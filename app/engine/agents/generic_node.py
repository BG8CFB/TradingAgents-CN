"""通用智能体节点执行器（任意 agent_specs 条目的单节点执行路径）。

按节点类型物化：用户自定义的 single 节点（judge/debater/trader/summarizer/
terminal 或节点类型注册表登记的自定义类型）与单人分析师节点：
- 从 agent_specs 读取 roleDefinition 与 template_inputs（store.get_agent_spec）
- 渲染工作流声明的输入槽（state["_stage_inputs"]；roleDefinition 含
  ``{{inputs.槽名}}`` 占位符时按契约渲染，否则作为上游输入消息注入）
- 执行 LLM 会话：经 run_node_turn 挂 submit_report 工具（schema 按 node.type
  由 submission.build_params_schema 构建）并走 finalize_submission
- 写回节点声明的 report_keys（含黑板 reports 与主键顶层值）；terminal 节点
  额外写 workflow terminal.decision_field 与 final_decision_signal
- tools_enabled：None = 按类型默认（analyst 开、其余关）；False 禁全部工具
  （仅保留 submit_report）；True 按 agent_specs 装配可调用工具集

驱动方式与 debaters/generic.py、stage_2/trader.py 对齐：真实 LLM 客户端
会话循环 + submit_report 提交协议；无 mock。
"""

import json
import logging
from dataclasses import replace
from typing import Any, Dict, List, Optional

from app.engine.orchestrator.invoker import empty_response_reason, run_node_turn
from app.engine.orchestrator.workflow.inputs import (
    extract_placeholders,
    format_report_bundle,
    missing_value,
    render_template,
)
from app.engine.orchestrator.workflow.plan import PlannedNode
from app.engine.orchestrator.workflow.spec import InputSlot
from app.llm.core.types import Message, Role

logger = logging.getLogger("orchestrator.generic_node")

# 期限锚点角色映射（注册档位不支持的节点类型不注入）
_HORIZON_ROLES = {
    "analyst": "analyst",
    "debater": "debater",
    "judge": "judge",
    "terminal": "terminal",
    "trader": "trader",
}

_DEFAULT_TASK_TEMPLATE = "请完成节点「{display}」的任务，输出完整报告并调用 submit_report 提交。"


def _load_agent_spec(slug: str) -> Optional[Dict[str, Any]]:
    from app.engine.orchestrator.workflow import store

    return store.get_agent_spec(slug)


def _load_slots(template_inputs: Optional[List[dict]]) -> Dict[str, InputSlot]:
    """agent_specs.template_inputs 条目列表 → {slot: InputSlot}（非法条目跳过）"""
    slots: Dict[str, InputSlot] = {}
    for entry in template_inputs or []:
        if not isinstance(entry, dict):
            continue
        try:
            slot = InputSlot.model_validate(entry)
        except Exception:  # noqa: BLE001 - 契约条目损坏不阻断执行
            continue
        slots[slot.slot] = slot
    return slots


def _format_slot_value(slot: str, value: Any, slots: Dict[str, InputSlot]) -> str:
    if value is None:
        return missing_value(slots.get(slot))
    if isinstance(value, dict):
        if value and all(isinstance(v, str) for v in value.values()):
            return format_report_bundle(value)
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _compose_inputs_message(stage_inputs: Dict[str, Any], slots: Dict[str, InputSlot]) -> str:
    """阶段输入槽 → 上游输入消息（XML 边界包裹；无槽返回空串）"""
    parts: List[str] = []
    for slot, value in stage_inputs.items():
        text = _format_slot_value(slot, value, slots)
        parts.append(f'<input name="{slot}">\n{text}\n</input>')
    if not parts:
        return ""
    return "=== 上游输入 ===\n" + "\n\n".join(parts)


