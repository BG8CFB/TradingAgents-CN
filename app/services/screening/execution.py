"""统一处理筛选页及工作流的筛选请求、排序、评分与运行快照。"""

import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.data.schema.domains.factor_scores import FACTOR_FIELDS
from app.models import screening_dsl as dsl
from app.models.screening import ALL_DSL_FIELDS
from app.services.enhanced_screening_service import get_enhanced_screening_service
from app.services.screening.run_service import persist_run
from app.services.screening.strategy_service import StrategyService

logger = logging.getLogger(__name__)


class OrderByItem(BaseModel):
    """单个排序字段及方向，字段别名在执行前按策略类型解析。"""

    field: str
    direction: str = Field("desc", pattern=r"^(?i)(asc|desc)$")


class ScreeningRequest(BaseModel):
    """筛选页和业务工作流共用的筛选契约，空日期使用当前可用数据。"""

    market: str = Field("CN", description="市场：CN")
    date: Optional[str] = Field(None, description="交易日YYYY-MM-DD，缺省为最新")
    adj: str = Field("qfq", description="请求复权参数，历史行情以未复权原价展示")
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

    use_database_optimization: bool = True

    @field_validator("date")
    @classmethod
    def validate_cutoff(cls, value: Optional[str]) -> Optional[str]:
        """拒绝无效截止日，禁止历史请求意外筛选最新市场。"""
        return dsl.validate_screening_date(value)


# 策略结果排序允许字段
_STRATEGY_SORT_FIELDS = (
    set(FACTOR_FIELDS)
    | {"score", "score_short_term", "score_balanced", "score_value",
       "symbol", "code", "name", "industry"}
)


def _rule_flags(req: ScreeningRequest) -> Dict[str, Any]:
    return {
        "exclude_st": req.exclude_st,
        "exclude_suspended": req.exclude_suspended,
        "exclude_new_days": req.exclude_new_days,
    }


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


async def _screen_conditions(req: ScreeningRequest, node, order, universe) -> dict:
    """自定义条件按全量命中集排序后分页，保持同一时点与筛选范围。"""
    limit = req.limit or 50
    score_style = req.score_style or None
    if score_style is not None:
        StrategyService.validate_score_style(score_style)

    enhanced_svc = get_enhanced_screening_service()
    query_kwargs = dict(
        conditions=node,
        market=req.market,
        date=req.date,
        adj=req.adj,
        order_by=order,
        use_database_optimization=req.use_database_optimization,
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
    result.update(limit=limit, offset=req.offset)
    if score_style is not None:
        result["score_style"] = score_style
    return result


async def execute_screening(req: ScreeningRequest, *, user_id: Optional[str]) -> Dict[str, Any]:
    """执行同一筛选契约，返回可展示的分页结果。登录用户同时保存可导出的快照。

    条件、日期、股票池及排序不合法时拒绝执行。无用户上下文的引擎直调不写记录。
    """
    if (req.strategy_id or req.score_style) and req.market.upper() != "CN":
        raise dsl.ScreeningDSLError("策略和多因子评分仅支持 CN 市场")
    universe = _validate_universe(req.universe)
    node = _normalize_conditions(req.conditions)
    order = _normalize_order_by(
        req.sort if req.sort is not None else req.order_by,
        _STRATEGY_SORT_FIELDS if req.strategy_id else ALL_DSL_FIELDS,
    )
    flags = _rule_flags(req)
    if req.strategy_id:
        result = await StrategyService().run_strategy(
            req.strategy_id,
            extra_conditions=node,
            limit=req.limit,
            offset=req.offset,
            order_by=order,
            universe=universe,
            score_style=req.score_style,
            date=req.date,
            **flags,
        )
        result.update(optimization_used="strategy", source="factor_scores")
        result.setdefault("score_style", result["style"])
    else:
        result = await _screen_conditions(req, node, order, universe)

    run_id = None
    if user_id:
        run_id = await persist_run(
            user_id=user_id,
            kind="strategy" if req.strategy_id else "screen",
            market=req.market, date=req.date, adj=req.adj,
            conditions=node, order_by=order or [], universe=universe,
            rule_flags=flags, strategy_id=req.strategy_id,
            strategy_name=result.get("strategy_name"), score_style=result.get("score_style"),
            total=result["total"], items=result["items"],
            exclusions=result.get("exclusions"), data_status=result.get("data_status"),
            took_ms=result.get("took_ms"), optimization_used=result.get("optimization_used"),
            source=result.get("source"), as_of=result.get("as_of"),
        )
    logger.info(
        "筛选完成 market=%s date=%s strategy=%s total=%s took_ms=%s",
        req.market, req.date, req.strategy_id, result["total"], result.get("took_ms"),
    )
    payload = {
        "date": req.date, "run_id": run_id, "total": result["total"], "items": result["items"],
        "optimization_used": result.get("optimization_used"), "source": result.get("source"),
        "exclusions": result.get("exclusions"), "data_status": result.get("data_status"),
    }
    if req.strategy_id:
        payload.update(
            as_of=result["as_of"], strategy=result["strategy"],
            strategy_name=result.get("strategy_name"), style=result["style"],
        )
    else:
        payload.update(limit=result["limit"], offset=result["offset"], took_ms=result.get("took_ms"))
    if result.get("score_style") is not None:
        payload["score_style"] = result["score_style"]
    return payload
