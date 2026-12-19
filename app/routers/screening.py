
import logging
from fastapi import APIRouter, HTTPException, Depends, Query, Response
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any
from app.routers.auth_db import get_current_user
from app.core.response import ok, safe_error_message

from app.services.enhanced_screening_service import get_enhanced_screening_service
from app.services.screening.strategy_service import (
    StrategyService, StrategyNotFoundError, StrategyTemplateExistsError,
)
from app.services.screening.run_service import (
    persist_run, list_runs, get_run, export_run, render_csv,
)
from app.utils.timezone import now_tz
from app.services.screening.insight_service import (
    ScreeningInsightService, QuotaExceededError,
)
from app.data.schema.domains.factor_scores import FACTOR_FIELDS
from app.models.screening import (
    FieldInfo, BASIC_FIELDS_INFO, FACTOR_FIELDS_INFO, ALL_DSL_FIELDS,
)
from app.models import screening_dsl as dsl

router = APIRouter(prefix="/api/screening", tags=["Screening"])
logger = logging.getLogger(__name__)


# 筛选字段配置响应模型
class FieldConfigResponse(BaseModel):
    """筛选字段配置响应"""
    fields: Dict[str, FieldInfo]
    categories: Dict[str, List[str]]


# 传统的请求/响应模型（保持向后兼容）
class OrderByItem(BaseModel):
    field: str
    direction: str = Field("desc", pattern=r"^(?i)(asc|desc)$")


class ScreeningRequest(BaseModel):
    market: str = Field("CN", description="市场：CN")
    date: Optional[str] = Field(None, description="交易日YYYY-MM-DD，缺省为最新")
    adj: str = Field("qfq", description="复权口径：qfq/hfq/none（P0占位）")
    strategy_id: Optional[str] = Field(None, description="策略模板 id/slug；传入时走 L0 因子策略路径")
    conditions: Any = Field(default_factory=dict, description="条件 DSL 树或旧格式条件")
    order_by: Optional[List[OrderByItem]] = None
    sort: Optional[List[OrderByItem]] = None
    limit: Optional[int] = Field(None, ge=1, le=500)
    offset: int = Field(0, ge=0)
    universe: Optional[Dict[str, Any]] = Field(None, description="可选：symbols/industries/market")
    exclude_st: bool = Field(True, description="剔除 ST/*ST")
    exclude_suspended: bool = Field(True, description="剔除停牌")
    exclude_new_days: int = Field(60, ge=0, le=1000, description="上市不足 N 交易日剔除")
    score_style: Optional[str] = Field(None, description="策略评分风格覆盖")

    @field_validator("date")
    @classmethod
    def validate_cutoff(cls, value: Optional[str]) -> Optional[str]:
        """拒绝无效截止日，禁止历史请求意外筛选最新市场。"""
        return dsl.validate_screening_date(value)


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


# 策略结果排序允许字段
_STRATEGY_SORT_FIELDS = (
    set(FACTOR_FIELDS)
    | {"score", "score_short_term", "score_balanced", "score_value",
       "symbol", "code", "name", "industry"}
)


def get_enhanced_service():
    """延迟获取增强筛选服务，避免模块导入时实例化。"""
    return get_enhanced_screening_service()


def _user_id(user: Dict[str, Any]) -> str:
    return str(user.get("id") or user.get("username") or "anonymous")


def _rule_flags(req: ScreeningRequest) -> Dict[str, Any]:
    return {
        "exclude_st": req.exclude_st,
        "exclude_suspended": req.exclude_suspended,
        "exclude_new_days": req.exclude_new_days,
    }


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
            "technical": ["ma20", "rsi14", "kdj_k", "kdj_d", "kdj_j", "dif", "dea", "macd_hist"],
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


def _convert_value_for_legacy_field(raw_field: Any, mapped_field: str, value: Any) -> Any:
    """市值单位转换：前端旧字段 market_cap 约定传入万元，后端使用亿元。"""
    if raw_field == "market_cap" and mapped_field == "total_mv":
        if isinstance(value, list):
            converted = [
                v / 10000 if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                for v in value
            ]
            logger.info(f"[screening] 市值单位转换: {value} 万元 -> {converted} 亿元")
            return converted
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            converted_v = value / 10000
            logger.info(f"[screening] 市值单位转换: {value} 万元 -> {converted_v} 亿元")
            return converted_v
    return value


