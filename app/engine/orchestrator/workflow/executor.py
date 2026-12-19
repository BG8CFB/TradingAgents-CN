"""Workflow 执行器：按 CompiledPlan 有序遍历阶段（编排与机制分离）。

等价性约束（golden 基线锁定，见 tests/engine/workflow/）：
- 本模块改的是「遍历什么」（plan 驱动），执行机制全部沿用 pipeline 模块级函数：
  顺序合并/辩论 barrier 合并/失败记录/report_ready diff 发射均 import 自 pipeline
- 闭包机制（_execute_node 重试/事件/计时、_run_debate_round 公平 barrier、
  _run_analyst 降级）与旧 run_pipeline 内实现逐行等价
- 内置 9 节点工厂绑定表（slug → 工厂）是 P2 内置工作流的 materialize 实现；
  P5 自定义节点类型在此扩展注册
"""

import asyncio
import time
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Tuple

import logging

from .. import registry
from ..state import make_generic_report_content
from ..pipeline import (
    PipelineDeps,
    _emit_report_ready,
    _merge_debate_updates,
    _merge_state_update,
    _record_error,
    interpolate_percent,
)
from .compiler import REPORT_VIEWS
from .debate import BUILTIN_DEBATE_SIDE_KEYS, DebateGroup, DebateNodeBinding
from .node_types import (
    ROLE_DEBATE_JUDGE,
    ROLE_DEBATE_SIDE,
    ROLE_SINGLE,
    NodeMaterializeContext,
    get_node_type,
)
from .plan import (
    MEMORY_SLOT_FIELDS,
    CompiledPlan,
    PlannedBatch,
    PlannedBatchMember,
    PlannedDebate,
    PlannedNode,
    PlannedSingle,
)

logger = logging.getLogger("orchestrator.pipeline")

# 辩论侧 state 轮次键（slug → rounds[idx] 内的 side key）：
# 权威表在 debate.py（compiler 推导反思声明共用）；自定义辩手无条目 →
# side_key = slug 本身（无歧义，报告视图按 side_key 派生）
_DEBATE_SIDE_KEYS = BUILTIN_DEBATE_SIDE_KEYS


def _slot_memory(deps: PipelineDeps, slot: Optional[str]):
    """记忆槽位名 → deps 上的记忆实例（未知槽位/缺实例返回 None，不阻断）"""
    if not slot:
        return None
    return getattr(deps, MEMORY_SLOT_FIELDS.get(slot, ""), None)


def _debate_binding(node: PlannedNode, side_key: str = "") -> DebateNodeBinding:
    return DebateNodeBinding(
        slug=node.slug,
        node_name=node.node_name,
        event_key=node.event_key,
        report_key=node.report_key,
        side_key=side_key,
        memory=node.memory or "",
        terminal=node.terminal,
    )


def _default_materializer(node: PlannedNode, deps: PipelineDeps, context: NodeMaterializeContext):
    """自定义节点类型的默认物化：任意 agent_specs 条目走通用智能体执行器。"""
    horizon = (deps.config or {}).get("horizon")
    max_tool_calls = int((deps.config or {}).get("max_tool_calls", 12))
    if context.role == ROLE_DEBATE_SIDE:
        from app.engine.agents.debaters import create_generic_debater

        return create_generic_debater(
            deps.debate_client,
            _debate_binding(node, context.side_key),
            context.group,
            horizon=horizon,
            tools_enabled=node.tools_enabled,
            toolkit=deps.toolkit,
            mcp_tools=context.mcp_tools,
            max_tool_calls=max_tool_calls,
        )
    if context.role == ROLE_DEBATE_JUDGE:
        from app.engine.agents.debaters import create_generic_judge

        return create_generic_judge(
            deps.debate_client,
            _debate_binding(node),
            context.group,
            memory=_slot_memory(deps, node.memory),
            horizon=horizon,
            tools_enabled=node.tools_enabled,
            toolkit=deps.toolkit,
            mcp_tools=context.mcp_tools,
            max_tool_calls=max_tool_calls,
        )
    from app.engine.agents.generic_node import create_generic_node

    return create_generic_node(
        deps.debate_client,
        node=node,
        phase=context.phase or "single",
        terminal_field=context.terminal_field,
        horizon=horizon,
        toolkit=deps.toolkit,
        mcp_tools=context.mcp_tools,
        max_tool_calls=max_tool_calls,
        event_sink=context.event_sink,
    )


