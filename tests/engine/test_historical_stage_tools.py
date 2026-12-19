"""阶段 2/3/4 主动工具装配的历史时点门禁（真实工具工厂、真实 DB 写入，无 mock）。

验证 build_tools_for_agent 与 debaters/generic._extra_tools_for 只按节点自身
state 判定历史分析：历史模式仅返回本地 calc_tool_defs，普通模式保留 skill
入口与 MCP 工具。
"""

from uuid import uuid4

import pytest

from app.engine.agents.debaters.generic import _extra_tools_for
from app.engine.agents.generic_node import build_tools_for_agent
from app.engine.tools.builtin.calc import calc_tool_defs
from app.engine.tools.common.date_window import shanghai_today

pytestmark = pytest.mark.requires_db

_SLUG = f"hist-stage-tool-agent-{uuid4().hex}"
_SKILL_PREFIX = f"histtest_{uuid4().hex}"
_SKILL_TOOL_ID = f"{_SKILL_PREFIX}.news"
_MCP_TOOL_NAME = "hist_mcp_tool"


@pytest.fixture
def historical_agent_spec(mongodb_available):
    """向真实 agent_specs 集合写入专用条目，用例后删除（不触碰其他条目）。"""
    from app.engine.orchestrator.workflow import store

    coll = store._db()[store.AGENT_SPECS_COLLECTION]
    coll.insert_one(
        {
            "_id": _SLUG,
            "spec": {
                "slug": _SLUG,
                "name": "历史工具验证智能体",
                "roleDefinition": "验证历史模式下工具装配。",
                "skills": [_SKILL_TOOL_ID],
                "mcp_tools": [_MCP_TOOL_NAME],
            },
        }
    )
    store.invalidate_store_cache()
    try:
        yield _SLUG
    finally:
        coll.delete_one({"_id": _SLUG})
        store.invalidate_store_cache()


@pytest.fixture
def registered_skill_entry():
    """经生产注册入口登记一个真实 skill 脚本入口，用例后卸载。"""
    from app.engine.tools.builtin.registry import (
        BuiltinToolSpec,
        register_skill_entrypoint,
        unregister_skill_entrypoints,
    )

    from app.engine.tools.datasources.news import get_stock_news

    spec = BuiltinToolSpec(
        tool_id=_SKILL_TOOL_ID,
        display_name="历史验证 skill 入口",
        domains=["CN"],
        markets=["CN"],
        fn=get_stock_news,
        inject_args={},
        description="历史工具装配测试用 skill 脚本入口",
    )
    assert register_skill_entrypoint(spec)
    try:
        yield _SKILL_TOOL_ID
    finally:
        unregister_skill_entrypoints(_SKILL_PREFIX)


@pytest.fixture
def mcp_tool_defs():
    """经生产包装器构造真实 MCP ToolDef 形态的外部工具。"""
    from app.llm.tools.wrappers import func_to_tooldef

    from app.engine.tools.datasources.fundamentals import get_stock_basic_info

    return [
        func_to_tooldef(
            get_stock_basic_info,
            name=_MCP_TOOL_NAME,
            description="历史工具装配测试用 MCP 工具",
        )
    ]


def _calc_names() -> set:
    return {t.name for t in calc_tool_defs()}


def _toolkit():
    from app.engine.agents.utils.agent_utils import Toolkit

    return Toolkit({"enable_mcp": True})


def test_past_date_only_calc_and_no_external(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    tools = build_tools_for_agent(
        historical_agent_spec,
        _toolkit(),
        mcp_tool_defs,
        state={"trade_date": "2024-12-31"},
    )
    names = {t.name for t in tools}
    assert len(tools) == len(calc_tool_defs())
    assert names == _calc_names()
    assert registered_skill_entry not in names
    assert _MCP_TOOL_NAME not in names


def test_today_keeps_skill_and_mcp(historical_agent_spec, registered_skill_entry, mcp_tool_defs):
    tools = build_tools_for_agent(
        historical_agent_spec,
        _toolkit(),
        mcp_tool_defs,
        state={"trade_date": shanghai_today()},
    )
    names = {t.name for t in tools}
    assert registered_skill_entry in names
    assert _MCP_TOOL_NAME in names
    assert _calc_names() <= names


def test_missing_date_is_ordinary(historical_agent_spec, registered_skill_entry, mcp_tool_defs):
    tools = build_tools_for_agent(
        historical_agent_spec,
        _toolkit(),
        mcp_tool_defs,
        state={},
    )
    names = {t.name for t in tools}
    assert registered_skill_entry in names
    assert _MCP_TOOL_NAME in names


def test_state_explicit_historical_overrides_missing_date(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    tools = build_tools_for_agent(
        historical_agent_spec,
        _toolkit(),
        mcp_tool_defs,
        state={"_historical_mode": True},
    )
    names = {t.name for t in tools}
    assert names == _calc_names()
    assert registered_skill_entry not in names
    assert _MCP_TOOL_NAME not in names


def test_state_flag_false_with_past_date_still_historical(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    tools = build_tools_for_agent(
        historical_agent_spec,
        _toolkit(),
        mcp_tool_defs,
        state={"_historical_mode": False, "trade_date": "2024-12-31"},
    )
    assert {t.name for t in tools} == _calc_names()


def test_toolkit_marker_not_used_for_historical_decision(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    """共享 toolkit 上的历史标记不生效，判定只看节点 state。"""
    toolkit = {"enable_mcp": True, "historical_mode": True, "prefetch_data": False}
    tools = build_tools_for_agent(
        historical_agent_spec,
        toolkit,
        mcp_tool_defs,
        state={"trade_date": shanghai_today()},
    )
    names = {t.name for t in tools}
    assert registered_skill_entry in names
    assert _MCP_TOOL_NAME in names


def test_generic_debater_extra_tools_historical(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    tools = _extra_tools_for(
        historical_agent_spec,
        True,
        _toolkit(),
        mcp_tool_defs,
        state={"trade_date": "2024-12-31"},
    )
    names = {t.name for t in tools}
    assert names == _calc_names()
    assert registered_skill_entry not in names
    assert _MCP_TOOL_NAME not in names


def test_generic_debater_extra_tools_normal(
    historical_agent_spec, registered_skill_entry, mcp_tool_defs
):
    tools = _extra_tools_for(
        historical_agent_spec,
        True,
        _toolkit(),
        mcp_tool_defs,
        state={"trade_date": shanghai_today()},
    )
    names = {t.name for t in tools}
    assert registered_skill_entry in names
    assert _MCP_TOOL_NAME in names
