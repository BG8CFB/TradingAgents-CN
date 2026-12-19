"""分析任务生命周期：基于 MongoDB 单文档条件更新的原子状态流转。

状态流转经 DataInterface 暴露的无状态 analysis_tasks 仓储执行，以单文档
条件更新的原子性保证多进程互斥；不引入跨集合事务。本模块负责用户提示、
失败分类、恢复决策与记录值，不校验用户权限（调用方需先完成归属校验）。
存储异常不吞，由调用方处理。
"""

from datetime import datetime, timezone

from app.data.core.interface import DataInterface
from app.utils.timezone import now_utc

_MESSAGE_PROCESSING = "任务分析中…"
_MESSAGE_SAVING = "正在保存分析报告…"
_MESSAGE_COMPLETED = "任务已完成"
_MESSAGE_FAILED = "任务执行失败"
_MESSAGE_CANCELLED = "任务已取消"

# 失败场景只落固定安全短句，避免底层异常、路径或凭据进入任务文档。
NO_ANALYSIS_OUTPUT = "未生成有效分析内容"
NO_ANALYSIS_MODEL = "未配置可用的分析或辩论聊天模型"
MISSING_MODEL_KEY = "分析模型缺少可用的凭据"
_FAILURE_DETAIL = "分析任务执行失败，请稍后重试"


def _repo():
    return DataInterface.get_instance().analysis_tasks


def safe_failure_reason(error: str | None) -> str:
    """失败说明只使用可公开的固定类别，原始错误由日志追踪。"""
    if error in (
        "LLM 连接超时",
        "分析任务已取消",
        "股票数据准备失败",
        "分析任务超时或中断",
        "分析报告保存失败",
        NO_ANALYSIS_OUTPUT,
        NO_ANALYSIS_MODEL,
        MISSING_MODEL_KEY,
    ):
        return error
    return _FAILURE_DETAIL


async def claim(task_id: str, run_id: str) -> bool:
    """将 pending/queued 任务原子认领为 processing，并绑定当前执行者 run_id。

    成功返回 True 并写入 run_id、started_at、updated_at、initialization 阶段、
    progress=5 与提示。任务不存在、已被认领或非可认领状态返回 False；重复
    领取与旧执行者均不成功。存储异常不吞。
    """
    return await _repo().claim(
        task_id,
        run_id,
        progress=5,
        message=_MESSAGE_PROCESSING,
        now=now_utc(),
    )


async def fail_active(task_id: str) -> bool:
    """人工终止可取消的任务，重复请求和正在保存的任务均拒绝。"""
    return await _repo().end_active(
        task_id,
        message=_MESSAGE_FAILED,
        last_error="用户手动标记为失败",
        now=now_utc(),
    )


async def begin_save(task_id: str, run_id: str) -> bool:
    """允许持有 run_id 的执行者一次取得报告保存权。

    仅 processing 且 run_id 匹配、尚未进入 saving 的任务成功，状态保持
    processing，写入 saving、progress=95、updated_at 与提示。任务不存在、
    非当前执行者、已进入 saving 或已终止返回 False；存储异常不吞。
    """
    return await _repo().begin_save(
        task_id,
        run_id,
        progress=95,
        message=_MESSAGE_SAVING,
        now=now_utc(),
    )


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

    repo = _repo()
    owner = task.get("user_id")
    report = await repo.completed_report(task_id, owner) if owner else None
    if report:
        linked = await repo.resolve_save(task_id, run_id, updated_at=updated, report=report)
        if linked == "linked" and await finish(task_id, run_id, success=True):
            return "completed"
        return None

    now = now_utc()
    failure = {
        "status": "failed",
        "progress": 0,
        "message": _MESSAGE_FAILED,
        "current_step": "failed",
        "completed_at": now,
        "updated_at": now,
        "last_error": safe_failure_reason("分析报告保存失败"),
    }
    outcome = await repo.resolve_save(task_id, run_id, updated_at=updated, report=None, failure=failure)
    return "failed" if outcome == "failed" else None


def take_workflow_snapshot(result: dict) -> dict | None:
    """取出本次执行的非空计划，避免将内部元数据重复写入对外 state。"""
    state = result.get("state")
    plan = state.pop("_plan_snapshot", None) if isinstance(state, dict) else None
    return plan if isinstance(plan, dict) and plan else None


async def finish(
    task_id: str,
    run_id: str,
    *,
    success: bool,
    error: str | None = None,
    workflow_snapshot: dict | None = None,
) -> bool:
    """仅由当前 run_id 将任务落为 completed 或 failed 终态。

    成功仅允许已取得保存权（current_step == saving）的运行；失败允许在保存
    前后发生。失败说明固定为安全短句，error 参数中的底层异常原文不会落库。
    失败时可随终态一并保存非空执行计划，成功时仍由结果文档保存计划。
    任务不存在、非当前执行者、状态或阶段不匹配返回 False；存储异常不吞。
    """
    return await _repo().finish(
        task_id,
        run_id,
        success=success,
        progress=100 if success else 0,
        message=_MESSAGE_COMPLETED if success else _MESSAGE_FAILED,
        last_error=None if success else safe_failure_reason(error),
        now=now_utc(),
        workflow_snapshot=workflow_snapshot,
    )


async def cancel(task_id: str) -> bool:
    """取消尚未进入 saving 的活跃任务并写入 cancelled 终态。

    仅 pending/queued/processing/running 且在 saving 之前成功，写入
    cancel_requested_at（Unix 秒）、completed_at、updated_at、message、
    current_step。重复取消、不存在、终态、已进入 saving 或条件冲突返回
    False；存储异常不吞。权限由调用方先校验。
    """
    now = now_utc()
    return await _repo().end_active(
        task_id,
        message=_MESSAGE_CANCELLED,
        cancel_requested_at=int(now.timestamp()),
        now=now,
    )
