"""分析任务生命周期：基于 MongoDB 单文档条件更新的原子状态流转。

所有写操作都通过 analysis_tasks 上的条件 update_one 完成，以单文档更新的
原子性保证多进程互斥；不引入跨集合事务。本模块不校验用户权限，调用方需先
完成归属校验。存储异常不吞，由调用方处理。
"""

from datetime import datetime, timezone

from app.core.database import get_mongo_db
from app.utils.timezone import now_utc

_CLAIMABLE_STATUSES = ("pending", "queued")
_CANCELLABLE_STATUSES = ("pending", "queued", "processing", "running")
_SAVING_STEP = "saving"

_MESSAGE_PROCESSING = "任务分析中…"
_MESSAGE_SAVING = "正在保存分析报告…"
_MESSAGE_COMPLETED = "任务已完成"
_MESSAGE_FAILED = "任务执行失败"
_MESSAGE_CANCELLED = "任务已取消"

# 失败场景只落固定安全短句，避免底层异常、路径或凭据进入任务文档。
_FAILURE_DETAIL = "分析任务执行失败，请稍后重试"


def safe_failure_reason(error: str | None) -> str:
    """失败说明只使用可公开的固定类别，原始错误由日志追踪。"""
    if error in ("LLM 连接超时", "分析任务已取消", "股票数据准备失败", "分析任务超时或中断", "分析报告保存失败"):
        return error
    return _FAILURE_DETAIL


async def claim(task_id: str, run_id: str) -> bool:
    """将 pending/queued 任务原子认领为 processing，并绑定当前执行者 run_id。

    成功返回 True 并写入 run_id、started_at、updated_at、initialization 阶段、
    progress=5 与提示。任务不存在、已被认领或非可认领状态返回 False；重复
    领取与旧执行者均不成功。存储异常不吞。
    """
    now = now_utc()
    result = await get_mongo_db().analysis_tasks.update_one(
        {
            "task_id": task_id,
            "status": {"$in": list(_CLAIMABLE_STATUSES)},
            "$or": [{"queue_lease_id": {"$exists": False}}, {"queue_lease_id": run_id}],
        },
        {
            "$set": {
                "status": "processing",
                "run_id": run_id,
                "started_at": now,
                "updated_at": now,
                "current_step": "initialization",
                "progress": 5,
                "message": _MESSAGE_PROCESSING,
            }
        },
    )
    return result.modified_count > 0


async def fail_active(task_id: str) -> bool:
    """人工终止可取消的任务，重复请求和正在保存的任务均拒绝。"""
    now = now_utc()
    result = await get_mongo_db().analysis_tasks.update_one(
        {
            "task_id": task_id,
            "status": {"$in": list(_CANCELLABLE_STATUSES)},
            "current_step": {"$ne": _SAVING_STEP},
        },
        {
            "$set": {
                "status": "failed",
                "current_step": "failed",
                "message": _MESSAGE_FAILED,
                "last_error": "用户手动标记为失败",
                "completed_at": now,
                "updated_at": now,
            }
        },
    )
    return result.modified_count > 0


async def begin_save(task_id: str, run_id: str) -> bool:
    """允许持有 run_id 的执行者一次取得报告保存权。

    仅 processing 且 run_id 匹配、尚未进入 saving 的任务成功，状态保持
    processing，写入 saving、progress=95、updated_at 与提示。任务不存在、
    非当前执行者、已进入 saving 或已终止返回 False；存储异常不吞。
    """
    now = now_utc()
    result = await get_mongo_db().analysis_tasks.update_one(
        {
            "task_id": task_id,
            "status": "processing",
            "run_id": run_id,
            "current_step": {"$ne": _SAVING_STEP},
        },
        {
            "$set": {
                "current_step": _SAVING_STEP,
                "progress": 95,
                "updated_at": now,
                "message": _MESSAGE_SAVING,
            }
        },
    )
    return result.modified_count > 0