async def _build_context_prefix(ticker: str, trade_date: str) -> str:
    """环境上下文 KV 前缀（公司名解析失败回落代码；不阻断节点执行）"""
    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(ticker)
        from app.engine.agents.utils.agent_config import resolve_company_name

        company_name = await resolve_company_name(ticker, market_info, trade_date)
        from app.engine.prompts.builder import context_prefix

        prefix = context_prefix(ticker, company_name, market_info["currency_name"])
        return prefix + f"分析日期：{trade_date}\n"
    except Exception as e:  # noqa: BLE001 - 环境信息构建失败走最小前缀
        logger.warning(f"⚠️ [generic-node] 环境上下文构建失败，使用最小前缀: {e}")
        return f"股票代码：{ticker}\n分析日期：{trade_date}\n"


def _horizon_anchor(horizon: Optional[str], node_type: str) -> str:
    role = _HORIZON_ROLES.get(node_type)
    if not role:
        return ""
    from app.engine.prompts.horizon import build_horizon_anchor

    return build_horizon_anchor(horizon, role=role)  # type: ignore[arg-type]


def is_historical_node_state(state: Any) -> bool:
    """按节点自身 state 判定历史分析：显式 ``_historical_mode`` 或基准日早于上海今天。

    标记只对当前任务生效，避免不同日期的分析共享工具配置。
    """
    if not isinstance(state, dict):
        return False
    if state.get("_historical_mode"):
        return True
    from app.engine.tools.common.date_window import is_historical_analysis

    return is_historical_analysis(state.get("trade_date"), None)


def build_tools_for_agent(
    slug: str,
    toolkit: Any = None,
    mcp_tools: Optional[List[Any]] = None,
    state: Optional[Dict[str, Any]] = None,
) -> List[Any]:
    """按 agent_specs 条目的 skills/mcp_tools 声明装配可调用工具（失败降级为空表）。

    普通模式与 build_analyst_specs 的工具集口径一致：skills 入口 + 确定性计算工具 +
    （启用 MCP 时）过滤后的 MCP 工具。数据预注入工具仅分析师批量路径装配。
    历史模式（由节点 state 判定）仅装配本地 calc_tool_defs；框架的 submit_report
    由 run_node_turn 另行挂载，外部 skill 入口、MCP 与其他脚本入口一律不装配。
    """
    agent_spec = _load_agent_spec(slug)
    if not agent_spec:
        return []
    try:
        from app.engine.tools.builtin.calc import calc_tool_defs

        if is_historical_node_state(state):
            logger.info(f"🕰️ [historical] 节点 {slug} 历史模式：仅装配本地计算工具")
            return list(calc_tool_defs())

        from app.engine.tools.builtin.registry import get_all_callable_specs, get_skill_entry_specs
        from app.llm.tools.wrappers import func_to_tooldef

        configured_skills = agent_spec.get("skills") or []
        entries = get_skill_entry_specs(configured_skills) if configured_skills else get_all_callable_specs()
        tools: List[Any] = [
            func_to_tooldef(s.fn, name=s.tool_id, description=s.description) for s in entries
        ]
        tools.extend(calc_tool_defs())
        enable_mcp = bool(getattr(toolkit, "enable_mcp", False))
        if isinstance(toolkit, dict):
            enable_mcp = bool(toolkit.get("enable_mcp", False))
        if enable_mcp and mcp_tools:
            configured_mcp = agent_spec.get("mcp_tools") or []
            if configured_mcp:
                allowed = set(configured_mcp)
                tools.extend(t for t in mcp_tools if getattr(t, "name", "") in allowed)
            else:
                tools.extend(mcp_tools)
        return tools
    except Exception as e:  # noqa: BLE001 - 工具装配失败不阻断会话（仅无额外工具）
        logger.warning(f"⚠️ [generic-node] 工具装配失败（{slug}）: {e}")
        return []


