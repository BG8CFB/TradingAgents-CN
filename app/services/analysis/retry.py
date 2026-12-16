"""失败/取消分析任务的重试：从持久化的任务档案重建原始分析请求。

重试不是原地复活旧任务（旧任务状态与事件保留审计），而是用原任务的股票、工作流与
参数快照创建一个新任务重新执行；仅 failed / cancelled 状态允许重试。
"""

from typing import Any, Dict

from app.models.analysis import AnalysisParameters, SingleAnalysisRequest

RETRYABLE_STATUSES = {"failed", "cancelled"}


class RetryNotAllowedError(ValueError):
    """任务当前状态不允许重试（或缺少重建请求所需字段）。"""


async def build_retry_request(task_id: str, user: Dict[str, Any]) -> SingleAnalysisRequest:
    """按任务归属校验并重建 SingleAnalysisRequest。

    Raises:
        LookupError: 任务不存在或无权访问。
        RetryNotAllowedError: 状态不可重试或原任务档案缺少股票代码。
    """
    from app.services.analysis import get_analysis_service

    service = get_analysis_service()
    user_id = None if user.get("is_admin") else user.get("id")
    overview = await service.get_task_overview(task_id, user_id=user_id)
    if not overview:
        raise LookupError("任务不存在")

    status = overview.get("status")
    if status not in RETRYABLE_STATUSES:
        raise RetryNotAllowedError(f"仅失败或已取消的任务可以重试（当前状态: {status}）")

    symbol = overview.get("symbol") or overview.get("stock_code")
    if not symbol:
        raise RetryNotAllowedError("原任务缺少股票代码，无法重试")

    raw_params = dict(overview.get("parameters") or {})
    workflow_slug = raw_params.pop("workflow_slug", None)
    params = AnalysisParameters(**raw_params)
    return SingleAnalysisRequest(symbol=symbol, workflow_slug=workflow_slug, parameters=params)