async def recover_interrupted_save(task: dict, grace_seconds: int) -> str | None:
    """恢复过期队列任务的保存结果。只补同一归属的引用与终态，不重复执行或结算。

    仅在租约已失效时调用。返回本次补写的终态，仍在宽限期或条件已改变返回 None。
    存储访问异常交由队列下一轮重查，不能把暂时读不到当作报告不存在。
    """
    task_id, run_id = task["task_id"], task["run_id"]
    if (task.get("result") or {}).get("analysis_id"):
        return "completed" if await finish(task_id, run_id, success=True) else None

    updated = task.get("updated_at")
    if isinstance(updated, datetime):
        timestamp = updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc)
        if (now_utc() - timestamp).total_seconds() < grace_seconds:
            return None

    db = get_mongo_db()
    owner = task.get("user_id")
    report = None
    if owner:
        report = await db.analysis_reports.find_one(
            {
                "task_id": task_id,
                "user_id": {"$in": [owner, str(owner)]},
                "status": "completed",
                "analysis_id": {"$type": "string", "$ne": ""},
            },
            {"state": 0, "reports": 0},
        )
    guard = {
        "task_id": task_id,
        "status": "processing",
        "run_id": run_id,
        "current_step": _SAVING_STEP,
        "updated_at": updated,
        "result.analysis_id": {"$in": [None, ""]},
    }
    if report:
        linked = await db.analysis_tasks.update_one(guard, {"$set": {"result": report}})
        if linked.matched_count and await finish(task_id, run_id, success=True):
            return "completed"
    else:
        result = await db.analysis_tasks.update_one(guard, _failure_update("分析报告保存失败"))
        if result.modified_count:
            return "failed"
    return None


def _failure_update(error: str | None) -> dict:
    now = now_utc()
    return {
        "$set": {
            "status": "failed",
            "progress": 0,
            "message": _MESSAGE_FAILED,
            "current_step": "failed",
            "completed_at": now,
            "updated_at": now,
            "last_error": safe_failure_reason(error),
        }
    }


async def finish(
    task_id: str,
    run_id: str,
    *,
    success: bool,
    error: str | None = None,
) -> bool:
    """仅由当前 run_id 将任务落为 completed 或 failed 终态。

    成功仅允许已取得保存权（current_step == saving）的运行；失败允许在保存
    前后发生。失败说明固定为安全短句，error 参数中的底层异常原文不会落库。
    任务不存在、非当前执行者、状态或阶段不匹配返回 False；存储异常不吞。
    """
    now = now_utc()
    query = {"task_id": task_id, "status": "processing", "run_id": run_id}
    if success:
        query["current_step"] = _SAVING_STEP
        update = {
            "$set": {
                "status": "completed",
                "progress": 100,
                "message": _MESSAGE_COMPLETED,
                "current_step": "completed",
                "completed_at": now,
                "updated_at": now,
            }
        }
    else:
        update = _failure_update(error)

    result = await get_mongo_db().analysis_tasks.update_one(query, update)
    return result.modified_count > 0


async def cancel(task_id: str) -> bool:
    """取消尚未进入 saving 的活跃任务并写入 cancelled 终态。

    仅 pending/queued/processing/running 且在 saving 之前成功，写入
    cancel_requested_at（Unix 秒）、completed_at、updated_at、message、
    current_step。重复取消、不存在、终态、已进入 saving 或条件冲突返回
    False；存储异常不吞。权限由调用方先校验。
    """
    now = now_utc()
    result = await get_mongo_db().analysis_tasks.update_one(
        {
            "task_id": task_id,
            "status": {"$in": list(_CANCELLABLE_STATUSES)},
            "current_step": {"$ne": _SAVING_STEP},
        },
        {
            "$set": {
                "status": "cancelled",
                "cancel_requested_at": int(now.timestamp()),
                "completed_at": now,
                "updated_at": now,
                "message": _MESSAGE_CANCELLED,
                "current_step": "cancelled",
            }
        },
    )
    return result.modified_count > 0
