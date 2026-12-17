"""通用同步任务基类 — 编排: 读检查点 → FallbackRouter.fetch → 写仓储 → 更新检查点 → 写 sync_event。"""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from app.core.config import settings
from app.data.config.update_strategy import is_trading_day_only
from app.data.core.domain import DataDomain, MARKET_DATA_DOMAINS
from app.data.scheduler.checkpoint import CheckpointManager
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

    async def execute(self) -> dict:
        """执行同步任务（跨进程分布式互斥，避免 Web/Worker 多实例重复同步）。"""
        from app.data.storage.redis.locks import DistributedLock

        lock = DistributedLock(
            f"lock:sync:{self.market}:{self.domain}",
            ttl=int(getattr(settings, "SYNC_LOCK_TTL_SECONDS", 3600)),
        )
        if not await lock.acquire():
            logger.info(f"⏭️ 跳过 {self.market}/{self.domain}：同类同步任务正在其他实例执行")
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

        try:
            if self.domain not in _SUPPORTED_SYNC_DOMAINS:
                raise NotImplementedError(
                    f"同步任务暂未打通该域: {self.market}/{self.domain}"
                )

            # 非交易日跳过（force_sync 时跳过检查；是否按交易日由 update_strategy.yaml 决定）
            if not self.force_sync and self._domain_trading_day_only():
                if not await self._is_trading_day():
                    logger.info(f"非交易日，跳过 {self.market}/{self.domain}")
                    return {"status": "skipped", "reason": "non_trading_day"}

            # 读取检查点
            if self.sync_mode == "full":
                start_date = "1970-01-01"
            else:
                checkpoint = await self._checkpoint.get_checkpoint(
                    self.market, self.domain, "scheduled"
                )
                start_date = checkpoint or "1970-01-01"

            # 获取符号列表（basic_info/trade_calendar 不需要逐符号）
            symbols = (
                await self._get_symbols() if self._needs_symbol_list() else ["__all__"]
            )

            total_count = 0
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
            if len(symbols) <= 1:
                # 单 symbol 或 __all__：保持原串行路径，避免额外调度开销
                for symbol in symbols:
                    try:
                        result = await self._fetch_and_write(router, symbol, start_date)
                    except Exception as e:  # noqa: BLE001 - 单 symbol 异常计入失败，不中断整体
                        _record_failure(symbol, e)
                        continue
                    if self._is_symbol_failure(result):
                        _record_failure(symbol, result.get("error"))
                        continue
                    succeeded_count += 1
                    total_count += result.get("count", 0)
                    src = result.get("data_source")
                    if src:
                        last_source = src
            else:
                concurrency = _resolve_sync_concurrency(self.market)
                semaphore = asyncio.Semaphore(concurrency)
                logger.info(
                    f"并发同步 {self.market}/{self.domain}: symbols={len(symbols)} concurrency={concurrency}"
                )

                async def _limited_fetch(sym: str) -> dict:
                    async with semaphore:
                        return await self._fetch_and_write(router, sym, start_date)

                results = await asyncio.gather(
                    *[_limited_fetch(sym) for sym in symbols],
                    return_exceptions=True,
                )
                for sym, res in zip(symbols, results):
                    if isinstance(res, Exception):
                        _record_failure(sym, res)
                        continue
                    if self._is_symbol_failure(res):
                        _record_failure(sym, res.get("error"))
                        continue
                    succeeded_count += 1
                    total_count += res.get("count", 0)
                    src = res.get("data_source")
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

            # 更新检查点：用市场本地日期，避免跨时区边界日期错位
            from app.data.core.market import get_market_timezone

            market_tz = get_market_timezone(self.market)
            today = datetime.now(market_tz).strftime("%Y-%m-%d")
            await self._checkpoint.update_checkpoint(
                self.market, self.domain, "scheduled", today, total_count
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
                        "failed_count": failed_count,
                        "failed_symbols": [s for s, _ in failed_items[:20]],
                        "error": self._summarize_failures(failed_items),
                        "latency_ms": elapsed,
                    }
                )
                return {
                    "status": "success",
                    "count": total_count,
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
                    "latency_ms": elapsed,
                }
            )

            return {"status": "success", "count": total_count, "latency_ms": elapsed}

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

        if result.success and result.records:
            count = await self._write_records(result.records)
            return {"count": count, "data_source": result.source}
        return {"count": 0, "data_source": result.source, "error": result.error}

    async def _write_records(self, records: list) -> int:
        """写入仓储。"""
        from app.data.core.reader import Reader

        reader = Reader()
        repo = reader._get_repo(self.domain)
        if repo:
            return await repo.upsert_many(records, self.market)
        return 0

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