def _materialize_node(node: PlannedNode, deps: PipelineDeps, context: NodeMaterializeContext):
    """PlannedNode → 节点执行函数（按 node.type 查节点类型注册表取 materializer）。

    内置 9 节点的 slug → 工厂绑定收敛在内置类型 materializer 内；自定义类型通过
    register_node_type 登记 materializer，未提供时按 agent-free 默认通用执行器物化。
    """
    type_spec = get_node_type(node.kind)
    if type_spec is None:
        raise RuntimeError(
            f"节点 '{node.slug}' 的类型 '{node.kind.value if hasattr(node.kind, 'value') else node.kind}' "
            "未在节点类型注册表登记"
        )
    if type_spec.materializer is not None:
        return type_spec.materializer(node, deps, context)
    if not type_spec.agent_free:
        raise RuntimeError(f"节点类型 '{type_spec.type}' 未提供 materializer 且非 agent-free")
    return _default_materializer(node, deps, context)


def _allows_retry(node: PlannedNode) -> bool:
    """仅已注册且声明可重试的节点允许在异常时重复调用。"""
    spec = get_node_type(node.kind)
    return bool(spec and spec.retry_on_failure)


def _mark_running(sink: Any, key: str, *, accepts_messages: bool) -> bool:
    """仅具备原子入队能力的事件接收器可开通留言，兼容只记录事件的旧接口。"""
    if not callable(getattr(sink, "try_enqueue_user_message", None)):
        sink.mark_running(key)
        return False
    sink.mark_running(key, accepts_messages=accepts_messages)
    return accepts_messages


