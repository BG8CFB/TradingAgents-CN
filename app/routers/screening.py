
import logging
from fastapi import APIRouter, HTTPException, Depends, Query, Response
from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from app.routers.auth_db import get_current_user
from app.core.response import ok, safe_error_message

from app.services.enhanced_screening_service import get_enhanced_screening_service
from app.services.screening.strategy_service import (
    StrategyService, StrategyNotFoundError, StrategyTemplateExistsError,
)
from app.services.screening.run_service import (
    list_runs, get_run, export_run, render_csv,
)
from app.utils.timezone import now_tz
from app.services.screening.insight_service import (
    ScreeningInsightService, QuotaExceededError,
)
from app.services.screening.execution import ScreeningRequest, execute_screening
from app.models.screening import (
    FieldInfo, BASIC_FIELDS_INFO, FACTOR_FIELDS_INFO,
)
from app.models import screening_dsl as dsl

router = APIRouter(prefix="/api/screening", tags=["Screening"])
logger = logging.getLogger(__name__)


# 筛选字段配置响应模型
class FieldConfigResponse(BaseModel):
    """筛选字段配置响应"""
    fields: Dict[str, FieldInfo]
    categories: Dict[str, List[str]]


class ScreeningResponse(BaseModel):
    total: int
    items: List[dict]


class InsightRequest(BaseModel):
    """服务端按标的与榜单因子日重取数据，禁止前端提供任意因子值。"""
    factor_date: Optional[str] = Field(None, description="榜单所用的实际因子截面日，省略取最近交易日")
    symbols: List[str] = Field(..., min_length=1, max_length=30)
    strategy_id: Optional[str] = None
    conditions_digest: Optional[str] = Field(None, max_length=200,
                                             description="触发筛选条件摘要，仅审计用")


class CustomStrategyCreate(BaseModel):
    slug: str
    name: str
    description: str = ""
    style: str
    risks: str = ""
    applicable_scene: str = ""
    data_domains: Optional[Any] = None
    conditions: Optional[Any] = None
    filters: Optional[List[Dict[str, Any]]] = None
    score_style: Optional[str] = None
    top_n: int = Field(30, ge=1, le=500)


class CustomStrategyUpdate(BaseModel):
    slug: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    style: Optional[str] = None
    risks: Optional[str] = None
    applicable_scene: Optional[str] = None
    data_domains: Optional[Any] = None
    conditions: Optional[Any] = None
    filters: Optional[List[Dict[str, Any]]] = None
    score_style: Optional[str] = None
    top_n: Optional[int] = Field(None, ge=1, le=500)


def _user_id(user: Dict[str, Any]) -> str:
    return str(user.get("id") or user.get("username") or "anonymous")


@router.get("/fields")
async def get_screening_fields(user: dict = Depends(get_current_user)):
    """
    获取筛选字段配置
    返回所有可用的筛选字段及其配置信息（含 data_domain/freshness/unit/label）
    """
    try:
        categories = {
            "basic": ["symbol", "name", "industry", "area", "market"],
            "market_value": ["total_mv", "circ_mv"],
            "financial": ["pe", "pb", "pe_ttm", "pb_mrq", "roe"],
            "trading": ["turnover_rate", "volume_ratio"],
            "price": ["close", "pct_chg", "amount", "volume"],
            "technical": [name for name, info in BASIC_FIELDS_INFO.items() if info.data_domain == "daily_quotes"],
            "factor": list(FACTOR_FIELDS_INFO.keys()),
        }
        fields: Dict[str, FieldInfo] = {**FACTOR_FIELDS_INFO, **BASIC_FIELDS_INFO}
        return ok(FieldConfigResponse(
            fields=fields,
            categories=categories
        ).model_dump(mode='json'))

    except Exception as e:
        logger.error(f"[get_screening_fields] 获取字段配置失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取字段配置失败"))


@router.post("/run")
async def run_screening(req: ScreeningRequest, user: dict = Depends(get_current_user)):
    """执行筛选，按登录人保存快照并返回页面结果。"""
    try:
        return ok(await execute_screening(req, user_id=_user_id(user)))
    except HTTPException:
        raise
    except dsl.ScreeningDSLError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except StrategyNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except StrategyTemplateExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error(f"[screening] 处理失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "筛选处理失败"))


@router.get("/strategies")
async def list_strategies(user: dict = Depends(get_current_user)):
    """策略模板列表（YAML 驱动，0 token；含风险/适用场景/数据域说明）。"""
    try:
        return ok({"strategies": await StrategyService().list_strategies()})
    except Exception as e:
        logger.error(f"[list_strategies] 获取策略列表失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取策略列表失败"))


