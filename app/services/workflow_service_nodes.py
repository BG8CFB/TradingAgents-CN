"""内置服务节点处理函数：筛选、预测验证评分/审核、复盘沉淀。

每个处理函数接收 ``{params, ticker, trade_date, state}``，返回
``{"report": str, "data": Any}``；节点 slug 与 WorkflowSpec 中的 NodeSpec.slug
一致。只调用服务层公开方法，不直接访问 MongoDB 或上游数据源。
"""

from __future__ import annotations

import json
from typing import Any, Dict


class ServiceNodeInputError(ValueError):
    """业务节点缺少必要输入或有效信号。允许提示核对任务或表单，不回显输入值。"""


class ServiceNodeNoSignalError(ServiceNodeInputError):
    """已分析任务缺少可用于评分的有效方向。"""


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


async def screening_run_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """与筛选页共用请求校验、排序和落库逻辑，保留节点的输出类型。"""
    from app.services.screening.execution import ScreeningRequest, execute_screening

    params = dict(request.get("params") or {})
    params["market"] = str(params.get("market") or "CN").upper()
    if params.get("limit") is None:
        params["limit"] = 50
    req = ScreeningRequest.model_validate(params)
    user_id = params.get("user_id")
    result = await execute_screening(req, user_id=str(user_id) if user_id else None)
    kind = "strategy" if req.strategy_id else "conditions"
    as_of = result.get("as_of") or req.date
    summary = (
        f"筛选完成，共 {result['total']} 只命中，当前显示 {len(result['items'])} 只。"
        + (f"数据截至 {as_of}。" if as_of else "")
    )
    return {"report": summary, "data": {"kind": kind, **result}}


async def verification_score_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """验证评分节点：对已分析的验证任务做真实结果对照与初步评分。"""
    params = dict(request.get("params") or {})
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        raise ServiceNodeInputError("verification-score 节点缺少 params.task_id")
    from app.services.verification_service import VerificationService

    result = await VerificationService().score_task(
        task_id,
        owner_id=params.get("owner_id"),
        expected_updated_at=params.get("expected_task_updated_at"),
    )
    if result["reason"] == "no_signal" and result["task_status"] == "analyzed":
        raise ServiceNodeNoSignalError("验证任务缺少有效方向信号，无法评分")
    summary = "验证评分完成" if result["scored"] else "本次未重新评分"
    return {"report": f"{summary}: task_id={task_id}\n{_json_text(result)}", "data": result}


async def verification_review_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """验证人工审核节点：提交审核结论（verdict/reason/归因）。"""
    params = dict(request.get("params") or {})
    task_id = str(params.get("task_id") or "").strip()
    if not task_id:
        raise ServiceNodeInputError("verification-review 节点缺少 params.task_id")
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
        raise ServiceNodeInputError("verification-review 节点缺少 params.review 或审核字段")
    from app.services.verification_service import VerificationService

    if params.get("expected_task_updated_at") is not None:
        review = {**review, "review_status": "pending"}
    result = await VerificationService().review_task(
        task_id,
        review,
        reviewer=str(params.get("reviewer") or ""),
        owner_id=params.get("owner_id"),
        expected_updated_at=params.get("expected_task_updated_at"),
    )
    return {"report": f"验证审核已提交: task_id={task_id}\n{_json_text(result)}", "data": result}


async def review_create_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """复盘草稿节点：从验证任务生成（或手动创建）复盘记录。"""
    params = dict(request.get("params") or {})
    from app.services.review_service import ReviewService

    svc = ReviewService()
    payload = dict(params["payload"]) if isinstance(params.get("payload"), dict) else dict(params)
    payload.pop("actor", None)
    record = await svc.create_review_record(payload, actor=params.get("actor"))
    return {"report": f"复盘记录已生成: record_id={record.get('record_id')}\n{_json_text(record)}", "data": record}


async def review_promote_handler(request: Dict[str, Any]) -> Dict[str, Any]:
    """复盘沉淀节点：把复盘记录晋升为待审核知识条目。"""
    params = dict(request.get("params") or {})
    # 注册表兼容带空白的旧标识。已创建草稿时不得回退到请求中的其他 record_id。
    results = request.get("service_results") or {}
    created = next((value for key, value in reversed(results.items()) if key.strip() == "review-create"), None)
    source = created if isinstance(created, dict) else params
    record_id = str(source.get("record_id") or "").strip()
    if not record_id:
        raise ServiceNodeInputError("review-promote 节点缺少 record_id")
    from app.services.review_service import ReviewService

    # 组合流程的 payload 属于上游复盘草稿，不能把其中的字段当作用户选定的晋升参数。
    payload = params.get("promotion")
    if payload is None and created is None and isinstance(params.get("payload"), dict):
        payload = params["payload"]
    if payload is None:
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