async def run_compiled(
    plan: CompiledPlan,
    deps: PipelineDeps,
    state: Dict[str, Any],
    *,
    event_sink: Optional[Any],
    mcp_tools: List,
    node_timings: Dict[str, float],
    progress_range: tuple = (0, 100),
) -> None:
    """按 plan 有序执行全部阶段（就地更新 state；异常语义/partial_state 由调用方处理）。

    config 读取（max_tool_calls / enable_subagent / debate_parallel）是执行机制参数，
    不属于拓扑，保持经 deps.config 透传（现状行为）。
    """
    config = deps.config or {}
    debate_parallel = bool(config.get("debate_parallel", True))

    completed_box = [0]
    # 进度分母：编译期计划原子数先兜底（无 batch 阶段的工作流没有运行时回填点）；
    # batch 阶段按实际装配数覆盖
    total_units_box = [plan.total_units()]
    progress_lo, progress_hi = progress_range

    def _progress_text(node_name: str) -> str:
        """节点名 → 中文进度文案（registry；无映射回退节点名）"""
        try:
            return registry.progress_text(node_name) or f"🔍 {node_name}"
        except Exception as e:  # noqa: BLE001
            logger.warning(f"⚠️ [orchestrator] 进度文案解析失败: {e}")
            return f"🔍 {node_name}"

    async def _emit_unit_done(node_name: str, phase: str, agent_key: str) -> None:
        """单元完成（含失败降级）即计数 +1 并发射结构化进度事件（completed/total/percent/step_text）"""
        if event_sink is None:
            return
        completed_box[0] += 1
        total = total_units_box[0]
        percent = interpolate_percent(completed_box[0], total, progress_lo, progress_hi)
        try:
            await event_sink.emit(
                "progress",
                agent_key=agent_key or node_name,
                phase=phase,
                completed=completed_box[0],
                total=total,
                percent=percent,
                step_text=_progress_text(node_name),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"⚠️ [orchestrator] 进度事件发射失败: {e}")

    async def _execute_node(
        node_name: str,
        node_fn,
        st: Dict[str, Any],
        event_key: str = "",
        display_name: str = "",
        critical: bool = False,
        retry_on_failure: bool = True,
        limit_key: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """执行单个节点：计时 + 事件 + 失败记录/重试 + 模型级并发限流，返回 update（不合并 state）"""
        from app.llm.limiter import alimit

        key = event_key or registry.event_key_for_node(node_name)
        start = time.time()
        if event_sink is not None:
            _mark_running(event_sink, key, accepts_messages=False)
            await event_sink.emit(
                "agent_start",
                agent_key=key,
                phase=st.get("_phase", ""),
                name=display_name or registry.display_name_for_node(node_name) or node_name,
                accepts_messages=False,
            )
        try:
            try:
                async with alimit(limit_key, limit):
                    update = await node_fn(st)
            except Exception as e:  # noqa: BLE001 - 节点异常：先记录再决定重试/上抛
                logger.error(f"❌ [orchestrator] 节点 {node_name} 异常: {e}", exc_info=True)
                if not critical or not retry_on_failure:
                    _record_error(st, node_name, str(e), start, retried=False)
                    if critical:
                        raise
                    update = {}
                else:
                    logger.warning(f"🔁 [orchestrator] 关键节点 {node_name} 失败，重试 1 次")
                    try:
                        async with alimit(limit_key, limit):
                            update = await node_fn(st)
                    except Exception as e2:  # 重试仍失败 → 记录后上抛（不再静默吞掉）
                        _record_error(st, node_name, str(e2), start, retried=True)
                        raise
        finally:
            elapsed = time.time() - start
            node_timings[node_name] = elapsed
            logger.info(f"⏱️ [{node_name}] 耗时: {elapsed:.2f}秒")
            if event_sink is not None:
                event_sink.mark_completed(key)
                await event_sink.emit("agent_end", agent_key=key, duration_ms=int(elapsed * 1000))
                # 完成驱动计数（critical 重试上抛路径同样经过 finally → 计数，不卡死）
                await _emit_unit_done(node_name, phase=st.get("_phase", ""), agent_key=key)
        return update or {}

    async def _run_node(
        node_name: str,
        node_fn,
        st: Dict[str, Any],
        event_key: str = "",
        display_name: str = "",
        critical: bool = False,
        retry_on_failure: bool = True,
        limit_key: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> None:
        """_execute_node + 顺序合并（串行路径：Trader/Judge/Manager/Summary 等）"""
        key = event_key or registry.event_key_for_node(node_name)
        update = await _execute_node(
            node_name,
            node_fn,
            st,
            event_key=event_key,
            display_name=display_name,
            critical=critical,
            retry_on_failure=retry_on_failure,
            limit_key=limit_key,
            limit=limit,
        )
        _before_reports = dict(st.get("reports") or {})  # 合并前快照（report_ready diff 依据）
        _merge_state_update(st, update or {})
        # 单份报告就绪即发（diff 本次 update 的 reports：新增或内容变化的 key）
        await _emit_report_ready(
            event_sink,
            update or {},
            agent_key=key,
            phase=st.get("_phase", ""),
            before_reports=_before_reports,
            display_name=display_name or registry.display_name_for_node(node_name) or "",
        )

    async def _run_debate_round(
        side_nodes: List[Tuple[str, str, Any]],
        st: Dict[str, Any],
        *,
        state_key: str,
        side_keys: List[str],
        report_keys: List[str],
        report_view: Callable[[Dict[str, Any], str], str],
        has_latest_speaker: bool = False,
    ) -> None:
        """同轮多方并行辩论（barrier 语义）：gather 并行执行各侧 → 全部完成后字段级合并。

        side_nodes = (node_name, event_key, 节点函数)：event_key 来自编译期
        NodeSpec（内置值与 registry 查表一致；自定义节点 registry 无条目，必须
        显式传递，否则事件流 agent_key 会回退显示名）。
        公平性保证：各侧节点只读 rounds[0:current_round_index]（完整历史轮，
        不见本轮对手），与旧串行的上下文注入逐字节一致；差异仅在执行顺序。
        """
        updates = await asyncio.gather(
            *[
                _execute_node(
                    node_name,
                    node_fn,
                    st,
                    event_key=event_key,
                    critical=False,
                    limit_key=deps.debate_limit_key,
                    limit=deps.debate_limit,
                )
                for node_name, event_key, node_fn in side_nodes
            ]
        )

        _before_reports = dict(st.get("reports") or {})
        _merge_debate_updates(
            st,
            updates,
            state_key=state_key,
            side_keys=side_keys,
            has_latest_speaker=has_latest_speaker,
        )

        # reports 统一重派生（各 update 内的派生视图只含自己本轮，不可信）+ report_ready 事件
        ds = st.get(state_key) or {}
        for (node_name, event_key, _fn), side_key, report_key in zip(side_nodes, side_keys, report_keys):
            content = report_view(ds, side_key)
            if not content:
                continue
            st.setdefault("reports", {})[report_key] = content
            await _emit_report_ready(
                event_sink,
                {"reports": {report_key: content}},
                agent_key=event_key or registry.event_key_for_node(node_name),
                phase=st.get("_phase", ""),
                before_reports=_before_reports,
                display_name=registry.display_name_for_node(node_name) or node_name,
            )

    async def _run_batch_stage(stage: PlannedBatch) -> None:
        """并行批阶段（分析师段）：装配 specs → 按成员 inputs 依赖拓扑分波执行 → 回填合并。

        无依赖成员保持并行（同一波 gather）；有依赖成员等待其依赖完成并把已完成
        成员的报告快照按 NodeRef.inputs 注入（resolve_inputs 在波开始时取值）。
        """
        from ..agents import build_analyst_specs, is_historical_analyst, run_analyst
        from .inputs import resolve_inputs
        from .spec import ALL_UPSTREAM, normalize_binding

        specs = await build_analyst_specs(
            list(stage.slugs),
            deps.toolkit,
            max_tool_calls=int(config.get("max_tool_calls", 12)),
            mcp_tools=mcp_tools,
            enable_subagent=bool(config.get("enable_subagent", False)),
            historical=bool(state.get("_historical_mode")),
            horizon=config.get("horizon"),
        )
        concurrency = max(1, int(stage.concurrency or 1))
        # 模型级并发限额（LLMConfig.max_concurrency）封顶编排并行度：灵活占位语义
        if deps.analyst_limit:
            concurrency = min(concurrency, int(deps.analyst_limit))
        semaphore = asyncio.Semaphore(concurrency)
        # 进度分母在此确定（分析师实际装配数 + 各阶段展开节点数）
        total_units_box[0] = plan.total_units(len(specs))

        def _internal_key(slug: str) -> str:
            return slug.replace("-analyst", "").replace("-", "_")

        members = stage.members or tuple(PlannedBatchMember(slug=s) for s in stage.slugs)
        slug_by_key = {}
        seen_slugs = set()
        for member in members:
            key = _internal_key(member.slug)
            if key in specs and member.slug not in seen_slugs:
                slug_by_key[member.slug] = key
                seen_slugs.add(member.slug)
        active = [m for m in members if m.slug in slug_by_key]

        # 阶段内依赖边：成员 inputs 连线键命中其他成员 report_keys
        outputs = {m.slug: set(m.report_keys) for m in active}
        deps_map: Dict[str, set] = {m.slug: set() for m in active}
        for member in active:
            if not member.inputs:
                continue
            for binding in dict(member.inputs).values():
                for key in normalize_binding(binding):
                    if key == ALL_UPSTREAM:
                        continue
                    root = key.split(".", 1)[0]
                    for other in active:
                        if other.slug == member.slug:
                            continue
                        if key in outputs[other.slug] or root in outputs[other.slug]:
                            deps_map[member.slug].add(other.slug)

        async def _run_analyst(member: PlannedBatchMember, member_inputs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            """单个分析师并行单元：事件/计时/进度 + run_analyst（失败降级）"""
            internal_key = slug_by_key[member.slug]
            spec = specs[internal_key]
            node_name = registry.format_analyst_node(internal_key)
            start = time.time()
            try:
                if event_sink is not None:
                    accepts = _mark_running(
                        event_sink,
                        internal_key,
                        accepts_messages=not is_historical_analyst(state, spec),
                    )
                    await event_sink.emit(
                        "agent_start",
                        agent_key=internal_key,
                        phase=stage.event_phase,
                        name=spec.name,
                        accepts_messages=accepts,
                    )
                from app.llm.limiter import alimit

                async with semaphore, alimit(deps.analyst_limit_key, deps.analyst_limit):
                    return await run_analyst(
                        spec,
                        deps.analyst_client,
                        state,
                        event_sink=event_sink,
                        stage_inputs=member_inputs,
                    )
            except Exception as e:  # noqa: BLE001 - run_analyst 内部已有降级，此处兜底
                logger.error(f"❌ [orchestrator] 分析师 {spec.name} 异常: {e}", exc_info=True)
                _record_error(state, node_name, str(e), start, retried=False)
                return {}
            finally:
                elapsed = time.time() - start
                node_timings[node_name] = elapsed
                logger.info(f"⏱️ [{node_name}] 耗时: {elapsed:.2f}秒")
                if event_sink is not None:
                    # 先关闭投递入口，再告知哪些消息没有加入模型上下文。未送达正文不持久化。
                    for pending in event_sink.mark_completed(internal_key) or ():
                        await event_sink.emit(
                            "user_message_dropped",
                            agent_key=internal_key,
                            phase=stage.event_phase,
                            message_id=pending.message_id,
                            reason="分析师已结束，消息未加入本次分析",
                        )
                    await event_sink.emit(
                        "agent_end",
                        agent_key=internal_key,
                        duration_ms=int(elapsed * 1000),
                    )
                    await _emit_unit_done(node_name, stage.event_phase, internal_key)

        done: set = set()
        pending = list(active)
        while pending:
            ready = [m for m in pending if deps_map[m.slug] <= done]
            if not ready:
                raise RuntimeError(
                    f"parallel_batch 阶段 '{stage.stage_id}' 成员依赖无法满足（编译期应已拦截循环依赖）"
                )
            # 波开始时快照解析各成员输入：只可见此前已完成波次的产出（不读同波并发写）
            wave_inputs = {
                m.slug: (resolve_inputs(dict(m.inputs), state) if m.inputs else None) for m in ready
            }
            wave_results = await asyncio.gather(*[_run_analyst(m, wave_inputs[m.slug]) for m in ready])
            # 按成员顺序回填合并（与旧串行执行的 state 报告顺序一致）
            for member, update in zip(ready, wave_results):
                internal_key = slug_by_key[member.slug]
                _before = dict(state.get("reports") or {})
                _merge_state_update(state, update or {})
                await _emit_report_ready(
                    event_sink,
                    update or {},
                    agent_key=internal_key,
                    phase=stage.event_phase,
                    before_reports=_before,
                )
                done.add(member.slug)
            pending = [m for m in pending if m.slug not in done]

    async def _run_debate_stage(stage: PlannedDebate) -> None:
        """辩论阶段：轮次公平发言（parallel/serial 双路径）+ judge 裁决（N 方泛化）"""
        # 与实际循环次数同步（state 初始值为硬编码默认，用于日志分母与 prompt 文案）；
        # setdefault 兼容自定义辩论组的 state_key（create_initial_state 只建两个内置键）
        state.setdefault(stage.state_key, {})["max_rounds"] = stage.rounds + 1

        side_keys = [_DEBATE_SIDE_KEYS.get(n.slug, n.slug) for n in stage.sides]
        node_names = [n.node_name for n in stage.sides]
        # 报告派生视图绑定：generic = 按 sides 元数据物化带标签视图；
        # 内置 investment/risk 视图直接取注册表（行为与旧路径一致）
        if stage.report_view == "generic":
            view_fn = make_generic_report_content(dict(zip(side_keys, node_names)))
            has_latest_speaker = False
        else:
            view_fn, has_latest_speaker = REPORT_VIEWS[stage.report_view]
        judge_decision_field = (
            plan.terminal.decision_field if (stage.judge.terminal and plan.terminal is not None) else ""
        )
        group = DebateGroup(
            state_key=stage.state_key,
            per_turn=len(side_keys),
            sides=tuple(zip(side_keys, node_names)),
            report_view=view_fn,
            event_phase=stage.event_phase,
            judge_decision_field=judge_decision_field,
        )

        side_nodes: List[Tuple[str, str, Any]] = []
        for n, sk in zip(stage.sides, side_keys):
            side_ctx = replace(
                base_context,
                group=group,
                side_key=sk,
                role=ROLE_DEBATE_SIDE,
                phase=stage.event_phase,
                terminal_field="",
            )
            side_nodes.append((n.node_name, n.event_key, _materialize_node(n, deps, side_ctx)))
        report_keys = [n.report_key for n in stage.sides]

        # 总发言 len(sides)*(rounds+1)。debate_parallel=True：同轮各方并行 + barrier
        # （上下文注入只读完整历史轮，与串行等价）；False：旧串行交替（回退保险丝）
        for _round in range(stage.rounds + 1):
            if debate_parallel:
                await _run_debate_round(
                    side_nodes,
                    state,
                    state_key=stage.state_key,
                    side_keys=side_keys,
                    report_keys=report_keys,
                    report_view=view_fn,
                    has_latest_speaker=has_latest_speaker,
                )
            else:
                for node_name, event_key, node_fn in side_nodes:
                    await _run_node(
                        node_name,
                        node_fn,
                        state,
                        event_key=event_key,
                        limit_key=deps.debate_limit_key,
                        limit=deps.debate_limit,
                    )
        judge_ctx = replace(
            base_context,
            group=group,
            role=ROLE_DEBATE_JUDGE,
            phase=stage.event_phase,
            terminal_field=judge_decision_field,
        )
        await _run_node(
            stage.judge.node_name,
            _materialize_node(stage.judge, deps, judge_ctx),
            state,
            event_key=stage.judge.event_key,
            critical=True,
            retry_on_failure=_allows_retry(stage.judge),
            limit_key=deps.debate_limit_key,
            limit=deps.debate_limit,
        )

    async def _run_single_stage(stage: PlannedSingle) -> None:
        """执行关键单节点，是否允许失败重试由类型注册项决定。"""
        terminal_field = (
            plan.terminal.decision_field if (stage.node.terminal and plan.terminal is not None) else ""
        )
        node_ctx = replace(
            base_context,
            role=ROLE_SINGLE,
            stage=stage,
            phase=stage.event_phase,
            terminal_field=terminal_field,
        )
        await _run_node(
            stage.node.node_name,
            _materialize_node(stage.node, deps, node_ctx),
            state,
            event_key=stage.node.event_key,
            critical=True,
            retry_on_failure=_allows_retry(stage.node),
            limit_key=deps.debate_limit_key,
            limit=deps.debate_limit,
        )

    base_context = NodeMaterializeContext(
        plan=plan,
        event_sink=event_sink,
        mcp_tools=list(mcp_tools or []),
    )

    for stage in plan.stages:
        state["_phase"] = stage.event_phase
        if isinstance(stage, (PlannedDebate, PlannedSingle)):
            # 输入声明化取值（P3 §4.6）：阶段开始时按 inputs 连线从黑板快照，
            # 节点消费集 = 声明集（黑名单动态收集退役）；辩论组各侧/judge 共用
            # 同一份快照（同轮防泄漏由 debate 机制保证，输入在阶段内不随轮次变化）
            from .inputs import resolve_inputs

            state["_stage_inputs"] = resolve_inputs(dict(stage.inputs), state)
        if isinstance(stage, PlannedBatch):
            await _run_batch_stage(stage)
        elif isinstance(stage, PlannedDebate):
            await _run_debate_stage(stage)
        else:
            await _run_single_stage(stage)
    if plan.terminal is None:
        state["terminal_mode"] = "none"
