"""用量与费用查询。普通用户的所有读接口统一限定为本人。"""

import logging
from datetime import datetime
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.response import safe_error_message
from app.routers.auth_db import get_current_user, require_admin
from app.services.usage_statistics_service import usage_statistics_service, usage_time_utc

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/usage-statistics", tags=["Usage Statistics"])


def _viewer_id(current_user: dict = Depends(get_current_user)) -> str | None:
    """仅管理员可向统计服务传入 None。"""
    if current_user.get("is_admin") is True:
        return None
    user_id = str(current_user.get("id") or "").strip()
    if not user_id:
        raise HTTPException(status_code=403, detail="缺少用户标识，无法查看用量")
    return user_id


def _date(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return usage_time_utc(datetime.fromisoformat(value))
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail="请使用有效的 ISO 日期时间") from exc


async def _read(query, subject: str):
    """保留读取失败与真实空结果的区别。"""
    try:
        return await query
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="无权访问该任务的用量数据") from exc
    except Exception as exc:
        message = f"获取{subject}失败"
        logger.error(message, exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(exc, message)) from exc


@router.get("/records", summary="获取使用记录")
async def get_usage_records(
    provider: str | None = Query(None, description="供应商"),
    model_name: str | None = Query(None, description="模型名称"),
    start_date: str | None = Query(None, description="开始日期(ISO格式)"),
    end_date: str | None = Query(None, description="结束日期(ISO格式)"),
    task_id: str | None = Query(None, description="按任务ID过滤"),
    limit: int = Query(100, ge=1, le=1000, description="返回记录数"),
    viewer_id: str | None = Depends(_viewer_id),
) -> dict:
    """获取筛选范围内最近的调用。total 为本次返回条数。"""
    start, end = _date(start_date), _date(end_date)
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="开始时间不得晚于结束时间")
    records = await _read(
        usage_statistics_service.get_usage_records(
            provider=provider,
            model_name=model_name,
            start_date=start,
            end_date=end,
            limit=limit,
            user_id=viewer_id,
            task_id=task_id,
        ),
        "使用记录",
    )
    return {
        "success": True,
        "message": "获取使用记录成功",
        "data": {"records": [record.model_dump() for record in records], "total": len(records)},
    }


@router.get("/statistics", summary="获取使用统计")
async def get_usage_statistics(
    days: int = Query(7, ge=1, le=365, description="统计天数"),
    provider: str | None = Query(None, description="供应商"),
    model_name: str | None = Query(None, description="模型名称"),
    end_date: str | None = Query(None, description="滚动时间窗截止时刻(ISO格式)，默认当前时间"),
    viewer_id: str | None = Depends(_viewer_id),
) -> dict:
    """按统一的时间窗、用户、供应商和模型过滤后返回汇总及各分组。"""
    stats = await _read(
        usage_statistics_service.get_usage_statistics(
            days=days, provider=provider, model_name=model_name, user_id=viewer_id, end_date=_date(end_date)
        ),
        "使用统计",
    )
    return {"success": True, "message": "获取使用统计成功", "data": stats.model_dump()}


@router.get("/cost/by-provider", summary="按供应商统计成本")
async def get_cost_by_provider(
    days: int = Query(7, ge=1, le=365, description="统计天数"),
    viewer_id: str | None = Depends(_viewer_id),
) -> dict:
    """获取按供应商统计的历史成本字段，分币种费用见 statistics。"""
    data = await _read(usage_statistics_service.get_cost_by_provider(days=days, user_id=viewer_id), "成本统计")
    return {"success": True, "message": "获取成本统计成功", "data": data}


@router.get("/cost/daily", summary="每日成本统计")
async def get_daily_cost(
    days: int = Query(7, ge=1, le=365, description="统计天数"),
    viewer_id: str | None = Depends(_viewer_id),
) -> dict:
    """获取按上海自然日统计的历史成本字段，分币种费用见 statistics。"""
    data = await _read(usage_statistics_service.get_daily_cost(days=days, user_id=viewer_id), "每日成本")
    return {"success": True, "message": "获取每日成本成功", "data": data}


@router.get("/tasks/{task_id}", summary="获取单任务 token 用量明细")
async def get_task_usage(task_id: str, viewer_id: str | None = Depends(_viewer_id)) -> dict:
    """管理员可查全部任务，普通用户仅能查询自己拥有的任务。"""
    data = await _read(usage_statistics_service.get_task_usage(task_id, user_id=viewer_id), "任务用量")
    return {"success": True, "message": "获取任务用量成功", "data": data}


@router.delete("/records/old", summary="删除旧记录")
async def delete_old_records(
    days: int = Query(90, ge=30, le=365, description="保留天数"), current_user: dict = Depends(require_admin)
) -> Dict[str, Any]:
    """删除旧记录"""
    try:
        deleted_count = await usage_statistics_service.delete_old_records(days=days)

        return {"success": True, "message": "删除旧记录成功", "data": {"deleted_count": deleted_count}}
    except Exception as e:
        logger.error(f"删除旧记录失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "删除旧记录失败"))
