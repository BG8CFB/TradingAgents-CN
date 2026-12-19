"""服务节点工作流（service）验收：筛选 / 验证评分审核 / 复盘沉淀以规格编排。

全真 I/O：真实 MongoDB 测试库、真实服务层；不调用外部 LLM 或数据源。
"""

import asyncio
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.requires_db

from app.core.async_utils import set_main_loop
from app.core.database import close_database, get_mongo_db, init_database
from app.engine.orchestrator.pipeline import PipelineDeps
from app.engine.orchestrator.state import create_initial_state
from app.engine.orchestrator.workflow import store
from app.engine.orchestrator.workflow.compiler import CompileError, compile_workflow
from app.engine.orchestrator.workflow.executor import run_compiled
from app.engine.orchestrator.workflow.loader import WorkflowLoadError, load_analysis_workflow
from app.engine.orchestrator.workflow.seeds import load_workflow_seeds
from app.engine.orchestrator.workflow.service_nodes import (
    get_service_handler,
    register_service_handler,
    unregister_service_handler,
)
from app.engine.orchestrator.workflow.spec import CompileParams, WorkflowSpec
from app.engine.orchestrator.workflow.validator import validate
from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION
from app.services.workflow_runner_service import (
    ServiceWorkflowError,
    VerificationOrderError,
    planned_service_slugs,
    run_service_workflow,
)
from app.services.workflow_service_nodes import ServiceNodeNoSignalError

SERVICE_FLOWS = ("flow-screening", "flow-verification", "flow-review-learning")
ANALYSIS_STAGES = (
    {"mode": "single", "node": "market-analyst"},
    {"mode": "parallel_batch", "nodes": [{"ref": "market-analyst"}]},
    {"mode": "parallel_batch", "pool": "phase1_analysts"},
)


@pytest.fixture
async def db():
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await init_database()
    set_main_loop(asyncio.get_running_loop())
    try:
        yield get_mongo_db()
    finally:
        set_main_loop(None)
        await close_database()
        reset_client()


def _seed_spec(slug: str) -> WorkflowSpec:
    for entry in load_workflow_seeds():
        if entry["slug"] == slug:
            return WorkflowSpec.model_validate(entry)
    raise AssertionError(f"种子中缺少工作流 {slug}")


def _clone(slug: str) -> dict:
    return {**_seed_spec(slug).model_dump(mode="json"), "slug": f"{slug}-copy", "builtin": False}


async def _run_flow(slug: str, params: dict) -> dict:
    spec = _seed_spec(slug)
    plan = compile_workflow(spec, CompileParams())
    deps = PipelineDeps(
        analyst_client=None,
        debate_client=None,
        toolkit=None,
        config={"service_params": params},
    )
    state = create_initial_state("000001", "2026-12-17")
    await run_compiled(plan, deps, state, event_sink=None, mcp_tools=[], node_timings={})
    return state


async def test_critical_service_failure_is_not_retried(db):
    """验证评分缺任务时只调用一次，失败必须上抛并留下未重试的记录。"""
    plan = compile_workflow(_seed_spec("flow-verification"), CompileParams())
    deps = PipelineDeps(analyst_client=None, debate_client=None, toolkit=None, config={})
    state = create_initial_state("000001", "2026-12-17")
    with pytest.raises(ValueError, match="task_id"):
        await run_compiled(plan, deps, state, event_sink=None, mcp_tools=[], node_timings={})
    assert len(state["errors"]) == 1
    assert state["errors"][0]["retried"] is False
    assert not state.get("service_results")


def test_service_flow_seeds_validate_and_compile():
    seeds = {w["slug"]: w for w in load_workflow_seeds()}
    for slug in SERVICE_FLOWS:
        seed = seeds[slug]
        assert seed["builtin"] is True
        assert all(node["builtin"] is True for node in seed["nodes"])
        spec = WorkflowSpec.model_validate(seed)
        assert spec.builtin is True
        assert validate(spec) == []
        plan = compile_workflow(spec, CompileParams())
        assert plan.stages, slug
        assert spec.terminal is None
        for node in spec.nodes:
            assert node.type.value == "service"
            assert get_service_handler(node.slug) is not None


def test_service_handler_registry_override():
    handler = get_service_handler("screening-run")
    assert handler is not None
    register_service_handler("test-only-service", handler)
    try:
        assert get_service_handler("test-only-service") is handler
    finally:
        unregister_service_handler("test-only-service")
    assert get_service_handler("test-only-service") is None


