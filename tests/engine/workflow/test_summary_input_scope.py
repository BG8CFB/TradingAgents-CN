"""总结输入范围的纯函数回归：planned_input_keys 与 prepare_summary_input。

仅使用真实 WorkflowSpec / CompiledPlan / resolve_inputs 与种子库数据，不调用 LLM。
"""

from app.engine.agents.stage_4.summary_agent import prepare_summary_input
from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.inputs import planned_input_keys, resolve_inputs
from app.engine.orchestrator.workflow.plan import PlannedSingle
from app.engine.orchestrator.workflow.seeds import load_workflow_seeds
from app.engine.orchestrator.workflow.spec import (
    ALL_UPSTREAM,
    CompileParams,
    NodeType,
    StageOverride,
    WorkflowSpec,
)


FAILED_REPORT = "  ❌ 分析失败：带工具模式下模型输出不是合法 JSON"
LEGACY_CORE_TAGS = (
    "trader_plan",
    "final_decision",
    "market_report",
    "news_report",
    "fundamentals_report",
    "sentiment_report",
    "risk_debate",
)


def _seed_spec(slug: str) -> WorkflowSpec:
    for entry in load_workflow_seeds():
        if entry["slug"] == slug:
            return WorkflowSpec.model_validate(entry)
    raise AssertionError(f"种子缺少工作流: {slug}")


def _summary_stage(plan):
    for stage in plan.stages:
        if isinstance(stage, PlannedSingle) and stage.node.kind == NodeType.SUMMARIZER:
            return stage
    raise AssertionError("编译计划缺少总结阶段")


def _scope_keys(scope: dict) -> set:
    return {key for keys in scope.values() for key in keys}


def _state_for(summary: PlannedSingle, *, reports: dict, fields: dict | None = None) -> dict:
    """按 executor 的方式用 resolve_inputs 生成 _stage_inputs 快照。"""
    state = {
        "company_of_interest": "000001",
        "trade_date": "2024-12-31",
        "reports": dict(reports),
    }
    state.update(fields or {})
    state["_stage_inputs"] = resolve_inputs(dict(summary.inputs), state)
    return state


def _custom_scope_spec() -> WorkflowSpec:
    """含自定义报告键、点路径、all_upstream 且总结后仍有阶段的真实工作流。"""
    return WorkflowSpec.model_validate(
        {
            "slug": "scope-custom",
            "name": "总结输入范围测试工作流",
            "nodes": [
                {
                    "slug": "early-node",
                    "type": "trader",
                    "execution": "single_turn",
                    "node_name": "Early Node",
                    "event_key": "early",
                    "report_keys": ["early_report", "custom_report"],
                },
                {
                    "slug": "side-a",
                    "type": "debater",
                    "execution": "single_turn",
                    "node_name": "Side A",
                    "event_key": "side_a",
                    "report_keys": ["side_a_report"],
                },
                {
                    "slug": "judge-a",
                    "type": "judge",
                    "execution": "single_turn",
                    "node_name": "Judge A",
                    "event_key": "judge_a",
                    "report_keys": ["judge_report"],
                },
                {
                    "slug": "late-node",
                    "type": "trader",
                    "execution": "single_turn",
                    "node_name": "Late Node",
                    "event_key": "late",
                    "report_keys": ["late_report"],
                },
                {
                    "slug": "summary",
                    "type": "summarizer",
                    "execution": "single_turn",
                    "node_name": "Summary Agent",
                    "event_key": "summary",
                    "report_keys": [],
                },
            ],
            "stages": [
                {"id": "early", "mode": "single", "node": "early-node", "inputs": {}},
                {
                    "id": "debate",
                    "mode": "debate",
                    "state_key": "custom_state",
                    "sides": ["side-a"],
                    "judge": "judge-a",
                    "rounds": 0,
                    "report_view": "generic",
                    "inputs": {},
                },
                {
                    "id": "summary",
                    "mode": "single",
                    "node": "summary",
                    "inputs": {
                        "analyst_reports": ["early_report", "custom_report", "late_report"],
                        "custom_view": "custom_state.judge_decision",
                        "all_reports": ALL_UPSTREAM,
                    },
                },
                {"id": "late", "mode": "single", "node": "late-node", "inputs": {}},
            ],
        }
    )


