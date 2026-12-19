"""内置服务节点处理函数：筛选、预测验证评分/审核、复盘沉淀。

每个处理函数接收 ``{params, ticker, trade_date, state}``，返回
``{"report": str, "data": Any}``；节点 slug 与 WorkflowSpec 中的 NodeSpec.slug
一致。只调用服务层公开方法，不直接访问 MongoDB 或上游数据源。
"""

from __future__ import annotations

import json
from typing import Any, Dict


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


async def screening_run_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """筛选执行节点：strategy_id 走策略模板，否则走条件 DSL。"""
    params = dict(request.get("params") or {})
    market = str(params.get("market") or "CN").upper()
    limit = int(params.get("limit") or 50)
    offset = int(params.get("offset") or 0)
    conditions = params.get("conditions")
    order_by = params.get("sort") or params.get("order_by")
    exclude_st = bool(params.get("exclude_st", True))
    exclude_suspended = bool(params.get("exclude_suspended", True))
    exclude_new_days = int(params.get("exclude_new_days", 60))
    universe = params.get("universe")

    strategy_id = params.get("strategy_id")
    if strategy_id:
        from app.services.screening.strategy_service import StrategyService

        result = await StrategyService().run_strategy(
            str(strategy_id),
            extra_conditions=conditions,
            limit=limit,
            offset=offset,
            order_by=order_by,
            exclude_st=exclude_st,
            exclude_suspended=exclude_suspended,
            exclude_new_days=exclude_new_days,
            universe=universe,
            score_style=params.get("score_style"),
            date=params.get("date"),
        )
        kind = "strategy"
    else:
        from app.services.enhanced_screening_service import get_enhanced_screening_service

        result = await get_enhanced_screening_service().screen_stocks(
            conditions=conditions,
            market=market,
            date=params.get("date"),
            adj=str(params.get("adj") or "qfq"),
            limit=limit,
            offset=offset,
            order_by=order_by,
            use_database_optimization=bool(params.get("use_database_optimization", True)),
            exclude_st=exclude_st,
            exclude_suspended=exclude_suspended,
            exclude_new_days=exclude_new_days,
            universe=universe,
        )
        kind = "conditions"

    run_id = None
    user_id = params.get("user_id")
    if user_id:
        from app.services.screening.run_service import persist_run

        items = result.get("items") or []
        run_id = await persist_run(
            user_id=str(user_id),
            kind=kind,
            market=market,
            date=params.get("date"),
            adj=str(params.get("adj") or "qfq"),
            conditions=conditions,
            order_by=order_by or [],
            universe=universe,
            rule_flags={},
            strategy_id=strategy_id,
            strategy_name=result.get("strategy_name"),
            score_style=result.get("score_style"),
            total=int(result.get("total") or len(items)),
            items=items,
            exclusions=result.get("exclusions"),
            data_status=result.get("data_status"),
            optimization_used=result.get("optimization_used"),
            source=result.get("source"),
        )

    data = {"kind": kind, "run_id": run_id, **result}
    summary = (
        f"筛选完成（{kind}）：共 {data.get('total', len(data.get('items') or []))} 只命中"
        f"；market={market}；limit={limit}；offset={offset}"
        + (f"；run_id={run_id}" if run_id else "")
    )
    return {"report": summary, "data": data}


async def verification_score_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """验证评分节点：对已分析的验证任务做真实结果对照与初步评分。"""
    params = dict(request.get("params") or {})
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("verification-score 节点缺少 params.task_id")
    from app.services.verification_service import VerificationService

    result = await VerificationService().score_task(
        task_id, owner_id=params.get("owner_id")
    )
    return {"report": f"验证评分完成: task_id={task_id}\n{_json_text(result)}", "data": result}


async def verification_review_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """验证人工审核节点：提交审核结论（verdict/reason/归因）。"""
    params = dict(request.get("params") or {})
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("verification-review 节点缺少 params.task_id")
    review = params.get("review") if isinstance(params.get("review"), dict) else {
        k: params[k]
        for k in (
            "verdict",
            "reason",
            "controllable_factors",
            "uncontrollable_factors",
            "review_status",
        )
        if k in params
    }
    if not review:
        raise ValueError("verification-review 节点缺少 params.review 或审核字段")
    from app.services.verification_service import VerificationService

    result = await VerificationService().review_task(
        task_id,
        review,
        reviewer=str(params.get("reviewer") or ""),
        owner_id=params.get("owner_id"),
    )
    return {"report": f"验证审核已提交: task_id={task_id}\n{_json_text(result)}", "data": result}


async def review_create_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """复盘草稿节点：从验证任务生成（或手动创建）复盘记录。"""
    params = dict(request.get("params") or {})
    from app.services.review_service import ReviewService

    svc = ReviewService()
    payload = params.get("payload") if isinstance(params.get("payload"), dict) else dict(params)
    payload.pop("actor", None)
    record = await svc.create_review_record(payload, actor=params.get("actor"))
    return {"report": f"复盘记录已生成: record_id={record.get('record_id')}\n{_json_text(record)}", "data": record}


async def review_promote_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """复盘沉淀节点：把复盘记录晋升为待审核知识条目。"""
    params = dict(request.get("params") or {})
    record_id = str(params.get("record_id") or "").strip()
    if not record_id:
        for result in (request.get("service_results") or {}).values():
            if isinstance(result, dict) and result.get("record_id"):
                record_id = str(result["record_id"]).strip()
                break
    if not record_id:
        raise ValueError("review-promote 节点缺少 params.record_id（且上游无 record_id）")
    from app.services.review_service import ReviewService

    payload = params.get("payload") if isinstance(params.get("payload"), dict) else None
    if payload is None and any(k in params for k in ("lesson", "category", "tags")):
        payload = {k: params[k] for k in ("lesson", "category", "tags") if k in params}
    result = await ReviewService().promote(record_id, payload, actor=params.get("actor"))
    return {"report": f"复盘已晋升知识条目: record_id={record_id}\n{_json_text(result)}", "data": result}


BUILTIN_SERVICE_HANDLERS = {
    "screening-run": screening_run_handler,
    "verification-score": verification_score_handler,
    "verification-review": verification_review_handler,
    "review-create": review_create_handler,
    "review-promote": review_promote_handler,
}
