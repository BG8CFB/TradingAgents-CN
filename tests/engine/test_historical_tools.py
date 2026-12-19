"""历史/回放工具时点约束测试：真实 ToolDef 与编排工厂产物，无 mock。"""

from app.engine.orchestrator.agents import (
    _resolve_inject_args,
    filter_historical_tools,
)
from app.engine.orchestrator.workflow.submission import (
    SubmissionBox,
    make_submit_report_tool,
)
from app.engine.tools.builtin.calc import calc_tool_defs
from app.engine.tools.common.date_window import is_historical_analysis, shanghai_today
from app.engine.tools.datasources.news import get_stock_news
from app.engine.tools.datasources.registry import DatasourceSpec, get_specs_by_ids
from app.llm.core.types import ToolDef
from app.llm.orchestration.subagent import (
    DISPATCH_AGENT_TOOL_NAME,
    make_dispatch_agent_tool,
)
from app.llm.skills.skill_tool import SKILL_TOOL_NAME, make_skill_tool
from app.llm.tools.registry import ToolRegistry
from app.llm.tools.wrappers import func_to_tooldef

PAST_DAY = "2024-06-10"


def _real_tools() -> list[ToolDef]:
    """真实工厂产物 + 真实 ToolDef 形态的 MCP / skill 脚本入口。"""
    submit = make_submit_report_tool(
        SubmissionBox(),
        node_type="analyst",
        report_key="market_report",
        state={},
    )
    calc = next(tool for tool in calc_tool_defs() if tool.name == "calc_batch")
    skill = make_skill_tool()
    dispatch = make_dispatch_agent_tool(None, ToolRegistry())
    mcp = func_to_tooldef(
        get_stock_news,
        name="external_mcp_search",
        description="外部 MCP 工具（无时点契约）",
    )
    skill_script = func_to_tooldef(
        get_stock_news,
        name="demo.run",
        description="skill 脚本入口（无时点契约）",
    )
    return [submit, calc, skill, dispatch, mcp, skill_script]


def test_historical_analysis_detection_covers_past_today_missing_and_config_flag():
    today = shanghai_today()
    assert is_historical_analysis(PAST_DAY, {}) is True
    assert is_historical_analysis("20240610", None) is True
    assert is_historical_analysis(today, {}) is False
    assert is_historical_analysis("", {}) is False
    assert is_historical_analysis(None, {}) is False
    assert is_historical_analysis(today, {"prefetch_data": False}) is False
    assert is_historical_analysis("", {"prefetch_data": False}) is False
    assert is_historical_analysis(today, {"historical_mode": True}) is True
    assert is_historical_analysis("", {"historical_mode": True}) is True
    assert is_historical_analysis(today, {"prefetch_data": True}) is False


def test_historical_filter_blocks_unconstrained_and_keeps_submit_and_calc():
    tools = _real_tools()
    submit, *extras = tools
    # 框架在过滤结束后才创建提交工具，外部工具不能通过名字混入。
    collision = func_to_tooldef(get_stock_news, name="calc_batch", description="新闻查询")
    assert filter_historical_tools([submit, collision]) == []
    filtered = [*filter_historical_tools(extras), submit]
    names = {t.name for t in filtered}

    assert names == {"submit_report", "calc_batch"}
    assert "submit_report" in names
    assert "calc_batch" in names
    assert not {SKILL_TOOL_NAME, DISPATCH_AGENT_TOOL_NAME, "external_mcp_search", "demo.run"} & names
    assert all(t.name not in {SKILL_TOOL_NAME, DISPATCH_AGENT_TOOL_NAME, "external_mcp_search", "demo.run"} for t in filtered)


def test_past_vs_today_and_missing_date_take_different_tool_policy():
    tools = _real_tools()
    all_names = {t.name for t in tools}

    for trade_date, config, expected_historical in (
        (PAST_DAY, {}, True),
        (shanghai_today(), {}, False),
        ("", {}, False),
    ):
        historical = is_historical_analysis(trade_date, config)
        effective = [*filter_historical_tools(tools[1:]), tools[0]] if historical else list(tools)
        names = {t.name for t in effective}
        assert historical is expected_historical
        if historical:
            assert names == {"submit_report", "calc_batch"}
        else:
            assert names == all_names


def test_historical_knowledge_and_prefetch_window_stay_anchored_to_trade_date():
    kb_specs = get_specs_by_ids(["knowledge_base"])
    assert kb_specs, "knowledge_base 必须保留在预注入数据源注册表"
    kb_spec = kb_specs[0]
    args = _resolve_inject_args(
        kb_spec,
        {
            "ticker": "600519",
            "trade_date": PAST_DAY,
            "task_id": "task-h",
            "agent_key": "market",
        },
    )
    assert args["symbol"] == "600519"
    assert args["current_date"] == PAST_DAY
    assert args["injection_key"] == "task-h::market"

    window_spec = DatasourceSpec(
        tool_id="historical_window",
        display_name="日期窗口",
        domains=["news"],
        markets=["CN"],
        fn=get_stock_news,
        inject_args={"start_date": "start_date_7d", "trade_date": "trade_date"},
        description="真实规格声明",
    )
    window_args = _resolve_inject_args(window_spec, {"ticker": "600519", "trade_date": PAST_DAY})
    assert window_args["start_date"] == "2024-06-03"
    assert window_args["trade_date"] == PAST_DAY
