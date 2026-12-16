"""复盘记录与改进动作 REST API（方向五：学习进化机制）。

路由只做参数校验、鉴权与响应封装；业务与数据访问全部在
`app/services/review_service.py` 与 `app/services/knowledge_entry_service.py`。
鉴权：登录用户可读/创建/编辑/提交/创建改进动作/晋升草稿；审核通过（approve）需管理员。
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.response import ok
from app.models.review import (
    REVIEW_RECORD_STATUSES,
    REVIEW_VERDICTS,
    ImprovementActionCreate,
    ImprovementActionUpdate,
    PromoteRequest,
    ReviewRecordCreate,
    ReviewRecordUpdate,
)
from app.routers.auth_db import get_current_user, require_admin
from app.services.review_service import (
    ReviewNotFoundError,
    ReviewService,
    ReviewStateError,
    ReviewValidationError,
    get_review_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/review", tags=["Review"])


def _actor_name(user: dict) -> str:
    return str(user.get("username") or user.get("id") or "")


def _raise_review_http(exc: Exception) -> None:
    if isinstance(exc, ReviewNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ReviewStateError):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ReviewValidationError):
        raise HTTPException(status_code=400, detail=str(exc))
    raise exc


# ── 复盘记录 ────────────────────────────────────────────────────────────────


@router.post("/records/from-verification/{verification_id}")
async def create_review_from_verification(
    verification_id: str,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """由验证任务生成复盘草稿（幂等：已存在返回既有记录）。"""
    try:
        record = await svc.create_from_verification(verification_id, actor=_actor_name(user))
        return ok(record, "复盘草稿已生成")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"由验证任务生成复盘草稿失败 verification_id={verification_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="复盘草稿生成失败")


@router.post("/records")
async def create_review_record(
    request: ReviewRecordCreate,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """创建复盘记录（带 verification_id 时从验证任务生成草稿并叠加显式字段）。"""
    try:
        record = await svc.create_review_record(request, actor=_actor_name(user))
        return ok(record, "复盘记录已创建")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"创建复盘记录失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="复盘记录创建失败")


@router.get("/records")
async def list_review_records(
    status: Optional[str] = Query(None, description="draft/submitted/approved"),
    verdict: Optional[str] = Query(None, description="accurate/partial/inaccurate"),
    symbol: Optional[str] = Query(None),
    market: Optional[str] = Query(None, description="CN/HK/US"),
    verification_id: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    if status and status not in REVIEW_RECORD_STATUSES:
        raise HTTPException(status_code=422, detail=f"status 非法: {status}")
    if verdict and verdict not in REVIEW_VERDICTS:
        raise HTTPException(status_code=422, detail=f"verdict 非法: {verdict}")
    try:
        data = await svc.list_review_records(
            status=status,
            verdict=verdict,
            symbol=symbol,
            market=market,
            verification_id=verification_id,
            page=page,
            page_size=page_size,
        )
        return ok(data)
    except (ReviewValidationError, ReviewStateError, ReviewNotFoundError) as e:
        _raise_review_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"复盘记录列表获取失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="复盘记录列表获取失败")


@router.get("/records/{record_id}")
async def get_review_record(
    record_id: str,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    try:
        return ok(await svc.get_review_record(record_id))
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


@router.put("/records/{record_id}")
async def update_review_record(
    record_id: str,
    request: ReviewRecordUpdate,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """编辑复盘记录（approved 不可改）。"""
    try:
        record = await svc.update_review_record(record_id, request, actor=_actor_name(user))
        return ok(record, "复盘记录已更新")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


@router.post("/records/{record_id}/submit")
async def submit_review_record(
    record_id: str,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """提交审核：draft → submitted。"""
    try:
        record = await svc.submit_review_record(record_id, actor=_actor_name(user))
        return ok(record, "复盘记录已提交审核")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


@router.post("/records/{record_id}/approve")
async def approve_review_record(
    record_id: str,
    user: dict = Depends(require_admin),
    svc: ReviewService = Depends(get_review_service),
):
    """审核通过：submitted → approved（管理员）。"""
    try:
        record = await svc.approve_review_record(record_id, actor=_actor_name(user))
        return ok(record, "复盘记录已审核通过")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


@router.post("/records/{record_id}/promote")
async def promote_review_record(
    record_id: str,
    request: Optional[PromoteRequest] = None,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """由复盘记录晋升为知识条目（pending_review）并回填 knowledge_entry_ids。"""
    try:
        result = await svc.promote(record_id, request, actor=_actor_name(user))
        return ok(result, "知识条目草稿已生成（待审核）")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"复盘记录晋升知识条目失败 record_id={record_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识条目晋升失败")


@router.post("/records/{record_id}/actions")
async def create_improvement_action(
    record_id: str,
    request: ImprovementActionCreate,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """为复盘记录创建改进动作并回填 improvement_action_ids。"""
    try:
        action = await svc.create_improvement_action(record_id, request, actor=_actor_name(user))
        return ok(action, "改进动作已创建")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


# ── 改进动作 ────────────────────────────────────────────────────────────────


@router.get("/actions/{action_id}")
async def get_improvement_action(
    action_id: str,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    try:
        return ok(await svc.get_improvement_action(action_id))
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)


@router.put("/actions/{action_id}")
async def update_improvement_action(
    action_id: str,
    request: ImprovementActionUpdate,
    user: dict = Depends(get_current_user),
    svc: ReviewService = Depends(get_review_service),
):
    """更新改进动作（状态/关联 commit/file/验证时间等）。"""
    try:
        action = await svc.update_improvement_action(action_id, request, actor=_actor_name(user))
        return ok(action, "改进动作已更新")
    except (ReviewNotFoundError, ReviewValidationError, ReviewStateError) as e:
        _raise_review_http(e)
