"""分析任务仓储 — analysis_tasks 单文档生命周期流转（无市场后缀）。

无连接状态：每次调用经 get_motor_db() 取当前数据库。仓储封装条件查询与
$set 更新，调用方只提供普通状态和记录字段值（用户提示、失败分类由服务
决定），不接受查询或更新操作符。存储异常不吞。
"""

from datetime import datetime
from typing import Any, Dict, Optional

from app.data.storage.mongo.client import get_motor_db

ANALYSIS_TASKS_COLLECTION = "analysis_tasks"
ANALYSIS_REPORTS_COLLECTION = "analysis_reports"

_CLAIMABLE_STATUSES = ("pending", "queued")
_ACTIVE_STATUSES = ("pending", "queued", "processing", "running")
_PROCESSING_STATUS = "processing"
_SAVING_STEP = "saving"


class AnalysisTasksRepo:
    """analysis_tasks 条件更新与保存恢复查询。"""

    def _tasks(self):
        return get_motor_db()[ANALYSIS_TASKS_COLLECTION]

    async def claim(
        self,
        task_id: str,
        run_id: str,
        *,
        progress: int,
        message: str,
        now: datetime,
    ) -> bool:
        """pending/queued 领取为 processing；租约条件由仓储封装。"""
        result = await self._tasks().update_one(
            {
                "task_id": task_id,
                "status": {"$in": list(_CLAIMABLE_STATUSES)},
                "$or": [
                    {"queue_lease_id": {"$exists": False}},
                    {"queue_lease_id": run_id},
                ],
            },
            {
                "$set": {
                    "status": _PROCESSING_STATUS,
                    "run_id": run_id,
                    "started_at": now,
                    "updated_at": now,
                    "current_step": "initialization",
                    "progress": progress,
                    "message": message,
                }
            },
        )
        return result.modified_count > 0

    async def end_active(
        self,
        task_id: str,
        *,
        message: str,
        now: datetime,
        last_error: Optional[str] = None,
        cancel_requested_at: Optional[int] = None,
    ) -> bool:
        """结束尚未进入 saving 的活跃任务（失败或取消）。"""
        status = "cancelled" if cancel_requested_at is not None else "failed"
        values: Dict[str, Any] = {
            "status": status,
            "current_step": status,
            "message": message,
            "completed_at": now,
            "updated_at": now,
        }
        if last_error is not None:
            values["last_error"] = last_error
        if cancel_requested_at is not None:
            values["cancel_requested_at"] = cancel_requested_at
        result = await self._tasks().update_one(
            {
                "task_id": task_id,
                "status": {"$in": list(_ACTIVE_STATUSES)},
                "current_step": {"$ne": _SAVING_STEP},
            },
            {"$set": values},
        )
        return result.modified_count > 0

    async def begin_save(
        self,
        task_id: str,
        run_id: str,
        *,
        progress: int,
        message: str,
        now: datetime,
    ) -> bool:
        """当前 run_id 的执行者一次取得保存权，状态保持 processing。"""
        result = await self._tasks().update_one(
            {
                "task_id": task_id,
                "status": _PROCESSING_STATUS,
                "run_id": run_id,
                "current_step": {"$ne": _SAVING_STEP},
            },
            {
                "$set": {
                    "current_step": _SAVING_STEP,
                    "progress": progress,
                    "updated_at": now,
                    "message": message,
                }
            },
        )
        return result.modified_count > 0

    async def finish(
        self,
        task_id: str,
        run_id: str,
        *,
        success: bool,
        progress: int,
        message: str,
        last_error: Optional[str],
        now: datetime,
        workflow_snapshot: dict | None = None,
    ) -> bool:
        """当前 run_id 落终态。成功要求已进入 saving，失败计划与终态原子写入。"""
        status = "completed" if success else "failed"
        query: Dict[str, Any] = {
            "task_id": task_id,
            "status": _PROCESSING_STATUS,
            "run_id": run_id,
        }
        values: Dict[str, Any] = {
            "status": status,
            "progress": progress,
            "message": message,
            "current_step": status,
            "completed_at": now,
            "updated_at": now,
        }
        if success:
            query["current_step"] = _SAVING_STEP
        else:
            values["last_error"] = last_error
            if isinstance(workflow_snapshot, dict) and workflow_snapshot:
                values["workflow_snapshot"] = workflow_snapshot
        result = await self._tasks().update_one(query, {"$set": values})
        return result.modified_count > 0

    async def completed_report(self, task_id: str, owner: Any) -> Optional[Dict[str, Any]]:
        """按归属与完成条件查询可直接引用的持久报告（瘦身投影）。"""
        return await get_motor_db()[ANALYSIS_REPORTS_COLLECTION].find_one(
            {
                "task_id": task_id,
                "user_id": {"$in": [owner, str(owner)]},
                "status": "completed",
                "analysis_id": {"$type": "string", "$ne": ""},
            },
            {"state": 0, "reports": 0},
        )

    async def resolve_save(
        self,
        task_id: str,
        run_id: str,
        *,
        updated_at: Optional[datetime],
        report: Optional[Dict[str, Any]],
        failure: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """保存中中断后的条件收尾：补引用返回 linked，标失败返回 failed。

        guard 包含任务、run_id、saving 阶段、原 updated_at 与缺失结果引用。
        failure 为服务给出的普通字段值映射，不接受操作符。
        """
        if failure and any(str(key).startswith("$") for key in failure):
            raise ValueError("resolve_save 不接受查询或更新操作符")
        guard = {
            "task_id": task_id,
            "status": _PROCESSING_STATUS,
            "run_id": run_id,
            "current_step": _SAVING_STEP,
            "updated_at": updated_at,
            "result.analysis_id": {"$in": [None, ""]},
        }
        coll = self._tasks()
        if report:
            linked = await coll.update_one(guard, {"$set": {"result": report}})
            return "linked" if linked.matched_count else None
        if failure:
            updated = await coll.update_one(guard, {"$set": dict(failure)})
            return "failed" if updated.modified_count else None
        return None
