"""节点类型注册表（工作流扩展点）。

职责：
- 声明节点类型（NodeTypeSpec）：默认执行语义、物化器（materializer）、
  submit_report 参数 schema 构建器、终端声明约束、agent-free 通用性标记
- 内置 6 类型（analyst/debater/judge/trader/summarizer/terminal）注册项，
  行为与历史实现一致；新类型通过公开函数 register_node_type(...) 登记，
  spec.py 的 NodeType 校验与 submission.SUPPORTED_NODE_TYPES 均从这里派生
- executor 按 node.type 查本表取 materializer，不再按 slug 硬编码分支
  （内置 9 个节点的 slug → 工厂绑定收敛在内置 materializer 内）

依赖方向：本模块只依赖 spec.Execution；agent 工厂、submission、executor
均在函数内延迟 import，避免模块级循环依赖。
"""

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .spec import Execution

# 节点物化上下文角色（materializer 据此区分 single / 辩论侧 / 辩论裁决）
ROLE_SINGLE = "single"
ROLE_DEBATE_SIDE = "debate_side"
ROLE_DEBATE_JUDGE = "debate_judge"


@dataclass(frozen=True)
class SubmissionSchema:
    """自定义节点类型的 submit_report 附加参数契约。

    properties / required 追加在统一的 content 参数之外；validator(fields) 在
    工具 handler 内同步执行（返回规范化后的结构化字段；抛 SubmissionError
    则回传模型重试）；description_extra 拼接进工具描述。
    """

    properties: Dict[str, Any] = field(default_factory=dict)
    required: Tuple[str, ...] = ()
    description_extra: str = ""
    validator: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None


@dataclass(frozen=True)
class NodeTypeSpec:
    """单个节点类型的注册项。

    type: 类型名（写入 WorkflowSpec NodeSpec.type）
    execution: 默认/强制执行语义（tool_loop / single_turn）
    materializer: 物化器工厂 ``(node, deps, context) -> async node_fn``；
        None = 使用默认通用智能体执行器（需 agent_free=True）
    schema_builder: submit_report 附加参数 schema 构建器（无参可调用 → SubmissionSchema）；
        None = 仅 content 参数
    enforce_execution: True 时 NodeSpec.execution 必须与 execution 一致（内置 6 类型技能锚点）
    allow_no_terminal: 该类型节点是否允许出现在未声明 terminal 契约的工作流中
    agent_free: 是否可由通用智能体工厂从任意 agent_specs 条目物化
    retry_on_failure: 关键节点异常时可否重试一次。会触发业务写入的类型应关闭。
    """

    type: str
    execution: Execution = Execution.SINGLE_TURN
    materializer: Optional[Callable[..., Any]] = None
    schema_builder: Optional[Callable[[], SubmissionSchema]] = None
    enforce_execution: bool = False
    allow_no_terminal: bool = True
    agent_free: bool = True
    retry_on_failure: bool = True


@dataclass
class NodeMaterializeContext:
    """节点物化上下文（executor 构造；materializer 只读消费）。"""

    plan: Any = None
    group: Any = None  # DebateGroup | None（None = single 节点）
    side_key: str = ""
    role: str = ROLE_SINGLE
    phase: str = ""
    terminal_field: str = ""
    event_sink: Any = None
    mcp_tools: List[Any] = field(default_factory=list)
    stage: Any = None  # 已编译单节点，供物化时核实实际启用的上游输入


# ── 注册表存储 ──────────────────────────────────────────────────────────────

_REGISTRY: Dict[str, NodeTypeSpec] = {}
_lock = threading.Lock()

# 内置 6 类型（注册顺序即 SUPPORTED_NODE_TYPES 历史顺序）
BUILTIN_NODE_TYPES: Tuple[str, ...] = (
    "analyst",
    "debater",
    "judge",
    "trader",
    "summarizer",
    "terminal",
)


def _sync_submission_supported() -> None:
    """登记变化后的派生同步钩子。

    submission.SUPPORTED_NODE_TYPES 为动态只读视图（成员关系/迭代实时查询
    本注册表），无需回写；保留此钩子便于后续扩展（如通知其他缓存）。
    """
    return None


