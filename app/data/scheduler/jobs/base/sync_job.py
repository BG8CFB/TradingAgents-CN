"""通用同步任务基类 — 编排: 读检查点 → FallbackRouter.fetch → 写仓储 → 更新检查点 → 写 sync_event。"""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from functools import cached_property
from typing import Optional

from app.core.config import settings
from app.data.config.update_strategy import is_trading_day_only
from app.data.core.as_of import normalize_day
from app.data.core.domain import DataDomain, MARKET_DATA_DOMAINS
from app.data.core.market import get_market_timezone, is_market_sync_enabled
from app.data.scheduler.checkpoint import CheckpointManager, checkpoint_field, latest_stored_day
from app.data.storage.mongo.repositories.key_spec import build_filter
from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

logger = logging.getLogger(__name__)

_SUPPORTED_SYNC_DOMAINS = {
    "basic_info",
    "trade_calendar",
    "daily_quotes",
    "index_quotes",
    "daily_indicators",
    "adj_factors",
    "corporate_actions",
    "financial_data",
    "market_quotes",
    "news",
    "intraday_quotes",
    "money_flow",
    "margin_trading",
    "dragon_tiger",
    "block_trade",
    "tushare_universe",
    "connect_status",
    "southbound_holding",
    "pre_post_market",
    "sector_quotes",
    # 手动/按需投研扩展域（全市场口径 fetch，不排定时）
    "dividend",
    "announcements",
    "macro",
    "concepts",
    "trading_suspensions",
    "earnings_forecast",
}


def _resolve_sync_concurrency(market: str) -> int:
    """按市场读取并发上限（带兜底）。"""
    mapping = {
        "CN": "CN_SYNC_CONCURRENCY",
        "HK": "HK_SYNC_CONCURRENCY",
        "US": "US_SYNC_CONCURRENCY",
    }
    attr = mapping.get(market.upper(), "DATA_SYNC_CONCURRENCY")
    value = getattr(settings, attr, None)
    if isinstance(value, int) and value >= 1:
        return value
    return settings.DATA_SYNC_CONCURRENCY


