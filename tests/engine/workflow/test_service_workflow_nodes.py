"""服务节点工作流（service）验收：筛选 / 验证评分审核 / 复盘沉淀以规格编排。

全真 I/O：真实 MongoDB 测试库、真实服务层；不调用外部 LLM 或数据源。
"""

import asyncio

import pytest

pytestmark = pytest.mark.requires_db

from app.core.async_utils import set_main_loop
from app.core.database import close_database, get_mongo_db, init_database
from app.engine.orchestrator.pipeline import PipelineDeps
from app.engine.orchestrator.state import create_initial_state
from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.executor import run_compiled
from app.engine.orchestrator.workflow.seeds import load_workflow_seeds
from app.engine.orchestrator.workflow.service_nodes import (
    get_service_handler,
    register_service_handler,
    unregister_service_handler,
)
from app.engine.orchestrator.workflow.spec import CompileParams, WorkflowSpec
from app.engine.orchestrator.workflow.validator import validate

SERVICE_FLOWS = ("flow-screening", "flow-verification", "flow-review-learning")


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
    async def _dummy(request):
        return {"report": "ok", "data": {"echo": request["params"]}}

    register_service_handler("test-only-service", _dummy)
    try:
        assert get_service_handler("test-only-service") is _dummy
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


async def test_review_promotion_is_bound_to_new_record_and_distinct_input(db):
    """同一组合流程只能晋升本次生成的复盘，草稿和经验正文分别取值。"""
    state = await _run_flow(
        "flow-review-learning",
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
    record = state["service_results"]["review-create"]
    entry = state["service_results"]["review-promote"]["entry"]
    try:
        assert entry["source"]["review_record_id"] == record["record_id"]
        assert entry["lesson"] == "判断量能前先列出缺失的行情日"
        assert entry["review_status"] == "pending_review"
        assert entry["tags"] == ["行情"]
    finally:
        await db.review_records.delete_one({"record_id": record["record_id"]})
        await db.knowledge_entries.delete_one({"entry_id": entry["entry_id"]})


async def test_workflow_runner_service_flow_from_db(db):
    """runner 从 workflow_specs 加载 service 流程并返回报告与结构化结果。"""
    from app.engine.orchestrator.workflow import store
    from app.services.workflow_runner_service import run_service_workflow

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
