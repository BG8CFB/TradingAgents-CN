"""服务型工作流执行器：按 WorkflowSpec 运行纯 service 节点流程（不调用 LLM）。

供管理 API ``POST /api/workflows/{slug}/run`` 使用；只允许包含 service 节点
的工作流，分析类/LLM 工作流走分析任务入口。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict

from app.engine.orchestrator.pipeline import PipelineDeps
from app.engine.orchestrator.state import create_initial_state
from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.executor import run_compiled
from app.engine.orchestrator.workflow.loader import load_workflow_by_slug
from app.engine.orchestrator.workflow.spec import CompileParams


class ServiceWorkflowError(ValueError):
    """工作流不是纯 service 流程或未启用。"""


async def run_service_workflow(
    slug: str, service_params: Dict[str, Any] | None = None, *, ticker: str = "", trade_date: str = ""
) -> Dict[str, Any]:
    """加载并执行 service 节点工作流，返回 reports 与各节点结构化结果。"""
    spec, spec_hash = load_workflow_by_slug(slug)
    if not spec.enabled:
        raise ServiceWorkflowError(f"工作流 {slug} 已停用")
    non_service = [n.slug for n in spec.nodes if n.type.value != "service"]
    if non_service:
        raise ServiceWorkflowError(
            f"工作流 {slug} 含非 service 节点 {non_service}，请通过分析任务入口执行"
        )
    plan = compile_workflow(spec, CompileParams(), spec_hash=spec_hash)
    deps = PipelineDeps(
        analyst_client=None,
        debate_client=None,
        toolkit=None,
        config={"service_params": dict(service_params or {})},
    )
    state = create_initial_state(ticker or "", trade_date or date.today().isoformat())
    await run_compiled(plan, deps, state, event_sink=None, mcp_tools=[], node_timings={})
    return {
        "workflow_slug": slug,
        "spec_hash": spec_hash,
        "reports": state.get("reports") or {},
        "service_results": state.get("service_results") or {},
    }