async def test_flow_screening_executes_via_workflow_spec(db):
    state = await _run_flow(
        "flow-screening",
        {
            "conditions": {
                "logic": "AND",
                "children": [{"field": "pe_ttm", "operator": "<=", "value": 20}],
            },
            "market": "CN",
            "limit": 5,
        },
    )
    report = state["reports"].get("screening_result", "")
    assert "筛选完成" in report
    data = state["service_results"]["screening-run"]
    assert data["kind"] == "conditions"
    assert "total" in data and "items" in data


async def test_flow_review_learning_runs_two_service_nodes(db):
    state = await _run_flow(
        "flow-review-learning",
        {
            "symbol": "000001",
            "market": "CN",
            "as_of_date": "2026-09-30",
            "verdict": "partial",
            "summary": "测试复盘：数据缺失导致结论偏保守",
            "actor": "workflow-test",
        },
    )
    record = state["service_results"]["review-create"]
    promoted = state["service_results"]["review-promote"]
    assert record["record_id"]
    assert "review_promote_result" in state["reports"]
    entry = promoted["entry"]
    assert entry["source"]["review_record_id"] == record["record_id"]
    assert promoted["review_record"]["record_id"] == record["record_id"]
    assert entry["entry_id"] in (promoted["review_record"].get("knowledge_entry_ids") or [])

    # 清理本用例产生的应用层记录
    await db.review_records.delete_many({"record_id": record["record_id"]})
    await db.knowledge_entries.delete_many({"entry_id": entry["entry_id"]})


@pytest.mark.parametrize("create_slug", ["review-create", " review-create "])
async def test_review_promotion_is_bound_to_new_record_and_distinct_input(threaded_mongo_db, create_slug):
    """同一组合流程只能晋升本次生成的复盘，草稿和经验正文分别取值。"""
    db = threaded_mongo_db
    raw = _clone("flow-review-learning")
    raw["nodes"][0]["slug"] = raw["stages"][0]["node"] = create_slug
    store.save_workflow_spec(raw)
    state = await run_service_workflow(
        raw["slug"],
        {
            "actor": "workflow-test",
            "record_id": "unrelated-record",
            "payload": {
                "symbol": "000001",
                "market": "CN",
                "as_of_date": "2026-09-30",
                "summary": "草稿只描述当时的数据缺口",
                "verdict": "partial",
            },
            "promotion": {"lesson": "判断量能前先列出缺失的行情日", "tags": ["行情"]},
        },
    )
    record = state["service_results"][create_slug]
    entry = state["service_results"]["review-promote"]["entry"]
    try:
        assert entry["source"]["review_record_id"] == record["record_id"]
        assert entry["lesson"] == "判断量能前先列出缺失的行情日"
        assert entry["review_status"] == "pending_review"
        assert entry["tags"] == ["行情"]
    finally:
        await db.review_records.delete_one({"record_id": record["record_id"]})
        await db.knowledge_entries.delete_one({"entry_id": entry["entry_id"]})


@pytest.mark.parametrize("position", ["parallel_batch", "side", "judge"])
def test_active_service_node_only_allowed_in_single_stage(position):
    raw = _clone("default-4stage")
    raw["nodes"].extend(_clone("flow-screening")["nodes"])
    mode = "parallel_batch" if position == "parallel_batch" else "debate"
    stage = next(stage for stage in raw["stages"] if stage["mode"] == mode)
    raw["stages"] = [stage]
    if mode == "parallel_batch":
        stage.update(pool=None, nodes=[{"ref": "screening-run", "disabled": True}, {"ref": "market-analyst"}])
        assert validate(WorkflowSpec.model_validate(raw)) == []
        stage["nodes"][0]["disabled"] = False
    else:
        stage["inputs"] = {}
        assert validate(WorkflowSpec.model_validate(raw)) == []
        if position == "side":
            stage["sides"][0] = "screening-run"
        else:
            stage["judge"] = "screening-run"
    errors = validate(WorkflowSpec.model_validate(raw))
    assert any(stage["id"] in err and "screening-run" in err and "single" in err for err in errors)


@pytest.mark.parametrize("stage", ANALYSIS_STAGES)
async def test_service_library_does_not_hide_an_active_analyst(threaded_mongo_db, stage):
    raw = _clone("flow-screening")
    raw["stages"][0]["disabled"] = True
    raw["stages"].append({"id": "analysis", **stage})
    store.save_workflow_spec(raw)
    spec, _ = load_analysis_workflow(raw["slug"])
    assert not spec.service_only
    plan = compile_workflow(spec, CompileParams(
        selected_nodes=("market-analyst",), stage_overrides={"screening": {"enabled": True}}
    ))
    assert [s.stage_id for s in plan.stages] == ["analysis"]
    with pytest.raises(ServiceWorkflowError, match="分析任务入口"):
        await run_service_workflow(raw["slug"])
    assert await threaded_mongo_db[SERVICE_RUNS_COLLECTION].count_documents({}) == 0


