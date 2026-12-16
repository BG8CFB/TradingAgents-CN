"""预测验证与复盘 REST API（方向四）。

路由只做参数校验、鉴权与响应封装；全部业务与数据访问在
`app/services/verification_service.py`。鉴权语义：
- 所有端点要求登录（get_current_user）；
- 普通用户仅能访问本人创建的验证任务，管理员可访问/列表全量；
- 审核人取当前登录用户，不接受客户端伪造 reviewer。
"""

import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response

from app.core.response import ok
from app.models.verification import CreateVerificationRequest, ReviewRequest
from app.routers.auth_db import get_current_user
from app.services.verification_service import (
    VerificationNotFoundError,
    VerificationPermissionError,
    VerificationService,
    VerificationStateError,
    VerificationValidationError,
    get_verification_service,
)

router = APIRouter(prefix="/api/verification", tags=["Verification"])
logger = logging.getLogger(__name__)


def _owner_scope(user: dict) -> Optional[str]:
    """普通用户按 user_id 收窄范围；管理员返回 None（全量可见）。"""
    if user.get("is_admin"):
        return None
    return str(user.get("id") or user.get("username") or "")


def _reviewer_name(user: dict) -> str:
    return str(user.get("username") or user.get("id") or "")


def _raise_http(exc: Exception, action: str) -> None:
    """把服务层异常映射为 HTTP 状态码（错误消息带任务现场）。"""
    if isinstance(exc, VerificationNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, VerificationPermissionError):
        raise HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, VerificationStateError):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, VerificationValidationError):
        raise HTTPException(status_code=400, detail=str(exc))
    raise exc


@router.post("/tasks")
async def create_verification_task(
    request: CreateVerificationRequest,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    """创建验证任务；创建后排队执行时点隔离分析。"""
    user_id = str(user.get("id") or user.get("username") or "")
    try:
        task = await svc.create_task(request, user_id)
    except (VerificationValidationError, VerificationStateError) as e:
        logger.warning(f"创建验证任务失败 user={user_id}: {e}")
        _raise_http(e, "create")
    background_tasks.add_task(svc.run_analysis_task, task["task_id"])
    return ok(data=task, message="验证任务已创建并进入执行队列")


@router.get("/tasks")
async def list_verification_tasks(
    status: Optional[str] = Query(None, description="pending|running|analyzed|scored|reviewed|failed"),
    symbol: Optional[str] = Query(None, description="按标的过滤"),
    market: Optional[str] = Query(None, description="CN|HK|US"),
    horizon: Optional[str] = Query(None, description="short|mid|long"),
    start_date: Optional[str] = Query(None, description="as_of_date 起 YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="as_of_date 止 YYYY-MM-DD"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        data = await svc.list_tasks(
            status=status,
            symbol=symbol,
            market=market,
            horizon=horizon,
            start_date=start_date,
            end_date=end_date,
            user_id=_owner_scope(user),
            page=page,
            page_size=page_size,
        )
    except VerificationValidationError as e:
        _raise_http(e, "list")
    return ok(data=data.model_dump(), message="ok")


@router.get("/statistics")
async def get_verification_statistics(
    horizon: Optional[str] = Query(None, description="short|mid|long"),
    market: Optional[str] = Query(None, description="CN|HK|US"),
    start_date: Optional[str] = Query(None, description="as_of_date 起 YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="as_of_date 止 YYYY-MM-DD"),
    symbol: Optional[str] = Query(None, description="按标的过滤"),
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        stats = await svc.get_statistics(
            horizon=horizon,
            market=market,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            user_id=_owner_scope(user),
        )
    except VerificationValidationError as e:
        _raise_http(e, "statistics")
    return ok(data=stats.model_dump(), message="ok")


@router.get("/tasks/{task_id}")
async def get_verification_task(
    task_id: str,
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        data = await svc.get_task(task_id, owner_id=_owner_scope(user))
    except VerificationNotFoundError as e:
        _raise_http(e, "get")
    except VerificationPermissionError as e:
        _raise_http(e, "get")
    return ok(data=data, message="ok")


@router.post("/tasks/{task_id}/score")
async def score_verification_task(
    task_id: str,
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    """到期后对照真实结果并初步评分；未到期返回 scored=false / reason=not_due。"""
    try:
        data = await svc.score_task(task_id, owner_id=_owner_scope(user))
    except Exception as e:  # noqa: BLE001 - 统一映射服务层异常
        _raise_http(e, "score")
    return ok(data=data, message="ok")


@router.post("/tasks/{task_id}/review")
async def review_verification_task(
    task_id: str,
    payload: ReviewRequest,
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        data = await svc.review_task(
            task_id, payload, reviewer=_reviewer_name(user), owner_id=_owner_scope(user)
        )
    except Exception as e:  # noqa: BLE001
        _raise_http(e, "review")
    return ok(data=data, message="审核已保存")


@router.post("/tasks/{task_id}/review/confirm")
async def confirm_verification_review(
    task_id: str,
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        data = await svc.confirm_review(
            task_id, reviewer=_reviewer_name(user), owner_id=_owner_scope(user)
        )
    except Exception as e:  # noqa: BLE001
        _raise_http(e, "confirm")
    return ok(data=data, message="复核已确认")


@router.get("/tasks/{task_id}/export")
async def export_verification_task(
    task_id: str,
    format: str = Query("md", description="导出格式 md|csv|json"),
    user: dict = Depends(get_current_user),
    svc: VerificationService = Depends(get_verification_service),
):
    try:
        content, media_type = await svc.export_task(
            task_id, fmt=format, owner_id=_owner_scope(user)
        )
    except Exception as e:  # noqa: BLE001
        _raise_http(e, "export")
    ext = str(format or "md").strip().lower()
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="verification_{task_id}.{ext}"'},
    )
