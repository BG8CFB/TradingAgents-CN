"""分析队列服务，管理并发领取、可见性租约和任务终态。"""
# data-access-exempt: analysis_tasks 属应用集合，任务资格与终态通过条件更新保护。

import json
import logging
import time
import uuid
from typing import Any, Dict, Optional

from redis.asyncio import Redis

from app.core.config import settings
from app.core.database import get_mongo_db, get_redis_client
from app.services.queue import (
    BATCH_PREFIX,
    BATCH_TASKS_PREFIX,
    READY_LIST,
    SET_COMPLETED,
    SET_DEAD_LETTER,
    SET_FAILED,
    SET_PROCESSING,
    TASK_PREFIX,
    USER_PROCESSING_PREFIX,
    VISIBILITY_TIMEOUT_PREFIX,
    transitions,
)
from app.utils.timezone import now_utc

logger = logging.getLogger(__name__)


class QueueService:
    """在 Redis 中分配执行名额，由 MongoDB 记录任务归属、执行者和终态。"""

    def __init__(self, redis: Redis):
        self.r = redis
        self.user_concurrent_limit = settings.DEFAULT_USER_CONCURRENT_LIMIT
        self.global_concurrent_limit = settings.GLOBAL_CONCURRENT_LIMIT
        self.visibility_timeout = settings.QUEUE_VISIBILITY_TIMEOUT
        self.task_timeout = int(getattr(settings, "TASK_TIMEOUT_SECONDS", 600))

    async def enqueue_task(
        self,
        user_id: str,
        symbol: str,
        params: Dict[str, Any],
        batch_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> str:
        """持久化等待记录并幂等投递，只接受服务显式传入的任务编号。"""
        task_id = str(task_id) if task_id else str(uuid.uuid4())
        user_id = str(user_id or "")
        # 任务身份始终取自信封，禁止分析参数携带或替换归属、任务号和租约。
        reserved = {"task_id", "lease_id", "run_id", "user_id", "symbol", "stock_code", "batch_id", "created_at"}
        params = {k: v for k, v in (params or {}).items() if k not in reserved}
        payload = json.dumps(params, allow_nan=False)
        task = await self._ensure_waiting_record(task_id, user_id, symbol, params, batch_id)
        if task.get("status") not in {"queued", "pending"}:
            raise ValueError("不能重复投递已启动或已结束的任务")
        try:
            code = await self.r.eval(
                transitions.ENQUEUE, 3, TASK_PREFIX + task_id, READY_LIST, BATCH_TASKS_PREFIX + (batch_id or ""),
                task_id, user_id, symbol, payload, str(int(time.time())), batch_id or "",
            )
        except Exception:
            # 连接中断时提交结果未知，使用原任务号重试不会重复进入 ready 列表。
            logger.error("队列入队结果未确认，任务号 %s", task_id, exc_info=True)
            raise
        if int(code) < 0:
            raise ValueError("同一任务编号的队列归属或股票不一致")
        if code:
            logger.info("任务已入队: %s", task_id)
        return task_id

    @staticmethod
    async def _ensure_waiting_record(
        task_id: str, user_id: str, symbol: str, params: Dict[str, Any], batch_id: Optional[str]
    ) -> Dict[str, Any]:
        """兼容旧队列中只有 Redis 记录的任务，不能覆盖存量任务的归属或状态。"""
        if not task_id or not user_id or not symbol:
            raise ValueError("任务编号、归属和股票不能为空")
        coll = get_mongo_db().analysis_tasks
        doc = {
            "task_id": task_id, "user_id": user_id, "symbol": symbol, "stock_code": symbol,
            "status": "pending", "progress": 0, "created_at": now_utc(), "parameters": dict(params or {}),
            "queue_lease_id": "",
        }
        if batch_id:
            doc["batch_id"] = batch_id
        await coll.update_one({"task_id": task_id}, {"$setOnInsert": doc}, upsert=True)
        task = await coll.find_one(
            {"task_id": task_id}, {"user_id": 1, "symbol": 1, "stock_code": 1, "status": 1, "batch_id": 1}
        )
        if not task or str(task.get("user_id") or "") != user_id:
            raise ValueError("任务归属不一致")
        if (task.get("symbol") or task.get("stock_code")) != symbol or task.get("batch_id") != batch_id:
            raise ValueError("任务标的或批次不一致")
        return task

    async def dequeue_task(self, worker_id: str) -> Optional[Dict[str, Any]]:
        """原子检查两级并发上限、占用执行名额，给每次领取分配独立的 lease_id。"""
        lease_id = uuid.uuid4().hex
        task_id = await self.r.eval(
            transitions.DEQUEUE, 3, READY_LIST, SET_PROCESSING, SET_FAILED,
            TASK_PREFIX, USER_PROCESSING_PREFIX, VISIBILITY_TIMEOUT_PREFIX, worker_id, lease_id,
            str(int(time.time())), str(self.visibility_timeout),
            str(self.user_concurrent_limit), str(self.global_concurrent_limit),
        )
        if not task_id:
            return None
        task = await self.get_task(task_id)
        if not task or task.get("lease_id") != lease_id or task.get("status") != "processing":
            return None
        return task

    async def renew_lease(self, task_id: str, lease_id: str) -> bool:
        """续期仅限当前仍有效的领取号，超时后即使同一 Worker 也不能再续期。"""
        return bool(await self.r.eval(
            transitions.RENEW, 2, TASK_PREFIX + task_id, VISIBILITY_TIMEOUT_PREFIX + task_id,
            lease_id, str(int(time.time())), str(self.visibility_timeout),
        ))

    async def prepare_execution(self, task_data: Dict[str, Any]) -> bool:
        """核对本人、股票和有效领取号，再绑定 MongoDB 的准入条件。"""
        tid, lease = task_data["id"], task_data["lease_id"]
        if not await self.renew_lease(tid, lease):
            return False
        record = await self._ensure_waiting_record(
            tid, task_data["user"], task_data["symbol"], task_data.get("parameters") or {}, task_data.get("batch_id")
        )
        if record.get("status") not in {"pending", "queued"}:
            return False
        coll = get_mongo_db().analysis_tasks
        result = await coll.update_one(
            {"_id": record["_id"], "status": {"$in": ["pending", "queued"]},
             "queue_lease_id": {"$in": [None, "", lease]}},
            {"$set": {"queue_lease_id": lease}},
        )
        if not result.matched_count:
            return False
        if await self.renew_lease(tid, lease):
            return True
        await coll.update_one(
            {"task_id": tid, "queue_lease_id": lease, "status": {"$in": ["pending", "queued"]}},
            {"$set": {"queue_lease_id": ""}},
        )
        return False

    async def _release(self, task_id: str, action: str, lease_id: str = "", user: str = "") -> int:
        """在同一脚本中校验领取者、迁移状态、归还名额并清理可见性记录。"""
        return int(await self.r.eval(
            transitions.RELEASE, 7,
            TASK_PREFIX + task_id, READY_LIST, SET_PROCESSING, VISIBILITY_TIMEOUT_PREFIX + task_id,
            SET_COMPLETED, SET_FAILED, SET_DEAD_LETTER,
            task_id, USER_PROCESSING_PREFIX, action, str(int(time.time())), lease_id,
            str(settings.QUEUE_MAX_RETRIES), user,
        ))

    async def sync_manual_failure(self, task_id: str) -> None:
        """仅在 MongoDB 已标失败后调用，移除排队副本或交还当前运行名额。"""
        await self._release(task_id, "manual_failure")

    async def sync_terminal(self, task_id: str, lease_id: str) -> None:
        """补齐领取前后发生的终态变化，未获得资格的 Worker 不得把活跃任务置为失败。"""
        from app.services.analysis import lifecycle

        queued = await self.get_task(task_id)
        if not queued or queued.get("lease_id") != lease_id:
            return
        record = await get_mongo_db().analysis_tasks.find_one(
            {"task_id": task_id}, {"status": 1, "user_id": 1}
        )
        if not record or str(record.get("user_id")) != queued.get("user"):
            return
        status = record.get("status")
        if status in {"cancelled", "canceled"}:
            await self._release(task_id, "cancelled")
        elif status in {"completed", "failed"}:
            await self._release(task_id, status, lease_id)
        elif status in {"pending", "queued"} and queued.get("status") == "cancelled":
            # 老任务可能在 Redis 取消的同时才首次补录 Mongo，此时不能残留孤立的等待项。
            await lifecycle.cancel(task_id)

    async def ack_task(self, task_id: str, success: bool = True, *, lease_id: str = "") -> bool:
        """以持久化终态为准确认本次领取，过期执行者没有权限释放下一次的名额。"""
        task = await self.get_task(task_id)
        if not task or (task.get("lease_id") or "") != lease_id:
            return False
        coll = get_mongo_db().analysis_tasks
        doc = await coll.find_one({"task_id": task_id}, {"status": 1, "queue_lease_id": 1, "run_id": 1})
        action = "completed" if success else "failed"
        if doc:
            status = doc.get("status")
            if status in {"cancelled", "canceled"}:
                await self._release(task_id, "cancelled")
                return False
            if status in {"pending", "queued"} and not success and lease_id:
                # 领取后参数校验等失败，执行器尚未来得及写入 processing。
                changed = await self._fail_waiting(task_id, lease_id)
                if not changed:
                    return False
                status = "failed"
            if status not in {"completed", "failed"}:
                return False
            action = status
        return await self._release(task_id, action, lease_id) == 1

    async def create_batch(self, user_id: str, symbols: list[str], params: Dict[str, Any]) -> tuple[str, int]:
        batch_id = str(uuid.uuid4())
        now = int(time.time())
        batch_key = BATCH_PREFIX + batch_id
        await self.r.hset(batch_key, mapping={
            "id": batch_id,
            "user": user_id,
            "status": "queued",
            "submitted": str(len(symbols)),
            "created_at": str(now),
        })
        for s in symbols:
            await self.enqueue_task(user_id=user_id, symbol=s, params=params, batch_id=batch_id)
        return batch_id, len(symbols)

    async def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        key = TASK_PREFIX + task_id
        data = await self.r.hgetall(key)
        if not data:
            return None
        # parse fields
        if "params" in data:
            try:
                data["parameters"] = json.loads(data.pop("params"))
            except Exception as e:
                logger.debug(f"解析队列任务参数失败: {e}")
                data["parameters"] = {}
        if "created_at" in data and data["created_at"].isdigit():
            data["created_at"] = int(data["created_at"])
        if "submitted" in data and str(data["submitted"]).isdigit():
            data["submitted"] = int(data["submitted"])
        return data

    async def get_batch(self, batch_id: str) -> Optional[Dict[str, Any]]:
        key = BATCH_PREFIX + batch_id
        data = await self.r.hgetall(key)
        if not data:
            return None
        # enrich with tasks count if set exists
        submitted = data.get("submitted")
        if submitted is not None and str(submitted).isdigit():
            data["submitted"] = int(submitted)
        if "created_at" in data and data["created_at"].isdigit():
            data["created_at"] = int(data["created_at"])
        data["tasks"] = list(await self.r.smembers(BATCH_TASKS_PREFIX + batch_id))
        return data

    async def stats(self) -> Dict[str, int]:
        queued = await self.r.llen(READY_LIST)
        processing = await self.r.scard(SET_PROCESSING)
        completed = await self.r.scard(SET_COMPLETED)
        failed = await self.r.scard(SET_FAILED)
        return {
            "queued": int(queued or 0),
            "processing": int(processing or 0),
            "completed": int(completed or 0),
            "failed": int(failed or 0),
        }

    @staticmethod
    async def _fail_waiting(task_id: str, lease_id: str | None) -> bool:
        now = now_utc()
        failed = await get_mongo_db().analysis_tasks.update_one(
            {"task_id": task_id, "status": {"$in": ["pending", "queued"]}, "queue_lease_id": lease_id},
            {"$set": {"status": "failed", "completed_at": now, "updated_at": now,
                      "current_step": "failed", "last_error": "任务未能启动，请重新提交"}},
        )
        return failed.modified_count > 0

    async def cleanup_expired_tasks(self) -> None:
        """从处理中集合找超时任务，也能找回旧版本已自动删除可见性键的任务。"""
        async for tid in self.r.sscan_iter(SET_PROCESSING, count=100):
            try:
                await self._handle_expired_task(tid)
            except Exception:
                logger.warning("任务 %s 过期收尾暂时失败，下一轮重试", tid, exc_info=True)

    async def _handle_expired_task(self, task_id: str, expected_worker_id: Optional[str] = None) -> None:
        """尚未启动的过期领取可重排，已执行者失败后需新任务号，防止串接旧事件。"""
        from app.services.analysis import lifecycle

        task = await self.get_task(task_id) or {}
        if expected_worker_id and task.get("worker_id") != expected_worker_id:
            return
        lease = task.get("lease_id") or ""
        visibility = await self.r.hgetall(VISIBILITY_TIMEOUT_PREFIX + task_id)
        if visibility.get("lease_id") and visibility["lease_id"] != lease:
            return
        if int(visibility.get("timeout_at") or 0) > int(time.time()):
            return
        coll = get_mongo_db().analysis_tasks
        doc = await coll.find_one(
            {"task_id": task_id}, {"status": 1, "run_id": 1, "current_step": 1,
                                   "queue_lease_id": 1, "result.analysis_id": 1,
                                   "updated_at": 1, "task_id": 1, "user_id": 1}
        )
        if doc:
            status = doc.get("status")
            if status in {"cancelled", "canceled"}:
                await self._release(task_id, "cancelled")
                return
            if status in {"completed", "failed"}:
                await self._release(task_id, status, lease)
                return
            if status in {"processing", "running"}:
                if not lease or doc.get("run_id") != lease:
                    return
                if doc.get("current_step") == "saving":
                    outcome = await lifecycle.recover_interrupted_save(
                        doc, max(self.task_timeout, self.visibility_timeout)
                    )
                    if outcome:
                        await self._release(task_id, outcome, lease)
                elif await lifecycle.finish(task_id, lease, success=False, error="分析任务超时或中断"):
                    await self._release(task_id, "failed", lease)
                return
            if doc.get("queue_lease_id") not in (None, "", lease):
                return
            if int(task.get("retry_count") or 0) >= settings.QUEUE_MAX_RETRIES:
                if not await self._fail_waiting(task_id, doc.get("queue_lease_id")):
                    return
            else:
                released = await coll.update_one(
                    {"task_id": task_id, "status": {"$in": ["pending", "queued"]},
                     "queue_lease_id": {"$in": [None, "", lease]}},
                    {"$set": {"queue_lease_id": ""}},
                )
                if not released.matched_count:
                    return
        await self._release(task_id, "expire", lease)

    async def cancel_task(self, task_id: str) -> bool:
        """优先取消 MongoDB 中的活跃任务，再同步 Redis。旧队列任务按状态原子取消。"""
        from app.services.analysis import lifecycle

        doc = await get_mongo_db().analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
        if not doc:
            return await self._release(task_id, "cancelled") == 1
        if not await lifecycle.cancel(task_id):
            return False
        try:
            await self._release(task_id, "cancelled", user=str(doc.get("user_id") or ""))
        except Exception:
            logger.warning("任务 %s 已取消，队列暂未同步", task_id, exc_info=True)
        return True

def get_queue_service() -> QueueService:
    return QueueService(get_redis_client())