def register_node_type(
    spec_or_type: Any,
    *,
    execution: Optional[Any] = None,
    materializer: Optional[Callable[..., Any]] = None,
    schema_builder: Optional[Callable[[], SubmissionSchema]] = None,
    enforce_execution: bool = False,
    allow_no_terminal: bool = True,
    agent_free: bool = True,
    retry_on_failure: bool = True,
) -> NodeTypeSpec:
    """登记（或覆盖）一个节点类型。

    支持两种调用形态：
    - register_node_type(NodeTypeSpec(...))
    - register_node_type("my-type", execution=Execution.SINGLE_TURN, ...)
    """
    if isinstance(spec_or_type, NodeTypeSpec):
        if any(
            v is not None
            for v in (execution,)
        ) or materializer is not None or schema_builder is not None:
            raise TypeError("register_node_type(NodeTypeSpec) 不接受额外关键字参数")
        spec = spec_or_type
    elif isinstance(spec_or_type, str):
        if not spec_or_type.strip():
            raise ValueError("节点类型名不能为空")
        exec_value = execution if execution is not None else Execution.SINGLE_TURN
        if not isinstance(exec_value, Execution):
            exec_value = Execution(str(exec_value))
        spec = NodeTypeSpec(
            type=spec_or_type,
            execution=exec_value,
            materializer=materializer,
            schema_builder=schema_builder,
            enforce_execution=enforce_execution,
            allow_no_terminal=allow_no_terminal,
            agent_free=agent_free,
            retry_on_failure=retry_on_failure,
        )
    else:
        raise TypeError(f"register_node_type 需要 NodeTypeSpec 或类型名字符串，收到 {type(spec_or_type).__name__}")
    if not isinstance(spec.type, str) or not spec.type.strip():
        raise ValueError("NodeTypeSpec.type 不能为空")
    if not isinstance(spec.execution, Execution):
        raise TypeError("NodeTypeSpec.execution 必须是 Execution")
    with _lock:
        _REGISTRY[spec.type] = spec
    _sync_submission_supported()
    return spec


def unregister_node_type(type_name: str) -> None:
    """移除自定义节点类型（测试清理用；内置类型同样可移除后重新注册）。"""
    with _lock:
        _REGISTRY.pop(type_name, None)
    _sync_submission_supported()


def get_node_type(type_name: Any) -> Optional[NodeTypeSpec]:
    """类型名（或 str Enum 值）→ NodeTypeSpec；未登记返回 None。"""
    if hasattr(type_name, "value"):
        type_name = type_name.value
    if not isinstance(type_name, str):
        return None
    with _lock:
        return _REGISTRY.get(type_name)


def is_registered_node_type(type_name: Any) -> bool:
    return get_node_type(type_name) is not None


def registered_node_types() -> Tuple[str, ...]:
    """当前全部已登记类型名（保持登记顺序）。"""
    with _lock:
        return tuple(_REGISTRY.keys())


# ── 内置物化器 ──────────────────────────────────────────────────────────────

# 内置研究员/风险辩手的 side 参数（slug → 工厂 side 实参）
_BUILTIN_RESEARCHER_SIDES: Dict[str, str] = {
    "bull-researcher": "bull",
    "bear-researcher": "bear",
}
_BUILTIN_RISK_SIDES: Dict[str, str] = {
    "risky-analyst": "risky",
    "safe-analyst": "safe",
    "neutral-analyst": "neutral",
}


def _slot_memory(deps, slot: Optional[str]):
    """记忆槽位名 → deps 上的记忆实例（未知槽位/缺实例返回 None，不阻断）"""
    if not slot:
        return None
    from .plan import MEMORY_SLOT_FIELDS

    field_name = MEMORY_SLOT_FIELDS.get(slot, "")
    return getattr(deps, field_name, None) if field_name else None


def _horizon(deps) -> Optional[str]:
    return (deps.config or {}).get("horizon")


def _max_tool_calls(deps) -> int:
    return int((deps.config or {}).get("max_tool_calls", 12))


def _generic_single(node, deps, context: NodeMaterializeContext):
    from app.engine.agents.generic_node import create_generic_node

    return create_generic_node(
        deps.debate_client,
        node=node,
        phase=context.phase or "single",
        terminal_field=context.terminal_field,
        horizon=_horizon(deps),
        toolkit=deps.toolkit,
        mcp_tools=context.mcp_tools,
        max_tool_calls=_max_tool_calls(deps),
        event_sink=context.event_sink,
    )


def _materialize_analyst(node, deps, context: NodeMaterializeContext):
    if context.role != ROLE_SINGLE:
        return _materialize_debater(node, deps, context)
    from app.engine.agents.generic_node import create_analyst_single_node

    return create_analyst_single_node(
        deps.analyst_client,
        node=node,
        phase=context.phase or "analysts",
        horizon=_horizon(deps),
        toolkit=deps.toolkit,
        mcp_tools=context.mcp_tools,
        max_tool_calls=_max_tool_calls(deps),
        event_sink=context.event_sink,
    )


def _materialize_debater(node, deps, context: NodeMaterializeContext):
    horizon = _horizon(deps)
    if context.role == ROLE_SINGLE or context.group is None:
        return _generic_single(node, deps, context)
    if node.slug in _BUILTIN_RESEARCHER_SIDES:
        from app.engine.agents.stage_2.researcher_factory import create_researcher

        return create_researcher(
            deps.debate_client,
            _slot_memory(deps, node.memory),
            side=_BUILTIN_RESEARCHER_SIDES[node.slug],
            group=context.group,
            horizon=horizon,
        )
    if node.slug in _BUILTIN_RISK_SIDES:
        from app.engine.agents.stage_3.debator_factory import create_debator

        return create_debator(
            deps.debate_client,
            side=_BUILTIN_RISK_SIDES[node.slug],
            group=context.group,
            horizon=horizon,
        )
    from app.engine.agents.debaters import create_generic_debater
    from .debate import DebateNodeBinding

    binding = DebateNodeBinding(
        slug=node.slug,
        node_name=node.node_name,
        event_key=node.event_key,
        report_key=node.report_key,
        side_key=context.side_key,
        memory=node.memory or "",
        terminal=node.terminal,
    )
    return create_generic_debater(
        deps.debate_client,
        binding,
        context.group,
        horizon=horizon,
        tools_enabled=node.tools_enabled,
        toolkit=deps.toolkit,
        mcp_tools=context.mcp_tools,
        max_tool_calls=_max_tool_calls(deps),
    )


