"""DataInterface — 数据平台统一门面。消费层的唯一入口。"""

import asyncio
import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo

from app.data.core.as_of import compute_data_cutoff, normalize_as_of
from app.data.core.errors import DataUnavailableError
from app.data.core.index_universe import index_quote_window
from app.data.core.result import RefreshResult
from app.data.core.reader import Reader
from app.data.core.refresh_service import HISTORY_DAYS_MAX_DAYS, DataRefreshService
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.core.symbols import normalize_symbol
from app.data.storage.cache.memory_cache import TTLCache
from app.data.storage.mongo.repositories.chat_repo import ChatRepo

# 消费方可从本门面直接取用的数据层常量：history_days 的上限（路由层入参校验用）；
# ChatRepo 供服务层可注入构造参数做类型注解，避免服务层直接导入存储包
__all__ = ["DataInterface", "ChatRepo", "HISTORY_DAYS_MAX_DAYS", "database_reads_only"]

logger = logging.getLogger(__name__)

_DATABASE_READS_ONLY: ContextVar[bool] = ContextVar(
    "database_reads_only", default=False
)


@contextmanager
def database_reads_only() -> Iterator[None]:
    """只读库上下文：作用域内 ``DataInterface.read`` 忽略 auto_refresh 补数。

    用于历史回放与编排测试，避免读库为空或异常时触发外部数据源写入。
    只约束 ``read`` 的按需补采，不禁止手动 ``refresh``、写接口或其他外部访问。
    支持嵌套，退出（含异常）时恢复外层值。
    """
    token = _DATABASE_READS_ONLY.set(True)
    try:
        yield
    finally:
        _DATABASE_READS_ONLY.reset(token)


_instance: Optional["DataInterface"] = None
_instance_lock = threading.Lock()

_VALID_MARKETS = ("CN", "HK", "US")


def _normalize_market(market: str) -> str:
    """市场标识入口归一（大小写不敏感），非法值 fail-fast。"""
    m = (market or "").strip().upper()
    if m not in _VALID_MARKETS:
        raise ValueError(f"未知市场类型: {market!r}（支持 CN/HK/US）")
    return m


async def _estimated_count(coll) -> int:
    """集合总行数：优先元数据计数（千万级集合避免全表扫描）。

    集合实现没有 estimated_document_count（如测试内存模拟集合）时回退
    count_documents({})——否则属性缺失被上层宽 except 吞掉，看板会把
    该域记成 records: 0。
    """
    fn = getattr(coll, "estimated_document_count", None)
    if fn is not None:
        return await fn()
    return await coll.count_documents({})