def _convert_legacy_conditions_to_new_format(legacy_conditions: Any) -> Any:
    """把旧条件格式递归转换为条件树，仅做字段同义词 / 单位映射并保留嵌套逻辑。

    旧格式示例:
    {"logic": "AND", "children": [
        {"field": "market_cap", "op": "between", "value": [5000000, 9007199254740991]},
        {"logic": "OR", "children": [...NOT 嵌套...]}
    ]}
    """
    if legacy_conditions is None or legacy_conditions == {} or legacy_conditions == []:
        return None
    if isinstance(legacy_conditions, list):
        children = [_convert_legacy_conditions_to_new_format(c) for c in legacy_conditions]
        return [c for c in children if c not in (None, {}, [])]
    if not isinstance(legacy_conditions, dict):
        return legacy_conditions

    if "children" in legacy_conditions or (
        "logic" in legacy_conditions and "field" not in legacy_conditions
    ):
        raw_children = legacy_conditions.get("children") or []
        if not isinstance(raw_children, (list, tuple)):
            raise dsl.ScreeningDSLError("组合节点的 children 必须为数组")
        children = []
        for child in raw_children:
            converted = _convert_legacy_conditions_to_new_format(child)
            if converted not in (None, {}, []):
                children.append(converted)
        return {
            "logic": legacy_conditions.get("logic", "AND"),
            "children": children,
        }

    raw_field = legacy_conditions.get("field")
    mapped_field = dsl.resolve_field(raw_field)
    operator = legacy_conditions.get("operator", legacy_conditions.get("op"))
    target_raw = legacy_conditions.get("target_field", legacy_conditions.get("right_field"))
    out: Dict[str, Any] = {"field": mapped_field, "operator": operator}
    if target_raw is not None:
        out["target_field"] = dsl.resolve_field(target_raw)
    else:
        value = legacy_conditions.get("value")
        out["value"] = _convert_value_for_legacy_field(raw_field, mapped_field, value)
    return out


def _normalize_conditions(raw: Any) -> Optional[Dict[str, Any]]:
    converted = _convert_legacy_conditions_to_new_format(raw)
    node = dsl.normalize_tree(converted)
    dsl.validate_tree(node)
    return node