def _materialize_judge(node, deps, context: NodeMaterializeContext):
    if context.role == ROLE_SINGLE or context.group is None:
        return _generic_single(node, deps, context)
    if node.slug == "research-manager":
        from app.engine.agents.stage_2.research_manager import create_research_manager

        return create_research_manager(
            deps.debate_client, deps.invest_judge_memory, horizon=_horizon(deps)
        )
    if node.slug == "risk-manager":
        from app.engine.agents.stage_3.risk_manager import create_risk_manager

        return create_risk_manager(
            deps.debate_client, deps.risk_manager_memory, horizon=_horizon(deps)
        )
    from app.engine.agents.debaters import create_generic_judge
    from .debate import DebateNodeBinding

    binding = DebateNodeBinding(
        slug=node.slug,
        node_name=node.node_name,
        event_key=node.event_key,
        report_key=node.report_key,
        memory=node.memory or "",
        terminal=node.terminal,
    )
    return create_generic_judge(
        deps.debate_client,
        binding,
        context.group,
        memory=_slot_memory(deps, node.memory),
        horizon=_horizon(deps),
        tools_enabled=node.tools_enabled,
        toolkit=deps.toolkit,
        mcp_tools=context.mcp_tools,
        max_tool_calls=_max_tool_calls(deps),
    )


def _materialize_trader(node, deps, context: NodeMaterializeContext):
    if context.role == ROLE_SINGLE and node.slug == "trader":
        from app.engine.agents.stage_2.trader import create_trader

        return create_trader(
            deps.debate_client,
            _slot_memory(deps, node.memory),
            horizon=_horizon(deps),
        )
    if context.role == ROLE_DEBATE_SIDE:
        return _materialize_debater(node, deps, context)
    if context.role == ROLE_DEBATE_JUDGE:
        return _materialize_judge(node, deps, context)
    return _generic_single(node, deps, context)


def _materialize_summarizer(node, deps, context: NodeMaterializeContext):
    if context.role == ROLE_SINGLE and node.slug == "summary":
        from app.engine.agents.stage_4.summary_agent import create_summary_agent

        from .inputs import planned_input_keys

        return create_summary_agent(
            deps.debate_client,
            horizon=_horizon(deps),
            input_scope=planned_input_keys(context.plan, context.stage),
        )
    if context.role == ROLE_DEBATE_SIDE:
        return _materialize_debater(node, deps, context)
    if context.role == ROLE_DEBATE_JUDGE:
        return _materialize_judge(node, deps, context)
    return _generic_single(node, deps, context)


def _materialize_terminal(node, deps, context: NodeMaterializeContext):
    if context.role == ROLE_DEBATE_SIDE:
        return _materialize_debater(node, deps, context)
    if context.role == ROLE_DEBATE_JUDGE:
        return _materialize_judge(node, deps, context)
    return _generic_single(node, deps, context)


def _builtin_schema_builder(type_name: str):
    def _build() -> SubmissionSchema:
        from . import submission

        return submission._builtin_submission_schema(type_name)

    return _build


def _register_builtin_node_types() -> None:
    specs = (
        NodeTypeSpec(
            type="analyst",
            execution=Execution.TOOL_LOOP,
            materializer=_materialize_analyst,
            schema_builder=_builtin_schema_builder("analyst"),
            enforce_execution=True,
        ),
        NodeTypeSpec(
            type="debater",
            execution=Execution.SINGLE_TURN,
            materializer=_materialize_debater,
            schema_builder=_builtin_schema_builder("debater"),
            enforce_execution=True,
        ),
        NodeTypeSpec(
            type="judge",
            execution=Execution.SINGLE_TURN,
            materializer=_materialize_judge,
            schema_builder=_builtin_schema_builder("judge"),
            enforce_execution=True,
        ),
        NodeTypeSpec(
            type="trader",
            execution=Execution.SINGLE_TURN,
            materializer=_materialize_trader,
            schema_builder=_builtin_schema_builder("trader"),
            enforce_execution=True,
        ),
        NodeTypeSpec(
            type="summarizer",
            execution=Execution.SINGLE_TURN,
            materializer=_materialize_summarizer,
            schema_builder=_builtin_schema_builder("summarizer"),
            enforce_execution=True,
        ),
        NodeTypeSpec(
            type="terminal",
            execution=Execution.SINGLE_TURN,
            materializer=_materialize_terminal,
            schema_builder=_builtin_schema_builder("terminal"),
            enforce_execution=True,
        ),
    )
    for spec in specs:
        _REGISTRY[spec.type] = spec


_register_builtin_node_types()