def create_generic_node(
    llm,
    *,
    node: PlannedNode,
    phase: str,
    terminal_field: str = "",
    horizon: Optional[str] = None,
    toolkit: Any = None,
    mcp_tools: Optional[List[Any]] = None,
    max_tool_calls: int = 12,
    event_sink: Optional[Any] = None,
):
    """创建通用单节点执行函数（任意 agent_specs 条目按 node.type 物化）。"""
    display = node.node_name or node.slug
    node_type = node.kind.value if hasattr(node.kind, "value") else str(node.kind)
    is_terminal = bool(node.terminal)
    schema_type = "terminal" if (is_terminal and node_type == "judge") else node_type
    report_keys = tuple(node.report_keys or ((node.report_key,) if node.report_key else ()))
    primary_report_key = node.report_key or (report_keys[0] if report_keys else "")
    if not primary_report_key:
        report_keys = ()

    async def generic_node(state) -> Dict[str, Any]:
        logger.debug(f"🧩 [DEBUG] ===== 通用节点 {display} 开始 =====")

        def _fallback_update(content: str) -> Dict[str, Any]:
            update: Dict[str, Any] = {}
            if report_keys:
                update["reports"] = {rk: content for rk in report_keys}
                if primary_report_key:
                    update[primary_report_key] = content
            if is_terminal and terminal_field:
                update[terminal_field] = content
            return update

        try:
            agent_spec = _load_agent_spec(node.slug)
            if not agent_spec:
                error_msg = f"❌ 未找到 {node.slug} 智能体配置，请检查 agent_specs 智能体库（DB）。"
                logger.warning(error_msg)
                raise ValueError(error_msg)

            role_definition = agent_spec.get("roleDefinition") or ""
            slots = _load_slots(agent_spec.get("template_inputs"))
            stage_inputs = state.get("_stage_inputs") or {}

            # roleDefinition 含有 {{inputs.槽名}} 占位符时按声明插槽渲染
            if extract_placeholders(role_definition):
                role_definition = render_template(role_definition, stage_inputs, slots)

            ticker = state.get("company_of_interest", "Unknown")
            trade_date = state.get("trade_date", "")
            context_prefix = await _build_context_prefix(ticker, trade_date)
            # 终态 judge 使用带 action 的 terminal 提交契约，普通裁决仅提交正文。
            anchor = _horizon_anchor(horizon, schema_type)
            system = context_prefix + "\n\n" + role_definition + anchor

            inputs_message = _compose_inputs_message(stage_inputs, slots)
            history: List[Message] = []
            if inputs_message:
                history.append(Message(role=Role.USER, content=inputs_message))
            task_message = _DEFAULT_TASK_TEMPLATE.format(display=display)
            if trade_date:
                task_message += f"\n分析日期：{trade_date}"

            enable_tools = node.tools_enabled if node.tools_enabled is not None else False
            extra_tools = (
                build_tools_for_agent(node.slug, toolkit, mcp_tools, state=state) if enable_tools else []
            )
            eff_sink = state.get("_event_sink")
            if eff_sink is None:
                eff_sink = event_sink

            submission = await run_node_turn(
                llm,
                history,
                task_message,
                system=system,
                node_type=schema_type,
                report_key=primary_report_key,
                state=state,
                task_id=state.get("task_id") or "",
                agent_key=node.event_key or node.slug,
                phase=phase or state.get("_phase", "") or "single",
                user_id=state.get("user_id") or "",
                event_sink=eff_sink,
                display_name=display,
                tools=extra_tools,
                max_turns=max(2, int(max_tool_calls)) if extra_tools else 2,
            )
            content = submission.content
            if not content.strip():
                content = f"⚠️ {display}未能生成有效报告（{empty_response_reason(submission.stop_reason)}）。"
                logger.warning(f"🧩 [{display}] 空响应（stop_reason={submission.stop_reason or 'unknown'}），使用占位文本")

            update: Dict[str, Any] = {
                "messages": [Message(role=Role.ASSISTANT, content=content)],
            }
            if report_keys:
                update["reports"] = {rk: content for rk in report_keys}
                if primary_report_key:
                    update[primary_report_key] = content
            if is_terminal and terminal_field:
                update[terminal_field] = content
                # 终端结构化决策字段 → 信号提取一手来源（与 generic_judge 同槽口径）
                if submission.fields:
                    update["final_decision_signal"] = dict(submission.fields)
            elif node_type == "trader" and submission.fields:
                update["trader_decision_signal"] = dict(submission.fields)
            return update

        except Exception:
            logger.error(f"🧩 [{display}] 节点执行异常，降级返回以保持流程继续", exc_info=True)
            fallback_content = f"⚠️ {display}节点执行异常，未能生成有效报告。"
            return _fallback_update(fallback_content)

    return generic_node