def _validate_universe(universe: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if universe is None:
        return None
    if not isinstance(universe, dict):
        raise dsl.ScreeningDSLError("universe 必须为对象")
    allowed = {"symbols", "industries", "market"}
    unknown = set(universe.keys()) - allowed
    if unknown:
        raise dsl.ScreeningDSLError(f"universe 不支持的键: {sorted(unknown)}")
    out: Dict[str, Any] = {}
    if universe.get("symbols") is not None:
        syms = universe["symbols"]
        if not isinstance(syms, list) or not all(isinstance(s, str) for s in syms):
            raise dsl.ScreeningDSLError("universe.symbols 必须为字符串数组")
        out["symbols"] = syms
    if universe.get("industries") is not None:
        inds = universe["industries"]
        if not isinstance(inds, list) or not all(isinstance(i, str) for i in inds):
            raise dsl.ScreeningDSLError("universe.industries 必须为字符串数组")
        out["industries"] = inds
    if universe.get("market") is not None:
        mk = universe["market"]
        if not isinstance(mk, (str, list)):
            raise dsl.ScreeningDSLError("universe.market 必须为字符串或字符串数组")
        if isinstance(mk, list) and not all(isinstance(m, str) for m in mk):
            raise dsl.ScreeningDSLError("universe.market 数组元素必须为字符串")
        out["market"] = mk
    return out or None


def _normalize_order_by(
    items: Optional[List[OrderByItem]], allowed_fields
) -> Optional[List[Dict[str, str]]]:
    if not items:
        return None
    out: List[Dict[str, str]] = []
    for item in items:
        field = dsl.resolve_field(item.field)
        if field not in allowed_fields:
            raise dsl.ScreeningDSLError(f"不支持的排序字段: {item.field}")
        out.append({"field": field, "direction": item.direction.lower()})
    return out


# 传统筛选接口（保持向后兼容，但使用增强服务）
@router.post("/run")
async def run_screening(req: ScreeningRequest, user: dict = Depends(get_current_user)):
    try:
        user_id = _user_id(user)
        universe = _validate_universe(req.universe)
        order_items = req.sort if req.sort is not None else req.order_by
        flags = _rule_flags(req)

        # 策略路径：L0 因子策略模板（内置 YAML 或自定义 DB 模板）
        if req.strategy_id:
            extra_node = _normalize_conditions(req.conditions)
            order = _normalize_order_by(order_items, _STRATEGY_SORT_FIELDS)
            svc = StrategyService()
            result = await svc.run_strategy(
                req.strategy_id,
                extra_conditions=extra_node,
                limit=req.limit,
                offset=req.offset,
                order_by=order,
                exclude_st=req.exclude_st,
                exclude_suspended=req.exclude_suspended,
                exclude_new_days=req.exclude_new_days,
                universe=universe,
                score_style=req.score_style,
                date=req.date,
            )
            run_id = await persist_run(
                user_id=user_id, kind="strategy",
                market=req.market, date=req.date, adj=req.adj,
                conditions=extra_node, order_by=order or [], universe=universe,
                rule_flags=flags,
                strategy_id=req.strategy_id,
                strategy_name=result.get("strategy_name"),
                score_style=result.get("score_style"),
                total=result["total"], items=result["items"],
                exclusions=result.get("exclusions"),
                data_status=result.get("data_status"),
                optimization_used="strategy", source="factor_scores",
                as_of=result.get("as_of"),
            )
            return ok({
                "total": result["total"],
                "items": result["items"],
                "date": req.date,
                "as_of": result["as_of"],
                "strategy": result["strategy"],
                "strategy_name": result.get("strategy_name"),
                "style": result["style"],
                "score_style": result.get("score_style", result["style"]),
                "exclusions": result.get("exclusions"),
                "data_status": result.get("data_status"),
                "run_id": run_id,
                "optimization_used": "strategy",
                "source": "factor_scores",
            })

        logger.info(f"[screening] 请求条件: {req.conditions}")
        logger.info(f"[screening] 排序与分页: order_by={order_items}, limit={req.limit}, offset={req.offset}")

        node = _normalize_conditions(req.conditions)
        order = _normalize_order_by(order_items, ALL_DSL_FIELDS)
        limit = req.limit or 50
        score_style = req.score_style or None
        if score_style is not None:
            StrategyService.validate_score_style(score_style)

        enhanced_svc = get_enhanced_service()
        query_kwargs = dict(
            conditions=node,
            market=req.market,
            date=req.date,
            adj=req.adj,
            order_by=order,
            use_database_optimization=True,
            exclude_st=req.exclude_st,
            exclude_suspended=req.exclude_suspended,
            exclude_new_days=req.exclude_new_days,
            universe=universe,
        )
        result = await enhanced_svc.screen_stocks(
            limit=limit, offset=req.offset, **query_kwargs
        )
        if score_style is not None:
            # 多因子打分：与策略路径同源读取 factor_scores 的预计算分；
            # 未指定排序时按 score 降序分页，需先取全量命中再排序切片。
            svc = StrategyService()
            if order is None and (req.offset > 0 or result["total"] > len(result["items"])):
                full = await enhanced_svc.screen_stocks(
                    limit=result["total"], offset=0, **query_kwargs
                )
                scored = await svc.enrich_items_with_factor_scores(
                    full["items"], score_style, date=req.date
                )
                scored = dsl.sort_records(
                    scored, [{"field": "score", "direction": "desc"}]
                )
                result["items"] = scored[req.offset: req.offset + limit]
            else:
                scored = await svc.enrich_items_with_factor_scores(
                    result["items"], score_style, date=req.date
                )
                if order is None:
                    scored = dsl.sort_records(
                        scored, [{"field": "score", "direction": "desc"}]
                    )
                result["items"] = scored

        logger.info(f"[screening] 筛选完成: total={result.get('total')}, "
                   f"took={result.get('took_ms')}ms, optimization={result.get('optimization_used')}")

        run_id = await persist_run(
            user_id=user_id, kind="screen",
            market=req.market, date=req.date, adj=req.adj,
            conditions=node, order_by=order or [], universe=universe,
            rule_flags=flags,
            total=result["total"], items=result["items"],
            exclusions=result.get("exclusions"),
            data_status=result.get("data_status"),
            took_ms=result.get("took_ms"),
            optimization_used=result.get("optimization_used"),
            source=result.get("source"),
            score_style=score_style,
        )

        payload = {
            "date": req.date,
            "total": result["total"],
            "items": result["items"],
            "took_ms": result.get("took_ms"),
            "optimization_used": result.get("optimization_used"),
            "source": result.get("source"),
            "exclusions": result.get("exclusions"),
            "data_status": result.get("data_status"),
            "run_id": run_id,
            "limit": limit,
            "offset": req.offset,
        }
        if score_style is not None:
            payload["score_style"] = score_style
        return ok(payload)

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
        enhanced_svc = get_enhanced_service()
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
