"""计算型任务基类 — 读库内标准域 → 批量计算 → 写结果域。

与 BaseSyncJob 的区别：不走 FallbackRouter/checkpoint 的外部数据同步流程，
输入全部来自库内标准集合。保留与 BaseSyncJob 一致的调度链路约定：
1. engine 的属性注入约定（sync_mode/preferred_source/dependencies/force_sync）
2. 分布式互斥锁（lock:sync:{market}:{domain}），避免多实例重复计算
3. 失败按 update_strategy.yaml 的退避策略重试并写 SYNC_RETRY 事件
4. 非交易日跳过（按 update_strategy.yaml 的 trading_day_only）+ sync_events 终态事件
"""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Dict, Optional

from app.core.config import settings
from app.data.config.update_strategy import (
    RetryPolicy,
    get_retry_policy,
    is_trading_day_only,
)

logger = logging.getLogger(__name__)


class ComputeJob(ABC):
    market: str = "CN"
    domain: str = ""

    # engine 注入属性（计算任务仅消费 force_sync；其余接收不使用）
    sync_mode: str = "incremental"
    preferred_source: Optional[str] = None
    dependencies: list = []
    force_sync: bool = False

    async def execute(self) -> Dict:
        """执行计算任务（跨实例分布式互斥，避免多实例重复计算）。"""
        from app.data.storage.redis.locks import DistributedLock

        lock = DistributedLock(
            f"lock:sync:{self.market}:{self.domain}",
            ttl=int(getattr(settings, "SYNC_LOCK_TTL_SECONDS", 3600)),
        )
        if not await lock.acquire():
            logger.info("⏭️ 跳过 %s/%s：同类计算任务正在其他实例执行", self.market, self.domain)
            try:
                await self._insert_event(
                    {
                        "event_type": "SYNC_SKIPPED",
                        "market": self.market,
                        "domain": self.domain,
                        "reason": "locked",
                    }
                )
            except Exception:  # noqa: BLE001 - 事件写入失败不阻断跳过返回
                logger.warning(
                    "写 SYNC_SKIPPED(locked) 事件失败 %s/%s", self.market, self.domain, exc_info=True
                )
            return {"status": "skipped", "reason": "locked"}
        try:
            return await self._execute_unlocked()
        finally:
            await lock.release()

    def _get_retry_policy(self) -> RetryPolicy:
        """读取本域的失败重试策略（update_strategy.yaml；可被子类覆盖）。"""
        return get_retry_policy(self.market, self.domain)

    async def _execute_unlocked(self) -> Dict:
        """按重试策略执行计算主体：失败后按退避重试，最后一次仍失败则返回 failed。"""
        policy = self._get_retry_policy()
        await self._insert_event(
            {
                "event_type": "SYNC_START",
                "market": self.market,
                "domain": self.domain,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        result: Dict = {"status": "failed", "error": "unknown"}
        for attempt in range(1, max(1, policy.max_attempts) + 1):
            result = await self._execute_once()
            if result.get("status") != "failed":
                return result
            if attempt >= policy.max_attempts:
                break
            delay = policy.delay_before(attempt + 1)
            try:
                await self._insert_event(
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
                logger.warning(
                    "写 SYNC_RETRY 事件失败 %s/%s", self.market, self.domain, exc_info=True
                )
            logger.warning(
                "计算任务失败重试 %s/%s: 第 %d 次失败，%ss 后重试（最多 %d 次）",
                self.market,
                self.domain,
                attempt,
                delay,
                policy.max_attempts,
            )
            if delay > 0:
                await asyncio.sleep(delay)
        return result

    async def _execute_once(self) -> Dict:
        """单次计算尝试（调用方已持有分布式锁，SYNC_START 已在外部写入）。"""
        start = time.time()
        # 非交易日跳过（force_sync 手动触发不跳；是否按交易日由 update_strategy.yaml 决定）
        if (
            not self.force_sync
            and self._trading_day_only()
            and await self._should_skip_non_trading_day()
        ):
            await self._insert_event(
                {
                    "event_type": "SYNC_SKIPPED",
                    "market": self.market,
                    "domain": self.domain,
                    "reason": "non_trading_day",
                }
            )
            return {"status": "skipped", "reason": "non_trading_day"}

        try:
            result = await self.compute()
            if isinstance(result, dict) and result.get("status") == "failed":
                error = str(result.get("error") or "compute returned failed")
                await self._insert_event(
                    {
                        "event_type": "SYNC_FAILED",
                        "market": self.market,
                        "domain": self.domain,
                        "error": error,
                        "latency_ms": int((time.time() - start) * 1000),
                    }
                )
                return {"status": "failed", "error": error}
            await self._insert_event(
                {
                    "event_type": "SYNC_SUCCESS",
                    "market": self.market,
                    "domain": self.domain,
                    "result": result,
                    "latency_ms": int((time.time() - start) * 1000),
                }
            )
            return result
        except Exception as e:
            # 返回 failed 而不是抛出：由 _execute_unlocked 重试，最终由调度引擎据
            # result["status"] == "failed" 让 monitor 记为失败。
            logger.error("计算任务失败 %s/%s: %s", self.market, self.domain, e, exc_info=True)
            await self._insert_event(
                {
                    "event_type": "SYNC_FAILED",
                    "market": self.market,
                    "domain": self.domain,
                    "error": str(e),
                    "latency_ms": int((time.time() - start) * 1000),
                }
            )
            return {"status": "failed", "error": str(e)}

    async def _insert_event(self, event: Dict) -> None:
        """写一条 sync_events 事件。"""
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        await MetadataRepo().insert_event(event)

    def _trading_day_only(self) -> bool:
        """是否只在交易日执行：读 update_strategy.yaml，缺失时按交易日（保持原语义）。"""
        return is_trading_day_only(self.market, self.domain, default=True)

    async def _should_skip_non_trading_day(self) -> bool:
        from app.data.core.market import is_trading_day

        # is_trading_day(market) 不传日期时默认取当天（对齐 BaseSyncJob._is_trading_day）
        return not await is_trading_day(self.market)

    @abstractmethod
    async def compute(self) -> Dict:
        """执行计算并返回摘要 dict。"""
        ...