def test_planned_input_keys_requires_plan_and_summary_stage():
    plan = compile_workflow(_seed_spec("quick-2stage"), CompileParams())
    summary = _summary_stage(plan)
    trader = next(
        stage
        for stage in plan.stages
        if isinstance(stage, PlannedSingle) and stage.node.kind == NodeType.TRADER
    )

    assert planned_input_keys(None, summary) is None
    assert planned_input_keys(plan, None) is None
    assert planned_input_keys(plan, trader) is None


def test_planned_input_keys_intersects_selected_prior_outputs():
    plan = compile_workflow(
        _seed_spec("default-4stage"),
        CompileParams(
            selected_nodes=("market-analyst", "financial-news-analyst"),
            stage_overrides={"risk_debate": StageOverride(enabled=False)},
        ),
    )
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)

    assert isinstance(scope, dict)
    assert all(
        isinstance(slot, str)
        and isinstance(keys, tuple)
        and all(isinstance(key, str) for key in keys)
        for slot, keys in scope.items()
    )
    assert "market_report" in scope.get("analyst_reports", ())
    assert "financial_news_report" in scope.get("analyst_reports", ())
    assert "fundamentals_report" not in scope.get("analyst_reports", ())
    assert "trader_investment_plan" in scope.get("trader_plan", ())
    assert not scope.get("risk_debate_history")

    flat = _scope_keys(scope)
    for excluded in (
        "fundamentals_report",
        "social_media_report",
        "short_term_capital_report",
        "china_market_report",
    ):
        assert excluded not in flat
    assert not any("risk_debate" in key for key in flat)


def test_quick_workflow_scope_omits_unselected_stage_tags_and_labels():
    plan = compile_workflow(_seed_spec("quick-2stage"), CompileParams())
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)

    assert scope is not None
    assert "market_report" in scope.get("analyst_reports", ())
    assert "short_term_capital_report" in scope.get("analyst_reports", ())
    flat = _scope_keys(scope)
    assert not any(
        token in key
        for key in flat
        for token in ("news", "fundamentals", "social_media", "risk_debate")
    )

    state = _state_for(
        summary,
        reports={
            "market_report": "MARKET_VALID_MARKER",
            "short_term_capital_report": "CAPITAL_VALID_MARKER",
        },
        fields={"trader_investment_plan": "TRADER_PLAN_MARKER"},
    )
    prompt, assessment = prepare_summary_input(state, input_scope=scope)

    assert "<market_report>MARKET_VALID_MARKER</market_report>" in prompt
    assert "CAPITAL_VALID_MARKER" in prompt
    for tag in ("news_report", "fundamentals_report", "sentiment_report", "risk_debate"):
        assert f"<{tag}>" not in prompt
    assert assessment["missing_labels"] == []
    assert assessment["degraded_inputs"] == []
    assert assessment["all_non_empty_failed"] is False