class DataInterface:
    """数据平台统一接口（单例门面）。

    组合 Reader + RefreshService + CapabilityRegistry + PriorityConfig。
    消费层只通过此类访问数据。
    """

    def __init__(self, sync_trigger_callback=None):
        self.reader = Reader()
        self._registry = CapabilityRegistry()
        self._priority = PriorityConfig()
        self.refresh_service = DataRefreshService(self._registry, self._priority)
        self._sync_trigger_callback = sync_trigger_callback

        from app.data.storage.mongo.repositories.analysis_tasks_repo import (
            AnalysisTasksRepo,
        )
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo
        from app.data.storage.mongo.repositories.screening_insights_repo import (
            ScreeningInsightsRepo,
        )
        from app.data.storage.mongo.repositories.screening_recommendations_repo import (
            ScreeningRecommendationsRepo,
        )
        from app.data.storage.mongo.repositories.screening_runs_repo import (
            ScreeningRunsRepo,
        )
        from app.data.storage.mongo.repositories.screening_strategy_templates_repo import (
            ScreeningStrategyTemplatesRepo,
        )

        self._metadata_repo = MetadataRepo()
        # 应用记录领域仓储：均无连接状态，操作经数据库管理器取当前连接
        self.chat = ChatRepo()
        self.analysis_tasks = AnalysisTasksRepo()
        self.screening_runs = ScreeningRunsRepo()
        self.screening_insights = ScreeningInsightsRepo()
        self.screening_recommendations = ScreeningRecommendationsRepo()
        self.screening_templates = ScreeningStrategyTemplatesRepo()
        # Dashboard 统计 60s 共享缓存（stats 与 overview 各自键位、键含 market+domains）：
        # 数据本身分钟级更新，同步后 60s 内 dashboard 数字略旧是可接受的
        self._dashboard_cache = TTLCache(default_ttl=60)

    @classmethod
    def get_instance(cls) -> "DataInterface":
        """获取全局单例。"""
        global _instance
        if _instance is None:
            with _instance_lock:
                if _instance is None:
                    _instance = cls()
        return _instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（测试用）。"""
        global _instance
        with _instance_lock:
            _instance = None

    async def ensure_indexes(self) -> None:
        """启动期业务集合索引保障（应用层组装时调用一次）。

        业务集合索引的唯一事实源在 storage/mongo/index_definitions.py；
        core.database 不再 import 数据模块，由应用层经本契约入口触发。
        """
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.index_definitions import ensure_all_market_indexes

        await ensure_all_market_indexes(get_motor_db())

    def reset_connections(self) -> None:
        """应用关闭前清除 MongoDB 桥接缓存，Redis 每次直接读取应用当前连接。"""
        from app.data.storage.mongo import client as mongo_bridge

        mongo_bridge.reset_client()
        logger.info("数据侧连接桥接缓存已重置")

    # ── 数据读取 ──

    async def read(
        self,
        market: str,
        domain: str,
        symbol: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        filters: Optional[Dict] = None,
        *,
        auto_refresh: bool = False,
        refresh_timeout: int = 30,
        as_of: Optional[str] = None,
    ) -> Dict:
        """读取标准数据（消费方唯一读入口）。

        Args:
            market: 市场 (CN/HK/US，大小写不敏感)
            domain: 数据域 (basic_info/daily_quotes/...)，未注册域抛 ValueError
            symbol: 股票代码（可选，容忍多种写法：``000001.SZ`` / ``sz000001`` /
                ``1`` 均归一为存储口径；envelope 的 symbol 回显归一化结果）
            start_date: 起始日期（可选）
            end_date: 结束日期（可选）
            filters: 额外过滤条件（可选，如 list_status/statement_type 等）
            auto_refresh: 库空时自动触发该域按需刷新后重读一次（需 symbol，
                无 symbol 时该选项无效）。刷新自身失败不抛异常，落 refresh 摘要。
                处于 database_reads_only() 上下文时被忽略（不触发补数，读异常照常抛出）。
            refresh_timeout: auto_refresh 的刷新超时秒数
            as_of: 历史时点（YYYY-MM-DD 或 ISO 时间）。给定时只返回该时点
                已公开/已产生的数据：业务日期 <= as_of（end_date 超界被截断）；
                financial_data 按 announce_date 过滤且缺失公告日的记录不返回；
                news 按 publish_time 过滤。auto_refresh 的补数同样按 as_of 截断。

        Returns:
            envelope dict：{"data", "freshness", "market", "symbol", "domain",
            "auto_refreshed", "refresh", "as_of", "data_cutoff"}。
            as_of 回显归一化后的入参（未传为 None）；data_cutoff 为本次可见
            数据的最新截止日期/时间（字符串，空结果 None）。形状不变式：
            列表语义域 data 恒为 List[Dict]（空为 ``[]``）；单例语义
            （basic_info + symbol）data 为 Dict（空为 ``None``）。

        Raises:
            ValueError: domain 未注册、market 非法或 as_of 格式非法（编程错误，fail-fast）
            DataUnavailableError: 存储故障（auto_refresh 补数后仍失败同样抛出）
        """
        market = _normalize_market(market)
        if _DATABASE_READS_ONLY.get():
            auto_refresh = False
        if not self.reader.supports_domain(domain):
            raise ValueError(f"未注册的数据域: {domain!r}")
        if symbol is not None:
            # 指数域（index_quotes 等）的存储口径带交易所后缀，归一化按域区分
            symbol = normalize_symbol(symbol, market, domain)
        as_of_norm = normalize_as_of(as_of)
        if domain == "index_quotes" and symbol:
            window = index_quote_window(market, symbol, as_of_norm, start_date, end_date)
            if window:
                start_date, end_date = window
                if start_date > end_date:
                    # 公开前的回溯行情不属于漏采，禁止用实时上游填充这个窗口。
                    auto_refresh = False

        read_kwargs: Dict[str, Any] = dict(
            start_date=start_date, end_date=end_date, filters=filters,
            as_of=as_of_norm,
        )

        refreshed_summary: Optional[Dict] = None
        auto_refreshed = False
        try:
            data, freshness = await self.reader.get_data(
                market, domain, symbol, **read_kwargs
            )
        except Exception as e:
            if not (auto_refresh and symbol):
                raise DataUnavailableError(market, domain, e) from e
            data = None

        # 库空/首读失败 → 按需补数后重读一次（无 symbol 无法按股补数，不触发）
        if auto_refresh and symbol and not data:
            auto_refreshed = True
            domain_result = None
            try:
                rr = await self.refresh(
                    market, symbol, domains=[domain],
                    force=True, timeout=refresh_timeout, as_of=as_of_norm,
                )
                domain_result = rr.domains.get(domain) if rr else None
            except Exception as e:  # noqa: BLE001 — 补数失败降级为摘要，不中断读取
                logger.warning(f"[read] {market}/{domain}/{symbol} 按需刷新失败: {e}")
            if domain_result is not None:
                refreshed_summary = {
                    "status": domain_result.status,
                    "source": domain_result.source,
                    "record_count": domain_result.record_count,
                    **({"trade_count": domain_result.trade_count} if domain_result.trade_count is not None else {}),
                    "error": domain_result.error,
                }
                try:
                    data, freshness = await self.reader.get_data(
                        market, domain, symbol, **read_kwargs
                    )
                except Exception as e:
                    raise DataUnavailableError(market, domain, e) from e
            else:
                refreshed_summary = {
                    "status": "skipped", "source": None,
                    "record_count": 0, "error": None,
                }

        # 形状钳制：单例语义折叠为单 dict，列表语义空结果为 []（不再吐 None）
        if domain == "basic_info" and symbol:
            if isinstance(data, list):
                data = data[0] if data else None
        elif data is None:
            data = []

        return {
            "data": data,
            "freshness": freshness,
            "market": market,
            "symbol": symbol,
            "domain": domain,
            "auto_refreshed": auto_refreshed,
            "refresh": refreshed_summary,
            "as_of": as_of_norm,
            "data_cutoff": compute_data_cutoff(domain, data, as_of_norm),
        }

    async def read_latest(
        self,
        market: str,
        domain: str,
        symbol: str,
        projection: Optional[Dict] = None,
        as_of_date: Optional[str] = None,
    ) -> Optional[Dict]:
        """读取指定股票在某域的最新一条记录（排序键按域自动推导）。

        as_of_date：只看排序键不晚于该日期的记录，取其中最新一条（as-of 读取，
        如取某交易日当天及之前最近的一行复权因子）；None 取全量最新一条。
        """
        market = _normalize_market(market)
        symbol = normalize_symbol(symbol, market, domain)
        return await self.reader.read_latest(market, domain, symbol, projection, as_of_date)

    async def read_latest_batch(
        self,
        market: str,
        domain: str,
        symbols: List[str],
        projection: Optional[Dict] = None,
    ) -> Dict[str, Dict]:
        """批量读取多只股票各自的最新一条记录，返回 {symbol: doc}。"""
        market = _normalize_market(market)
        symbols = [normalize_symbol(s, market, domain) for s in symbols]
        return await self.reader.read_latest_batch(
            market, domain, symbols, projection
        )

    async def read_batch(
        self,
        market: str,
        domain: str,
        symbols: List[str],
        projection: Optional[Dict] = None,
        sort: Optional[List] = None,
        limit: int = 0,
    ) -> List[Dict]:
        """批量读取多只股票的记录（不折叠）。"""
        market = _normalize_market(market)
        symbols = [normalize_symbol(s, market, domain) for s in symbols]
        return await self.reader.read_batch(
            market, domain, symbols, projection, sort, limit
        )

    async def search_basic_info(
        self,
        market: str,
        query: str,
        fields: Optional[List[str]] = None,
        limit: int = 20,
    ) -> List[Dict]:
        """在 basic_info 中模糊搜索股票（symbol 前缀 / 名称包含）。"""
        market = _normalize_market(market)
        return await self.reader.search_basic_info(market, query, fields, limit)

    # ── 知识库检索（AI 数据面契约）──

    async def kb_search(
        self,
        market: str,
        symbol: str,
        query: str,
        *,
        as_of: Optional[str] = None,
        top_k: Optional[int] = None,
        types: Optional[List[str]] = None,
    ) -> List[Dict]:
        """新闻知识库向量检索 top-K 语料（AI 侧知识通道的唯一入口）。

        Args:
            market: 市场 (CN/HK/US)
            symbol: 股票代码（自动归一）
            query: 检索文本（关键词或自然语言）
            as_of: 截止日期，防前视硬约束——分析注入路径必须传分析日期
            top_k: 返回条数（默认 6）
            types: 语料类型过滤（news/announcement/…）

        Returns:
            语料 dict 列表；索引未就绪 / 未配置向量模型 / 无命中返回 []。
        """
        market = _normalize_market(market)
        symbol = normalize_symbol(symbol, market)
        from app.data.knowledge.retrieval import search

        return await asyncio.to_thread(
            search, market, symbol, query,
            as_of, top_k if top_k is not None else 6, types,
        )

    async def kb_record_citation(self, doc: Dict) -> bool:
        """写入一条引用校验记录（失败只记日志返回 False，不影响分析主链路）。"""
        from app.data.knowledge.stats import record_citation_stats

        return await asyncio.to_thread(record_citation_stats, doc)

    # ── 数据可用性（AI 可用性面契约）──

    async def get_availability(
        self, market: str, domains: Optional[List[str]] = None
    ) -> Dict[str, Dict]:
        """查询各域数据可用性（configured 与 has_data 正交）。

        - configured: 能力矩阵注册了源 → 可触发同步/refresh 补数
        - has_data: 库内有记录 → 可立即 read
        「有源无货」= 可补数；「无源有货」= 只能消费存量。

        Args:
            market: 市场 (CN/HK/US)
            domains: 待查域列表；None = 该市场全部注册域；含未注册域抛 ValueError

        Returns:
            {domain: {"configured", "has_data", "records", "last_updated", "sources"}}
        """
        market = _normalize_market(market)
        registered = set(self._registry.get_domains(market))
        if domains is None:
            targets = sorted(registered)
        else:
            unknown = [d for d in domains if d not in registered]
            if unknown:
                raise ValueError(f"未注册的数据域: {unknown}")
            targets = list(dict.fromkeys(domains))

        stats = await self.get_domain_stats(market, targets)
        availability: Dict[str, Dict] = {}
        for domain in targets:
            stat = stats.get(domain, {})
            records = stat.get("records", 0)
            availability[domain] = {
                "configured": True,
                "has_data": records > 0,
                "records": records,
                "last_updated": stat.get("last_updated"),
                "sources": self._registry.get_available_sources(
                    domain, market=market
                ) or [],
            }
        return availability

    # ── 筛选查询 ──

    async def screen(
        self,
        market: str,
        stage: str,
        filters: Optional[Dict] = None,
        projection: Optional[Dict] = None,
        sort: Optional[List] = None,
        skip: int = 0,
        limit: int = 100,
        *,
        include_total: bool = True,
    ) -> Dict:
        """返回单阶段筛选的 items 与 total。只需样本时可关闭计数，total 返回 None。"""
        from app.data.query.screening_query import ScreeningQueryService

        return await ScreeningQueryService().screen(
            market, stage,
            filters=filters,
            projection=projection,
            sort=sort,
            skip=skip,
            limit=limit,
            include_total=include_total,
        )

    # ── 数据刷新 ──

    async def refresh(
        self,
        market: str,
        symbol: str,
        domains: Optional[List[str]] = None,
        force: bool = False,
        timeout: int = 30,
        history_days: Optional[int] = None,
        as_of: Optional[str] = None,
        overall_timeout: float | None = None,
    ) -> RefreshResult:
        """按需刷新指定股票数据（symbol 容忍多种写法，自动归一）。

        history_days: 显式要求的历史深度（天）；None=纯增量（旧行为）。
        as_of: 历史时点。给定时刷新范围上界截到 as_of，返回记录按业务日期/
        公告日/发布时间过滤后才写入标准库（不写入晚于 as_of 的数据）。
        overall_timeout: 多域刷新总预算（秒）；None 维持原行为，给定时到点
        （秒）保留已完成域，未完成域记 timeout 并取消收尾。
        单域刷新且该域为指数域时，symbol 按指数规范码归一（保留交易所
        后缀）；多域刷新不区分（股票码语义）。
        """
        market = _normalize_market(market)
        norm_domain = domains[0] if domains and len(domains) == 1 else None
        symbol = normalize_symbol(symbol, market, norm_domain)
        return await self.refresh_service.refresh(
            market, symbol, domains, force, timeout, history_days,
            as_of=normalize_as_of(as_of),
            overall_timeout=overall_timeout,
        )

    async def daily_gaps(
        self, symbol: str, start_date: str, end_date: str, *, repair: bool = False
    ) -> Dict[str, Any]:
        """检查 A 股历史日线，按需只补缺失日。返回剩余候选日及日历覆盖情况。

        自然日闭区间不含上海当天，最长 366 天。非法参数抛 ValueError。
        停牌或上市前也可能无行情，因此仅作为候选，不填充合成价格。
        """
        if not (symbol.isascii() and symbol.isdigit() and len(symbol) == 6):
            raise ValueError("请填写六位 A 股代码")
        try:
            start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
            if start.isoformat() != start_date or end.isoformat() != end_date:
                raise ValueError
        except ValueError as exc:
            raise ValueError("起止日期须为有效的 YYYY-MM-DD 日期") from exc
        span = (end - start).days + 1
        if not 1 <= span <= 366 or end >= datetime.now(ZoneInfo("Asia/Shanghai")).date():
            raise ValueError("请选择截至昨天或更早的 1 至 366 个自然日")

        bounds = {"start_date": start_date, "end_date": end_date}
        calendar = await self.read("CN", "trade_calendar", **bounds)
        days = {(start + timedelta(days=i)).isoformat() for i in range(span)}
        known = {}
        for row in calendar["data"]:
            day = row.get("cal_date")
            if day not in days:
                continue
            value = row.get("is_open")
            if isinstance(value, bool):
                known[day] = value
            elif isinstance(value, int) and value in (0, 1):
                known[day] = bool(value)
        unknown = sorted(days - known.keys())
        open_days = {day for day, is_open in known.items() if is_open}

        async def remaining() -> List[str]:
            if not open_days:
                return []
            quotes = await self.read("CN", "daily_quotes", symbol, filters={"period": "daily"}, **bounds)
            return sorted(open_days - {row["trade_date"] for row in quotes["data"]})

        missing = await remaining()
        status = "calendar_incomplete" if unknown else "gaps" if missing else "complete"
        result = None
        if repair and status == "gaps":
            result = await self.refresh_service.fill_daily_gaps(symbol, missing)
            # 以上游返回数判断会高估效果，例如已存在的重复行或上游忽略了日期过滤。
            missing = await remaining()
            status = result.status
            if not missing:
                status = "complete"
            elif status == "refreshed":
                status = "partial"
        return {
            "symbol": symbol, **bounds, "status": status, "open_days": len(open_days),
            "missing_dates": missing, "unknown_dates": unknown,
            "inserted": result.record_count if result else 0,
            "data_source": result.source if result else None,
        }

    # ── 同步管理 ──

    async def trigger_sync(
        self,
        market: str,
        domain: str,
        mode: Optional[str] = None,
        source: Optional[str] = None,
    ) -> str:
        """手动触发同步任务。优先走注入的回调，降级走调度引擎，最终降级走记录事件。

        mode/source 为调用方指定的覆盖值（incremental/full），
        仅在调度引擎分支生效；回调分支由回调方自行决定是否接收。
        """
        from datetime import datetime, timezone

        task_id = (
            f"sync_{market}_{domain}_{int(datetime.now(timezone.utc).timestamp())}"
        )

        # 优先使用注入的回调（由上层 worker 模块注册）
        if self._sync_trigger_callback:
            try:
                import inspect

                result = self._sync_trigger_callback(market, domain)
                # 回调可能是协程：需 await 才能真正执行
                if inspect.iscoroutine(result):
                    result = await result
                if result:
                    logger.info(f"通过回调触发同步: {result}")
                    return result
            except Exception as e:
                logger.warning(f"回调触发失败: {e}")

        # 降级：尝试调度引擎（后台执行，立即返回标识）。
        # SchedulerEngine 本就是数据模块组件（app/data/scheduler/engine），
        # 直接取其单例，不再绕道 app.worker（保持 data 不依赖上层）
        try:
            from app.data.scheduler.engine import SchedulerEngine

            engine = SchedulerEngine.get_instance()
            if engine:
                result = engine.run_job_now(market, domain, mode=mode, source=source)
                if result.get("status") in ("triggered", "already_running"):
                    logger.info(f"通过调度引擎触发同步: {result['task_id']}")
                    return result["task_id"]
        except Exception as e:
            logger.warning(f"调度引擎触发失败，降级到直接同步: {e}")

        # 降级：只记录事件（实际执行需等调度引擎可用）
        repo = self._metadata_repo
        await repo.insert_event(
            {
                "market": market,
                "event_type": "SYNC_START",
                "domain": domain,
                "task_id": task_id,
            }
        )
        logger.info(f"记录同步事件（降级模式）: {task_id}")
        return task_id

    async def get_running_sync_tasks(self, market: str) -> List[Dict]:
        """查询调度监控中当前运行中的同步任务（内存快照，进程重启后为空）。

        供 /sync/status 端点向前端暴露运行态：检查点只在任务收尾写入，
        没有这个快照前端无法感知「同步进行中」。
        """
        try:
            from app.data.scheduler.monitors import SchedulerMonitor

            monitor = SchedulerMonitor()
            if not getattr(monitor, "_running", False):
                return []
            return [
                r for r in monitor.get_running_tasks()
                if r.get("task_id", "").startswith(f"{market}:")
            ]
        except Exception as e:
            logger.debug(f"获取运行中同步任务失败: {e}")
            return []

    async def get_sync_status(
        self, market: str, domain: Optional[str] = None,
        trigger: Optional[str] = None,
    ) -> List[Dict]:
        """查询同步检查点列表。

        trigger: 仅返回该触发类型的检查点（manual/scheduled），None=不过滤。
        """
        return await self._metadata_repo.get_all_checkpoints(market, domain, trigger)

    async def get_sync_events(
        self, market: str, domain: Optional[str] = None, limit: int = 50
    ) -> List[Dict]:
        """查询同步事件。"""
        return await self._metadata_repo.get_events(market, domain, limit)

    async def get_sync_events_page(
        self,
        market: str,
        domain: Optional[str] = None,
        event_type: Optional[str] = None,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict:
        """分页查询同步事件，返回白名单投影后的 items/total/page/page_size。"""
        market = _normalize_market(market)
        return await self._metadata_repo.get_events_page(
            market,
            domain=domain,
            event_type=event_type,
            page=page,
            page_size=page_size,
        )

    # ── 数据源管理 ──

    async def probe_baostock(self) -> Dict:
        """用受限请求校验匿名登录和交易日历，不触发落库。返回可展示的连接状态。"""
        from app.data.sources.base.exceptions import DataSourceError, NetworkError
        from app.data.sources.cn.baostock.api.connection import is_available
        from app.data.sources.cn.baostock.api.isolation import run_baostock

        if not is_available():
            return {"ok": False, "message": "BaoStock 库未安装"}
        try:
            probe = await run_baostock("probe")
        except NetworkError:
            return {"ok": False, "message": "BaoStock 连接超时或网络异常"}
        except DataSourceError:
            return {"ok": False, "message": "BaoStock 请求未正常完成"}
        if probe["ok"]:
            return {"ok": True, "message": "成功连接到 BaoStock 数据源"}
        return {
            "ok": False,
            "message": "BaoStock 登录失败" if probe.get("stage") == "login" else "BaoStock 交易日历查询失败",
        }

    async def get_source_health(self, market: str) -> List[Dict]:
        """获取数据源健康状态。优先从 MongoDB 读取，回退到内存监控。"""
        mongo_health = await self._metadata_repo.get_all_health(market)

        if mongo_health:
            return mongo_health

        from app.data.monitoring.source_health import SourceHealthMonitor

        monitor = SourceHealthMonitor()
        return monitor.get_all_health(market)

    async def reset_source_circuit(self, market: str, source: str, domain: str) -> None:
        """运维重置指定源的熔断器（消费层路由的合法入口）。

        含三件事：重置 FallbackRouter 进程级单例里的熔断状态、同步内存
        health 条目（防 30s flush 用旧值覆盖）、把 Mongo health 快照置
        closed（进程刚重启内存无条目时，Mongo 是前端唯一可见状态）。
        """
        from app.data.processor.fallback_router import FallbackRouter

        router = FallbackRouter.get_instance()
        router._circuit.reset(source, domain=domain, market=market)

        from app.data.monitoring.source_health import SourceHealthMonitor

        SourceHealthMonitor().mark_circuit_closed(market, source, domain)

        await self._metadata_repo.upsert_health(
            market, source, domain, {"circuit_state": "closed"}
        )

    def get_capability_registry(self) -> CapabilityRegistry:
        """获取能力注册表。"""
        return self._registry

    # ── 域健康（数据可观测性三支柱：freshness / volume / 运行健康）──

    async def get_domain_health(self, market: str) -> Dict:
        """聚合 domain_stats + sync_checkpoints + source_health，返回域健康判定。

        判定逻辑在 app/data/core/health.py（纯逻辑可单测），本方法只做信号聚合：
        - 记录数 / 最新 updated_at：get_domain_stats
        - 最近同步时间 / 是否成功同步过：sync_checkpoints（忽略 scope=single；
          只有单股检查点时不用其时间或域统计时间代表整域）
        - 源运行状态：source_health（stale 快照过滤：>2h 且无内存热数据 → 无信号）
        - 覆盖率：domain 内 distinct symbol 数 / basic_info 股票总数（豁免域为 None）
        """
        from app.data.core.health import (
            DomainHealthCalculator,
            HEALTH_SNAPSHOT_MAX_AGE_HOURS,
            apply_single_only_scope,
            resolve_domain_sync_signal,
        )

        calculator = DomainHealthCalculator()
        domains = self._registry.get_domains(market)
        degraded_fields: List[str] = []

        domain_stats = await self.get_domain_stats(market, domains)

        checkpoints: List[Dict] = []
        try:
            checkpoints = await self._metadata_repo.get_all_checkpoints(market)
        except Exception as e:
            degraded_fields.append("sync_checkpoints")
            logger.warning(f"读取 {market} sync_checkpoints 失败: {e}")

        health_items: List[Dict] = []
        try:
            health_items = await self.get_source_health(market)
        except Exception as e:
            degraded_fields.append("source_health")
            logger.warning(f"读取 {market} source_health 失败: {e}")

        # stale Mongo 快照过滤：updated_at 超龄的条目视为无信号
        # （内存热数据无 updated_at 字段，天然保留）
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        fresh_health: List[Dict] = []
        for item in health_items:
            age = DomainHealthCalculator._age_hours(item.get("updated_at"), now)
            if age is not None and age > HEALTH_SNAPSHOT_MAX_AGE_HOURS:
                continue
            fresh_health.append(item)

        # 按 domain 分组源健康
        sources_by_domain: Dict[str, List[Dict]] = {}
        for item in fresh_health:
            sources_by_domain.setdefault(item.get("domain", ""), []).append(item)

        # checkpoint 按 domain 分组（保持 last_sync_time 降序）
        checkpoints_by_domain: Dict[str, List[Dict]] = {}
        for cp in checkpoints:
            checkpoints_by_domain.setdefault(cp.get("domain", ""), []).append(cp)

        # 覆盖率：豁免域为 None，其余 = distinct symbols / basic_info 总数
        basic_info_total: Optional[int] = None
        symbol_counts: Dict[str, int] = {}
        try:
            from app.data.storage.mongo.client import get_motor_db
            from app.data.storage.mongo.collections import get_collection_name

            db = get_motor_db()
            basic_coll = db[get_collection_name("basic_info", market)]
            basic_info_total = await basic_coll.count_documents({})
            for domain in domains:
                if calculator._is_coverage_exempt(domain):
                    continue
                coll = db[get_collection_name(domain, market)]
                pipeline = [{"$group": {"_id": "$symbol"}}, {"$count": "n"}]
                agg = await coll.aggregate(pipeline).to_list(length=1)
                symbol_counts[domain] = agg[0]["n"] if agg else 0
        except Exception as e:
            degraded_fields.append("coverage")
            logger.warning(f"计算 {market} 覆盖率失败: {e}")

        domain_health = []
        for domain in domains:
            stats = domain_stats.get(domain, {})
            last_sync_time, checkpoint_success, single_only = resolve_domain_sync_signal(
                checkpoints_by_domain.get(domain, []), stats
            )
            coverage = None
            if basic_info_total and symbol_counts.get(domain) is not None:
                coverage = round(symbol_counts[domain] / basic_info_total, 4)
            health = calculator.evaluate(
                market=market,
                domain=domain,
                record_count=stats.get("records", 0),
                last_sync_time=last_sync_time,
                checkpoint_success=checkpoint_success,
                sources=sources_by_domain.get(domain),
                coverage=coverage,
                monitoring_available=bool(fresh_health) or bool(sources_by_domain),
            )
            if single_only:
                health = apply_single_only_scope(health)
            domain_health.append(health)

        summary = DomainHealthCalculator.summarize(domain_health)
        summary["degraded_fields"] = degraded_fields
        return {"domains": domain_health, "summary": summary}

    # ── 配置管理 ──

    async def get_config(self, market: str, domain: str) -> Optional[Dict]:
        """获取数据源优先级配置。"""
        return await self._metadata_repo.get_config(
            "data_source_priority", market, domain
        )

    async def update_config(
        self, market: str, domain: str, sources: List[str], updated_by: str = "user"
    ) -> bool:
        """更新数据源优先级。"""
        await self._metadata_repo.upsert_config(
            "data_source_priority",
            market,
            domain,
            {"sources": sources},
            updated_by,
        )
        self._priority.invalidate_cache(market, domain)
        logger.info(f"更新优先级: {market}/{domain} → {sources}")
        return True

    # ── Dashboard 统计 ──

    async def get_domain_stats(
        self, market: str, domains: List[str]
    ) -> Dict[str, Dict]:
        """获取各域统计信息（记录数 + 最后更新时间，60s 共享缓存）。"""
        cache_key = f"stats:{market}:{','.join(domains)}"
        cached = self._dashboard_cache.get(cache_key)
        if cached is not None:
            return cached

        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        db = get_motor_db()
        stats: Dict[str, Dict] = {}
        for domain in domains:
            try:
                coll = db[get_collection_name(domain, market)]
                # 用元数据计数：千万级集合 count_documents({}) 要 4s+ 全表扫描，
                # 看板场景可接受轻微偏差（异常宕机后可能略有出入）
                count = await _estimated_count(coll)
                last_doc = await coll.find_one(
                    {},
                    {"updated_at": 1},
                    sort=[("updated_at", -1)],
                )
                stats[domain] = {
                    "records": count,
                    "last_updated": last_doc.get("updated_at") if last_doc else None,
                }
            except Exception as e:
                logger.debug(f"获取域统计失败: {domain}: {e}")
                stats[domain] = {"records": 0, "last_updated": None}
        self._dashboard_cache.set(cache_key, stats)
        return stats

    async def get_quotes_stats(self, market: str) -> Dict[str, int]:
        """获取日线行情集合统计（记录数 + 股票数）。

        用 aggregate $group 替代 distinct，避免大集合全表扫描。
        """
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        db = get_motor_db()
        coll = db[get_collection_name("daily_quotes", market)]
        # 元数据计数（同 get_domain_stats：避免千万级全表扫描）
        total_records = await _estimated_count(coll)
        pipeline = [{"$group": {"_id": "$symbol"}}, {"$count": "n"}]
        cursor = coll.aggregate(pipeline)
        agg = await cursor.to_list(length=1)
        total_symbols = agg[0]["n"] if agg else 0
        return {"total_records": total_records, "total_symbols": total_symbols}

    # ── 数据质量 ──

    async def get_quality_overview(
        self, market: str, domains: List[str]
    ) -> Dict[str, Dict]:
        """获取各域质量概览（记录数、完整率、最新日期，60s 共享缓存）。"""
        cache_key = f"overview:{market}:{','.join(domains)}"
        cached = self._dashboard_cache.get(cache_key)
        if cached is not None:
            return cached

        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        db = get_motor_db()
        overview: Dict[str, Dict] = {}
        for domain in domains:
            try:
                coll = db[get_collection_name(domain, market)]
                # 元数据计数（同 get_domain_stats）；带条件的 missing 计数仍是
                # 全表扫描，属已知遗留成本。完整率分母口径：missing == 0 时
                # 无需精确化（estimated 即可）；missing > 0 说明 schema 已破损，
                # 此时再取精确总数做分母，避免「精确分子 / 元数据近似分母」混用
                total = await _estimated_count(coll)
                missing_symbol = await coll.count_documents(
                    {"symbol": {"$exists": False}}
                )
                if missing_symbol == 0:
                    completeness = 1.0 if total > 0 else 0.0
                else:
                    exact_total = await coll.count_documents({})
                    completeness = (
                        round((exact_total - missing_symbol) / exact_total, 3)
                        if exact_total > 0
                        else 0.0
                    )
                latest_doc = await coll.find_one(
                    {"trade_date": {"$exists": True}},
                    sort=[("trade_date", -1)],
                )
                latest_date = latest_doc.get("trade_date") if latest_doc else None
                overview[domain] = {
                    "total_records": total,
                    "missing_symbol": missing_symbol,
                    # 空集合 = 0% 完整（无数据不是"完整"，避免健康误报）
                    "completeness": completeness,
                    "empty": total == 0,
                    "latest_date": latest_date,
                }
            except Exception as e:
                overview[domain] = {"error": str(e)}
        self._dashboard_cache.set(cache_key, overview)
        return overview

    async def check_domain_quality(self, market: str, domain: str,
                                   exact: bool = True) -> Dict:
        """对指定域执行质量检查。

        计数口径：total_records 恒用集合元数据估算（与 get_domain_stats 一致，
        千万级集合避免全表 count）。必填字段缺失检查：exact=True（单域深查）
        全集精确计数；exact=False（全量巡检，路由不带 domain 时的形态）对
        时序域限定在近 30 天窗口内（走 trade_date 索引），非时序域集合规模
        可接受、保持精确。两类调用返回结构相同，窗口口径多一个 scope 字段。
        """
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name
        from datetime import datetime, timedelta, timezone

        _REQUIRED_FIELDS: Dict[str, List[str]] = {
            "daily_quotes": ["symbol", "trade_date", "close"],
            "daily_indicators": ["symbol", "trade_date"],
            "financial_data": ["symbol", "report_period"],
            "basic_info": ["symbol"],
        }
        _TIMESERIES_DOMAINS = ("daily_quotes", "daily_indicators", "adj_factors")

        db = get_motor_db()
        coll = db[get_collection_name(domain, market)]
        total = await _estimated_count(coll)
        stats: Dict = {"total_records": total, "issues": []}

        if total == 0:
            stats["status"] = "empty"
            return stats

        thirty_days_ago = (
            datetime.now(timezone.utc) - timedelta(days=30)
        ).strftime("%Y-%m-%d")
        windowed = not exact and domain in _TIMESERIES_DOMAINS
        if windowed:
            # 窗口口径的缺失数与占比共用窗口分母（走 trade_date 索引的 count）
            window_total = await coll.count_documents(
                {"trade_date": {"$gte": thirty_days_ago}}
            )
            stats["scope"] = "recent_30d"
        else:
            window_total = total

        required = _REQUIRED_FIELDS.get(domain, ["symbol"])
        for field in required:
            query: Dict = {
                "$or": [{field: {"$exists": False}}, {field: None}, {field: ""}],
            }
            if windowed:
                query["trade_date"] = {"$gte": thirty_days_ago}
            missing_count = await coll.count_documents(query)
            if missing_count > 0:
                stats["issues"].append(
                    {
                        "type": "missing_field",
                        "field": field,
                        "count": missing_count,
                        "percentage": round(missing_count / window_total * 100, 2)
                        if window_total
                        else 0.0,
                    }
                )

        if domain in _TIMESERIES_DOMAINS:
            try:
                pipeline = [
                    {"$match": {"trade_date": {"$gte": thirty_days_ago}}},
                    {"$group": {"_id": "$trade_date", "count": {"$sum": 1}}},
                    {"$sort": {"_id": 1}},
                ]
                cursor = coll.aggregate(pipeline)
                date_counts = await cursor.to_list(length=None)
                trading_days_covered = len(date_counts)
                try:
                    cal_coll = db[get_collection_name("trade_calendar", market)]
                    # 入库口径是布尔值（adapter 侧 is_open=bool(...)）；
                    # 兼容可能残留数字 1 的旧行，两种都计入
                    expected_days = await cal_coll.count_documents(
                        {
                            "is_open": {"$in": [True, 1]},
                            "cal_date": {"$gte": thirty_days_ago},
                        }
                    )
                except Exception as e:
                    logger.debug(f"交易日历查询失败: {e}")
                    expected_days = None
                stats["date_continuity"] = {
                    "trading_days_covered": trading_days_covered,
                    "expected_trading_days": expected_days,
                    "coverage_rate": round(trading_days_covered / expected_days, 3)
                    if expected_days
                    else None,
                    "period": "last_30_days",
                }
            except Exception as e:
                stats["date_continuity"] = {"error": str(e)}

        if domain == "daily_quotes":
            try:
                bi_coll = db[get_collection_name("basic_info", market)]
                active_stocks = await bi_coll.count_documents({"list_status": "L"})
                if active_stocks > 0:
                    latest = await coll.find_one(sort=[("trade_date", -1)])
                    if latest:
                        latest_date = latest.get("trade_date", "")
                        covered = await coll.count_documents(
                            {"trade_date": latest_date}
                        )
                        stats["stock_coverage"] = {
                            "active_stocks": active_stocks,
                            "covered_stocks": covered,
                            "coverage_rate": round(covered / active_stocks, 3),
                            "latest_date": latest_date,
                        }
            except Exception as e:
                stats["stock_coverage"] = {"error": str(e)}

        stats["status"] = "ok" if not stats["issues"] else "warning"
        return stats
