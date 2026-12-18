"""单股自定义选择测试：任意分析师子集与任意阶段开关均可执行，缺失输入按占位降级。"""

import pytest

from app.engine.orchestrator.pipeline import PipelineDeps, run_pipeline
from app.engine.orchestrator.workflow.compiler import CompileError, compile_workflow
from app.engine.orchestrator.workflow.loader import load_default_spec
from app.engine.orchestrator.workflow.spec import CompileParams, StageOverride
from tests.engine.workflow.test_golden_equivalence import _FixedReplyClient, _ListSink


async def _run(config: dict, selected: list) -> dict:
    deps = PipelineDeps(
        analyst_client=_FixedReplyClient("分析师报告：均线多头排列。"),
        debate_client=_FixedReplyClient("阶段输出：综合判断为积极。"),
        toolkit=None,
        config=dict(config),
    )
    state = await run_pipeline(
        deps,
        "000001",
        "2024-12-31",
        selected_analysts=list(selected),
        event_sink=_ListSink(),
    )
    return state


@pytest.mark.asyncio
@pytest.mark.usefixtures("workflow_replay_db")
async def test_any_analyst_subset_runs_without_required_rejection():
    """只选新闻分析师（未选市场技术/短线资金）也能完成流水线，缺失由下游占位降级。"""
    state = await _run(
        {
            "phase2_enabled": True,
            "phase3_enabled": True,
            "stage_overrides": {
                "summary": {"enabled": False},
            },
        },
        ["financial-news-analyst"],
    )
    assert state.get("financial_news_report")
    assert state.get("trader_investment_plan")
    # 未选择市场/短线资金：对应报告为空，下游仍产出
    assert not state.get("market_report")
    assert not state.get("short_term_capital_report")


@pytest.mark.asyncio
@pytest.mark.usefixtures("workflow_replay_db")
async def test_disable_trader_and_summary_stages():
    """关闭交易员与总结阶段后仍可执行（仅分析师+辩论），不抛 CompileError。"""
    state = await _run(
        {
            "phase2_enabled": True,
            "phase3_enabled": False,
            "stage_overrides": {
                "trader": {"enabled": False},
                "summary": {"enabled": False},
            },
        },
        ["market-analyst", "short-term-capital-analyst"],
    )
    assert state.get("market_report")
    assert (state.get("reports") or {}).get("bull_researcher")
    assert not state.get("trader_investment_plan")


@pytest.mark.asyncio
@pytest.mark.usefixtures("workflow_replay_db")
async def test_disable_risk_debate_keeps_trader_decision():
    """关闭风险管理辩论：交易员仍产出计划，总结阶段正常运行。"""
    state = await _run(
        {
            "phase2_enabled": False,
            "phase3_enabled": False,
            "stage_overrides": {
                "risk_debate": {"enabled": False},
            },
        },
        ["market-analyst"],
    )
    assert state.get("trader_investment_plan")


def test_disable_all_stages_rejected():
    spec, _ = load_default_spec()
    all_off = {
        stage.id: StageOverride(enabled=False)
        for stage in spec.stages
    }
    with pytest.raises(CompileError, match="至少需要启用一个阶段"):
        compile_workflow(spec, CompileParams(selected_nodes=("market-analyst",), stage_overrides=all_off))


def test_disable_trader_compiles_without_trader_stage():
    spec, _ = load_default_spec()
    plan = compile_workflow(
        spec,
        CompileParams(
            selected_nodes=("market-analyst",),
            stage_overrides={"trader": StageOverride(enabled=False)},
        ),
    )
    assert "trader" not in [s.stage_id for s in plan.stages]
    assert any(s.stage_id == "summary" for s in plan.stages)
