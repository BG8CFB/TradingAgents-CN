"""数据刷新服务 — 按需刷新指定股票数据。"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, List, Optional, Tuple

from app.data.core.domain import DataDomain
from app.data.core.result import RefreshResult, DomainRefreshResult
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.schema.base.enums import RefreshStatus
from app.data.storage.mongo.repositories.adj_factors_repo import AdjFactorsRepo
from app.data.storage.redis.locks import DistributedLock
from app.data.storage.cache.memory_cache import TTLCache

if TYPE_CHECKING:
    from app.data.processor.fallback_router import FallbackRouter

logger = logging.getLogger(__name__)

_cooldown_cache = TTLCache(default_ttl=300)  # 5 分钟冷却
_SUPPORTED_ON_DEMAND_DOMAINS = {
    "basic_info",
    "trade_calendar",
    "daily_quotes",
    "daily_indicators",
    "adj_factors",
    "corporate_actions",
    "financial_data",
    "news",
    "market_quotes",
    # 分析前预拉取扩展域
    "intraday_quotes",
    "money_flow",
    "margin_trading",
    "dragon_tiger",
    "block_trade",
}

# 按日期增量刷新的域：{domain: (date_field, default_lookback_days)}
_INCREMENTAL_DOMAINS = {
    "daily_quotes": ("trade_date", 60),
    "daily_indicators": ("trade_date", 60),
    "financial_data": ("report_period", 365),
    "intraday_quotes": ("datetime", 5),
    "money_flow": ("trade_date", 60),
    "margin_trading": ("trade_date", 60),
    "dragon_tiger": ("trade_date", 60),
    "block_trade": ("trade_date", 60),
    "corporate_actions": ("ex_date", 365),
    "news": ("publish_time", 7),
}

# 整只替换的域：按需刷新时取全历史并替换该标的的整段序列，不按库内最新日期增量拉。
# 复权因子：各数据源的累计因子算法不同（同一只股票同一天相差约一成，比值还随历史
# 变化），增量写入会把两个来源的行拼在同一只股票里；整只替换让这只股票始终只跟随
# 当时可用的那一个来源。history_days 对这些域没有意义
_WHOLE_REPLACE_DOMAINS = {"adj_factors"}

# history_days 的上限（自然日，约 10 年）：刷新服务夹取用，路由层的入参校验
# 引用的是同一个值（经 app.data.core.interface 导出），两处不会各写一份而漂移
HISTORY_DAYS_MAX_DAYS = 3650
# 按域的更严上限：分钟线单股单日数百根、拉数千天既不可行也无意义；新闻回看
# 1 年足够。不在表里的域用 HISTORY_DAYS_MAX_DAYS。超过上限的请求按上限执行并记日志
_HISTORY_DAYS_DOMAIN_CAPS = {
    "intraday_quotes": 30,
    "news": 365,
}


class DataRefreshService:
    """数据刷新服务 — 编排按需刷新流程。"""

    def __init__(self, capability_registry: CapabilityRegistry, priority_config: PriorityConfig):
        self._registry = capability_registry
        self._priority = priority_config
        self._router: Optional["FallbackRouter"] = None

    def _get_router(self):
        """获取或创建缓存的 FallbackRouter 实例（断路器和限流器状态跨调用保持）。

        使用进程级单例，与 sync_job / multi_source_basics_sync 共享状态。
        """
        if self._router is None:
            from app.data.processor.fallback_router import FallbackRouter
            self._router = FallbackRouter.get_instance()
        return self._router

    async def refresh(
        self,
        market: str,
        symbol: str,
        domains: Optional[List[str]] = None,
        force: bool = False,
        timeout: int = 30,
        history_days: Optional[int] = None,
    ) -> RefreshResult:
        """刷新指定股票的数据。

        Args:
            market: 市场 (CN/HK/US)
            symbol: 股票代码
            domains: 要刷新的域列表（None = 全部）
            force: 是否强制刷新（忽略冷却期）
            timeout: 超时秒数
            history_days: 期望的历史深度（自然日）。None=纯增量（从库内最新
                记录前 7 天起拉）；给了 N 则当且仅当库内已有历史不足 N 天时，
                把起点拉到「今天 − N 天」补齐——已有足够历史则仍是纯增量。
                上限见 HISTORY_DAYS_MAX_DAYS 与 _HISTORY_DAYS_DOMAIN_CAPS。
                整只替换的域（见 _WHOLE_REPLACE_DOMAINS）总是取全历史，不用它

        Returns:
            RefreshResult 刷新结果
        """
        result = RefreshResult(symbol=symbol, market=market)
        start_time = time.time()

        if domains is None:
            domains = [d.value for d in DataDomain if d.value in _SUPPORTED_ON_DEMAND_DOMAINS]
        else:
            domains = list(domains)

        # 并行刷新各域
        tasks = []
        for domain in domains:
            tasks.append(self._refresh_domain(market, symbol, domain, force, timeout, history_days))

        domain_results = await asyncio.gather(*tasks, return_exceptions=True)

        for i, dr in enumerate(domain_results):
            if isinstance(dr, Exception):
                result.domains[domains[i]] = DomainRefreshResult(
                    domain=domains[i], status="failed", error=str(dr)
                )
            else:
                result.domains[domains[i]] = dr

        result.total_latency_ms = int((time.time() - start_time) * 1000)
        result.compute_status()
        return result

    async def _get_incremental_date_range(
        self, market: str, symbol: str, domain: str,
        history_days: Optional[int] = None,
    ) -> Tuple[str, str, Optional[str]]:
        """查询 MongoDB 最新记录，计算增量拉取的日期范围。

        Returns:
            (start_date, end_date, latest_db_date) —
            start_date 为最新记录日期往前 7 天（重叠容错）；
            end_date 为最近交易日（非交易日回退，避免周末空请求）；
            latest_db_date 为库中已有最新日期（"%Y-%m-%d" 或 None），
            调用方可据此判断数据是否已是最新。
            若无历史数据则 start 回退到默认 lookback。

        history_days 的「已有 ≥ N 天」按首尾跨度（最新 − 最早）判定：
        中间的缺口（停牌、稀疏域、历史同步中断）不触发补齐——按需刷新
        保证的是历史深度下限，不是连续性；稀疏域若改按实际行数判定会
        每次刷新都重拉全区间。中间缺口的补齐走完整性巡检 / 修复脚本，
        不在本服务职责内（已知边界，遗留）。
        """
        date_field, default_lookback = _INCREMENTAL_DOMAINS[domain]
        latest_db_date: Optional[str] = None
        earliest_db_date: Optional[str] = None

        try:
            from app.data.storage.mongo.client import get_motor_db
            from app.data.storage.mongo.collections import get_collection_name

            db = get_motor_db()
            coll_name = get_collection_name(domain, market)
            doc = await db[coll_name].find_one(
                {"symbol": symbol},
                {date_field: 1},
                sort=[(date_field, -1)],
            )
            first_doc = await db[coll_name].find_one(
                {"symbol": symbol},
                {date_field: 1},
                sort=[(date_field, 1)],
            )

            if doc and doc.get(date_field):
                latest = doc[date_field]
                if len(str(latest)) >= 10:
                    latest_date = datetime.strptime(str(latest)[:10], "%Y-%m-%d")
                else:
                    latest_date = datetime.strptime(str(latest), "%Y%m%d")
                latest_db_date = latest_date.strftime("%Y-%m-%d")
                start = (latest_date - timedelta(days=7)).strftime("%Y-%m-%d")
            else:
                start = (datetime.now(timezone.utc) - timedelta(days=default_lookback)).strftime("%Y-%m-%d")

            if first_doc and first_doc.get(date_field):
                v = str(first_doc[date_field])
                try:
                    ed = datetime.strptime(v[:10] if len(v) >= 10 else v,
                                           "%Y-%m-%d" if len(v) >= 10 else "%Y%m%d")
                    earliest_db_date = ed.strftime("%Y-%m-%d")
                except ValueError:
                    earliest_db_date = None
        except Exception as e:
            logger.debug(f"查询最新日期失败，使用默认范围: {e}")
            start = (datetime.now(timezone.utc) - timedelta(days=default_lookback)).strftime("%Y-%m-%d")

        # 期望历史深度（「同步 N 天」）：库内已有 ≥ N 天历史 → 纯增量；
        # 不足 N 天（含无历史）→ 把 start 夹到「今天 − N 天」补齐。单位自然日，
        # 按域设上限。同一条 (symbol, trade_date) 主键 upsert 覆盖写入。
        if history_days:
            try:
                cap = _HISTORY_DAYS_DOMAIN_CAPS.get(domain, HISTORY_DAYS_MAX_DAYS)
                days = max(1, min(int(history_days), cap))
                if days < int(history_days):
                    logger.info(
                        f"history_days={history_days} 超过 {market}/{domain} 的上限 {cap}，{symbol} 按 {days} 天执行"
                    )
                span_days = (
                    (datetime.strptime(latest_db_date, "%Y-%m-%d")
                     - datetime.strptime(earliest_db_date, "%Y-%m-%d")).days
                    if latest_db_date and earliest_db_date else 0
                )
                if span_days < days:
                    floor = (
                        datetime.now(timezone.utc) - timedelta(days=days)
                    ).strftime("%Y-%m-%d")
                    if floor < start:
                        start = floor
            except (TypeError, ValueError):
                pass

        # end_date 回退到最近交易日，避免周末/节假日请求空数据
        from app.data.core.market import get_latest_trade_day

        try:
            ltd = await get_latest_trade_day(market)
            if ltd is not None:
                end = ltd.strftime("%Y-%m-%d")
            else:
                end = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        except Exception as e:
            logger.debug(f"查询最近交易日失败，降级为今天: {e}")
            end = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        return start, end, latest_db_date

    async def _refresh_domain(
        self, market: str, symbol: str, domain: str, force: bool, timeout: int,
        history_days: Optional[int] = None,
    ) -> DomainRefreshResult:
        """刷新单个域。"""
        start = time.time()
        dr = DomainRefreshResult(domain=domain, status="pending")

        if domain not in _SUPPORTED_ON_DEMAND_DOMAINS:
            dr.status = "failed"
            dr.error = f"按需刷新暂不支持该域: {domain}"
            dr.latency_ms = int((time.time() - start) * 1000)
            return dr

        # 冷却期检查
        cooldown_key = f"cooldown:{market}:{symbol}:{domain}"
        if not force and _cooldown_cache.get(cooldown_key):
            dr.status = "fresh"
            return dr

        # 获取分布式锁
        lock = DistributedLock(f"lock:{market}:{domain}:{symbol}", ttl=timeout)
        acquired = await lock.acquire_with_wait(max_wait=5)
        if not acquired:
            # 另一刷新正在持有该 (market, domain, symbol) 锁——这是预期并发去重，
            # 不是失败。标记为 skipped 以避免被误判为 PARTIAL/FAILED。
            dr.status = RefreshStatus.SKIPPED.value
            dr.error = "另一刷新正在进行"
            dr.latency_ms = int((time.time() - start) * 1000)
            return dr

        try:
            router = self._get_router()

            # 增量域：只拉取最新记录之后的数据
            fetch_kwargs = {}
            end_date: Optional[str] = None
            latest_db_date: Optional[str] = None
            if domain in _INCREMENTAL_DOMAINS:
                start_date, end_date, latest_db_date = await self._get_incremental_date_range(
                    market, symbol, domain, history_days
                )
                fetch_kwargs["start_date"] = start_date
                fetch_kwargs["end_date"] = end_date

            fetch_result = await asyncio.wait_for(
                router.fetch(market, domain, symbol, **fetch_kwargs),
                timeout=timeout,
            )

            # 区分"源失败"与"源正常但无新数据"：
            # 若库中已有最新日期 >= 请求 end_date（最近交易日），说明数据已是最新，
            # 即使源返回空也属正常（无新增交易日），标 fresh 而非 failed。
            if not fetch_result.success:
                if latest_db_date and end_date and latest_db_date >= end_date:
                    dr.status = "fresh"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                if fetch_result.no_data:
                    # 所有源都正常但无记录（稀疏域常态，如该标的从无两融数据）：
                    # 不是失败，不写库、不记 checkpoint；下游（预拉取/前端）按
                    # 「无数据」呈现而非报错
                    dr.status = "no_data"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                dr.status = "failed"
                dr.error = fetch_result.error or "所有数据源失败"
                dr.fallback_from = fetch_result.fallback_from
                dr.latency_ms = int((time.time() - start) * 1000)
                return dr

            if not fetch_result.records:
                dr.status = "fresh"
                dr.source = fetch_result.source
                dr.latency_ms = int((time.time() - start) * 1000)
                return dr

            count = (
                await self._replace_whole_symbol(symbol, fetch_result.records, domain, market)
                if domain in _WHOLE_REPLACE_DOMAINS
                else await self._write_to_mongo(fetch_result.records, domain, market)
            )

            dr.status = "refreshed"
            dr.source = fetch_result.source
            dr.fallback_from = fetch_result.fallback_from
            dr.record_count = count
            dr.latency_ms = int((time.time() - start) * 1000)

            # 写 checkpoint，让 Dashboard 状态可见（手动单股刷新）。
            # 失败不阻断刷新主流程。
            try:
                from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

                await MetadataRepo().update_checkpoint(
                    market=market,
                    domain=domain,
                    source=fetch_result.source or "",
                    last_sync_date=end_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    record_count=count,
                    status="success",
                    duration_ms=dr.latency_ms,
                    scope="single",
                    trigger="manual",
                    symbol=symbol,
                )
            except Exception as cp_err:
                logger.debug(f"写 checkpoint 失败（不影响刷新结果）: {cp_err}")

            _cooldown_cache.set(cooldown_key, True, ttl=300)
            return dr

        except asyncio.TimeoutError:
            dr.status = "timeout"
            dr.error = f"超时 ({timeout}s)"
            dr.latency_ms = int((time.time() - start) * 1000)
            return dr
        except Exception as e:
            logger.warning(f"刷新 {market}/{symbol}/{domain} 失败: {e}")
            dr.status = "failed"
            dr.error = str(e)
            dr.latency_ms = int((time.time() - start) * 1000)
            return dr

        finally:
            await lock.release()

    async def _write_to_mongo(self, records: list, domain: str, market: str) -> int:
        """写入 MongoDB。通过 DataInterface 单例获取 Reader，避免创建多余实例。"""
        repo = self._get_repo(domain)
        if repo:
            return await repo.upsert_many(records, market)
        return 0

    async def _replace_whole_symbol(
        self, symbol: str, records: list, domain: str, market: str
    ) -> int:
        """整只替换：用这次取到的全历史序列替换该标的在库内的整段序列。

        走仓储的 replace_symbol（带「新序列必须覆盖库内首末日」的校验，校验不过抛
        ValueError，由 _refresh_domain 记成 failed）。
        """
        repo = self._get_repo(domain)
        if repo is None:
            return 0
        if isinstance(repo, AdjFactorsRepo):
            return await repo.replace_symbol(symbol, records, market)
        return await repo.upsert_many(records, market)

    @staticmethod
    def _get_repo(domain: str):
        """取该域的仓储：优先经 DataInterface 的 Reader，取不到时降级直接建 Reader。"""
        try:
            from app.data.core.interface import DataInterface
            return DataInterface.get_instance().reader._get_repo(domain)
        except Exception as e:
            logger.debug(f"通过 DataInterface 获取 Reader 失败，降级创建: {e}")
            from app.data.core.reader import Reader
            return Reader()._get_repo(domain)