def test_selected_empty_and_failed_inputs_keep_hints():
    plan = compile_workflow(
        _seed_spec("default-4stage"),
        CompileParams(
            selected_nodes=(
                "market-analyst",
                "financial-news-analyst",
                "fundamentals-analyst",
                "social-media-analyst",
            ),
            stage_overrides={"risk_debate": StageOverride(enabled=False)},
        ),
    )
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)
    state = _state_for(
        summary,
        reports={
            "market_report": FAILED_REPORT,
            "financial_news_report": "",
            "fundamentals_report": "FUNDAMENTALS_VALID_MARKER",
            "social_media_report": "SOCIAL_VALID_MARKER",
        },
        fields={
            "trader_investment_plan": "TRADER_PLAN_VALID_MARKER",
            "final_trade_decision": "FINAL_DECISION_VALID_MARKER",
        },
    )
    prompt, assessment = prepare_summary_input(state, input_scope=scope)

    assert set(assessment["missing_labels"]) == {"市场报告", "新闻报告"}
    assert set(assessment["degraded_inputs"]) == {"市场报告"}
    assert assessment["all_non_empty_failed"] is False
    assert "市场报告" in prompt and "新闻报告" in prompt
    assert "带工具模式" not in prompt
    assert "<market_report>" in prompt and "<news_report>" in prompt
    assert "<risk_debate>" not in prompt

    quick_plan = compile_workflow(_seed_spec("quick-2stage"), CompileParams())
    quick_summary = _summary_stage(quick_plan)
    quick_scope = planned_input_keys(quick_plan, quick_summary)
    failed_state = _state_for(
        quick_summary,
        reports={
            "market_report": FAILED_REPORT,
            "short_term_capital_report": FAILED_REPORT,
        },
        fields={"trader_investment_plan": FAILED_REPORT},
    )
    _, failed_assessment = prepare_summary_input(failed_state, input_scope=quick_scope)

    assert failed_assessment["all_non_empty_failed"] is True
    assert {"市场报告", "交易计划", "最终决策"} <= set(
        failed_assessment["degraded_inputs"]
    )
    assert "新闻报告" not in failed_assessment["missing_labels"]


def test_report_aliases_map_to_core_labels_with_scope():
    plan = compile_workflow(
        _seed_spec("default-4stage"),
        CompileParams(
            selected_nodes=("market-analyst", "financial-news-analyst", "social-media-analyst"),
            stage_overrides={"risk_debate": StageOverride(enabled=False)},
        ),
    )
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)

    assert "financial_news_report" in scope.get("analyst_reports", ())
    assert "social_media_report" in scope.get("analyst_reports", ())
    assert "fundamentals_report" not in scope.get("analyst_reports", ())

    fields = {
        "trader_investment_plan": "TRADER_PLAN_VALID_MARKER",
        "final_trade_decision": "FINAL_DECISION_VALID_MARKER",
    }
    state = _state_for(
        summary,
        reports={
            "market_report": "MARKET_VALID_MARKER",
            "financial_news_report": "FINANCIAL_NEWS_MARKER",
            "social_media_report": "SOCIAL_MEDIA_MARKER",
        },
        fields=fields,
    )
    prompt, assessment = prepare_summary_input(state, input_scope=scope)

    assert "<news_report>FINANCIAL_NEWS_MARKER</news_report>" in prompt
    assert "<sentiment_report>SOCIAL_MEDIA_MARKER</sentiment_report>" in prompt
    assert assessment["missing_labels"] == []
    assert "<fundamentals_report>" not in prompt

    empty_state = _state_for(
        summary,
        reports={
            "market_report": "MARKET_VALID_MARKER",
            "financial_news_report": "",
            "social_media_report": "",
        },
        fields=fields,
    )
    empty_prompt, empty_assessment = prepare_summary_input(empty_state, input_scope=scope)

    assert set(empty_assessment["missing_labels"]) == {"新闻报告", "情绪报告"}
    assert empty_assessment["degraded_inputs"] == []
    assert "<news_report>" in empty_prompt and "<sentiment_report>" in empty_prompt
    assert "<fundamentals_report>" not in empty_prompt


