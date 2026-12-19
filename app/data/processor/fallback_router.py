"""回退路由器 — 按优先级选择数据源，失败时降级。"""

import asyncio
import logging
import threading
import time
from typing import Dict, List, Optional

from app.data.processor.circuit_breaker import (
    CircuitBreaker,
    load_source_cooldown_config,
)
from app.data.processor.rate_limiter import RateLimiter
from app.data.processor.retry_policy import RetryPolicy
from app.data.processor.normalizer import Normalizer
from app.data.processor.validator import Validator
from app.data.core.market import is_market_sync_enabled
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.monitoring.source_health import SourceHealthMonitor
from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import DataSourceError, DataSourceUnavailableError, EmptyResultError
from app.data.sources.base.provider import BaseProvider

logger = logging.getLogger(__name__)

# 不区分标的的快照/列表域：basic_info（全市场股票列表）、market_quotes
# （全市场行情快照）。这些域的空结果是「快照整体为空」（源故障 / 上游
# 异常），与请求里带没带个股代码无关——单股刷新路径传入的 symbol 只是
# 触发者，不代表「该标的在此域无数据」，不参与逐标的空结果豁免。
_SYMBOL_INDEPENDENT_DOMAINS = frozenset({
    "basic_info", "market_quotes", "sector_quotes", "macro", "concepts",
})


def _is_batch_symbol(symbol) -> bool:
    """请求是否为全市场批量口径：symbol 为 None，或是「__」开头的伪代码（含 ``__all__``）。

    不区分标的的域有时用别的伪代码发起请求（如基础信息同步用 ``"__calendar__"``
    取交易日历），这类请求的空结果按整批为空处理，不走逐标的豁免。
    """
    return symbol is None or (isinstance(symbol, str) and symbol.startswith("__"))


def _is_cn_corporate_actions(market: str, domain: str) -> bool:
    """是否为 A 股公司行动域：按自然日稀疏扫描，空窗口/跳过源口径单独处理。"""
    return market == "CN" and domain == "corporate_actions"

# 交易日历的最长可信停更天数：最新开市日距今超过该值视为日历过期（同步
# 中断），回退库内行情日期。取值须覆盖真实市场最长闭市（春节连休加前后
# 周末约 10-12 天），取小了会把正常长假误判成日历过期。
_STALE_CALENDAR_MAX_GAP_DAYS = 12


# 进程级单例 — 同一进程内所有调用方共享同一份熔断器 / 限流器状态
_instance: Optional["FallbackRouter"] = None
_instance_lock = threading.Lock()


def _ensure_singleton() -> "FallbackRouter":
    """获取进程级 FallbackRouter 单例。

    所有调用方（refresh_service / sync_job / multi_source_basics_sync）
    共享同一份 circuit_breaker + rate_limiter 状态。
    """
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = FallbackRouter(
                    CapabilityRegistry(),
                    PriorityConfig(),
                )
    return _instance


def reset_singleton() -> None:
    """测试场景下重置单例（生产代码不应调用）。"""
    global _instance
    with _instance_lock:
        _instance = None


class FetchResult:
    """单次获取结果。"""

    def __init__(self):
        self.success: bool = False
        self.records: List[Dict] = []
        self.source: Optional[str] = None
        self.fallback_from: Optional[str] = None
        self.error: Optional[str] = None
        self.latency_ms: int = 0
        self.validation_errors: Optional[Dict] = None
        # 所有尝试过的源都返回业务性空结果（源正常、该标的无数据）时为 True；
        # 与「源故障」区分，供刷新服务把结果标成 no_data 而非 failed
        self.no_data: bool = False

    def finish_without_records(
        self, market: str, domain: str, failed: List[str], empty: List[str],
    ) -> None:
        """汇总已实际执行的来源。没有执行过的来源不能证明无数据，也不算失败。"""
        if failed:
            if empty:
                self.error = f"失败源: {', '.join(failed)}，无数据源: {', '.join(empty)}"
            else:
                self.error = f"所有源失败: {', '.join(failed)}"
        elif empty:
            self.no_data = True
            if _is_cn_corporate_actions(market, domain):
                self.source = empty[-1]
            self.error = f"所有源均无数据: {', '.join(empty)}"
        else:
            self.error = f"获取失败: {market}/{domain} 无可执行来源（全部跳过）"

    @property
    def data(self) -> List[Dict]:
        return self.records