class BaseSyncJob(ABC):
    """同步任务基类，三市场各域共用。"""

    def __init__(self, market: str, domain: str):
        self.market = market
        self.domain = domain
        self.sync_mode = "incremental"
        self.preferred_source = None
        self.dependencies = []
        self.force_sync = False
        self._checkpoint = CheckpointManager()
        self._metadata = MetadataRepo()
        self._candidate: Optional[tuple[str, dict]] = None
        # 作业的分布式锁与运行预算必须使用同一租期（秒）。
        self.lock_ttl_seconds = int(getattr(settings, "SYNC_LOCK_TTL_SECONDS", 3600))

    async def execute(self) -> dict:
        """执行同步任务（跨进程分布式互斥，避免 Web/Worker 多实例重复同步）。"""
        from app.data.storage.redis.locks import DistributedLock

        if not is_market_sync_enabled(self.market):
            return {"status": "skipped", "reason": "market_disabled"}
        lock = DistributedLock(
            f"lock:sync:{self.market}:{self.domain}",
            ttl=self.lock_ttl_seconds,
        )
        if not await lock.acquire():
            logger.info(f"⏭️ 跳过 {self.market}/{self.domain}：同类同步任务正在其他实例执行")
            await self._insert_skipped_event("locked")
            return {"status": "skipped", "reason": "locked"}
        try:
            return await self._execute_unlocked()
        finally:
            await lock.release()

    def _get_retry_policy(self):
        """读取本域的失败重试策略（update_strategy.yaml；可被子类覆盖）。"""
        from app.data.config.update_strategy import get_retry_policy

        return get_retry_policy(self.market, self.domain)

    async def _execute_unlocked(self) -> dict:
        """按重试策略执行同步主体：失败后按退避重试，最后一次仍失败则返回失败结果。"""
        policy = self._get_retry_policy()
        result: dict = {"status": "failed", "error": "unknown"}
        for attempt in range(1, max(1, policy.max_attempts) + 1):
            result = await self._execute_once()
            if result.get("status") != "failed":
                return result
            if attempt >= policy.max_attempts:
                break
            delay = policy.delay_before(attempt + 1)
            try:
                await self._metadata.insert_event(
                    {
                        "event_type": "SYNC_RETRY",
                        "market": self.market,
                        "domain": self.domain,
                        "attempt": attempt,
                        "next_attempt": attempt + 1,
                        "backoff_seconds": delay,
                        "error": result.get("error"),
                    }
                )
            except Exception:  # noqa: BLE001 - 事件写入失败不阻断重试
                logger.warning(f"写 SYNC_RETRY 事件失败 {self.market}/{self.domain}", exc_info=True)
            logger.warning(
                f"同步失败重试 {self.market}/{self.domain}: 第 {attempt} 次失败，"
                f"{delay}s 后重试（最多 {policy.max_attempts} 次）"
            )
            if delay > 0:
                await asyncio.sleep(delay)
        return result

    async def _execute_once(self) -> dict:
        """单次同步尝试（调用方已持有分布式锁）。"""
        start = time.time()
        event = {
            "event_type": "SYNC_START",
            "market": self.market,
            "domain": self.domain,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        await self._metadata.insert_event(event)

        self._candidate = None
        try:
            if self.domain not in _SUPPORTED_SYNC_DOMAINS:
                raise NotImplementedError(
                    f"同步任务暂未打通该域: {self.market}/{self.domain}"
                )

            # 非交易日跳过（force_sync 时跳过检查；是否按交易日由 update_strategy.yaml 决定）
            if not self.force_sync and self._domain_trading_day_only():
                if not await self._is_trading_day():
                    logger.info(f"非交易日，跳过 {self.market}/{self.domain}")
                    await self._insert_skipped_event("non_trading_day")
                    return {"status": "skipped", "reason": "non_trading_day"}

            # 读取检查点
            checkpoint = await self._checkpoint.get_checkpoint(
                self.market, self.domain, "scheduled"
            )

            # 获取符号列表（basic_info/trade_calendar 不需要逐符号）
            symbols = (
                await self._get_symbols() if self._needs_symbol_list() else ["__all__"]
            )
            # CN 指数逐只核对实库，避免个别标的缺历史时带偏整批起点；
            # 其它域仍只查询一次。
            if self.market == "CN" and self.domain == DataDomain.INDEX_QUOTES.value:
                start_dates = {
                    sym: await self._start_date(checkpoint, sym) for sym in symbols
                }
            else:
                start_date = await self._start_date(checkpoint)
                start_dates = {sym: start_date for sym in symbols}

            total_count = 0
            trade_count = None
            last_source = None
            succeeded_count = 0
            failed_items: list[tuple[str, str]] = []

            def _record_failure(symbol: str, error: object) -> None:
                message = str(error) if error else "unknown error"
                logger.warning(f"同步失败 {self.market}/{self.domain}/{symbol}: {message}")
                failed_items.append((symbol, message))

            # 使用进程级单例：与 refresh_service / multi_source_basics_sync
            # 共享 circuit_breaker + rate_limiter 状态
            from app.data.processor.fallback_router import FallbackRouter

            router = FallbackRouter.get_instance()

            # 关键：从串行 for 循环改为 Semaphore + gather 并发
            # - 单 symbol fetch 内部的 RateLimiter / CircuitBreaker 已是 asyncio.Lock 保护的并发安全状态
            # - Semaphore 不释放到 RateLimiter sleep 期间，保证 RateLimiter 窗口不被并发破坏
            # - return_exceptions=True 保证单个 symbol 失败不影响整体
            outcomes: list[tuple[str, object]] = []
            if len(symbols) <= 1:
                # 单 symbol 或 __all__：保持原串行路径，避免额外调度开销
                for symbol in symbols:
                    try:
                        outcomes.append(
                            (symbol, await self._fetch_and_write(router, symbol, start_dates[symbol]))
                        )
                    except Exception as e:  # noqa: BLE001 - 单 symbol 异常计入失败，不中断整体
                        outcomes.append((symbol, e))
            else:
                concurrency = _resolve_sync_concurrency(self.market)
                semaphore = asyncio.Semaphore(concurrency)
                logger.info(
                    f"并发同步 {self.market}/{self.domain}: symbols={len(symbols)} concurrency={concurrency}"
                )

                async def _limited_fetch(sym: str) -> dict:
                    async with semaphore:
                        return await self._fetch_and_write(router, sym, start_dates[sym])

                results = await asyncio.gather(
                    *[_limited_fetch(sym) for sym in symbols],
                    return_exceptions=True,
                )
                outcomes = list(zip(symbols, results))

            for symbol, outcome in outcomes:
                if isinstance(outcome, Exception):
                    _record_failure(symbol, outcome)
                    continue
                if self._is_symbol_failure(outcome):
                    error = outcome.get("error") if isinstance(outcome, dict) else outcome
                    _record_failure(symbol, error)
                    continue
                succeeded_count += 1
                total_count += outcome.get("count", 0)
                if "trade_count" in outcome:
                    trade_count = (trade_count or 0) + outcome["trade_count"]
                src = outcome.get("data_source")
                if src:
                    last_source = src

            failed_count = len(failed_items)
            # 全部标的失败（有失败且无一成功）：不推进检查点，交由重试/巡检补采
            if failed_count and succeeded_count == 0:
                elapsed = int((time.time() - start) * 1000)
                error_summary = self._summarize_failures(failed_items)
                logger.error(
                    "同步失败 %s/%s: 全部 %d 个标的失败: %s",
                    self.market,
                    self.domain,
                    failed_count,
                    error_summary,
                    exc_info=True,
                )
                await self._metadata.insert_event(
                    {
                        "event_type": "SYNC_FAILED",
                        "market": self.market,
                        "domain": self.domain,
                        "error": error_summary,
                        "failed_count": failed_count,
                        "failed_symbols": [s for s, _ in failed_items[:20]],
                        "latency_ms": elapsed,
                    }
                )
                return {
                    "status": "failed",
                    "error": error_summary,
                    "failed_count": failed_count,
                }

            checkpoint_date = await self._resolve_checkpoint_date(checkpoint)
            # 大宗同键可以有多笔；幂等重放收到的笔数与实际发生变化的组数分别保留。
            details = {"trade_count": trade_count} if trade_count is not None else {}
            await self._checkpoint.update_checkpoint(
                self.market, self.domain, "scheduled", checkpoint_date, total_count, **details
            )

            elapsed = int((time.time() - start) * 1000)
            if failed_count:
                await self._metadata.insert_event(
                    {
                        "event_type": "SYNC_PARTIAL",
                        "market": self.market,
                        "domain": self.domain,
                        "data_source": last_source,
                        "record_count": total_count,
                        **details,
                        "failed_count": failed_count,
                        "failed_symbols": [s for s, _ in failed_items[:20]],
                        "error": self._summarize_failures(failed_items),
                        "latency_ms": elapsed,
                    }
                )
                return {
                    "status": "success",
                    "count": total_count,
                    **details,
                    "latency_ms": elapsed,
                    "partial": True,
                    "failed_count": failed_count,
                }

            await self._metadata.insert_event(
                {
                    "event_type": "SYNC_SUCCESS",
                    "market": self.market,
                    "domain": self.domain,
                    "data_source": last_source,
                    "record_count": total_count,
                    **details,
                    "latency_ms": elapsed,
                }
            )

            return {"status": "success", "count": total_count, "latency_ms": elapsed, **details}

        except Exception as e:
            elapsed = int((time.time() - start) * 1000)
            logger.error(f"同步失败 {self.market}/{self.domain}: {e}", exc_info=True)
            await self._metadata.insert_event(
                {
                    "event_type": "SYNC_FAILED",
                    "market": self.market,
                    "domain": self.domain,
                    "error": str(e),
                    "latency_ms": elapsed,
                }
            )
            return {"status": "failed", "error": str(e)}

    @staticmethod
    def _is_symbol_failure(result: object) -> bool:
        """单 symbol 结果是否失败：带 error 且未取到数据；无 error 的 0 条属合法空数据。"""
        if not isinstance(result, dict):
            return True
        return bool(result.get("error")) and not result.get("count")

    async def _insert_skipped_event(self, reason: str) -> None:
        """写 SYNC_SKIPPED 事件；写入失败只告警，不改变跳过路径的返回契约。"""
        try:
            await self._metadata.insert_event(
                {
                    "event_type": "SYNC_SKIPPED",
                    "market": self.market,
                    "domain": self.domain,
                    "reason": reason,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        except Exception:  # noqa: BLE001 - 事件写入失败不阻断跳过返回
            logger.warning(
                f"写 SYNC_SKIPPED({reason}) 事件失败 {self.market}/{self.domain}",
                exc_info=True,
            )

    @cached_property
    def _date_field(self) -> Optional[str]:
        """一次作业使用同一检查点策略，避免对每个标的重复解析配置。"""
        return checkpoint_field(self.market, self.domain)

    async def _start_date(
        self, checkpoint: Optional[str], symbol: Optional[str] = None
    ) -> str:
        """虚高的旧检查点不能截断待补窗口，空库或全量同步走首次同步路径。

        传入 symbol 时按该标的实库最新日期核对（CN 指数逐只补采），否则按域整体核对。
        """
        initial = "1970-01-01"
        if self.sync_mode == "full" or not checkpoint:
            return initial
        if not self._date_field:
            return checkpoint
        target = (
            symbol
            if symbol and self.market == "CN" and self.domain == DataDomain.INDEX_QUOTES.value
            else None
        )
        actual = await latest_stored_day(
            self.market, self.domain, self._date_field, symbol=target
        )
        return min(normalize_day(checkpoint) or initial, actual.isoformat() if actual else initial)

    def _track_checkpoint_candidate(self, records: list) -> None:
        """只保存本次各成功批次中业务键完整的最新日期和一个回读键。"""
        field = self._date_field
        if not field:
            return
        today = datetime.now(get_market_timezone(self.market)).date().isoformat()
        for row in records:
            if not isinstance(row, dict):
                continue
            raw = row.get(field)
            if not isinstance(raw, str) or raw > today or (self._candidate and raw <= self._candidate[0]):
                continue
            if normalize_day(raw) != raw:
                continue
            try:
                key = build_filter(self.domain, row)
            except KeyError:
                continue
            if all(isinstance(v, str) and v.strip() for v in key.values()):
                self._candidate = (raw, key)

    async def _resolve_checkpoint_date(self, checkpoint: Optional[str]) -> str:
        """仅以标准库实际存在的批次主键推进；无法证明写入时交给失败重试。"""
        if not self._date_field:
            return datetime.now(get_market_timezone(self.market)).date().isoformat()
        if not self._candidate:
            raise ValueError(f"{self.market}/{self.domain} 批次没有有效的 {self._date_field} 记录")
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        day, key = self._candidate
        coll = get_motor_db()[get_collection_name(self.domain, self.market)]
        if not await coll.find_one(key, {"_id": 1}):
            raise ValueError(f"{self.market}/{self.domain} 回读未找到 {day} 的批次主键")
        return max(day, normalize_day(checkpoint) or "")

    @staticmethod
    def _summarize_failures(
        failed_items: list[tuple[str, str]], sample_limit: int = 5, max_length: int = 500
    ) -> str:
        """拼接失败摘要：最多取前 sample_limit 个标的，单条与总长均截断。"""
        parts = []
        for symbol, error in failed_items[:sample_limit]:
            text = str(error or "unknown error")
            if len(text) > 120:
                text = text[:120] + "..."
            parts.append(f"{symbol}: {text}")
        summary = "; ".join(parts)
        if len(failed_items) > sample_limit:
            summary += f" (+{len(failed_items) - sample_limit} more)"
        if len(summary) > max_length:
            summary = summary[:max_length] + "..."
        return summary

    def _domain_trading_day_only(self) -> bool:
        """是否只在交易日执行：读 update_strategy.yaml，缺失时回退 MARKET_DATA_DOMAINS。"""
        try:
            default = DataDomain(self.domain) in MARKET_DATA_DOMAINS
        except ValueError:
            default = False
        return is_trading_day_only(self.market, self.domain, default=default)

    async def _fetch_and_write(self, router, symbol: str, start_date: str) -> dict:
        """通过 FallbackRouter 获取数据并写入。"""

        preferred_sources = [self.preferred_source] if self.preferred_source else None
        result = await router.fetch(
            self.market,
            self.domain,
            symbol,
            start_date,
            preferred_sources=preferred_sources,
        )

        if self.market == "CN" and self.domain == DataDomain.CORPORATE_ACTIONS.value:
            if result.no_data:
                return {"count": 0, "data_source": result.source}
            if result.validation_errors:
                raise ValueError("公司行动存在不完整事件，保留原检查点")
        if result.success and result.records:
            count = await self._write_records(result.records)
            outcome = {"count": count, "data_source": result.source}
            if self.market == "CN" and self.domain == DataDomain.BLOCK_TRADE.value:
                outcome["trade_count"] = len(result.records)
            return outcome
        return {"count": 0, "data_source": result.source, "error": result.error}

    async def _write_records(self, records: list) -> int:
        """写入仓储；配置检查点域的记录同时收集水位候选。"""
        from app.data.core.reader import Reader

        reader = Reader()
        repo = reader._get_repo(self.domain)
        if not repo:
            return 0
        if self.domain in (DataDomain.ADJ_FACTORS.value, DataDomain.DAILY_INDICATORS.value):
            # 变化数为零可能只是幂等重放，水位只依据仓储本次接受的记录。
            count, records = await repo.upsert_accepted(records, self.market)
        else:
            count = await repo.upsert_many(records, self.market)
        self._track_checkpoint_candidate(records)
        return count

    async def _is_trading_day(self) -> bool:
        """查询交易日历。"""
        from app.data.core.market import is_trading_day

        return await is_trading_day(self.market)

    def _needs_symbol_list(self) -> bool:
        """是否需要逐符号同步。

        basic_info 和 trade_calendar 是全量同步。
        daily_quotes / daily_indicators / financial_data / money_flow /
        adj_factors / margin_trading 使用批量模式（按日期/报告期参数一次
        获取全市场——逐 symbol 对全市场在限流下不可行，fallback_router 的
        _fetch_*_batch 负责选择批量分支）。
        market_quotes 使用批量快照模式。
        dragon_tiger / block_trade 按日期全量获取。
        news 使用市场级抓取（全市场财经快讯，不依赖逐 symbol）。
        """
        return self.domain not in (
            DataDomain.BASIC_INFO.value,
            DataDomain.TRADE_CALENDAR.value,
            DataDomain.MARKET_QUOTES.value,
            DataDomain.DAILY_QUOTES.value,
            DataDomain.DAILY_INDICATORS.value,
            DataDomain.FINANCIAL_DATA.value,
            DataDomain.MONEY_FLOW.value,
            DataDomain.ADJ_FACTORS.value,
            DataDomain.MARGIN_TRADING.value,
            DataDomain.DRAGON_TIGER.value,
            DataDomain.BLOCK_TRADE.value,
            DataDomain.NEWS.value,
            DataDomain.SECTOR_QUOTES.value,
        )

    async def _get_symbols(self) -> list:
        """获取当前市场活跃股票列表。"""
        from app.data.storage.mongo.repositories.basic_info_repo import BasicInfoRepo

        repo = BasicInfoRepo()
        stocks = await repo.get_active_symbols(self.market)
        symbols = [s["symbol"] for s in stocks]
        if not symbols:
            # 降级：list_status 字段可能缺失，改为获取所有记录
            from app.data.storage.mongo.client import get_motor_db
            from app.data.storage.mongo.collections import get_collection_name

            db = get_motor_db()
            coll = db[get_collection_name("basic_info", self.market)]
            cursor = coll.find({}, {"symbol": 1, "_id": 0})
            all_stocks = await cursor.to_list(length=None)
            symbols = [s["symbol"] for s in all_stocks if s.get("symbol")]
            logger.warning(f"list_status 字段缺失，降级获取全部股票: {len(symbols)} 只")
        return symbols

    @abstractmethod
    def get_cron(self) -> str:
        """返回 cron 表达式。"""
        ...

    @abstractmethod
    def get_timezone(self) -> str:
        """返回时区。"""
        ...