def test_custom_report_point_path_all_upstream_and_later_stage_outputs():
    spec = _custom_scope_spec()
    plan = compile_workflow(spec, CompileParams())
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)

    assert scope is not None
    assert set(scope.get("analyst_reports", ())) == {"early_report", "custom_report"}
    assert scope.get("custom_view")
    all_reports = set(scope.get("all_reports", ()))
    assert {
        "early_report",
        "custom_report",
        "side_a_report",
        "judge_report",
    } <= all_reports
    assert "late_report" not in all_reports

    state = _state_for(
        summary,
        reports={
            "early_report": "EARLY_REPORT_MARKER",
            "custom_report": "CUSTOM_REPORT_MARKER",
            "side_a_report": "DEBATE_SIDE_MARKER",
            "judge_report": "JUDGE_MARKER",
            "late_report": "LATE_REPORT_MARKER",
        },
        fields={"custom_state": {"judge_decision": "POINT_PATH_MARKER", "rounds": []}},
    )
    prompt, assessment = prepare_summary_input(state, input_scope=scope)

    for marker in ("EARLY_REPORT_MARKER", "CUSTOM_REPORT_MARKER", "POINT_PATH_MARKER"):
        assert marker in prompt
    assert "DEBATE_SIDE_MARKER" in prompt and "JUDGE_MARKER" in prompt
    assert "LATE_REPORT_MARKER" not in prompt
    assert assessment["missing_labels"] == []
    assert assessment["degraded_inputs"] == []

    disabled_plan = compile_workflow(
        spec,
        CompileParams(stage_overrides={"debate": StageOverride(enabled=False)}),
    )
    disabled_summary = _summary_stage(disabled_plan)
    disabled_scope = planned_input_keys(disabled_plan, disabled_summary)

    assert disabled_scope is not None
    assert not disabled_scope.get("custom_view")
    disabled_prompt, _ = prepare_summary_input(state, input_scope=disabled_scope)
    assert "POINT_PATH_MARKER" not in disabled_prompt
    assert "DEBATE_SIDE_MARKER" not in disabled_prompt and "JUDGE_MARKER" not in disabled_prompt


def test_scope_excludes_undeclared_reports_from_blackboard_bypass():
    plan = compile_workflow(
        _seed_spec("default-4stage"),
        CompileParams(
            selected_nodes=("market-analyst",),
            stage_overrides={"risk_debate": StageOverride(enabled=False)},
        ),
    )
    summary = _summary_stage(plan)
    scope = planned_input_keys(plan, summary)
    state = _state_for(
        summary,
        reports={
            "market_report": "MARKET_IN_SCOPE_MARKER",
            "fundamentals_report": "BYPASS_FUNDAMENTALS_MARKER",
            "social_media_report": "BYPASS_SOCIAL_MARKER",
            "short_term_capital_report": "BYPASS_CAPITAL_MARKER",
        },
        fields={
            "risk_debate_state": {"history": "UNSELECTED_RISK_MARKER"},
            "trader_investment_plan": "TRADER_PLAN_IN_SCOPE_MARKER",
            "final_trade_decision": "FINAL_DECISION_IN_SCOPE_MARKER",
        },
    )
    prompt, assessment = prepare_summary_input(state, input_scope=scope)

    assert "<market_report>MARKET_IN_SCOPE_MARKER</market_report>" in prompt
    for marker in (
        "BYPASS_FUNDAMENTALS_MARKER",
        "BYPASS_SOCIAL_MARKER",
        "BYPASS_CAPITAL_MARKER",
        "UNSELECTED_RISK_MARKER",
    ):
        assert marker not in prompt
    for tag in ("fundamentals_report", "sentiment_report", "news_report"):
        assert f"<{tag}>" not in prompt
    assert assessment["missing_labels"] == []


def test_legacy_without_plan_scope_keeps_full_core_prompt():
    state = {
        "company_of_interest": "000001",
        "trade_date": "2024-12-31",
        "_stage_inputs": {
            "analyst_reports": {"market_report": "LEGACY_MARKET_MARKER"},
            "trader_plan": "",
            "final_decision": "",
            "risk_debate_history": {},
        },
    }
    prompt, assessment = prepare_summary_input(state, input_scope=None)

    for tag in LEGACY_CORE_TAGS:
        assert f"<{tag}>" in prompt
    assert "LEGACY_MARKET_MARKER" in prompt
    assert set(assessment["missing_labels"]) == {
        "交易计划",
        "最终决策",
        "新闻报告",
        "基本面报告",
        "情绪报告",
        "风险辩论",
    }
    assert assessment["degraded_inputs"] == []
    assert assessment["all_non_empty_failed"] is False