class FallbackRouter:
    """回退路由器 — 选源 → 重试 → 降级 → 标准化 → 校验。

    建议使用 ``FallbackRouter.get_instance()`` 获取进程级单例，
    以便与 sync_job / refresh_service 等调用方共享熔断器与限流器状态。

    Note:
        单例状态保存在模块级 ``_instance`` / ``_instance_lock``（见文件顶部），
        类内部不再重复定义，避免双状态分裂。
    """

    def __init__(
        self,
        registry: CapabilityRegistry,
        priority: PriorityConfig,
        circuit_breaker: Optional[CircuitBreaker] = None,
        rate_limiter: Optional[RateLimiter] = None,
        retry_max_retries: int = 2,
    ):
        self._registry = registry
        self._priority = priority
        self._circuit = circuit_breaker or self._create_default_circuit_breaker()
        self._rate_limiter = rate_limiter or self._create_default_rate_limiter()
        self._normalizer = Normalizer()
        self._validator = Validator()
        self._health_monitor = SourceHealthMonitor()
        self._retry_max_retries = retry_max_retries
        # 源级重试配置（source_limits.yaml 的 retry: 块）；优先于全局默认
        self._retry_config: Dict[str, dict] = self._load_retry_config()

    @classmethod
    def get_instance(cls) -> "FallbackRouter":
        """获取进程级单例（首次调用时构造，后续复用）。

        保证 sync_job、refresh_service、multi_source_basics_sync
        等所有调用方共享同一份熔断器 + 限流器状态。
        """
        return _ensure_singleton()

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（仅测试用）。"""
        reset_singleton()

    @staticmethod
    def _create_default_circuit_breaker() -> CircuitBreaker:
        """从 source_limits.yaml 加载熔断冷却阶梯并构造 CircuitBreaker。"""
        try:
            steps_by_source = load_source_cooldown_config()
        except Exception as e:
            logger.warning(f"加载熔断冷却配置失败，使用默认阶梯: {e}")
            steps_by_source = {}
        return CircuitBreaker(source_cooldown_config=steps_by_source)

    @staticmethod
    def _create_default_rate_limiter() -> RateLimiter:
        """从 source_limits.yaml 加载限流配置。

        YAML 加载失败时 fail-safe 回退到 source_metadata（与 YAML 同源解析，
        含各字段默认值），不再维护与 YAML 漂移的硬编码兜底。
        """
        limiter = RateLimiter()

        try:
            from app.data.core.registry.source_metadata import SOURCE_METADATA

            for source, meta in SOURCE_METADATA.items():
                limiter.configure(
                    source,
                    rate_per_minute=meta.rate_per_minute,
                    polite_interval_ms=meta.polite_interval_ms,
                    rate_per_day=meta.rate_per_day,
                )
        except Exception as e:
            logger.warning(f"加载限流配置失败: {e}")

        return limiter

    @staticmethod
    def _load_retry_config() -> Dict[str, dict]:
        """从 source_limits.yaml 读取每个源的重试配置。

        YAML 字段（source 级）::

            retry:
              max_retries: 2
              backoff_base: 1.0

        读取失败返回空 dict，调用方回退到构造参数的全局默认值。
        """
        try:
            from app.data.config import load_yaml
            limits_config = load_yaml("source_limits.yaml")
        except Exception as e:
            logger.warning(f"加载重试配置失败，使用全局默认: {e}")
            return {}

        result: Dict[str, dict] = {}
        for source, cfg in limits_config.items():
            if not isinstance(cfg, dict):
                continue
            retry = cfg.get("retry")
            if isinstance(retry, dict):
                result[source] = {
                    "max_retries": int(retry.get("max_retries", 2)),
                    "backoff_base": float(retry.get("backoff_base", 1.0)),
                }
        return result

    async def fetch(
        self,
        market: str,
        domain: str,
        symbol: str,
        start_date: str = "1970-01-01",
        end_date: str = "2099-12-31",
        preferred_sources: Optional[List[str]] = None,
    ) -> FetchResult:
        """从最优数据源获取并处理数据。"""
        result = FetchResult()
        if not is_market_sync_enabled(market):
            result.error = "market_disabled"
            return result
        start = time.time()

        # None 与「__」开头的伪代码（如基础信息同步用 "__calendar__" 取交易日历）
        # 归一为全市场批量：下游按批量口径处理空结果（这类请求不针对某一只股票，
        # 整份为空是源的问题），provider 侧也不会把 None 混进 [symbol] 列表
        if _is_batch_symbol(symbol):
            symbol = "__all__"

        priority_list = await self._priority.get_priority(market, domain)
        sources = self._registry.get_ordered_sources(market, domain, user_priority=priority_list)
        if preferred_sources:
            preferred_order = {name: i for i, name in enumerate(preferred_sources)}
            original_order = {name: i for i, name in enumerate(sources)}
            sources.sort(
                key=lambda name: (
                    preferred_order.get(name, 999),
                    original_order.get(name, 999),
                )
            )

        if not sources:
            result.error = f"无可用数据源: {market}/{domain}"
            return result

        fallback_chain = []
        no_data_sources: List[str] = []
        default_exchange = {"CN": "SSE", "HK": "HKEX", "US": "NYSE"}.get(market, "SSE")

        for source_name in sources:
            status, records, verrs = await self.fetch_source(
                market, domain, source_name,
                lambda p, **fetch_options: self._fetch_raw(
                    p, domain, symbol, start_date, end_date, default_exchange,
                    market=market, **fetch_options,
                ),
                symbol=symbol,
            )
            if status == "failed":
                fallback_chain.append(source_name)
                continue
            if status == "no_data":
                # 业务性空结果：仍尝试次源（次源可能有该标的数据），但不计入故障链
                no_data_sources.append(source_name)
                continue
            if status == "skip":
                continue

            result.success = True
            result.records = records
            result.source = source_name
            result.latency_ms = int((time.time() - start) * 1000)
            if verrs:
                result.validation_errors = verrs
            if fallback_chain:
                result.fallback_from = " → ".join(fallback_chain)
            return result

        result.finish_without_records(market, domain, fallback_chain, no_data_sources)
        result.latency_ms = int((time.time() - start) * 1000)
        return result

    async def fetch_source(
        self,
        market: str,
        domain: str,
        source_name: str,
        raw_fetch,
        symbol: Optional[str] = None,
    ):
        """单数据源尝试：熔断检查 → 限流 → 重试获取 → 标准化 → 校验。

        仅由 fetch() 的循环体调用（全仓库无其他生产调用方）。

        Args:
            raw_fetch: 异步函数，接收 provider 并返回原始数据，CN 公司行动
                批量路径另接收 request_runner，将重试限定到当前上游请求。
                返回 ``_BATCH_NOT_SUPPORTED`` 哨兵表示源不支持该调用形态。
            symbol: 本次请求的标的，None 与 "__all__" 均表示全市场批量。
                仅用于区分空结果的熔断口径：逐标的空结果是业务常态（稀疏域
                只有部分标的有数据），豁免；整批为空更可能是源故障，计失败。

        Returns:
            (status, records, validation_errors)
            status: "success" / "failed"（已记熔断失败，应尝试次源）/
            "no_data"（业务性空结果：未计熔断失败，仍应尝试次源）/
            "skip"（源不可用或不支持，静默跳过，不计失败）
        """
        source_start = time.time()
        if _is_batch_symbol(symbol):
            symbol = "__all__"

        # 熔断检查：None=拒绝；0=Closed 常规放行；正数=本链持有半开探测令牌，
        # 结束时必须向熔断器回报（record_success / record_failure / clear_probe
        # 带令牌），探测状态才能轮转
        probe_token = self._circuit.acquire_permission(
            source_name, domain=domain, market=market
        )
        if probe_token is None:
            logger.debug(f"熔断跳过: {source_name}/{domain}")
            return "skip", [], None

        try:
            allowed, wait = await self._rate_limiter.acquire(source_name, domain)
            if not allowed:
                await asyncio.sleep(wait)
                # 等待期间熔断可能已被其他调用方触发；此时不应消耗已扣配额，归还之。
                # 探测链跳过复查：半开探测的许可不因别的调用链触发跳闸而失效
                if probe_token == 0 and self._circuit.is_open(
                    source_name, domain=domain, market=market
                ):
                    await self._rate_limiter.release(source_name, domain)
                    return "skip", [], None

            # M6 修复：acquire 成功后再检查一次熔断状态。
            # acquire 和 provider 调用之间有 await 切换点，其他协程可能在此期间
            # 触发熔断。虽然 Python 单线程 async 中该窗口很短，但若不检查会浪费
            # rate_limiter 配额（已扣配额但请求必然被熔断拒绝）。
            if probe_token == 0 and self._circuit.is_open(
                source_name, domain=domain, market=market
            ):
                await self._rate_limiter.release(source_name, domain)
                return "skip", [], None

            provider, adapter = await self._get_provider_adapter(market, source_name)
            if not provider or not adapter:
                # provider/adapter 获取失败：本链未发出请求，清理探测标记防残留
                self._circuit.clear_probe(
                    source_name, domain=domain, market=market, probe_token=probe_token
                )
                return "skip", [], None

            retry_cfg = self._retry_config.get(source_name, {})
            retry_policy = RetryPolicy(
                max_retries=retry_cfg.get("max_retries", self._retry_max_retries),
                backoff_base=retry_cfg.get("backoff_base", 1.0),
            )
            if _is_cn_corporate_actions(market, domain) and symbol == "__all__":
                # 逐次重试，防止后一个代码的瞬时错误触发全市场重抓。
                raw_data = await raw_fetch(provider, request_runner=retry_policy.execute_with_retry)
            else:
                raw_data = await retry_policy.execute_with_retry(raw_fetch, provider)

            # 批量模式不支持 → 静默跳过，不记录失败
            if raw_data is self._BATCH_NOT_SUPPORTED:
                logger.debug(f"源 {source_name}/{domain} 不支持批量模式，跳过")
                self._circuit.clear_probe(
                    source_name, domain=domain, market=market, probe_token=probe_token
                )
                return "skip", [], None

            if raw_data is None and _is_cn_corporate_actions(market, domain):
                raise DataSourceUnavailableError(source_name, domain, "接口未返回查询结果")

            if raw_data is None or (hasattr(raw_data, "empty") and raw_data.empty):
                # 空结果的口径按请求形态区分：
                # - 逐标的：该标的在此域本就可能无数据（两融/龙虎榜/大宗等稀疏域），
                #   记 EMPTY_RESULT 交由熔断器豁免，健康监控单独计 no_data——否则
                #   逐标的遍历时连续空结果会打开熔断，把同域后续标的整体短路；
                # - 全市场批量（symbol="__all__"）与不区分标的的快照域
                #   （basic_info / market_quotes）：整批/整份快照为空更可能是
                #   源故障，按真失败计。
                return self._handle_empty_result(
                    market, source_name, domain, symbol, source_start,
                    detail="empty data", probe_token=probe_token,
                ), [], None

            # M1 修复：区分"adapter 不支持该域"与"数据质量差"。
            # 不支持的域不应触发熔断。
            # normalize/validate 内部是 pandas 逐行处理（iterrows 等 CPU 密集逻辑），
            # 直接跑在事件循环上会在全量同步期间阻塞所有并发请求 → 卸载到线程池
            normalize_result = await asyncio.to_thread(
                self._normalizer.normalize_with_status, raw_data, domain, adapter
            )
            records = normalize_result.records
            if not records:
                if normalize_result.status == "error":
                    self._circuit.record_failure(
                        source_name, domain=domain, market=market,
                        probe_token=probe_token,
                    )
                self._health_monitor.record_call(
                    market,
                    source_name,
                    domain,
                    success=normalize_result.status != "error",
                    latency_ms=int((time.time() - source_start) * 1000),
                    error=f"normalize {normalize_result.status}",
                    circuit_state=self._circuit.get_state(source_name, domain=domain, market=market).value,
                )
                return "failed", [], None

            valid, errors = await asyncio.to_thread(
                self._validator.validate, records, domain, market
            )

            # 校验剔除的记录不等于源故障：仍记 success，但记录 warning 供排查
            dropped = len(records) - len(valid)
            if errors:
                logger.warning(
                    "数据校验剔除 %d/%d 条记录: market=%s domain=%s source=%s errors=%s",
                    dropped,
                    len(records),
                    market,
                    domain,
                    source_name,
                    errors[:5],
                )

            self._circuit.record_success(source_name, domain=domain, market=market)
            self._health_monitor.record_call(
                market,
                source_name,
                domain,
                success=True,
                latency_ms=int((time.time() - source_start) * 1000),
                circuit_state="closed",
            )
            validation_errors = None
            if errors:
                validation_errors = {
                    "dropped": dropped,
                    "total": len(records),
                    "samples": errors[:5],
                }
            return "success", valid, validation_errors

        except EmptyResultError as e:
            # 数据源明确表示「请求成功、上游无记录」：与路由内部拿到空 DataFrame
            # 同口径，逐标的和 CN 公司行动空窗口豁免熔断。
            logger.debug(f"源 {source_name}/{domain} 无记录: {e}")
            return self._handle_empty_result(
                market, source_name, domain, symbol, source_start,
                detail=str(e), probe_token=probe_token,
            ), [], None
        except DataSourceError as e:
            is_cn_actions = _is_cn_corporate_actions(market, domain)
            if is_cn_actions and e.code == DataErrorCode.NOT_SUPPORTED:
                # 源不支持该域：跳过，不能记为已检查的无事件，也不计入健康统计
                logger.debug(f"源 {source_name}/{domain} 不支持该域，跳过: {e}")
                self._circuit.clear_probe(
                    source_name, domain=domain, market=market,
                    probe_token=probe_token,
                )
                return "skip", [], None
            batch_missing = is_cn_actions and symbol == "__all__" and e.code == DataErrorCode.SYMBOL_NOT_FOUND
            if not batch_missing and e.code in (DataErrorCode.SYMBOL_NOT_FOUND, DataErrorCode.NOT_SUPPORTED):
                # 标的不存在 / 源不支持该域：业务性结果而非源故障，豁免熔断，
                # 健康监控按 no_data 计（不计失败，避免稀疏域拖垮域健康判定）
                self._circuit.record_failure(
                    source_name, domain=domain, market=market, error_code=e.code,
                    probe_token=probe_token,
                )
                self._health_monitor.record_call(
                    market,
                    source_name,
                    domain,
                    success=False,
                    latency_ms=int((time.time() - source_start) * 1000),
                    circuit_state=self._circuit.get_state(source_name, domain=domain, market=market).value,
                    no_data=True,
                )
                return "no_data", [], None
            # 其余异常照常计失败。EMPTY_RESULT 码但非 EmptyResultError 的
            # DataNotFoundError 属数据源侧未迁移完的兜底分支（吞掉了真实故障），
            # 防御性按真失败计（不传码，避免落进熔断器豁免清单）
            failure_code = None if batch_missing or e.code == DataErrorCode.EMPTY_RESULT else e.code
            self._circuit.record_failure(
                source_name, domain=domain, market=market, error_code=failure_code,
                probe_token=probe_token,
            )
            self._health_monitor.record_call(
                market,
                source_name,
                domain,
                success=False,
                latency_ms=int((time.time() - source_start) * 1000),
                error=str(e),
                circuit_state=self._circuit.get_state(source_name, domain=domain, market=market).value,
            )
            logger.warning(f"源 {source_name}/{domain} 失败: {e}")
            return "failed", [], None
        except NotImplementedError as e:
            # 源不支持该域（Provider 未覆写基类方法）：静默跳过，不记录失败
            # 避免错误地影响断路器状态和重试逻辑
            logger.debug(f"源 {source_name}/{domain} 不支持该域，跳过: {e}")
            self._circuit.clear_probe(
                source_name, domain=domain, market=market, probe_token=probe_token
            )
            return "skip", [], None
        except Exception as e:
            self._circuit.record_failure(
                source_name, domain=domain, market=market,
                probe_token=probe_token,
            )
            self._health_monitor.record_call(
                market,
                source_name,
                domain,
                success=False,
                latency_ms=int((time.time() - source_start) * 1000),
                error=str(e),
                circuit_state=self._circuit.get_state(source_name, domain=domain, market=market).value,
            )
            logger.warning(f"源 {source_name}/{domain} 异常: {e}")
            return "failed", [], None
        finally:
            # 请求被外层超时取消（refresh_service / prefetch 的 wait_for）等
            # 未向熔断器回报的路径兜底：CancelledError 是 BaseException 子类，
            # 不进 except Exception，若不清理，半开探测标记残留会让熔断器
            # 对该 key 跨冷却周期不自愈。令牌匹配使已回报过的清理成为空操作；
            # 清理不改变熔断状态，取消原样向上抛出（不吞）。
            if probe_token:
                self._circuit.clear_probe(
                    source_name, domain=domain, market=market,
                    probe_token=probe_token,
                )

    def _handle_empty_result(
        self,
        market: str,
        source_name: str,
        domain: str,
        symbol: Optional[str],
        source_start: float,
        detail: str = "empty data",
        probe_token: Optional[int] = None,
    ) -> str:
        """空结果的熔断与健康监控口径（逐标的和 A 股公司行动豁免）。

        返回 fetch_source 的 status："no_data"（无事件，未计熔断失败）或
        "failed"（全市场批量或不区分标的的快照域，已按真失败计）。
        """
        # 公司行动按自然日扫描，整个窗口没有除权除息也属正常。网络与格式异常另行上报。
        sparse_window = _is_cn_corporate_actions(market, domain)
        is_batch = not sparse_window and (symbol == "__all__" or domain in _SYMBOL_INDEPENDENT_DOMAINS)
        if is_batch:
            self._circuit.record_failure(
                source_name, domain=domain, market=market,
                probe_token=probe_token,
            )
        else:
            self._circuit.record_failure(
                source_name,
                domain=domain,
                market=market,
                error_code=DataErrorCode.EMPTY_RESULT,
                probe_token=probe_token,
            )
        self._health_monitor.record_call(
            market,
            source_name,
            domain,
            success=False,
            latency_ms=int((time.time() - source_start) * 1000),
            error=detail if is_batch else None,
            circuit_state=self._circuit.get_state(source_name, domain=domain, market=market).value,
            no_data=not is_batch,
        )
        return "failed" if is_batch else "no_data"

    async def _fetch_raw(
        self,
        provider,
        domain: str,
        symbol: str,
        start: str,
        end: str,
        exchange: str = "SSE",
        market: str = "",
        *,
        request_runner=None,
    ):
        if request_runner is not None:
            return await provider.get_corporate_actions(
                symbol=symbol, start_date=start, end_date=end, request_runner=request_runner,
            )
        # 带 symbol 参数的方法一律用关键字传参：具体 Provider 的签名可能在
        # symbol 之后插入自己的参数（如 get_dragon_tiger 的 trade_date），
        # 位置传参会把 start 绑到错位的形参上。
        method_map = {
            "basic_info": lambda: provider.get_stock_list(market=market),
            "trade_calendar": lambda: provider.get_trade_calendar(exchange, start, end),
            "daily_quotes": lambda: self._fetch_daily_quotes(provider, symbol, start, end),
            "index_quotes": lambda: provider.get_index_quotes(symbol=symbol, start_date=start, end_date=end),
            "daily_indicators": lambda: self._fetch_daily_indicators(provider, symbol, start, end),
            "financial_data": lambda: self._fetch_financial_batch(provider, symbol, start, end),
            "adj_factors": lambda: self._fetch_adj_factors_batch(provider, symbol, start, end),
            "corporate_actions": lambda: provider.get_corporate_actions(symbol=symbol, start_date=start, end_date=end),
            "news": lambda: provider.get_news(None if symbol == "__all__" else symbol, start_date=start, end_date=end),
            # 全市场批量时 symbols=None（传 ["__all__"] 会被源当成一只股票代码查询）
            "market_quotes": lambda: provider.get_market_quotes(None if symbol == "__all__" else [symbol]),
            "intraday_quotes": lambda: provider.get_intraday_quotes(symbol=symbol, start_date=start, end_date=end),
            "money_flow": lambda: self._fetch_money_flow_batch(provider, symbol, start, end),
            "margin_trading": lambda: self._fetch_margin_trading_batch(provider, symbol, start, end),
            "dragon_tiger": lambda: self._fetch_dragon_tiger_batch(provider, symbol, start, end),
            "block_trade": lambda: self._fetch_block_trade_batch(provider, symbol, start, end),
            "sector_quotes": lambda: provider.get_sector_quotes(
                symbol=symbol, start_date=start, end_date=end
            ),
            "dividend": lambda: provider.get_dividend(
                symbol=symbol, start_date=start, end_date=end
            ),
            "shareholder": lambda: provider.get_shareholder(
                symbol=symbol, start_date=start, end_date=end
            ),
            "research_reports": lambda: provider.get_research_reports(
                symbol=symbol, start_date=start, end_date=end
            ),
            "announcements": lambda: provider.get_announcements(
                symbol=symbol, start_date=start, end_date=end
            ),
            "macro": lambda: provider.get_macro(
                symbol=symbol, start_date=start, end_date=end
            ),
            "concepts": lambda: provider.get_concepts(
                symbol=symbol, start_date=start, end_date=end
            ),
            "trading_suspensions": lambda: provider.get_trading_suspensions(
                symbol=symbol, start_date=start, end_date=end
            ),
            "earnings_forecast": lambda: provider.get_earnings_forecast(
                symbol=symbol, start_date=start, end_date=end
            ),
        }
        method = method_map.get(domain)
        if method:
            return await method()
        return None

    # 批量模式不支持时返回此 sentinel，调用链应跳过而非记录失败
    _BATCH_NOT_SUPPORTED = object()

    async def _fetch_daily_quotes(self, provider, symbol: str, start: str, end: str):
        """获取日线行情：per-symbol 模式或按交易日批量模式。

        批量模式拉「最近 6 个交易日」（交易日历优先，库内行情日期兜底，
        两者并集）：逐 symbol 对全市场在 500 次/分钟配额下要 11+ 分钟且
        反复触发熔断；按 trade_date 分页批量只需 2 页/日。单日无数据
        （非交易日/未发布）跳过不阻塞其他日。
        """
        if symbol != "__all__":
            return await provider.get_daily_quotes(symbol, start, end)
        base_method = BaseProvider.get_daily_quotes_batch
        if type(provider).get_daily_quotes_batch is base_method:
            return self._BATCH_NOT_SUPPORTED

        from app.data.sources.base.exceptions import DataNotFoundError

        dates = await self._recent_sync_trade_dates(provider.market, 6)
        if not dates:
            return self._BATCH_NOT_SUPPORTED  # 无可用交易日，skip 不误记熔断

        import pandas as pd

        frames = []
        for d in dates:
            try:
                df = await provider.get_daily_quotes_batch(d)
            except DataNotFoundError:
                logger.debug(f"{provider.name} daily_quotes {d} 无数据，跳过")
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    async def _recent_sync_trade_dates(self, market: str, n: int) -> List[str]:
        """最近 n 个交易日（降序）：交易日历优先，库内行情日期兜底。

        窗口以交易日历上的开市日为准：日历知道「今天开市但库还没追上」的
        日期，而库内 distinct 永远只含已入库的旧日期——夜间批量要拉的正是
        当天，库内已有 n 个日期不代表不需要再拉新日期。日历不可用（未同步/
        查询失败/最新开市日距今超过最长节假日连休，即日历同步中断）时退回
        库内 distinct（此时只能滚动补库内已有日期）。

        当天行情尚未发布（发布晚于调度时刻）时，批量分支对该日拿到
        DataNotFoundError 会跳过不阻塞，次日窗口滚动仍含该日，自愈补齐。
        """
        try:
            from datetime import date, timedelta

            from app.data.schema.base.markets import MARKET_META, MarketType
            from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

            meta = MARKET_META.get(MarketType(market))
            if meta:
                end = date.today()
                # 回看 30 天：足以覆盖任意节假日连休下的 n（≤6）个开市日
                start = end - timedelta(days=30)
                docs = await TradeCalendarRepo().get_range(
                    meta.exchanges[0] if meta.exchanges else "", market,
                    start.isoformat(), end.isoformat(),
                )
                open_days = sorted(
                    (d["cal_date"] for d in docs if d.get("is_open") and d.get("cal_date")),
                    reverse=True,
                )
                if open_days:
                    newest_gap = (end - date.fromisoformat(open_days[0])).days
                    if newest_gap > _STALE_CALENDAR_MAX_GAP_DAYS:
                        # 日历停在最长连休之外（同步中断）：继续用它会让窗口
                        # 永远停在过期开市日，既不回退也不补新日期——按日历
                        # 不可用处理，回退库内行情日期
                        logger.debug(
                            "交易日历过期（最新开市日距今 %d 天），回退库内行情日期: %s/%s",
                            newest_gap, market, open_days[0],
                        )
                    else:
                        return open_days[:n]
        except Exception as e:
            logger.debug(f"交易日历不可用，回退库内行情日期: {e}")
        return await self._recent_quote_trade_dates(market, n)

    async def _fetch_daily_indicators(self, provider, symbol: str, start: str, end: str):
        """获取每日指标：per-symbol 模式或按日期批量模式。

        批量模式与 daily_quotes 相同的 6 个交易日滚动窗口（逐日请求、
        单日无数据跳过），自愈迟发布与单日失败；调用方显式指定单日
        （start == end，如基础信息批量同步附带的最新交易日拉取）时尊重
        原单日语义。
        """
        if symbol == "__all__":
            # 仅当 provider 真正覆写了 get_daily_indicators_batch 才调用
            base_method = BaseProvider.get_daily_indicators_batch
            provider_method = type(provider).get_daily_indicators_batch
            if provider_method is base_method:
                # 未覆写 → 不支持批量模式
                return self._BATCH_NOT_SUPPORTED

            if start == end:
                return await provider.get_daily_indicators_batch(end)

            from app.data.sources.base.exceptions import DataNotFoundError

            dates = await self._recent_sync_trade_dates(provider.market, 6)
            if not dates:
                return self._BATCH_NOT_SUPPORTED  # 无可用交易日，skip 不误记熔断

            import pandas as pd

            frames = []
            for d in dates:
                try:
                    df = await provider.get_daily_indicators_batch(d)
                except DataNotFoundError:
                    logger.debug(f"{provider.name} daily_indicators {d} 无数据，跳过")
                    continue
                if df is not None and not df.empty:
                    frames.append(df)
            if not frames:
                return pd.DataFrame()
            return pd.concat(frames, ignore_index=True)
        return await provider.get_daily_indicators(symbol, start, end)

    async def _fetch_financial_batch(self, provider, symbol: str, start: str, end: str):
        """获取财务数据：per-symbol 模式或按报告期批量模式（一次全市场）。

        逐 symbol 对全市场不可行（~5400 股 × 多表在限流下必熔断）；
        报告期窗口由 provider 实现自决（如最近 5 期，每日重拉覆盖迟披露）。
        """
        if symbol != "__all__":
            return await provider.get_financial_data(symbol, start, end)
        base_method = BaseProvider.get_financial_data_batch
        if type(provider).get_financial_data_batch is base_method:
            return self._BATCH_NOT_SUPPORTED
        return await provider.get_financial_data_batch()

    async def _fetch_adj_factors_batch(self, provider, symbol: str, start: str, end: str):
        """获取复权因子：per-symbol 模式或按交易日批量模式。

        批量拉最近 6 个交易日（与 daily_quotes 同窗口）：复权因子随行情
        每日发布，窗口式重拉可自愈单日缺失；单日无数据（停市/未发布）
        跳过不阻塞其他日。BaseProvider 未定义批量基方法（改动范围受限），
        能力探测用 getattr——仅覆写了该方法的源（CN tushare）进入批量分支，
        其余源返回 _BATCH_NOT_SUPPORTED 静默跳过，不误记熔断。
        """
        if symbol != "__all__":
            return await provider.get_adj_factors(symbol, start, end)
        batch_method = getattr(provider, "get_adj_factors_batch", None)
        if not callable(batch_method):
            return self._BATCH_NOT_SUPPORTED

        from app.data.sources.base.exceptions import DataNotFoundError

        dates = await self._recent_sync_trade_dates(provider.market, 6)
        if not dates:
            return self._BATCH_NOT_SUPPORTED  # 无可用交易日，skip 不误记熔断

        import pandas as pd

        frames = []
        for d in dates:
            try:
                df = await batch_method(d)
            except DataNotFoundError:
                logger.debug(f"{provider.name} adj_factors {d} 无数据，跳过")
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    async def _fetch_margin_trading_batch(self, provider, symbol: str, start: str, end: str):
        """获取融资融券明细：per-symbol 模式或按交易日批量模式。

        批量拉最近 6 个交易日（两融明细每日盘后更新上一交易日数据，
        窗口式重拉可自愈延迟发布）；单日无数据跳过不阻塞其他日。
        能力探测同 _fetch_adj_factors_batch（getattr，见其注释）。
        """
        if symbol != "__all__":
            return await provider.get_margin_trading(symbol, start, end)
        batch_method = getattr(provider, "get_margin_trading_batch", None)
        if not callable(batch_method):
            return self._BATCH_NOT_SUPPORTED

        from app.data.sources.base.exceptions import DataNotFoundError

        dates = await self._recent_sync_trade_dates(provider.market, 6)
        if not dates:
            return self._BATCH_NOT_SUPPORTED  # 无可用交易日，skip 不误记熔断

        import pandas as pd

        frames = []
        for d in dates:
            try:
                df = await batch_method(d)
            except DataNotFoundError:
                logger.debug(f"{provider.name} margin_trading {d} 无数据，跳过")
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    async def _fetch_dragon_tiger_batch(self, provider, symbol: str, start: str, end: str):
        """龙虎榜：per-symbol 查询或全市场按交易日批量。

        Tushare top_list 的全市场语义是「按 trade_date 拉当日榜单」——调度
        增量同步只带 start/end 区间（不带 trade_date），直连会把区间参数传给
        按日接口而拿不到数据。因此对带 trade_date 形参的源按 6 个交易日窗口
        逐日调用合并；区间语义的源（akshare）保持 symbol=None + 区间透传。
        单日无数据（未出榜/停市）跳过不阻塞其他日。
        """
        if symbol != "__all__":
            return await provider.get_dragon_tiger(symbol=symbol, start_date=start, end_date=end)
        if self._provider_supports_trade_date(provider, "get_dragon_tiger"):
            return await self._fetch_by_trade_dates(
                provider, provider.market, "get_dragon_tiger", "dragon_tiger")
        return await provider.get_dragon_tiger(symbol=None, start_date=start, end_date=end)

    async def _fetch_block_trade_batch(self, provider, symbol: str, start: str, end: str):
        """大宗交易：per-symbol 查询或全市场按交易日批量（api 层自行分页）。"""
        if symbol != "__all__":
            return await provider.get_block_trade(symbol=symbol, start_date=start, end_date=end)
        if self._provider_supports_trade_date(provider, "get_block_trade"):
            return await self._fetch_by_trade_dates(
                provider, provider.market, "get_block_trade", "block_trade")
        return await provider.get_block_trade(symbol=None, start_date=start, end_date=end)

    @staticmethod
    def _provider_supports_trade_date(provider, method_name: str) -> bool:
        """provider 的取数方法是否带 trade_date 形参（tushare 按日接口族）。"""
        import inspect

        try:
            params = inspect.signature(getattr(type(provider), method_name)).parameters
            return "trade_date" in params
        except (TypeError, ValueError):
            return False

    async def _fetch_by_trade_dates(self, provider, market: str,
                                    method_name: str, domain: str):
        """按 6 个交易日窗口逐日调用 provider 的按日接口并合并结果。"""
        from app.data.sources.base.exceptions import DataNotFoundError

        dates = await self._recent_sync_trade_dates(market, 6)
        if not dates:
            return self._BATCH_NOT_SUPPORTED  # 无可用交易日，skip 不误记熔断

        import pandas as pd

        method = getattr(provider, method_name)
        frames = []
        for d in dates:
            try:
                df = await method(symbol=None, trade_date=d)
            except DataNotFoundError:
                logger.debug(f"{provider.name} {domain} {d} 无数据，跳过")
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    async def _fetch_money_flow_batch(self, provider, symbol: str, start: str, end: str):
        """获取资金流向：per-symbol 模式或按交易日批量模式。

        批量拉最近 6 个交易日（引擎资金窗口 5 日 + 1 日冗余）：当日发布
        延迟或某日失败可由次日窗口自愈，首次部署即完成引擎窗口回填，
        无需独立回填脚本。单日无数据（停市/未发布）跳过不阻塞其他日。
        """
        if symbol != "__all__":
            return await provider.get_money_flow(symbol, start, end)
        base_method = BaseProvider.get_money_flow_batch
        if type(provider).get_money_flow_batch is base_method:
            return self._BATCH_NOT_SUPPORTED

        from app.data.sources.base.exceptions import DataNotFoundError

        dates = await self._recent_quote_trade_dates(provider.market, 6)
        if not dates:
            return self._BATCH_NOT_SUPPORTED  # 本地无行情日期，skip 不误记熔断

        import pandas as pd

        frames = []
        for d in dates:
            try:
                df = await provider.get_money_flow_batch(d)
            except DataNotFoundError:
                logger.debug(f"{provider.name} money_flow {d} 无数据，跳过")
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    async def _recent_quote_trade_dates(self, market: str, n: int) -> List[str]:
        """从 daily_quotes 取最近 n 个交易日（降序）——批量资金流日期窗口来源。"""
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        db = get_motor_db()
        distinct = await db[get_collection_name("daily_quotes", market)].distinct(
            "trade_date"
        )
        return sorted([d for d in distinct if d], reverse=True)[:n]

    async def _get_provider_adapter(self, market: str, source_name: str):
        try:
            if market == "CN":
                from app.data.sources.cn import get_cn_provider, get_cn_adapter

                return get_cn_provider(source_name), get_cn_adapter(source_name)
            elif market == "HK":
                from app.data.sources.hk import get_hk_provider, get_hk_adapter

                return get_hk_provider(source_name), get_hk_adapter(source_name)
            elif market == "US":
                from app.data.sources.us import get_us_provider, get_us_adapter

                return get_us_provider(source_name), get_us_adapter(source_name)
        except Exception as e:
            logger.debug(f"获取 Provider/Adapter 失败: {e}")
        return None, None
