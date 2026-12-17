"""quick-2stage 分析工作流种子验收：仅规格声明、可加载/校验/编译出预期阶段与执行单元。

全真 I/O：读取真实 config/seeds/workflows.json，校验走 validator（含 registry 锚点），
编译走纯函数 compile_workflow；不调用 LLM、不访问外网。
"""

from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.plan import PlannedBatch, PlannedSingle
from app.engine.orchestrator.workflow.seeds import load_workflow_seeds
from app.engine.orchestrator.workflow.spec import CompileParams, WorkflowSpec
from app.engine.orchestrator.workflow.validator import validate, validate_or_raise


def _quick_seed() -> dict:
    for entry in load_workflow_seeds():
        if entry["slug"] == "quick-2stage":
            return entry
    raise AssertionError("种子中缺少工作流 quick-2stage")


def test_all_builtin_seeds_declare_builtin_true():
    for entry in load_workflow_seeds():
        assert entry["builtin"] is True, entry["slug"]
        for node in entry["nodes"]:
            assert node["builtin"] is True, (entry["slug"], node["slug"])


def test_quick_seed_validates_with_anchor():
    spec = WorkflowSpec.model_validate(_quick_seed())
    assert validate(spec) == []
    validate_or_raise(spec)  # 含 registry 锚点，不抛


def test_quick_seed_compiles_expected_stages_and_units():
    spec = WorkflowSpec.model_validate(_quick_seed())
    plan = compile_workflow(spec, CompileParams())
    assert [s.stage_id for s in plan.stages] == ["analysts", "trader", "summary"]

    batch, trader, summary = plan.stages
    assert isinstance(batch, PlannedBatch)
    assert list(batch.slugs) == ["market-analyst", "short-term-capital-analyst"]
    assert batch.concurrency == 2
    assert isinstance(trader, PlannedSingle)
    assert trader.node.slug == "trader"
    assert isinstance(summary, PlannedSingle)
    assert summary.node.slug == "summary"
    # 2 名分析师并行 + trader + summary
    assert plan.total_units() == 4
    # 无辩论阶段，terminal 契约缺省（runtime 走默认回退链取 trader_investment_plan）
    assert not any(s.__class__.__name__ == "PlannedDebate" for s in plan.stages)
    assert plan.terminal is None


def test_quick_seed_default_selection_keeps_both_analysts():
    """dry-run 默认传入全部 phase1 slug 时不应裁掉 quick 工作流的固定分析师。"""
    spec = WorkflowSpec.model_validate(_quick_seed())
    params = CompileParams(selected_nodes=(
        "financial-news-analyst", "china-market-analyst", "market-analyst",
        "social-media-analyst", "fundamentals-analyst", "short-term-capital-analyst",
    ))
    plan = compile_workflow(spec, params)
    batch = plan.stages[0]
    assert list(batch.slugs) == ["market-analyst", "short-term-capital-analyst"]
