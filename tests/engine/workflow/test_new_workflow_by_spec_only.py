"""工作流模块化与可扩展性验收测试（规格/编译/执行/校验通用化）。

覆盖：
- 仅通过 JSON 规格 + agent_specs 已有注册创建并完整执行一个新工作流
  （自定义分析师单节点 → 自定义辩手辩论 → 自定义 terminal judge）
- 节点类型注册表扩展（schema_builder 与自定义 materializer）
- parallel_batch 成员 inputs 依赖拓扑（Kahn 稳定序、上游注入、循环依赖拒绝）
- phase1 分析师进入辩论组（通用辩手执行器 + 公平轮次 + 黑板）
- 无 terminal 工作流（terminal 契约可缺省，产出标记 terminal=none）
- 无 summary 工作流 / summary_node 可缺省
- 摘要节点任意输入槽（非固定 4 键，兼容既有 4 键）
- NodeRef.disabled / SingleStage.disabled 编译期跳过

驱动方式（项目规则：全真 I/O、禁 mock 库）：_FixedReplyClient 等均为
BaseLLMClient 真实子类；agent_specs 条目真实写入测试 Mongo 并在用例后清理。
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest

from app.engine.orchestrator import registry
from app.engine.orchestrator.pipeline import PipelineDeps, run_pipeline
from app.engine.orchestrator.state import create_initial_state
from app.engine.orchestrator.workflow import loader, node_types as node_types_module, store
from app.engine.orchestrator.workflow.compiler import (
    CompileError,
    compile_workflow,
)
from app.engine.orchestrator.workflow.executor import run_compiled
from app.engine.orchestrator.workflow.node_types import (
    SubmissionSchema,
    register_node_type,
    unregister_node_type,
)
from app.engine.orchestrator.workflow.spec import (
    CompileParams,
    DebateStage,
    Execution,
    NodeRef,
    NodeSpec,
    NodeType,
    ParallelBatchStage,
    SingleStage,
    TerminalSpec,
    WorkflowSpec,
)
from app.engine.orchestrator.workflow.submission import (
    SUPPORTED_NODE_TYPES,
    build_params_schema,
    validate_submission,
)
from app.engine.orchestrator.workflow.validator import (
    WorkflowValidationError,
    validate,
    validate_or_raise,
)
from app.llm.core.base import BaseLLMClient, StreamEvent
from app.llm.core.types import (
    ChatResponse,
    Message,
    Role,
    StopReason,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)

FLOWTEST_SLUGS = [
    # phase1 分析师
    "flowtest-analyst",
    "chain-a-analyst",
    "chain-b-analyst",
    # phase2 自定义节点
    "flowtest-debater-a",
    "flowtest-debater-b",
    "flowtest-judge",
    "flowtest-synth",
    "flowtest-producer-1",
    "flowtest-producer-2",
    "flowtest-skip",
    "flowtest-notes",
]

FLOWTEST_WORKFLOWS = [
    "flowtest-spec-only",
    "flowtest-custom-type",
    "flowtest-custom-materializer",
    "flowtest-batch-dag",
    "flowtest-analyst-side",
    "flowtest-no-terminal",
    "flowtest-custom-summary",
    "flowtest-disabled",
]

_MARKERS = {
    "flowtest-analyst": "你是流程分析师 flowtest-analyst，输出 {flow_analysis_report}。",
    "flowtest-debater-a": "你是自定义辩手A flowtest-debater-a。",
    "flowtest-debater-b": "你是自定义辩手B flowtest-debater-b。",
    "flowtest-judge": "你是自定义裁决官 flowtest-judge。",
    "flowtest-synth": "你是自定义节点 flowtest-synth，请输出 verdict。",
    "flowtest-producer-1": "你是产出节点1 flowtest-producer-1。",
    "flowtest-producer-2": "你是产出节点2 flowtest-producer-2。",
    "flowtest-skip": "你是被禁用节点 flowtest-skip。",
    "flowtest-notes": "你是笔记节点 flowtest-notes。",
    "chain-a-analyst": "链路分析师A ROLE_MARKER_A",
    "chain-b-analyst": "链路分析师B ROLE_MARKER_B",
}


def _make_agent_doc(slug: str, phase: int, position: int, **extra: Any) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    spec = {"slug": slug, "name": f"测试节点-{slug}", "roleDefinition": _MARKERS.get(slug, slug), **extra}
    return {
        "_id": slug,
        "phase": phase,
        "position": position,
        "builtin": False,
        "deleted": False,
        "created_at": now,
        "updated_at": now,
        "spec": spec,
    }


@pytest.fixture
def flowtest_agents(mongodb_available):
    """向 agent_specs 写入测试智能体条目（真实 Mongo），用例后清理。"""
    coll = store._db()[store.AGENT_SPECS_COLLECTION]
    coll.delete_many({"_id": {"$in": FLOWTEST_SLUGS}})
    docs = [
        _make_agent_doc("flowtest-analyst", 1, 950),
        _make_agent_doc("chain-a-analyst", 1, 951),
        _make_agent_doc("chain-b-analyst", 1, 952),
        _make_agent_doc("flowtest-debater-a", 2, 953),
        _make_agent_doc("flowtest-debater-b", 2, 954),
        _make_agent_doc("flowtest-judge", 2, 955),
        _make_agent_doc("flowtest-synth", 2, 956),
        _make_agent_doc("flowtest-producer-1", 2, 957),
        _make_agent_doc("flowtest-producer-2", 2, 958),
        _make_agent_doc("flowtest-skip", 2, 959),
        _make_agent_doc("flowtest-notes", 2, 960),
    ]
    coll.insert_many(docs)
    store.invalidate_store_cache()
    registry.clear_registry_cache()
    loader.clear_workflow_cache()
    yield
    coll.delete_many({"_id": {"$in": FLOWTEST_SLUGS}})
    store._db()[store.WORKFLOW_SPECS_COLLECTION].delete_many(
        {"_id": {"$in": FLOWTEST_WORKFLOWS}, "builtin": {"$ne": True}}
    )
    store.invalidate_store_cache()
    registry.clear_registry_cache()
    loader.clear_workflow_cache()


# ---------------------------------------------------------------------------
# 真实 LLM 客户端子类（非 mock 库）
# ---------------------------------------------------------------------------


class _FixedReplyClient(BaseLLMClient):
    """每次调用返回固定单轮文本回复，并记录 system / messages / tools。"""

    protocol = "test"
    model = "flowtest-fixed"

    def __init__(self, text: str = "固定回复正文。"):
        self._text = text
        self.calls: List[Dict[str, Any]] = []

    async def chat(self, messages, **kwargs) -> ChatResponse:
        return self._resp()

    async def chat_stream(self, messages, *, system=None, tools=None, **kwargs):
        self.calls.append(
            {
                "system": system or "",
                "messages": list(messages),
                "tools": [getattr(t, "name", "") for t in (tools or [])],
                "tool_schemas": {getattr(t, "name", ""): getattr(t, "params_schema", None) for t in (tools or [])},
            }
        )
        yield StreamEvent("message", response=self._resp())

    async def count_tokens(self, messages) -> int:
        return 16

    def _resp(self) -> ChatResponse:
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text=self._text)]),
            stop_reason=StopReason.END_TURN,
            usage=Usage(input_tokens=10, output_tokens=5),
            model=self.model,
        )


class _RoleReplyClient(_FixedReplyClient):
    """按 system 中的角色标记返回固定文本（用于区分上游/下游节点）。"""

    def __init__(self, markers: Dict[str, str], default: str = "默认回复。"):
        super().__init__(default)
        self._markers = markers
        self.replies: List[str] = []

    def _reply_for(self, system: str) -> str:
        for marker, text in self._markers.items():
            if marker in (system or ""):
                return text
        return self._text

    async def chat_stream(self, messages, *, system=None, tools=None, **kwargs):
        self.calls.append(
            {
                "system": system or "",
                "messages": list(messages),
                "tools": [getattr(t, "name", "") for t in (tools or [])],
            }
        )
        text = self._reply_for(system or "")
        self.replies.append(text)
        yield StreamEvent("message", response=self._resp_text(text))

    def _resp_text(self, text: str) -> ChatResponse:
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text=text)]),
            stop_reason=StopReason.END_TURN,
            usage=Usage(input_tokens=10, output_tokens=5),
            model=self.model,
        )


class _SubmittingCustomClient(BaseLLMClient):
    """自定义节点类型测试客户端：捕获工具 schema 并调用 submit_report 提交。"""

    protocol = "test"
    model = "flowtest-submit"

    def __init__(self, content: str = "合成结论正文。", fields: Dict[str, Any] | None = None):
        self._content = content
        self._fields = fields or {"verdict": "买入"}
        self.schemas: Dict[str, Any] = {}
        self.calls: int = 0

    def _last_is_tool_result(self, messages) -> bool:
        if not messages:
            return False
        last = messages[-1]
        return last.role == Role.USER and any(isinstance(b, ToolResultBlock) for b in last.blocks())

    async def chat_stream(self, messages, *, system=None, tools=None, **kwargs):
        self.calls += 1
        for t in tools or []:
            self.schemas[getattr(t, "name", "")] = getattr(t, "params_schema", None)
        if not self._last_is_tool_result(messages):
            resp = ChatResponse(
                message=Message(
                    role=Role.ASSISTANT,
                    content=[
                        TextBlock(text="提交如下。"),
                        ToolUseBlock(
                            id=f"toolu_flowtest_{self.calls}",
                            name="submit_report",
                            input={"content": self._content, **self._fields},
                        ),
                    ],
                ),
                stop_reason=StopReason.TOOL_USE,
                usage=Usage(input_tokens=10, output_tokens=5),
                model=self.model,
            )
        else:
            resp = ChatResponse(
                message=Message(role=Role.ASSISTANT, content=[TextBlock(text="已提交，收尾。")]),
                stop_reason=StopReason.END_TURN,
                usage=Usage(input_tokens=10, output_tokens=5),
                model=self.model,
            )
        yield StreamEvent("message", response=resp)

    async def chat(self, messages, **kwargs) -> ChatResponse:
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text="已提交，收尾。")]),
            stop_reason=StopReason.END_TURN,
            usage=Usage(input_tokens=10, output_tokens=5),
            model=self.model,
        )

    async def count_tokens(self, messages) -> int:
        return 16


class _ListSink:
    """事件捕获 sink（与 EventSink 接口兼容）"""

    def __init__(self):
        self.events: List[Dict[str, Any]] = []

    async def emit(self, event_type: str, **fields):
        self.events.append({"event_type": event_type, **fields})

    def mark_running(self, key: str):
        pass

    def mark_completed(self, key: str):
        pass


def _all_text(system: str, messages) -> str:
    parts = [system or ""]
    for m in messages:
        for b in m.blocks():
            parts.append(getattr(b, "text", "") or "")
    return "\n".join(parts)


async def _run_workflow_spec(
    raw_spec: Dict[str, Any],
    client,
    *,
    config: Dict[str, Any] | None = None,
    state_hook=None,
):
    """存规格 → 校验加载 → 编译 → run_pipeline / run_compiled 执行。"""
    slug = raw_spec["slug"]
    store.save_workflow_spec(raw_spec)
    store.invalidate_store_cache()
    loader.clear_workflow_cache()
    spec, spec_hash = loader.load_workflow_by_slug(slug)
    plan = compile_workflow(spec, CompileParams(), spec_hash=spec_hash)
    sink = _ListSink()
    state = create_initial_state("000001", "2024-12-31")
    state["_event_sink"] = sink
    if state_hook is not None:
        state_hook(state)
    deps = PipelineDeps(analyst_client=client, debate_client=client, toolkit=None, config=dict(config or {}))
    await run_compiled(plan, deps, state, event_sink=sink, mcp_tools=[], node_timings={})
    return spec, plan, state, sink.events


# ---------------------------------------------------------------------------
# 1. 仅 JSON 规格 + 已有注册创建并完整执行新工作流
# ---------------------------------------------------------------------------


def _spec_only_raw() -> Dict[str, Any]:
    return {
        "version": 1,
        "slug": "flowtest-spec-only",
        "name": "规格自定义工作流",
        "description": "自定义分析师单节点 → 自定义辩手辩论 → 自定义 terminal judge",
        "enabled": True,
        "builtin": False,
        "terminal": {
            "decision_field": "flow_final_decision",
            "signal_fallback": ["flow_final_decision", "flow_debate_state.judge_decision"],
        },
        "nodes": [
            {
                "slug": "flowtest-analyst",
                "type": "analyst",
                "execution": "tool_loop",
                "node_name": "Flow Analyst",
                "event_key": "flow_analyst",
                "report_keys": ["flow_analysis_report"],
                "builtin": False,
            },
            {
                "slug": "flowtest-debater-a",
                "type": "debater",
                "execution": "single_turn",
                "node_name": "Flow Debater A",
                "event_key": "flow_debater_a",
                "report_keys": ["flow_debate_a"],
                "builtin": False,
            },
            {
                "slug": "flowtest-debater-b",
                "type": "debater",
                "execution": "single_turn",
                "node_name": "Flow Debater B",
                "event_key": "flow_debater_b",
                "report_keys": ["flow_debate_b"],
                "builtin": False,
            },
            {
                "slug": "flowtest-judge",
                "type": "judge",
                "execution": "single_turn",
                "node_name": "Flow Judge",
                "event_key": "flow_judge",
                "report_keys": ["flow_judge_report"],
                "terminal": True,
                "builtin": False,
            },
        ],
        "stages": [
            {
                "id": "analysis",
                "optional": False,
                "event_phase": "flow_analysis",
                "mode": "single",
                "node": "flowtest-analyst",
                "inputs": {},
            },
            {
                "id": "debate",
                "optional": False,
                "event_phase": "flow_debate",
                "mode": "debate",
                "state_key": "flow_debate_state",
                "sides": ["flowtest-debater-a", "flowtest-debater-b"],
                "rounds": 1,
                "judge": "flowtest-judge",
                "report_view": "generic",
                "inputs": {"analyst_reports": ["flow_analysis_report"]},
            },
        ],
    }


class TestSpecOnlyWorkflow:
    async def test_new_workflow_created_and_executed_from_json_spec(self, flowtest_agents):
        raw = _spec_only_raw()
        spec, plan, state, events = await _run_workflow_spec(
            raw,
            _FixedReplyClient("规模型节点输出正文。"),
            config={"phase2_enabled": False, "phase3_enabled": False},
        )

        # 规格校验通过（无 terminal.summary_node、无 summary 节点同样合法）
        assert validate(spec) == []
        assert plan.terminal is not None
        assert plan.terminal.decision_field == "flow_final_decision"

        # 阶段首现序与事件完整性
        phases = []
        for e in events:
            if e["event_type"] == "agent_start" and e["phase"] not in phases:
                phases.append(e["phase"])
        assert phases == ["flow_analysis", "flow_debate"]
        starts = [e["agent_key"] for e in events if e["event_type"] == "agent_start"]
        # 分析师单节点 1 次 + 双方各 2 轮 + judge 1 次
        assert starts.count("flow_analyst") == 1
        assert starts.count("flow_debater_a") == 2
        assert starts.count("flow_debater_b") == 2
        assert starts.count("flow_judge") == 1
        assert "report_ready" in {e["event_type"] for e in events}

        # 状态与报告键
        assert state["flow_final_decision"] == "规模型节点输出正文。"
        ds = state["flow_debate_state"]
        assert len(ds["rounds"]) == 2
        assert set(ds["rounds"][0]) == {"flowtest-debater-a", "flowtest-debater-b"}
        assert ds["count"] == 4
        assert ds["judge_decision"] == "规模型节点输出正文。"
        reports = state["reports"]
        assert {
            "flow_analysis_report",
            "flow_debate_a",
            "flow_debate_b",
            "flow_judge_report",
        } <= set(reports)
        assert reports["flow_analysis_report"] == "规模型节点输出正文。"
        assert "## 初始观点：Flow Debater A" in reports["flow_debate_a"]

        # 计划快照：terminal declared + 记忆反思为空
        snap = plan.snapshot()
        assert snap["terminal"]["decision_field"] == "flow_final_decision"
        assert snap["terminal_mode"] == "declared"

    @pytest.mark.usefixtures("workflow_replay_db")
    async def test_run_pipeline_accepts_custom_workflow_slug(self, flowtest_agents):
        """经 run_pipeline 入口（config.workflow_slug）执行同一新工作流。"""
        raw = _spec_only_raw()
        store.save_workflow_spec(raw)
        store.invalidate_store_cache()
        loader.clear_workflow_cache()

        client = _FixedReplyClient("管线入口输出。")
        deps = PipelineDeps(analyst_client=client, debate_client=client, toolkit=None, config={"workflow_slug": raw["slug"]})
        state = await run_pipeline(
            deps,
            "000001",
            "2024-12-31",
            selected_analysts=[],
            event_sink=_ListSink(),
        )
        assert state["flow_final_decision"] == "管线入口输出。"
        assert state["_plan_snapshot"]["workflow_slug"] == "flowtest-spec-only"
        assert "flow_judge_report" in state["reports"]


# ---------------------------------------------------------------------------
# 2. 节点类型注册表扩展
# ---------------------------------------------------------------------------


class TestNodeTypeRegistry:
    def test_register_custom_type_schema_and_spec_validation(self):
        try:
            register_node_type(
                "flowtest-synth-type",
                execution=Execution.SINGLE_TURN,
                schema_builder=lambda: SubmissionSchema(
                    properties={"verdict": {"type": "string"}},
                    required=("verdict",),
                    description_extra="，并填写 verdict",
                    validator=lambda fields: {"verdict": str(fields.get("verdict", ""))},
                ),
                allow_no_terminal=True,
            )
            assert "flowtest-synth-type" in SUPPORTED_NODE_TYPES
            assert "flowtest-synth-type" in node_types_module.registered_node_types()

            schema = build_params_schema("flowtest-synth-type")
            assert set(schema["properties"]) == {"content", "verdict"}
            assert schema["required"] == ["content", "verdict"]
            assert validate_submission("flowtest-synth-type", "正文", {"verdict": "买入"}) == {"verdict": "买入"}

            # NodeSpec 接受已注册自定义类型；未注册类型仍被拒绝
            node = NodeSpec.model_validate(
                {
                    "slug": "flowtest-synth",
                    "type": "flowtest-synth-type",
                    "node_name": "Synth",
                    "event_key": "flowtest_synth",
                    "builtin": False,
                }
            )
            assert node.type.value == "flowtest-synth-type"
            assert node.execution == Execution.SINGLE_TURN  # 缺省取注册项默认执行语义
            with pytest.raises(Exception):
                NodeSpec.model_validate(
                    {"slug": "x", "type": "never-registered-type", "node_name": "X", "event_key": "x"}
                )
        finally:
            unregister_node_type("flowtest-synth-type")
        assert "flowtest-synth-type" not in node_types_module.registered_node_types()

    async def test_custom_node_type_executed_with_submit_schema(self, flowtest_agents):
        """注册自定义类型（默认通用物化）+ JSON 规格单节点执行，验证 schema 与提交校验。"""
        register_node_type(
            "flowtest-synth-type",
            execution=Execution.SINGLE_TURN,
            schema_builder=lambda: SubmissionSchema(
                properties={"verdict": {"type": "string"}},
                required=("verdict",),
                description_extra="，并填写 verdict",
                validator=lambda fields: {"verdict": str(fields.get("verdict", ""))},
            ),
        )
        try:
            raw = {
                "version": 1,
                "slug": "flowtest-custom-type",
                "name": "自定义节点类型工作流",
                "builtin": False,
                "nodes": [
                    {
                        "slug": "flowtest-synth",
                        "type": "flowtest-synth-type",
                        "node_name": "Synth Node",
                        "event_key": "flowtest_synth",
                        "report_keys": ["synth_report"],
                        "builtin": False,
                    }
                ],
                "stages": [
                    {"id": "synth", "mode": "single", "node": "flowtest-synth"},
                ],
            }
            client = _SubmittingCustomClient(content="合成结论正文。", fields={"verdict": "买入"})
            _, _, state, events = await _run_workflow_spec(raw, client)

            assert state["reports"]["synth_report"] == "合成结论正文。"
            assert state["synth_report"] == "合成结论正文。"
            assert "submit_report" in client.schemas
            schema = client.schemas["submit_report"]
            assert "verdict" in schema["properties"]
            assert "verdict" in schema["required"]
            starts = [e["agent_key"] for e in events if e["event_type"] == "agent_start"]
            assert starts == ["flowtest_synth"]
            # 无 terminal 契约：产出标记 terminal=none
            assert state["terminal_mode"] == "none"
        finally:
            unregister_node_type("flowtest-synth-type")

    async def test_custom_node_type_custom_materializer(self, flowtest_agents):
        """注册自定义类型并绑定 materializer 工厂，executor 按 node.type 分派。"""
        calls: List[str] = []

        def materializer(node, deps, context):
            async def echo_node(state):
                calls.append(node.slug)
                return {"reports": {"echo_report": f"ECHO:{node.slug}:{context.phase}"}}

            return echo_node

        register_node_type(
            "flowtest-echo-type",
            execution=Execution.SINGLE_TURN,
            materializer=materializer,
        )
        try:
            raw = {
                "version": 1,
                "slug": "flowtest-custom-materializer",
                "name": "自定义物化器",
                "builtin": False,
                "nodes": [
                    {
                        "slug": "echo-node",
                        "type": "flowtest-echo-type",
                        "node_name": "Echo Node",
                        "event_key": "echo_node",
                        "report_keys": ["echo_report"],
                        "builtin": False,
                    }
                ],
                "stages": [{"id": "echo", "event_phase": "echo_phase", "mode": "single", "node": "echo-node"}],
            }
            _, _, state, _ = await _run_workflow_spec(raw, _FixedReplyClient("未使用。"))
            assert calls == ["echo-node"]
            assert state["reports"]["echo_report"] == "ECHO:echo-node:echo_phase"
        finally:
            unregister_node_type("flowtest-echo-type")


# ---------------------------------------------------------------------------
# 3. parallel_batch 成员 inputs 依赖拓扑
# ---------------------------------------------------------------------------


def _batch_dag_spec(cycle: bool = False) -> WorkflowSpec:
    if cycle:
        refs = (
            NodeRef(ref="chain-a-analyst", inputs={"upstream": ["chain_b_report"]}),
            NodeRef(ref="chain-b-analyst", inputs={"upstream": ["chain_a_report"]}),
        )
    else:
        # B 依赖 A，但数组序把 B 放前面：编译器按 Kahn 稳定拓扑重排为 A → B
        refs = (
            NodeRef(ref="chain-b-analyst", inputs={"upstream": ["chain_a_report"]}),
            NodeRef(ref="chain-a-analyst"),
        )
    return WorkflowSpec(
        slug="flowtest-batch-dag",
        name="批次依赖拓扑",
        builtin=False,
        terminal=None,
        nodes=(),
        stages=(
            ParallelBatchStage(id="chain", event_phase="chain", nodes=refs, concurrency=2),
        ),
    )


class TestBatchDag:
    def test_compile_orders_members_by_input_dependency(self, flowtest_agents):
        spec = _batch_dag_spec()
        validate_or_raise(spec, check_anchor=False)
        plan = compile_workflow(spec, CompileParams())
        batch = plan.stages[0]
        assert list(batch.slugs) == ["chain-a-analyst", "chain-b-analyst"]
        by_slug = {m.slug: m for m in batch.members}
        assert by_slug["chain-a-analyst"].inputs == ()
        assert dict(by_slug["chain-b-analyst"].inputs) == {"upstream": ["chain_a_report"]}

    def test_cycle_rejected_at_validate_and_compile(self, flowtest_agents):
        spec = _batch_dag_spec(cycle=True)
        errors = validate(spec)
        assert any("循环依赖" in e for e in errors)
        with pytest.raises(CompileError, match="循环依赖"):
            compile_workflow(spec, CompileParams())
        with pytest.raises(WorkflowValidationError):
            validate_or_raise(spec, check_anchor=False)

    async def test_dependent_member_waits_and_receives_upstream_report(self, flowtest_agents):
        spec = _batch_dag_spec()
        plan = compile_workflow(spec, CompileParams())
        client = _RoleReplyClient(
            {
                "ROLE_MARKER_A": "MARKER_REPORT_FROM_A",
                "ROLE_MARKER_B": "MARKER_REPORT_FROM_B",
            }
        )
        sink = _ListSink()
        state = create_initial_state("000001", "2024-12-31")
        state["_event_sink"] = sink
        deps = PipelineDeps(analyst_client=client, debate_client=client, toolkit=None, config={})
        await run_compiled(plan, deps, state, event_sink=sink, mcp_tools=[], node_timings={})

        # 产出与事件
        assert state["reports"]["chain_a_report"] == "MARKER_REPORT_FROM_A"
        assert state["reports"]["chain_b_report"] == "MARKER_REPORT_FROM_B"
        starts = [e["agent_key"] for e in sink.events if e["event_type"] == "agent_start"]
        order = [
            e["agent_key"]
            for e in sink.events
            if e["event_type"] in ("agent_start", "agent_end")
        ]
        # A 完成后 B 才开始（依赖等待）
        assert starts == ["chain_a", "chain_b"]
        assert order.index("chain_a") < order.index("chain_b")

        # B 的会话输入注入了 A 的报告（依赖成员产出）
        b_calls = [c for c in client.calls if "ROLE_MARKER_B" in c["system"]]
        assert len(b_calls) == 1
        b_prompt = _all_text(b_calls[0]["system"], b_calls[0]["messages"])
        assert "MARKER_REPORT_FROM_A" in b_prompt
        assert '<upstream-report slot="upstream">' in b_prompt
        # A 无依赖，不注入 B 的报告
        a_calls = [c for c in client.calls if "ROLE_MARKER_A" in c["system"]]
        assert len(a_calls) == 1
        a_prompt = _all_text(a_calls[0]["system"], a_calls[0]["messages"])
        assert "MARKER_REPORT_FROM_B" not in a_prompt


# ---------------------------------------------------------------------------
# 4. phase1 分析师进入辩论组
# ---------------------------------------------------------------------------


def lead_slugs(stage) -> List[str]:
    return list(getattr(stage, "slugs", ()))


class TestAnalystInDebate:
    def _spec(self) -> WorkflowSpec:
        return WorkflowSpec(
            slug="flowtest-analyst-side",
            name="分析师进入辩论组",
            builtin=False,
            terminal=TerminalSpec(decision_field="panel_decision"),
            nodes=(
                NodeSpec(
                    slug="flowtest-judge",
                    type=NodeType.JUDGE,
                    execution=Execution.SINGLE_TURN,
                    node_name="Panel Judge",
                    event_key="flow_panel_judge",
                    report_keys=("panel_judgement",),
                    terminal=True,
                    builtin=False,
                ),
            ),
            stages=(
                ParallelBatchStage(
                    id="base",
                    event_phase="base",
                    nodes=(
                        NodeRef(ref="chain-a-analyst"),
                        NodeRef(ref="chain-b-analyst"),
                    ),
                ),
                DebateStage(
                    id="panel",
                    event_phase="panel",
                    state_key="panel_state",
                    sides=("chain-a-analyst", "chain-b-analyst"),
                    rounds=1,
                    judge="flowtest-judge",
                    report_view="generic",
                    inputs={"analyst_reports": ["chain_a_report", "chain_b_report"]},
                ),
            ),
        )

    def test_validator_allows_phase1_sides_and_requires_judge(self, flowtest_agents):
        spec = self._spec()
        assert validate(spec) == []
        validate_or_raise(spec, check_anchor=False)

        broken = spec.model_copy(
            update={
                "stages": (
                    spec.stages[0],
                    DebateStage(
                        id="panel",
                        state_key="panel_state",
                        sides=("chain-a-analyst",),
                        judge="flowtest-judge",
                    ),
                )
            }
        )
        errors = validate(broken)
        assert any("至少 2 方" in e for e in errors)

        no_judge = spec.model_copy(
            update={
                "stages": (
                    spec.stages[0],
                    DebateStage(
                        id="panel",
                        state_key="panel_state",
                        sides=("chain-a-analyst", "chain-b-analyst"),
                        judge="ghost-judge",
                    ),
                )
            }
        )
        errors = validate(no_judge)
        assert any("judge" in e and "ghost-judge" in e for e in errors)

    async def test_phase1_analysts_debate_with_fair_rounds(self, flowtest_agents):
        spec = self._spec()
        plan = compile_workflow(spec, CompileParams())
        base_stage, stage = plan.stages
        assert lead_slugs(base_stage) == ["chain-a-analyst", "chain-b-analyst"]
        assert [n.slug for n in stage.sides] == ["chain-a-analyst", "chain-b-analyst"]
        assert stage.judge.slug == "flowtest-judge"
        # phase1 分析师身份来自 registry 动态段（node_name/event_key/report_key）
        assert [n.node_name for n in stage.sides] == ["Chain_A Analyst", "Chain_B Analyst"]
        assert [n.event_key for n in stage.sides] == ["chain_a", "chain_b"]

        client = _RoleReplyClient(
            {
                "ROLE_MARKER_A": "A 方观点。",
                "ROLE_MARKER_B": "B 方观点。",
            }
        )
        sink = _ListSink()
        state = create_initial_state("000001", "2024-12-31")
        state["_event_sink"] = sink
        deps = PipelineDeps(analyst_client=client, debate_client=client, toolkit=None, config={})
        await run_compiled(plan, deps, state, event_sink=sink, mcp_tools=[], node_timings={})

        ds = state["panel_state"]
        assert ds["count"] == 4
        assert len(ds["rounds"]) == 2
        assert set(ds["rounds"][0]) == {"chain-a-analyst", "chain-b-analyst"}
        assert set(ds["rounds"][1]) == {"chain-a-analyst", "chain-b-analyst"}
        assert ds["judge_decision"] == "默认回复。"
        assert state["panel_decision"] == "默认回复。"
        assert "chain_a_report" in state["reports"]
        assert "chain_b_report" in state["reports"]
        assert "panel_judgement" in state["reports"]

        # 公平轮次：Round 1 双方会话均注入完整历史轮（self + 对手），且含基础报告
        round1_calls = [c for c in client.calls if "Round 1 辩论" in _all_text(c["system"], c["messages"])]
        assert len(round1_calls) == 2
        for call in round1_calls:
            prompt = _all_text(call["system"], call["messages"])
            assert prompt.count("【回顾】") == 2
            assert "A 方观点。" in prompt and "B 方观点。" in prompt

        judge_calls = [c for c in client.calls if "自定义裁决官" in c["system"]]
        assert len(judge_calls) == 1
        judge_prompt = _all_text(judge_calls[0]["system"], judge_calls[0]["messages"])
        assert judge_prompt.count("分析报告 ===") == 2

        starts = [e["agent_key"] for e in sink.events if e["event_type"] == "agent_start"]
        # 批阶段各 1 次 + 辩论 2 轮各 2 次
        assert starts.count("chain_a") == 3
        assert starts.count("chain_b") == 3
        assert starts.count("flow_panel_judge") == 1


# ---------------------------------------------------------------------------
# 5. 无 terminal / 无 summary / 摘要任意输入槽
# ---------------------------------------------------------------------------


class TestOptionalTerminalAndSummary:
    def test_spec_without_terminal_or_summary_node_validates(self, flowtest_agents):
        raw = {
            "version": 1,
            "slug": "flowtest-no-terminal-schema",
            "name": "无终端工作流",
            "builtin": False,
            "nodes": [
                {
                    "slug": "flowtest-notes",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Notes Node",
                    "event_key": "flowtest_notes",
                    "report_keys": ["notes_report"],
                    "builtin": False,
                }
            ],
            "stages": [{"id": "notes", "mode": "single", "node": "flowtest-notes"}],
        }
        spec = WorkflowSpec.model_validate(raw)
        assert spec.terminal is None
        assert validate(spec) == []
        # summary_node 可缺省（declared terminal 仅含 decision_field）
        spec2 = WorkflowSpec(
            slug="flowtest-summary-optional",
            name="summary_node 可缺省",
            builtin=False,
            terminal=TerminalSpec(decision_field="x_decision"),
            nodes=(
                NodeSpec(
                    slug="flowtest-judge",
                    type=NodeType.TERMINAL,
                    execution=Execution.SINGLE_TURN,
                    node_name="Judge",
                    event_key="judge",
                    report_keys=("judge_report",),
                    terminal=True,
                    builtin=False,
                ),
            ),
            stages=(
                SingleStage(
                    id="judge",
                    node="flowtest-judge",
                    inputs={},
                ),
            ),
        )
        assert validate(spec2) == []

    async def test_no_terminal_workflow_runs_and_marks_none(self, flowtest_agents):
        raw = {
            "version": 1,
            "slug": "flowtest-no-terminal",
            "name": "无终端工作流",
            "builtin": False,
            "nodes": [
                {
                    "slug": "flowtest-notes",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Notes Node",
                    "event_key": "flowtest_notes",
                    "report_keys": ["notes_report"],
                    "builtin": False,
                }
            ],
            "stages": [{"id": "notes", "mode": "single", "node": "flowtest-notes"}],
        }
        client = _FixedReplyClient("无终端产出正文。")
        spec, plan, state, events = await _run_workflow_spec(raw, client)

        assert spec.terminal is None
        assert plan.terminal is None
        assert plan.snapshot()["terminal"] is None
        assert plan.snapshot()["terminal_mode"] == "none"
        assert state["terminal_mode"] == "none"
        assert state["reports"]["notes_report"] == "无终端产出正文。"
        assert [e["agent_key"] for e in events if e["event_type"] == "agent_start"] == ["flowtest_notes"]

    async def test_summary_accepts_arbitrary_input_slots(self, flowtest_agents):
        """摘要节点消费任意报告/标量槽（非固定 4 键）。"""
        raw = {
            "version": 1,
            "slug": "flowtest-custom-summary",
            "name": "自定义摘要输入槽",
            "builtin": False,
            "nodes": [
                {
                    "slug": "flowtest-producer-1",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Producer 1",
                    "event_key": "producer_1",
                    "report_keys": ["prod1_report"],
                    "builtin": False,
                },
                {
                    "slug": "flowtest-producer-2",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Producer 2",
                    "event_key": "producer_2",
                    "report_keys": ["prod2_report"],
                    "builtin": False,
                },
                {
                    "slug": "summary",
                    "type": "summarizer",
                    "execution": "single_turn",
                    "node_name": "Summary Agent",
                    "event_key": "summary",
                    "report_keys": [],
                    "builtin": True,
                },
            ],
            "stages": [
                {"id": "p1", "mode": "single", "node": "flowtest-producer-1"},
                {"id": "p2", "mode": "single", "node": "flowtest-producer-2"},
                {
                    "id": "summary",
                    "mode": "single",
                    "node": "summary",
                    "inputs": {
                        "notes": ["prod1_report"],
                        "verdict_text": "prod2_report",
                    },
                },
            ],
        }
        # 前两个节点按角色返回固定正文；summary 走真实 summary_agent（解析失败兜底）
        client = _RoleReplyClient(
            {
                "产出节点1": "PRODUCER1_REPORT_MARKER",
                "产出节点2": "PRODUCER2_REPORT_MARKER",
            },
            default=json.dumps(
                {
                    "key_indicators": {},
                    "model_confidence": 50,
                    "risk_assessment": {"level": "Medium", "score": 5, "description": "ok"},
                    "analysis_summary": "摘要",
                    "investment_recommendation": "建议",
                    "final_signal": "Hold",
                    "data_cutoff": "2024-12-31",
                    "freshness": {},
                    "uncertainty": "",
                    "non_investment_advice": True,
                },
                ensure_ascii=False,
            ),
        )
        _, _, state, _ = await _run_workflow_spec(raw, client)

        assert state["reports"]["prod1_report"] == "PRODUCER1_REPORT_MARKER"
        assert state["reports"]["prod2_report"] == "PRODUCER2_REPORT_MARKER"
        assert state["structured_summary"]

        summary_calls = [
            c
            for c in client.calls
            if "请为以下公司生成结构化总结数据" in _all_text(c["system"], c["messages"])
        ]
        assert len(summary_calls) == 1
        prompt = _all_text(summary_calls[0]["system"], summary_calls[0]["messages"])
        assert "prod1_report" in prompt
        assert "PRODUCER1_REPORT_MARKER" in prompt
        assert "<verdict_text>PRODUCER2_REPORT_MARKER</verdict_text>" in prompt

    async def test_summary_legacy_four_slot_compatibility(self):
        """既有 4 槽语义保持（核心四报告标签位 + 其他报告 / 辩论历史）。"""
        from app.engine.agents.stage_4.summary_agent import create_summary_agent

        client = _FixedReplyClient("不是JSON")
        node = create_summary_agent(client)
        state = {
            "company_of_interest": "000001",
            "trade_date": "2024-12-31",
            "_stage_inputs": {
                "analyst_reports": {
                    "market_report": "MARKET_MARKER",
                    "news_report": "NEWS_MARKER",
                    "fundamentals_report": "FUND_MARKER",
                    "sentiment_report": "SENT_MARKER",
                    "extra_report": "EXTRA_MARKER",
                },
                "trader_plan": "TRADER_PLAN_MARKER",
                "final_decision": "FINAL_DECISION_MARKER",
                "risk_debate_history": {
                    "rounds": [{"risky": "RISK_MARKER"}],
                    "count": 1,
                },
            },
        }
        await node(state)
        assert len(client.calls) == 1
        prompt = _all_text(client.calls[0]["system"], client.calls[0]["messages"])
        for marker in (
            "MARKET_MARKER",
            "NEWS_MARKER",
            "FUND_MARKER",
            "SENT_MARKER",
            "EXTRA_MARKER",
            "TRADER_PLAN_MARKER",
            "FINAL_DECISION_MARKER",
            "RISK_MARKER",
        ):
            assert marker in prompt
        assert "<market_report>MARKET_MARKER</market_report>" in prompt
        assert "<news_report>NEWS_MARKER</news_report>" in prompt
        assert "<extra_inputs>" not in prompt  # 既有四槽不产生额外输入段


class TestToolsEnabled:
    async def test_tools_enabled_controls_submit_toolset(self, flowtest_agents):
        """tools_enabled：None/False 仅 submit_report；True 额外装配可调用工具。"""
        for index, flag in enumerate((None, False, True)):
            raw = {
                "version": 1,
                "slug": "flowtest-disabled",
                "name": "工具开关测试",
                "builtin": False,
                "nodes": [
                    {
                        "slug": "flowtest-notes",
                        "type": "judge",
                        "execution": "single_turn",
                        "node_name": "Notes Node",
                        "event_key": "flowtest_notes",
                        "report_keys": ["notes_report"],
                        "tools_enabled": flag,
                        "builtin": False,
                    }
                ],
                "stages": [{"id": "notes", "mode": "single", "node": "flowtest-notes"}],
            }
            client = _FixedReplyClient(f"工具开关输出{index}。")
            _, _, state, _ = await _run_workflow_spec(raw, client)
            assert state["reports"]["notes_report"] == f"工具开关输出{index}。"
            tool_names = client.calls[0]["tools"]
            assert "submit_report" in tool_names
            if flag is True:
                assert len(tool_names) > 1
            else:
                assert tool_names == ["submit_report"]


# ---------------------------------------------------------------------------
# 6. 禁用节点 / 阶段
# ---------------------------------------------------------------------------


class TestDisabledNodes:
    async def test_disabled_single_stage_and_batch_member_skipped(self, flowtest_agents):
        raw = {
            "version": 1,
            "slug": "flowtest-disabled",
            "name": "禁用节点工作流",
            "builtin": False,
            "nodes": [
                {
                    "slug": "flowtest-skip",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Skip Node",
                    "event_key": "flowtest_skip",
                    "report_keys": ["skip_report"],
                    "builtin": False,
                },
                {
                    "slug": "flowtest-notes",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Notes Node",
                    "event_key": "flowtest_notes",
                    "report_keys": ["notes_report"],
                    "builtin": False,
                },
            ],
            "stages": [
                {"id": "skipped", "mode": "single", "node": "flowtest-skip", "disabled": True},
                {"id": "notes", "mode": "single", "node": "flowtest-notes"},
            ],
        }
        spec = WorkflowSpec.model_validate(raw)
        assert validate(spec) == []
        plan = compile_workflow(spec, CompileParams())
        assert [s.stage_id for s in plan.stages] == ["notes"]

        client = _FixedReplyClient("保留节点输出。")
        _, _, state, events = await _run_workflow_spec(raw, client)
        assert "skip_report" not in state["reports"]
        assert state["reports"]["notes_report"] == "保留节点输出。"
        assert "flowtest_skip" not in {e.get("agent_key") for e in events if e["event_type"] == "agent_start"}

        # batch 成员 NodeRef.disabled：编译期剔除
        raw_batch = {
            "version": 1,
            "slug": "flowtest-disabled-batch",
            "name": "禁用批次成员",
            "builtin": False,
            "nodes": [
                {
                    "slug": "chain-a-analyst",
                    "type": "analyst",
                    "execution": "tool_loop",
                    "node_name": "Chain A Analyst",
                    "event_key": "chain_a",
                    "report_keys": ["chain_a_report"],
                    "builtin": False,
                },
                {
                    "slug": "chain-b-analyst",
                    "type": "analyst",
                    "execution": "tool_loop",
                    "node_name": "Chain B Analyst",
                    "event_key": "chain_b",
                    "report_keys": ["chain_b_report"],
                    "builtin": False,
                },
            ],
            "stages": [
                {
                    "id": "batch",
                    "mode": "parallel_batch",
                    "nodes": [
                        {"ref": "chain-a-analyst"},
                        {"ref": "chain-b-analyst", "disabled": True},
                    ],
                }
            ],
        }
        batch_spec = WorkflowSpec.model_validate(raw_batch)
        assert validate(batch_spec) == []
        plan2 = compile_workflow(batch_spec, CompileParams())
        assert plan2.stages[0].slugs == ("chain-a-analyst",)
        assert plan2.stages[0].members[0].slug == "chain-a-analyst"