def test_empty_service_plan_keeps_category_but_cannot_run():
    raw = _clone("flow-screening")
    raw["stages"][0]["disabled"] = True
    spec = WorkflowSpec.model_validate(raw)
    assert spec.service_only
    with pytest.raises(CompileError, match="至少需要启用一个阶段"):
        compile_workflow(spec, CompileParams(stage_overrides={"screening": {"enabled": True}}))


@pytest.mark.parametrize("stage", ANALYSIS_STAGES)
async def test_mixed_active_stages_are_rejected_on_load_and_run(threaded_mongo_db, stage):
    raw = _clone("flow-screening")
    raw["stages"].append({"id": "analysis", **stage})
    message = "业务节点与分析节点不能同时启用"
    assert any(message in err for err in validate(WorkflowSpec.model_validate(raw)))
    # 旧版本可能已经保存了混合规格，两种执行入口都必须在节点运行前拦住。
    store.save_workflow_spec(raw)
    with pytest.raises(WorkflowLoadError, match=message):
        load_analysis_workflow(raw["slug"])
    with pytest.raises(WorkflowLoadError, match=message):
        await run_service_workflow(raw["slug"])
    assert await threaded_mongo_db[SERVICE_RUNS_COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize("deleted", [True, False])
async def test_promote_only_ignores_unused_nodes(threaded_mongo_db, deleted):
    from app.services.review_service import ReviewService

    raw = _clone("flow-review-learning")
    if deleted:
        raw["stages"].pop(0)
    else:
        raw["stages"][0]["disabled"] = True
    raw["nodes"].extend(_clone("quick-2stage")["nodes"])
    raw["stages"].extend([
        {"id": "idle", "mode": "single", "node": "trader", "disabled": True},
        {"id": "batch", "mode": "parallel_batch", "nodes": [{"ref": "market-analyst", "disabled": True}]},
    ])
    store.save_workflow_spec(raw)
    with pytest.raises(WorkflowLoadError, match="业务工作流"):
        load_analysis_workflow(raw["slug"])
    spec = WorkflowSpec.model_validate(raw)
    overrides = {stage.id: {"enabled": True} for stage in spec.stages}
    plan = compile_workflow(spec, CompileParams(stage_overrides=overrides))
    assert [s.stage_id for s in plan.stages] == ["review-promote"]
    payload = {"symbol": "000001", "market": "CN", "as_of_date": "2026-09-30", "summary": "检查成交量缺口"}
    record = await ReviewService().create_review_record(payload, actor="workflow-test")
    result = await run_service_workflow(
        raw["slug"], {"record_id": record["record_id"], "payload": payload, "promotion": {"lesson": "核对停牌日"}},
        actor="workflow-test",
    )
    assert list(result["service_results"]) == ["review-promote"]
    assert result["service_results"]["review-promote"]["entry"]["source"]["review_record_id"] == record["record_id"]
    assert await threaded_mongo_db.review_records.count_documents({}) == 1


async def _verification_task(db, *, scored=True):
    from app.services.verification_service import VerificationService

    await db.verification_tasks.insert_one({
        "task_id": "wf-review", "user_id": "owner", "symbol": "000001", "market": "CN",
        "as_of_date": "2026-06-01", "horizon": "short", "horizon_days": 7,
        "status": "scored" if scored else "analyzed",
        "decision": {"signal": "Buy"} if scored else {},
        "outcome": {"settlement_status": "settled", "return_pct": 6.0} if scored else None,
        "prelim_score": {"direction_hit": True} if scored else None,
        "updated_at": datetime(2026, 6, 15, tzinfo=timezone.utc),
    })
    task = await VerificationService().get_task("wf-review")
    return {
        "task_id": task["task_id"], "expected_task_updated_at": task["updated_at"],
        "review": {"verdict": "partial", "reason": "方向符合，区间待核对"},
    }


@pytest.mark.parametrize("following", ["verification-score", "verification-review", " verification-score "])
async def test_review_must_be_last_verification_write(threaded_mongo_db, following):
    db = threaded_mongo_db
    raw = _clone("flow-verification")
    if following.strip() == "verification-score":
        raw["nodes"][0]["slug"] = following
    raw["stages"] = [raw["stages"][1], {"id": "again", "mode": "single", "node": following}]
    store.save_workflow_spec(raw)
    spec = WorkflowSpec.model_validate(raw)
    with pytest.raises(VerificationOrderError, match="复核"):
        planned_service_slugs(compile_workflow(spec, CompileParams()))
    preview = compile_workflow(spec, CompileParams(stage_overrides={"again": {"enabled": False}}))
    assert planned_service_slugs(preview) == ["verification-review"]
    params = await _verification_task(db)
    before = await db.verification_tasks.find_one({})
    with pytest.raises(VerificationOrderError, match="复核"):
        await run_service_workflow(raw["slug"], params, user_id="owner", reviewer="auditor")
    assert await db.verification_tasks.find_one({}) == before
    assert await db[SERVICE_RUNS_COLLECTION].count_documents({}) == 0


@pytest.mark.parametrize("score_first", [True, False])
async def test_review_accepts_previewed_score_and_skips_disabled_writes(threaded_mongo_db, score_first):
    db = threaded_mongo_db
    raw = _clone("flow-verification")
    raw["stages"][0]["disabled"] = not score_first
    raw["stages"].append({"id": "later", "mode": "single", "node": "verification-review", "disabled": True})
    store.save_workflow_spec(raw)
    params = await _verification_task(db)
    result = await run_service_workflow(raw["slug"], params, user_id="owner", reviewer="auditor")
    if score_first:
        assert result["service_results"]["verification-score"]["reason"] == "previewed_score"
        assert "验证评分完成" not in result["reports"]["verification_score_result"]
    else:
        assert list(result["service_results"]) == ["verification-review"]
    saved = await db.verification_tasks.find_one({})
    assert saved["review"]["reviewer"] == "auditor" and saved["review"]["review_status"] == "pending"
    assert (await db[SERVICE_RUNS_COLLECTION].find_one({}))["status"] == "completed"


async def test_score_without_signal_is_not_a_successful_run(threaded_mongo_db):
    db = threaded_mongo_db
    raw = _clone("flow-verification")
    raw["stages"].pop()
    store.save_workflow_spec(raw)
    params = await _verification_task(db, scored=False)
    before = await db.verification_tasks.find_one({})
    with pytest.raises(ServiceNodeNoSignalError, match="信号"):
        await run_service_workflow(raw["slug"], {"task_id": params["task_id"]}, user_id="owner")
    assert await db.verification_tasks.find_one({}) == before
    assert (await db[SERVICE_RUNS_COLLECTION].find_one({}))["status"] == "failed"


async def test_workflow_runner_service_flow_from_db(db):
    """runner 从 workflow_specs 加载 service 流程并返回报告与结构化结果。"""
    seed = next(w for w in load_workflow_seeds() if w["slug"] == "flow-screening")
    try:
        store.upsert_workflow_spec_from_seed(seed)
        result = await run_service_workflow(
            "flow-screening",
            {
                "conditions": {
                    "logic": "AND",
                    "children": [{"field": "pe_ttm", "operator": "<=", "value": 20}],
                },
                "limit": 3,
            },
            ticker="000001",
            trade_date="2026-12-17",
        )
        assert result["workflow_slug"] == "flow-screening"
        assert "筛选完成" in result["reports"]["screening_result"]
        assert "total" in result["service_results"]["screening-run"]
    finally:
        await db[store.WORKFLOW_SPECS_COLLECTION].delete_one({"_id": "flow-screening"})
        store.invalidate_store_cache()


async def test_service_workflow_requires_handler():
    spec = WorkflowSpec.model_validate(
        {
            "version": 1,
            "slug": "flow-missing-handler-test",
            "name": "缺处理函数",
            "description": "",
            "enabled": True,
            "builtin": False,
            "nodes": [
                {
                    "slug": "no-such-handler",
                    "type": "service",
                    "execution": "single_turn",
                    "node_name": "No Handler",
                    "event_key": "no_handler",
                    "report_keys": ["no_handler_result"],
                    "builtin": False,
                }
            ],
            "stages": [
                {
                    "id": "only",
                    "optional": False,
                    "event_phase": "only",
                    "mode": "single",
                    "node": "no-such-handler",
                    "inputs": {},
                }
            ],
        }
    )
    assert validate(spec) == []
    plan = compile_workflow(spec, CompileParams())
    deps = PipelineDeps(analyst_client=None, debate_client=None, toolkit=None, config={})
    state = create_initial_state("000001", "2026-12-17")
    with pytest.raises(RuntimeError) as exc:
        await run_compiled(plan, deps, state, event_sink=None, mcp_tools=[], node_timings={})
    assert "no-such-handler" in str(exc.value)
