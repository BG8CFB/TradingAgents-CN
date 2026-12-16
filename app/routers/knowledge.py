"""知识库路由 — 语料概览 / 索引状态与重建 / 检索测试 / 引用计数。

数据访问全部经 app/services/knowledge_service（不触碰数据层内部模块）。
"""

import logging
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.models.knowledge_entry import (
    REVIEW_STATUSES,
    ConflictRequest,
    ExpireRequest,
    KnowledgeEntryCreate,
    KnowledgeEntryUpdate,
    KnowledgeReviewRequest,
    MergeRequest,
    SearchEntriesRequest,
)
from app.routers.auth_db import get_current_user, require_admin
from app.services import knowledge_service
from app.services.knowledge_entry_service import (
    KnowledgeEntryService,
    KnowledgeNotFoundError,
    KnowledgeStateError,
    KnowledgeValidationError,
    get_knowledge_entry_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/knowledge", tags=["Knowledge"])


class SearchRequest(BaseModel):
    market: str = Field(default="CN", description="市场 (CN/HK/US)")
    symbol: str = Field(..., description="股票代码")
    query: str = Field(..., description="检索关键词或自然语言")
    as_of: Optional[str] = Field(None, description="截止日期 YYYY-MM-DD（防前视）")
    start_date: Optional[str] = Field(None, description="起始日期（时间窗）")
    top_k: int = Field(default=6, ge=1, le=20)
    types: Optional[List[str]] = Field(None, description="语料类型过滤（如 news/announcement）")


class RebuildRequest(BaseModel):
    market: Optional[str] = Field(None, description="市场；空 = 全部市场")


@router.get("/overview")
async def get_overview(current_user: dict = Depends(get_current_user)):
    """语料概览 + 索引状态 + 向量模型配置（概览/索引状态两 tab 共用）"""
    try:
        return ok(await knowledge_service.get_overview())
    except Exception as e:
        logger.error(f"知识库概览获取失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识库概览获取失败")


@router.post("/search")
async def search(
    request: SearchRequest,
    current_user: dict = Depends(get_current_user),
):
    """检索测试：symbol + 关键词 + 时间窗 → top-K 与出处"""
    if not request.symbol.strip() or not request.query.strip():
        raise HTTPException(status_code=422, detail="symbol 与 query 不能为空")
    if request.market.upper() not in ("CN", "HK", "US"):
        raise HTTPException(status_code=422, detail="market 必须是 CN/HK/US")
    try:
        results = await knowledge_service.search(
            request.market.upper(),
            request.symbol.strip(),
            request.query.strip(),
            as_of=request.as_of,
            top_k=request.top_k,
            types=request.types,
            start_date=request.start_date,
        )
        return ok({"results": results, "count": len(results)})
    except Exception as e:
        logger.error(f"知识库检索失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识库检索失败")


@router.post("/index")
async def run_index_now(
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(require_admin),
):
    """手动触发一轮增量索引（后台执行，进度看 overview 轮询）"""
    background_tasks.add_task(_bg_run_incremental)
    return ok({"message": "增量索引已提交后台执行"})


@router.post("/rebuild")
async def rebuild(
    request: RebuildRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(require_admin),
):
    """全量重建索引（切换向量模型/维度后必须执行）"""
    market = request.market.upper() if request.market else None
    if market and market not in ("CN", "HK", "US"):
        raise HTTPException(status_code=422, detail="market 必须是 CN/HK/US")
    background_tasks.add_task(_bg_rebuild, market)
    return ok({"message": f"知识库重建已提交后台执行（market={market or 'ALL'}）"})


@router.get("/citations")
async def get_citations(
    task_id: Optional[str] = Query(None),
    agent_key: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    """引用校验计数（记分卡「引用有效率」数据源，按 task/agent 过滤）"""
    import asyncio

    return ok({
        "records": await asyncio.to_thread(
            knowledge_service.query_citations,
            task_id, agent_key, limit,
        )
    })


# ── 经验知识条目（方向五） ────────────────────────────────────────────────────


def _actor_name(user: dict) -> str:
    return str(user.get("username") or user.get("id") or "")


def _raise_entry_http(exc: Exception) -> None:
    if isinstance(exc, KnowledgeNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, KnowledgeStateError):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, KnowledgeValidationError):
        raise HTTPException(status_code=400, detail=str(exc))
    raise exc


@router.get("/entries")
async def list_knowledge_entries(
    status: Optional[str] = Query(None, description="审核状态过滤"),
    symbol: Optional[str] = Query(None, description="标的代码"),
    market: Optional[str] = Query(None, description="CN/HK/US"),
    industry: Optional[str] = Query(None, description="行业"),
    horizon: Optional[str] = Query(None, description="期限 short/mid/long"),
    attribution_category: Optional[str] = Query(None, description="归因分类"),
    tag: Optional[str] = Query(None, description="标签"),
    source_type: Optional[str] = Query(None, description="来源类型 analysis/verification/review"),
    verification_id: Optional[str] = Query(None, description="来源验证任务 id"),
    task_id: Optional[str] = Query(None, description="来源任务 id"),
    date_from: Optional[str] = Query(None, description="创建日期起 YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="创建日期止 YYYY-MM-DD"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: Optional[str] = Query(None, description="检索词（提供则走经验条目检索）"),
    as_of: Optional[str] = Query(None, description="as-of 时点（防前视）"),
    top_k: int = Query(3, ge=1, le=20),
    max_chars: int = Query(1500, ge=50, le=20000),
    min_score: float = Query(0.35, ge=0.0, le=1.0),
    current_user: dict = Depends(get_current_user),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """经验条目列表（过滤/分页）；带 search 参数时按语义/过滤检索（仅 approved + as-of）。"""
    try:
        if search is not None:
            result = await svc.search_entries(
                search,
                as_of,
                symbol=symbol,
                market=market,
                industry=industry,
                horizon=horizon,
                attribution_category=attribution_category,
                tag=tag,
                source_type=source_type,
                top_k=top_k,
                max_chars=max_chars,
                min_score=min_score,
            )
            return ok({
                "items": result["entries"],
                "total": result["count"],
                "page": 1,
                "page_size": result["count"],
                "semantic": result["semantic"],
                "injected_text": result["injected_text"],
                "injected_chars": result["injected_chars"],
            })
        if status and status not in REVIEW_STATUSES:
            raise HTTPException(status_code=422, detail=f"status 非法: {status}")
        data = await svc.list_entries(
            status=status,
            symbol=symbol,
            market=market,
            industry=industry,
            horizon=horizon,
            attribution_category=attribution_category,
            tag=tag,
            source_type=source_type,
            verification_id=verification_id,
            task_id=task_id,
            date_from=date_from,
            date_to=date_to,
            page=page,
            page_size=page_size,
        )
        return ok(data)
    except HTTPException:
        raise
    except (KnowledgeValidationError, KnowledgeStateError, KnowledgeNotFoundError) as e:
        _raise_entry_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"知识条目列表获取失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识条目列表获取失败")


@router.post("/entries/search")
async def search_knowledge_entries(
    request: SearchEntriesRequest,
    current_user: dict = Depends(get_current_user),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """经验条目检索测试入口：仅 approved + 未过期 + as-of 防前视 + 注入长度控制。"""
    try:
        result = await svc.search_entries(
            request.query,
            request.as_of,
            symbol=request.symbol,
            market=request.market,
            industry=request.industry,
            horizon=request.horizon,
            attribution_category=request.attribution_category,
            tag=request.tag,
            source_type=request.source_type,
            top_k=request.top_k,
            max_chars=request.max_chars,
            min_score=request.min_score,
        )
        return ok(result)
    except (KnowledgeValidationError, KnowledgeStateError, KnowledgeNotFoundError) as e:
        _raise_entry_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"知识条目检索失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识条目检索失败")


@router.post("/entries")
async def create_knowledge_entry(
    request: KnowledgeEntryCreate,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """创建经验知识条目（管理员）。"""
    try:
        entry = await svc.create_entry(request, actor=_actor_name(current_user))
        return ok(entry, "知识条目已创建")
    except (KnowledgeValidationError, KnowledgeStateError, KnowledgeNotFoundError) as e:
        _raise_entry_http(e)


@router.get("/entries/{entry_id}")
async def get_knowledge_entry(
    entry_id: str,
    current_user: dict = Depends(get_current_user),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    try:
        return ok(await svc.get_entry(entry_id))
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.put("/entries/{entry_id}")
async def update_knowledge_entry(
    entry_id: str,
    request: KnowledgeEntryUpdate,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """编辑知识条目（递增 version 并写修订快照；管理员）。"""
    try:
        entry = await svc.update_entry(entry_id, request, actor=_actor_name(current_user))
        return ok(entry, "知识条目已更新")
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.post("/entries/{entry_id}/review")
async def review_knowledge_entry(
    entry_id: str,
    request: KnowledgeReviewRequest,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """审核动作：submit / approve / reject / reopen（管理员）。"""
    try:
        entry = await svc.review_entry(
            entry_id,
            request.action,
            actor=_actor_name(current_user),
            comment=request.comment,
        )
        return ok(entry, "知识条目审核状态已更新")
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.post("/entries/{entry_id}/expire")
async def expire_knowledge_entry(
    entry_id: str,
    payload: Optional[ExpireRequest] = None,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """手动失效知识条目（管理员）。"""
    try:
        entry = await svc.expire_entry(
            entry_id,
            actor=_actor_name(current_user),
            reason=payload.reason if payload else None,
        )
        return ok(entry, "知识条目已失效")
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.post("/entries/{entry_id}/merge")
async def merge_knowledge_entry(
    entry_id: str,
    request: MergeRequest,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """合并条目：当前条目 → merged + superseded_by=target，citation 并入目标（管理员）。"""
    try:
        result = await svc.merge_entry(
            entry_id, request.target_entry_id, actor=_actor_name(current_user)
        )
        return ok(result, "知识条目已合并")
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.post("/entries/{entry_id}/conflict")
async def mark_knowledge_entry_conflict(
    entry_id: str,
    request: ConflictRequest,
    current_user: dict = Depends(require_admin),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """标记冲突条目（双向写 conflict_with；管理员）。"""
    try:
        entry = await svc.mark_conflict(
            entry_id, request.other_entry_id, actor=_actor_name(current_user)
        )
        return ok(entry, "冲突标记已更新")
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.get("/entries/{entry_id}/revisions")
async def get_knowledge_entry_revisions(
    entry_id: str,
    current_user: dict = Depends(get_current_user),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """查看条目修订历史（按 version 升序）。"""
    try:
        revisions = await svc.get_revisions(entry_id)
        return ok({"revisions": revisions, "count": len(revisions)})
    except (KnowledgeNotFoundError, KnowledgeValidationError, KnowledgeStateError) as e:
        _raise_entry_http(e)


@router.get("/eval")
async def get_knowledge_eval(
    as_of: Optional[str] = Query(None, description="评估截止日 YYYY-MM-DD"),
    current_user: dict = Depends(get_current_user),
    svc: KnowledgeEntryService = Depends(get_knowledge_entry_service),
):
    """知识注入效果评估（注入 vs 未注入任务的方向命中率/平均收益 + 条目统计）。"""
    try:
        return ok(await svc.get_eval(as_of=as_of))
    except (KnowledgeValidationError, KnowledgeStateError, KnowledgeNotFoundError) as e:
        _raise_entry_http(e)
    except Exception as e:  # noqa: BLE001
        logger.error(f"知识注入效果评估失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="知识注入效果评估失败")


async def _bg_run_incremental():
    try:
        summary = await knowledge_service.run_index_now()
        logger.info(f"知识库手动增量索引完成: {summary}")
    except Exception as e:
        logger.error(f"知识库手动增量索引失败: {e}", exc_info=True)


async def _bg_rebuild(market: Optional[str]):
    try:
        summary = await knowledge_service.rebuild(market)
        logger.info(f"知识库重建完成: {summary}")
    except Exception as e:
        logger.error(f"知识库重建失败: {e}", exc_info=True)
