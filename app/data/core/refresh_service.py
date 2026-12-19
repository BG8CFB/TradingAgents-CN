"""数据刷新服务 — 按需刷新指定股票数据。"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.data.core.as_of import (
    HISTORY_DAYS_MAX_DAYS,
    as_of_day,
    as_of_timestamp,
    is_record_visible,
    mongo_as_of_filter,
    normalize_as_of,
)
from app.data.core.domain import DataDomain
from app.data.core.market import is_market_sync_enabled
from app.data.core.result import RefreshResult, DomainRefreshResult
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.schema.base.enums import RefreshStatus
from app.data.storage.mongo.repositories.adj_factors_repo import AdjFactorsRepo
from app.data.storage.mongo.repositories.daily_indicators_repo import DailyIndicatorsRepo
from app.data.storage.redis.locks import DistributedLock
from app.data.storage.cache.memory_cache import TTLCache
from app.core.lru_cache import BoundedLRUCache

if TYPE_CHECKING:
    from app.data.processor.fallback_router import FallbackRouter

logger = logging.getLogger(__name__)

_cooldown_cache = TTLCache(default_ttl=300)  # 5 分钟冷却
_event_empty_windows = BoundedLRUCache(maxsize=2048, ttl=120)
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
    "sector_quotes",
    "dividend",
    "shareholder",
    "research_reports",
    "announcements",
    "macro",
    "concepts",
    "trading_suspensions",
    "earnings_forecast",
}

# 仅允许显式单域刷新的域：不进入 domains=None 的默认股票刷新集合；
# 与其他域混合请求时该项直接失败，其余域保持原行为。
_INDEX_ONLY_DOMAINS = frozenset({"index_quotes"})

# 按日期增量刷新的域：{domain: (date_field, default_lookback_days)}
_INCREMENTAL_DOMAINS = {
    "daily_quotes": ("trade_date", 60),
    "index_quotes": ("trade_date", 60),
    "daily_indicators": ("trade_date", 60),
    "financial_data": ("report_period", 365),
    "intraday_quotes": ("datetime", 5),
    "money_flow": ("trade_date", 60),
    "margin_trading": ("trade_date", 60),
    "dragon_tiger": ("trade_date", 60),
    "block_trade": ("trade_date", 60),
    "corporate_actions": ("ex_date", 365),
    "news": ("publish_time", 7),
    "dividend": ("announce_date", 365),
    "shareholder": ("report_period", 365),
    "research_reports": ("publish_date", 90),
    "announcements": ("announce_date", 7),
    "macro": ("publish_date", 365),
    "concepts": ("trade_date", 7),
    "trading_suspensions": ("suspend_date", 60),
    "earnings_forecast": ("announce_date", 400),
}

# 整只替换的域：按需刷新时取全历史并替换该标的的整段序列，不按库内最新日期增量拉。
# 复权因子：各数据源的累计因子算法不同（同一只股票同一天相差约一成，比值还随历史
# 变化），增量写入会把两个来源的行拼在同一只股票里；整只替换让这只股票始终只跟随
# 当时可用的那一个来源。history_days 对这些域没有意义
_WHOLE_REPLACE_DOMAINS = {"adj_factors"}

# 按域的更严上限：分钟线单股单日数百根、拉数千天既不可行也无意义；新闻回看
# 1 年足够。不在表里的域用 HISTORY_DAYS_MAX_DAYS。超过上限的请求按上限执行并记日志
_HISTORY_DAYS_DOMAIN_CAPS = {
    "intraday_quotes": 30,
    "news": 365,
}

# 无时点字段的静态域（as_of 历史模式下不写入当前快照）
_STATIC_AS_OF_SKIP_DOMAINS = {"basic_info"}


def _resolve_refresh_domains(domains: Optional[List[str]]) -> Tuple[List[str], bool]:
    """展开待刷新域列表，并判断是否是指数域显式单域请求。

    domains=None 取股票默认集合（不含指数域）；显式列表只有恰好一个指数域
    时才返回允许标记 True，供混合请求里明确拒绝指数项。
    """
    if domains is None:
        resolved = [
            d.value for d in DataDomain if d.value in _SUPPORTED_ON_DEMAND_DOMAINS
        ]
    else:
        resolved = list(domains)
    allow_index = len(resolved) == 1 and resolved[0] in _INDEX_ONLY_DOMAINS
    return resolved, allow_index


def _index_bars_in_range(
    records: list, symbol: str, start_date: str, end_date: str
) -> list[dict]:
    """只写本次请求的指数与日期，拒绝空白、无效日期和同号的其他市场记录。"""
    bars = []
    for record in records:
        if not isinstance(record, dict) or str(record.get("symbol") or "").upper() != symbol:
            continue
        day = record.get("trade_date")
        if not isinstance(day, str) or len(day) != 10 or not start_date <= day <= end_date:
            continue
        try:
            parsed = datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            continue
        if parsed.date().isoformat() == day:
            bars.append({**record, "symbol": symbol})
    return bars


def _validate_single_event_rows(
    records: list, symbol: str, start_date: str, end_date: str,
    *, date_field: str = "trade_date",
) -> None:
    """核对单股事件整批记录；任一行标的、市场或日期不符即抛 ValueError。"""

    def is_day(value) -> bool:
        if not isinstance(value, str) or len(value) != 10:
            return False
        try:
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat() == value
        except ValueError:
            return False

    if not records:
        raise ValueError("单股事件记录为空")
    if not isinstance(symbol, str) or len(symbol) != 6 or not symbol.isascii() or not symbol.isdigit():
        raise ValueError("单股事件要求 6 位股票代码")
    if not is_day(start_date) or not is_day(end_date) or start_date > end_date:
        raise ValueError(f"单股事件日期区间无效: {start_date!r}..{end_date!r}")
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("单股事件记录格式无效")
        if record.get("symbol") != symbol:
            raise ValueError("单股事件记录标的不匹配")
        if "market" in record and record["market"] != "CN":
            raise ValueError("单股事件记录市场无效")
        day = record.get(date_field)
        if not is_day(day) or not start_date <= day <= end_date:
            raise ValueError("单股事件记录日期无效或越界")
        if date_field == "ex_date" and not is_day(record.get("announce_date")):
            raise ValueError("公司行动缺少有效的实施公告日")


def _history_backfill_required(start_date: str, latest_db_date: Optional[str]) -> bool:
    """增量起点是否因 history_days 被拉到常规重叠窗口（最新 − 7 天）之前。"""
    if not latest_db_date:
        return False
    incremental_start = (
        datetime.strptime(latest_db_date, "%Y-%m-%d") - timedelta(days=7)
    ).strftime("%Y-%m-%d")
    return start_date < incremental_start


def filter_records_for_as_of(
    domain: str, records: list, as_of: Optional[str]
) -> Tuple[list, int]:
    """按 as_of 过滤待写入记录，返回 (保留记录, 被排除条数)。

    financial_data 缺公告日、news 缺发布时间、日期域缺业务日期的记录在
    as_of 模式下无法证明当时已公开，一律排除。
    """
    if not as_of:
        return list(records or []), 0
    kept = []
    dropped = 0
    for rec in records or []:
        if is_record_visible(domain, rec, as_of):
            kept.append(rec)
        else:
            dropped += 1
    return kept, dropped


async def _cancel_and_wait(tasks: list[asyncio.Task]) -> None:
    """取消未完成任务并等待其收尾（含 finally 释放锁），不遗留后台任务。

    收尾等待期间若再次收到外层取消，继续等所有任务结束后再向上抛出取消。
    """
    for task in tasks:
        if not task.done():
            task.cancel()
    cancelled = False
    while True:
        unfinished = [task for task in tasks if not task.done()]
        if not unfinished:
            break
        try:
            await asyncio.gather(*unfinished, return_exceptions=True)
        except asyncio.CancelledError:
            cancelled = True
            for task in unfinished:
                if not task.done():
                    task.cancel()
    if cancelled:
        raise asyncio.CancelledError()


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
        as_of: Optional[str] = None,
        overall_timeout: float | None = None,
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
            as_of: 历史时点（YYYY-MM-DD 或 ISO 时间）。给定时拉取区间上界
                截到 as_of，返回记录按可见性日期/公告日/发布时间过滤后才写入
                标准库，不写入晚于 as_of 的数据。
            overall_timeout: 多域刷新总预算（秒）。None 维持原有按域独立
                等待；给定时到点收集已完成域，未完成域记 timeout、取消并
                等待收尾（分域锁照常释放），外层取消继续向上传播。
            domains 约定：指数日线（index_quotes）只接受显式单域刷新，
                domains=None 的默认股票刷新不包含它；混合请求中该项返回
                明确失败，其余域照常刷新。

        Returns:
            RefreshResult 刷新结果
        """
        as_of_norm = normalize_as_of(as_of)
        domains, allow_index = _resolve_refresh_domains(domains)
        if allow_index:
            from app.data.core.symbols import normalize_symbol

            symbol = normalize_symbol(symbol, market, domains[0])
        result = RefreshResult(symbol=symbol, market=market)
        if not is_market_sync_enabled(market):
            result.status = RefreshStatus.SKIPPED.value
            result.error = "market_disabled"
            result.domains = {
                d: DomainRefreshResult(domain=d, status=result.status, error=result.error)
                for d in domains
            }
            return result
        start_time = time.time()

        # 并行刷新各域
        tasks = [
            asyncio.create_task(
                self._refresh_domain(
                    market, symbol, domain, force, timeout, history_days,
                    as_of=as_of_norm, allow_index=allow_index,
                )
            )
            for domain in domains
        ]

        pending: set = set()
        if overall_timeout is None:
            domain_results = await asyncio.gather(*tasks, return_exceptions=True)
        else:
            try:
                if tasks:
                    pending = (
                        await asyncio.wait(tasks, timeout=overall_timeout)
                    )[1]
            except asyncio.CancelledError:
                await _cancel_and_wait(tasks)
                raise
            if pending:
                await _cancel_and_wait(list(pending))
            timeout_error = f"整体超时 ({overall_timeout}s)"
            elapsed_ms = int((time.time() - start_time) * 1000)
            domain_results = []
            for domain, task in zip(domains, tasks):
                if task in pending:
                    domain_results.append(
                        DomainRefreshResult(
                            domain=domain, status="timeout",
                            error=timeout_error, latency_ms=elapsed_ms,
                        )
                    )
                    continue
                try:
                    domain_results.append(task.result())
                except Exception as exc:
                    domain_results.append(
                        DomainRefreshResult(
                            domain=domain, status="failed", error=str(exc)
                        )
                    )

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

    async def fill_daily_gaps(
        self, symbol: str, missing_dates: list[str]
    ) -> DomainRefreshResult:
        """补采 CN 日线缺口，返回单域刷新结果。

        缺口日期由上层确认并排序；按缺口首尾跨度复用路由拉取一次（30 秒超时），
        仅保留同 symbol、period=daily 且落在候选日期内的记录，经
        ``DailyQuotesRepo.insert_missing`` 幂等插入，不覆盖已有数据、不写冷却与
        checkpoint。状态为 refreshed / no_data / timeout / failed / busy。
        """
        start = time.time()
        result = DomainRefreshResult(domain="daily_quotes", status="no_data")
        if not missing_dates:
            result.latency_ms = int((time.time() - start) * 1000)
            return result

        start_date, end_date = min(missing_dates), max(missing_dates)
        # 除 30 秒的拉取预算外，为筛选和数据库写入留出时间。
        lock = DistributedLock(f"lock:CN:daily_quotes:{symbol}", ttl=45)
        try:
            acquired = await lock.acquire_with_wait(max_wait=5)
        except Exception as e:
            result.status = "failed"
            result.error = "获取补采锁失败"
            result.latency_ms = int((time.time() - start) * 1000)
            logger.warning(
                "日线缺口补采获取锁失败 symbol=%s error_type=%s",
                symbol, type(e).__name__,
            )
            return result

        if not acquired:
            result.status = "busy"
            result.error = "另一刷新正在进行"
            result.latency_ms = int((time.time() - start) * 1000)
            return result

        try:
            router = self._get_router()
            fetch_result = await asyncio.wait_for(
                router.fetch(
                    "CN",
                    "daily_quotes",
                    symbol,
                    start_date=start_date,
                    end_date=end_date,
                ),
                timeout=30,
            )
            result.source = fetch_result.source
            if not fetch_result.success:
                if fetch_result.no_data:
                    result.status = "no_data"
                else:
                    result.status = "failed"
                    result.error = "所有数据源失败"
                result.latency_ms = int((time.time() - start) * 1000)
                return result

            candidates = set(missing_dates)
            records = [
                rec
                for rec in (fetch_result.records or [])
                if isinstance(rec, dict)
                and rec.get("symbol") == symbol
                and rec.get("period") == "daily"
                and rec.get("trade_date") in candidates
            ]
            if not records:
                result.status = "no_data"
                result.latency_ms = int((time.time() - start) * 1000)
                return result

            from app.data.storage.mongo.repositories.daily_quotes_repo import (
                DailyQuotesRepo,
            )

            count = await DailyQuotesRepo().insert_missing(records, "CN")
            result.status = "refreshed"
            result.record_count = count
            result.latency_ms = int((time.time() - start) * 1000)
            logger.info(
                "日线缺口补采完成 symbol=%s start=%s end=%s inserted=%d source=%s",
                symbol, start_date, end_date, count, result.source or "",
            )
            return result
        except asyncio.TimeoutError:
            result.status = "timeout"
            result.error = "补采超时 (30s)"
            result.latency_ms = int((time.time() - start) * 1000)
            return result
        except Exception as e:
            result.status = "failed"
            result.error = "补采失败"
            result.latency_ms = int((time.time() - start) * 1000)
            logger.warning(
                "日线缺口补采失败 symbol=%s start=%s end=%s error_type=%s",
                symbol, start_date, end_date, type(e).__name__,
            )
            return result
        finally:
            await lock.release()

    async def _get_incremental_date_range(
        self, market: str, symbol: str, domain: str,
        history_days: Optional[int] = None,
        as_of: Optional[str] = None,
    ) -> Tuple[str, str, Optional[str]]:
        """查询 MongoDB 最新记录，计算增量拉取的日期范围。

        Returns:
            (start_date, end_date, latest_db_date) —
            start_date 为最新记录日期往前 7 天（重叠容错）；
            end_date 为最近交易日（非交易日回退，避免周末空请求）；
            latest_db_date 为库中已有最新日期（"%Y-%m-%d" 或 None），
            调用方可据此判断数据是否已是最新。
            若无历史数据则 start 回退到默认 lookback。

        as_of 给定时：latest_db_date 只统计 <= as_of 的可见记录，end_date 截到
        as_of 日期，默认回看窗口与 history_days 补齐的起点同样锚定 as_of。

        history_days 的「已有 ≥ N 天」按首尾跨度（最新 − 最早）判定：
        中间的缺口（停牌、稀疏域、历史同步中断）不触发补齐——按需刷新
        保证的是历史深度下限，不是连续性；稀疏域若改按实际行数判定会
        每次刷新都重拉全区间。中间缺口的补齐走完整性巡检 / 修复脚本，
        不在本服务职责内（已知边界，遗留）。
        """
        date_field, default_lookback = _INCREMENTAL_DOMAINS[domain]
        latest_db_date: Optional[str] = None
        earliest_db_date: Optional[str] = None
        as_of_day_str = as_of_day(as_of)

        anchor_dt = (
            datetime.strptime(as_of_day_str, "%Y-%m-%d")
            if as_of_day_str
            else datetime.now(timezone.utc)
        )
        cn_action = market == "CN" and domain == "corporate_actions"
        if cn_action:
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            cutoff = min(today, anchor_dt.date()) if as_of_day_str else today
            anchor_dt = datetime.combine(cutoff, datetime.min.time())

        indicator_end = None
        base_query: dict = {"symbol": symbol}
        if cn_action:
            # 用读取端的双日历日条件，避免损坏的公告日期推进历史补采基线。
            base_query.update(mongo_as_of_filter(domain, cutoff.isoformat(), market=market))
        elif as_of:
            if domain == "financial_data":
                # 库内已有「当时已披露」的最新报告，避免未披露的未来公告
                # 把基线顶到 as_of 之后而误判为已最新
                base_query["announce_date"] = {
                    "$exists": True,
                    "$nin": [None, ""],
                    "$lte": as_of_day_str,
                }
            else:
                upper = (
                    as_of_timestamp(as_of)
                    if date_field in ("publish_time", "datetime")
                    else as_of_day_str
                )
                base_query[date_field] = {"$lte": upper}

        if market == "CN" and domain == "daily_indicators":
            # 首尾日期和补采上界使用同一份日历。旧库可能存有供应商按自然日重复的估值。
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            cutoff = min(today, anchor_dt.date()) if as_of_day_str else today
            closed = await DailyIndicatorsRepo.known_closed_dates(market, end=cutoff.isoformat())
            while cutoff.isoformat() in closed:
                cutoff -= timedelta(days=1)
            indicator_end = cutoff.isoformat()
            base_query[date_field] = {"$lte": indicator_end, "$nin": sorted(closed)}

        try:
            from app.data.storage.mongo.client import get_motor_db
            from app.data.storage.mongo.collections import get_collection_name

            db = get_motor_db()
            coll_name = get_collection_name(domain, market)
            doc = await db[coll_name].find_one(
                base_query,
                {date_field: 1},
                sort=[(date_field, -1)],
            )
            first_doc = await db[coll_name].find_one(
                base_query,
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
                start = (anchor_dt - timedelta(days=default_lookback)).strftime("%Y-%m-%d")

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
            start = (anchor_dt - timedelta(days=default_lookback)).strftime("%Y-%m-%d")

        # 期望历史深度（「同步 N 天」）：库内已有 ≥ N 天历史 → 纯增量；
        # 不足 N 天（含无历史）→ 把 start 夹到「锚定日 − N 天」补齐。单位自然日，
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
                    floor_dt = anchor_dt - timedelta(days=days)
                    # A 股指数周末没有日线。若首个工作日已有记录，重复请求
                    # 不应仅因自然日下界落在周末就重拉全窗。
                    if domain == "index_quotes" and market == "CN" and floor_dt.weekday() >= 5:
                        first_weekday = floor_dt + timedelta(days=7 - floor_dt.weekday())
                        if earliest_db_date and earliest_db_date <= first_weekday.date().isoformat():
                            floor_dt = first_weekday
                    floor = floor_dt.date().isoformat()
                    if floor < start and (not earliest_db_date or earliest_db_date > floor):
                        start = floor
            except (TypeError, ValueError):
                pass

        if cn_action:
            return start, cutoff.isoformat(), latest_db_date
        if indicator_end:
            return start, indicator_end, latest_db_date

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

        # as_of 历史模式：请求区间上界不越过基准日
        if as_of_day_str and end > as_of_day_str:
            end = as_of_day_str

        return start, end, latest_db_date

    async def _refresh_domain(
        self, market: str, symbol: str, domain: str, force: bool, timeout: int,
        history_days: Optional[int] = None,
        as_of: Optional[str] = None,
        allow_index: bool = False,
    ) -> DomainRefreshResult:
        """刷新单个域。as_of 给定时只写入 <= as_of 可见的记录。

        allow_index 仅由 refresh() 在显式单域请求指数域时置 True；
        指数域与其他域混合或走默认域集合时返回明确失败。
        """
        start = time.time()
        dr = DomainRefreshResult(domain=domain, status="pending")

        if domain not in _SUPPORTED_ON_DEMAND_DOMAINS and not (
            allow_index and domain in _INDEX_ONLY_DOMAINS
        ):
            dr.status = "failed"
            if domain in _INDEX_ONLY_DOMAINS:
                dr.error = (
                    f"指数数据域 {domain} 仅支持显式单域刷新，不能与其他域混合"
                )
            else:
                dr.error = f"按需刷新暂不支持该域: {domain}"
            dr.latency_ms = int((time.time() - start) * 1000)
            return dr

        # as_of 历史模式：无时点字段的静态域（basic_info）不刷新当前快照
        as_of_day_str = as_of_day(as_of)
        if as_of_day_str and domain in _STATIC_AS_OF_SKIP_DOMAINS:
            today_sh = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
            if as_of_day_str < today_sh:
                dr.status = RefreshStatus.SKIPPED.value
                dr.error = f"as_of 历史模式跳过无时点字段的数据域: {domain}"
                dr.latency_ms = int((time.time() - start) * 1000)
                return dr

        # 冷却期检查（键区分历史截止与历史回看请求）
        cooldown_key = (
            f"cooldown:{market}:{symbol}:{domain}"
            f":as_of={as_of or ''}"
            f":history_days={history_days if history_days is not None else ''}"
        )
        if not force and _cooldown_cache.get(cooldown_key):
            dr.status = "fresh"
            return dr

        single_event = market == "CN" and domain in {"dragon_tiger", "block_trade", "corporate_actions"}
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
            if single_event and force:
                _cooldown_cache.invalidate(cooldown_key)
                _event_empty_windows.invalidate(cooldown_key)
            router = self._get_router()

            # 增量域：只拉取最新记录之后的数据
            fetch_kwargs = {}
            end_date: Optional[str] = None
            latest_db_date: Optional[str] = None
            history_backfill = False
            if domain in _INCREMENTAL_DOMAINS:
                start_date, end_date, latest_db_date = await self._get_incremental_date_range(
                    market, symbol, domain, history_days, as_of=as_of,
                )
                if market == "CN" and domain == "corporate_actions" and force and history_days:
                    # 稀疏事件的首尾命中无法证明中间完整。人工补采要覆盖指定整窗。
                    days = max(1, min(int(history_days), HISTORY_DAYS_MAX_DAYS))
                    anchor = datetime.strptime(end_date, "%Y-%m-%d")
                    start_date = (anchor - timedelta(days=days)).date().isoformat()
                history_backfill = bool(history_days) and _history_backfill_required(
                    start_date, latest_db_date
                )
                fetch_kwargs["start_date"] = start_date
                fetch_kwargs["end_date"] = end_date
                if (
                    single_event
                    and not force
                    and _event_empty_windows.get(cooldown_key)
                    == (start_date, end_date)
                ):
                    dr.status = "no_data"
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                # 历史时点下库内已覆盖到 as_of 上界：无需再拉源（避免写入/覆盖）。
                # history_days 要求补齐更早历史时不能走此捷径。
                if (
                    as_of_day_str
                    and latest_db_date
                    and end_date
                    and latest_db_date >= end_date
                    and not history_backfill
                    and not (single_event and force)
                ):
                    dr.status = "fresh"
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr

            fetch_result = await asyncio.wait_for(
                router.fetch(market, domain, symbol, **fetch_kwargs),
                timeout=timeout,
            )

            # 区分"源失败"与"源正常但无新数据"：
            # 若库中已有最新日期 >= 请求 end_date（最近交易日），说明数据已是最新，
            # 即使源返回空也属正常（无新增交易日），标 fresh 而非 failed。
            if not fetch_result.success:
                if (
                    latest_db_date
                    and end_date
                    and latest_db_date >= end_date
                    and not history_backfill
                    and not (single_event and force)
                ):
                    dr.status = "fresh"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                if fetch_result.no_data:
                    # 所有源都正常但无记录（稀疏域常态，如该标的从无两融数据）：
                    # 不是失败，不写库、不记 checkpoint；下游（预拉取/前端）按
                    # 「无数据」呈现而非报错
                    if single_event:
                        _event_empty_windows.set(
                            cooldown_key, (start_date, end_date)
                        )
                    dr.status = "no_data"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                dr.status = "failed"
                dr.error = fetch_result.error or "所有数据源失败"
                dr.fallback_from = fetch_result.fallback_from
                dr.latency_ms = int((time.time() - start) * 1000)
                return dr

            records = fetch_result.records
            if single_event:
                if domain == "corporate_actions" and fetch_result.validation_errors:
                    raise ValueError("公司行动部分记录校验失败，未写入该批次")
                _validate_single_event_rows(
                    records, symbol, start_date, end_date, date_field=_INCREMENTAL_DOMAINS[domain][0],
                )
            if not records:
                dr.status = "fresh"
                dr.source = fetch_result.source
                dr.latency_ms = int((time.time() - start) * 1000)
                return dr

            if domain in _INDEX_ONLY_DOMAINS:
                records = _index_bars_in_range(records, symbol, start_date, end_date)
                if not records:
                    dr.status = "no_data"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr

            if as_of:
                records, dropped = filter_records_for_as_of(domain, records, as_of)
                if dropped:
                    logger.info(
                        f"[as_of] {market}/{domain}/{symbol} as_of={as_of_day_str} "
                        f"过滤晚于基准日/缺时点字段记录 {dropped} 条（保留 {len(records)} 条）"
                    )
                if not records:
                    dr.status = "no_data"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr

            # 整只替换域在 as_of 模式下若发生了过滤，按前缀 upsert 写入，
            # 避免用截断后的序列覆盖掉库内基准日之后的历史
            use_whole_replace = (
                domain in _WHOLE_REPLACE_DOMAINS
                and not (as_of and len(records) != len(fetch_result.records))
            )
            if domain == "daily_indicators" and market == "CN":
                count, accepted = await DailyIndicatorsRepo().upsert_accepted(records, market)
                if not accepted:
                    dr.status = "no_data"
                    dr.source = fetch_result.source
                    dr.latency_ms = int((time.time() - start) * 1000)
                    return dr
                end_date = max(row["trade_date"] for row in accepted)
            elif use_whole_replace:
                count = await self._replace_whole_symbol(symbol, records, domain, market)
            else:
                count = await self._write_to_mongo(records, domain, market)

            dr.status = "refreshed"
            dr.source = fetch_result.source
            dr.fallback_from = fetch_result.fallback_from
            dr.record_count = count
            if market == "CN" and domain == "block_trade":
                dr.trade_count = len(records)
                end_date = max(row["trade_date"] for row in records)
            elif market == "CN" and domain == "corporate_actions":
                end_date = max(row["ex_date"] for row in records)
            dr.latency_ms = int((time.time() - start) * 1000)

            # 写 checkpoint，让 Dashboard 状态可见（手动单股刷新）。
            # 失败不阻断刷新主流程。
            try:
                from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

                await MetadataRepo().update_checkpoint(
                    market=market,
                    domain=domain,
                    source=fetch_result.source or "",
                    last_sync_date=(
                        end_date or as_of_day_str
                        or datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    ),
                    record_count=count,
                    status="success",
                    duration_ms=dr.latency_ms,
                    scope="single",
                    trigger="manual",
                    symbol=symbol,
                    trade_count=dr.trade_count,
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
