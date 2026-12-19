"""服务型工作流执行器：按 WorkflowSpec 运行纯 service 节点流程（不调用 LLM）。

供管理 API ``POST /api/workflows/{slug}/run`` 使用；只允许包含 service 节点
的工作流，分析类/LLM 工作流走分析任务入口。

运行记录：纯 service、已启用且编译成功后才创建 `workflow_service_runs` 记录；
业务节点全部产出结果才标记 completed，异常/取消分别标记 failed/cancelled
后重抛。运行记录不包含原始参数、报告正文或异常详情，当前请求可直接读取结果。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Dict, List, Optional

from app.engine.orchestrator.pipeline import PipelineDeps
from app.engine.orchestrator.state import create_initial_state
from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.executor import run_compiled
from app.engine.orchestrator.workflow.loader import load_workflow_by_slug
from app.engine.orchestrator.workflow.plan import CompiledPlan, PlannedSingle
from app.engine.orchestrator.workflow.spec import CompileParams
from app.services.workflow_run_service import create_service_run, mark_service_run_finished

logger = logging.getLogger(__name__)


class ServiceWorkflowError(ValueError):
    """工作流未启用或执行计划不满足业务运行约束。"""


class WorkflowRevisionConflict(ServiceWorkflowError):
    """用户预览与执行之间工作流定义已变化，不能启动运行。"""


class VerificationOrderError(ServiceWorkflowError):
    """复核之后存在会复用失效版本的评分或复核节点。"""


def planned_service_slugs(plan: CompiledPlan) -> List[str]:
    """预览与执行共用的无写入检查，按执行顺序返回编译计划的业务节点标识。

    非业务计划抛出 ServiceWorkflowError，复核顺序冲突抛出 VerificationOrderError。
    """
    slugs: List[str] = []
    reviewed = False
    for stage in plan.stages:
        if not isinstance(stage, PlannedSingle) or stage.node.kind.value != "service":
            raise ServiceWorkflowError(f"工作流 {plan.workflow_slug} 不是纯 service 流程，请通过分析任务入口执行")
        # 处理器注册表去掉首尾空格匹配，执行结果仍按原规格的标识保存。
        handler_slug = stage.node.slug.strip()
        # 同一次运行共用 task_id 与预览版本。复核一旦提交，后续验证节点无法再使用该版本。
        if reviewed and handler_slug in {"verification-score", "verification-review"}:
            raise VerificationOrderError("复核会更新任务版本，请将评分放在复核之前，并且只保留一次复核")
        if handler_slug == "verification-review":
            reviewed = True
        slugs.append(stage.node.slug)
    return slugs


async def _mark_finished(run_id: str, status: str, *, suppress_errors: bool) -> None:
    """更新运行终态；异常路径抑制落库错误，避免覆盖待重抛的原始异常。"""
    try:
        await mark_service_run_finished(run_id, status)
    except Exception:  # noqa: BLE001
        if not suppress_errors:
            raise
        logger.exception("❌ [workflow_runner] 更新服务运行终态失败: task_id=%s status=%s", run_id, status)


async def run_service_workflow(
    slug: str,
    service_params: Dict[str, Any] | None = None,
    *,
    ticker: str = "",
    trade_date: str = "",
    user_id: Optional[str] = None,
    actor: Optional[str] = None,
    owner_id: Optional[str] = None,
    reviewer: Optional[str] = None,
    is_admin: bool = False,
    expected_spec_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """加载并执行 service 节点工作流，返回 reports 与各节点结构化结果。

    身份参数由服务端登录上下文派生；提供时覆盖 service_params 中同名键，
    防止客户端伪造 user_id/actor/owner_id/reviewer。未提供时保持旧直调兼容。
    """
    spec, spec_hash = load_workflow_by_slug(slug)
    if expected_spec_hash is not None and expected_spec_hash != spec_hash:
        raise WorkflowRevisionConflict("工作流已更新，请重新打开并检查执行参数")
    if not spec.enabled:
        raise ServiceWorkflowError(f"工作流 {slug} 已停用")
    plan = compile_workflow(spec, CompileParams(), spec_hash=spec_hash)
    planned_slugs = planned_service_slugs(plan)

    effective_params = dict(service_params or {})
    effective_params.pop("is_admin", None)
    identity = {
        "user_id": user_id,
        "actor": actor,
        "owner_id": None if is_admin else (owner_id or user_id),
        "reviewer": reviewer,
    }
    for key, value in identity.items():
        if user_id is not None or value is not None:
            effective_params[key] = value

    run_id = await create_service_run(
        slug,
        spec_hash,
        user_id=user_id,
        actor=actor,
        owner_id=owner_id,
        reviewer=reviewer,
        ticker=ticker,
    )
    deps = PipelineDeps(
        analyst_client=None,
        debate_client=None,
        toolkit=None,
        config={"service_params": effective_params},
    )
    state = create_initial_state(
        ticker or "",
        trade_date or date.today().isoformat(),
        task_id=run_id,
        user_id=user_id or "",
    )
    try:
        await run_compiled(plan, deps, state, event_sink=None, mcp_tools=[], node_timings={})
        # run_compiled 对非关键节点会吞掉异常只记录 error；必须核对计划内节点都产出结果
        completed = state.get("service_results") or {}
        if any(node_slug not in completed for node_slug in planned_slugs):
            raise RuntimeError("服务节点未全部完成")
    except asyncio.CancelledError:
        await _mark_finished(run_id, "cancelled", suppress_errors=True)
        raise
    except Exception:
        await _mark_finished(run_id, "failed", suppress_errors=True)
        raise
    await _mark_finished(run_id, "completed", suppress_errors=False)
    return {
        "workflow_slug": slug,
        "spec_hash": spec_hash,
        "run_id": run_id,
        "reports": state.get("reports") or {},
        "service_results": state.get("service_results") or {},
    }