@router.get("/strategies/custom")
async def list_custom_strategies(user: dict = Depends(get_current_user)):
    """自定义策略模板列表。"""
    try:
        return ok({"strategies": await StrategyService().list_custom_strategies()})
    except Exception as e:
        logger.error(f"[list_custom_strategies] 获取自定义策略失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取自定义策略失败"))


@router.post("/strategies/custom")
async def create_custom_strategy(req: CustomStrategyCreate,
                                 user: dict = Depends(get_current_user)):
    """创建自定义策略模板。"""
    try:
        payload = req.model_dump()
        payload = {k: v for k, v in payload.items() if v is not None}
        created = await StrategyService().create_custom_strategy(payload, _user_id(user))
        return ok(created)
    except StrategyTemplateExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except dsl.ScreeningDSLError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error(f"[create_custom_strategy] 创建失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "创建自定义策略失败"))


@router.put("/strategies/custom/{template_id}")
async def update_custom_strategy(template_id: str, req: CustomStrategyUpdate,
                                 user: dict = Depends(get_current_user)):
    """更新自定义策略模板（仅更新传入字段）。"""
    try:
        payload = req.model_dump(exclude_unset=True)
        updated = await StrategyService().update_custom_strategy(template_id, payload)
        return ok(updated)
    except StrategyNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except StrategyTemplateExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except dsl.ScreeningDSLError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error(f"[update_custom_strategy] 更新失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "更新自定义策略失败"))


@router.delete("/strategies/custom/{template_id}")
async def delete_custom_strategy(template_id: str,
                                 user: dict = Depends(get_current_user)):
    """删除自定义策略模板。"""
    try:
        await StrategyService().delete_custom_strategy(template_id)
        return ok({"deleted": True, "id": template_id})
    except StrategyNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"[delete_custom_strategy] 删除失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "删除自定义策略失败"))


@router.get("/runs")
async def list_screening_runs(
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """当前用户的筛选运行记录（分页列表，按创建时间倒序）。"""
    try:
        return ok(await list_runs(_user_id(user), offset, limit))
    except Exception as e:
        logger.error(f"[list_screening_runs] 获取运行记录失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取运行记录失败"))


@router.get("/runs/{run_id}/export")
async def export_screening_run(
    run_id: str,
    format: str = Query("json", description="导出格式: csv|json"),
    user: dict = Depends(get_current_user),
):
    """导出运行结果（CSV 返回文件流；JSON 走 success 信封）。"""
    try:
        fmt = (format or "json").lower()
        if fmt not in ("csv", "json"):
            raise HTTPException(status_code=422, detail="format 仅支持 csv 或 json")
        res = await export_run(run_id, _user_id(user), fmt)
        if res is None:
            raise HTTPException(status_code=404, detail="运行记录不存在")
        if fmt == "csv":
            return Response(
                content=res["csv"],
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="{res["filename"]}"'
                },
            )
        return ok(res)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[export_screening_run] 导出失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "导出失败"))


@router.get("/runs/{run_id}")
async def get_screening_run(run_id: str, user: dict = Depends(get_current_user)):
    """运行记录详情（含结果明细与条件摘要）。"""
    try:
        doc = await get_run(run_id, _user_id(user))
        if doc is None:
            raise HTTPException(status_code=404, detail="运行记录不存在")
        return ok(doc)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[get_screening_run] 获取运行详情失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取运行详情失败"))


@router.get("/daily")
async def get_daily_recommendations(
    strategy_id: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    """每日推荐（读落库结果，0 token）。返回最新交易日全部/指定策略。"""
    try:
        return ok(await StrategyService().get_daily(strategy_id))
    except Exception as e:
        logger.error(f"[get_daily_recommendations] 获取每日推荐失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取每日推荐失败"))