async def _build_analyst_spec(
    slug: str, toolkit: Any, mcp_tools, max_tool_calls: int, horizon: Optional[str], *, historical: bool = False
):
    """单节点分析师的 AnalystSpec：优先复用 build_analyst_specs 完整装配。"""
    from app.engine.orchestrator.agents import AnalystSpec, build_analyst_specs

    try:
        specs = await build_analyst_specs(
            [slug],
            toolkit,
            max_tool_calls=max_tool_calls,
            mcp_tools=mcp_tools,
            enable_subagent=False,
            horizon=horizon,
            historical=historical,
        )
        return next(iter(specs.values()))
    except Exception as e:  # noqa: BLE001 - phase1 索引未命中时按 agent_specs 条目最小装配
        logger.warning(f"⚠️ [generic-node] build_analyst_specs 未装配到 {slug}（{e}），改用 agent_specs 最小装配")
        agent_spec = _load_agent_spec(slug)
        if not agent_spec:
            raise ValueError(f"❌ 未找到 {slug} 智能体配置，请检查 agent_specs 智能体库（DB）。") from e
        internal_key = slug.replace("-analyst", "").replace("-", "_")
        return AnalystSpec(
            internal_key=internal_key,
            name=agent_spec.get("name") or slug,
            system_prompt=agent_spec.get("roleDefinition") or "",
            max_tool_calls=max_tool_calls,
        )


def create_analyst_single_node(
    llm,
    *,
    node: PlannedNode,
    phase: str = "analysts",
    horizon: Optional[str] = None,
    toolkit: Any = None,
    mcp_tools: Optional[List[Any]] = None,
    max_tool_calls: int = 12,
    event_sink: Optional[Any] = None,
):
    """创建 type=analyst 的单节点执行函数（复用分析师工具装配与 run_analyst）。

    tools_enabled=False 时剥离预注入/可调用工具（仅保留 submit_report）；
    None/True 保持分析师默认工具能力（数据预注入 + skills/MCP/计算工具）。
    """
    display = node.node_name or node.slug

    async def analyst_node(state) -> Dict[str, Any]:
        try:
            from app.engine.orchestrator.agents import run_analyst

            spec = await _build_analyst_spec(
                node.slug, toolkit, mcp_tools, max_tool_calls, horizon, historical=is_historical_node_state(state)
            )
            if node.tools_enabled is False:
                spec = replace(
                    spec,
                    inject_specs=[],
                    unavailable_tool_ids=[],
                    callable_tools=[],
                    enable_skill_listing=False,
                    enable_subagent=False,
                )
            eff_sink = state.get("_event_sink")
            if eff_sink is None:
                eff_sink = event_sink
            stage_inputs = state.get("_stage_inputs") or None
            report_key = node.report_key or (node.report_keys[0] if node.report_keys else "")
            update = await run_analyst(
                spec,
                llm,
                state,
                event_sink=eff_sink,
                event_key=node.event_key or node.slug,
                phase=phase or state.get("_phase", "") or "analysts",
                report_key=report_key or None,
                stage_inputs=stage_inputs,
            )
            return update
        except Exception:
            logger.error(f"🧩 [{display}] 分析师单节点执行异常，降级返回以保持流程继续", exc_info=True)
            report_key = node.report_key or (node.report_keys[0] if node.report_keys else "")
            content = f"⚠️ {display}节点执行异常，未能生成有效报告。"
            update: Dict[str, Any] = {"messages": [Message(role=Role.ASSISTANT, content=content)]}
            if report_key:
                update["reports"] = {rk: content for rk in (node.report_keys or (report_key,))}
                update[report_key] = content
            return update

    return analyst_node