@router.get("/daily/export")
async def export_daily_recommendations(
    strategy_id: Optional[str] = None,
    format: str = Query("json", description="导出格式: csv|json"),
    user: dict = Depends(get_current_user),
):
    """每日推荐导出（读落库推荐；CSV/JSON 与筛选运行导出同口径）。"""
    try:
        fmt = (format or "json").lower()
        if fmt not in ("csv", "json"):
            raise HTTPException(status_code=422, detail="format 仅支持 csv 或 json")
        daily = await StrategyService().get_daily(strategy_id)
        summary = "每日推荐" + (f"（策略 {strategy_id}）" if strategy_id else "")
        if fmt == "json":
            return ok({"trade_date": daily.get("trade_date"),
                       "conditions_summary": summary,
                       "strategies": daily.get("strategies", [])})
        flat_items = []
        for s in daily.get("strategies", []):
            for it in s.get("items", []):
                flat_items.append({
                    **it,
                    "strategy_id": s.get("strategy_id"),
                    "strategy_name": s.get("strategy_name"),
                })
        doc = {
            "run_id": f"daily_{daily.get('trade_date') or 'none'}",
            "created_at": now_tz().isoformat(),
            "conditions_summary": summary,
            "strategy_id": strategy_id or "all",
            "total": len(flat_items),
            "items": flat_items,
        }
        return Response(
            content=render_csv(doc),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition":
                    f'attachment; filename="daily_{daily.get("trade_date") or "none"}.csv"'
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[export_daily_recommendations] 导出每日推荐失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "导出每日推荐失败"))


@router.post("/insights")
async def generate_insights(req: InsightRequest, user: dict = Depends(get_current_user)):
    """L1 手动快速研判（单次 LLM 调用，按用户日配额限制）。

    429=配额用完；400=入参/因子数据问题；500=LLM 调用等内部失败（已落失败审计）。
    """
    svc = ScreeningInsightService()
    try:
        result = await svc.generate_manual(
            symbols=req.symbols, user_id=str(user["id"]),
            strategy_id=req.strategy_id,
            conditions_digest=req.conditions_digest, factor_date=req.factor_date)
        return ok(result)
    except QuotaExceededError as e:
        raise HTTPException(status_code=429, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[generate_insights] 研判失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "研判生成失败"))


@router.get("/insights/quota")
async def get_insight_quota(user: dict = Depends(get_current_user)):
    """当前用户今日手动研判剩余配额（0 token，供前端按钮态展示）。"""
    try:
        return ok({"quota_remaining":
                   await ScreeningInsightService().quota_remaining(str(user["id"]))})
    except Exception as e:
        logger.error(f"[get_insight_quota] 查询配额失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "查询配额失败"))


@router.get("/industries")
async def get_industries(user: dict = Depends(get_current_user)):
    """
    获取数据库中所有可用的行业列表
    根据系统配置的数据源优先级，从优先级最高的数据源获取行业分类数据
    返回按股票数量排序的行业列表
    """
    try:
        enhanced_svc = get_enhanced_screening_service()
        industry_data = await enhanced_svc.get_industries()

        return ok(industry_data)

    except Exception as e:
        logger.error(f"[get_industries] 获取行业列表失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取行业列表失败"))


@router.get("/knowledge")
async def get_screening_knowledge(
    strategy_id: Optional[str] = Query(default=None, description="策略模板 id/slug"),
    q: Optional[str] = Query(default=None, description="检索关键词"),
    market: str = Query(default="CN", description="市场"),
    as_of: Optional[str] = Query(default=None, description="as_of 历史时点"),
    limit: int = Query(default=5, ge=1, le=20),
    user: dict = Depends(get_current_user),
):
    """检索与筛选策略相关的已审核经验条目（知识库→筛选打通）。

    先按策略名称/描述/关键词检索；语义/关键词无命中时回退为同市场最近已审核条目，
    响应带 fallback 标记。只返回已审核通过且未过期条目（as_of 防前视由检索层保证）。
    """
    try:
        from app.services.knowledge_entry_service import KnowledgeEntryService

        query = str(q or "").strip()
        if not query and strategy_id:
            svc = StrategyService()
            candidates = await svc.list_strategies() + await svc.list_custom_strategies()
            hit = next(
                (s for s in candidates if strategy_id in (s.get("id"), s.get("slug"))),
                None,
            )
            if hit:
                query = " ".join(
                    p for p in (hit.get("name"), hit.get("description"), "复盘 经验") if p
                )
            else:
                query = f"{strategy_id} 筛选 经验"

        knowledge_svc = KnowledgeEntryService()
        result = await knowledge_svc.search_entries(
            query=query, as_of=as_of, market=market.upper(), top_k=limit
        )
        fallback = False
        entries = result.get("entries") or []
        if not entries and query:
            result = await knowledge_svc.search_entries(
                query="", as_of=as_of, market=market.upper(), top_k=limit
            )
            entries = result.get("entries") or []
            fallback = bool(entries)
        return ok({
            "entries": entries,
            "count": len(entries),
            "query": query,
            "semantic": bool(result.get("semantic")),
            "fallback": fallback,
            "injected_text": result.get("injected_text", ""),
        })
    except Exception as e:  # noqa: BLE001
        logger.error(f"[screening] 检索相关知识失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "检索相关知识失败"))
