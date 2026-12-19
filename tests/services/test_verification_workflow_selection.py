"""验证任务分析池与工作流规格一致的真库回归（无 mock、无注入、不执行模型）。

覆盖冻结契约 docs/design/06-workflow-default-selection.md：
- 固定快速工作流遵循显式成员，不套用期限池；
- 显式 selected_nodes 子集优先并保序；
- 期限 short/mid/long 默认池；
- 期限池外自定义固定节点；
- 池与显式批混合时按「池在前、显式在后」去重且跳过 disabled。
"""

import uuid

import pytest

from app.core.horizons import HORIZON_DEFAULT_POOL
from app.engine.orchestrator.workflow import store
from app.engine.orchestrator.workflow.compiler import compile_workflow
from app.engine.orchestrator.workflow.loader import (
    clear_workflow_cache,
    load_analysis_workflow,
)
from app.engine.orchestrator.workflow.plan import PlannedBatch
from app.engine.orchestrator.workflow.seeder import sync_agent_specs, sync_workflow_specs
from app.engine.orchestrator.workflow.spec import CompileParams
from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db

ANALYST_MODEL = "deepseek-flash"
DEBATE_MODEL = "deepseek-flash"


@pytest.fixture
async def workflow_selection_env(real_mongo_db):
    """注入内置种子，提供自定义工作流与创建记录的精确清理。"""
    db = real_mongo_db
    sync_agent_specs()
    sync_workflow_specs()
    clear_workflow_cache()
    state = {"workflows": [], "verifications": [], "analyses": []}

    def add_workflow(stages, *, nodes=None):
        slug = f"vt-sel-{uuid.uuid4().hex[:8]}"
        store.save_workflow_spec(
            {
                "version": 1,
                "slug": slug,
                "name": "验证分析池测试",
                "description": "",
                "enabled": True,
                "builtin": False,
                "nodes": nodes or [],
                "stages": stages,
            }
        )
        state["workflows"].append(slug)
        return slug

    state["add_workflow"] = add_workflow
    yield state
    for slug in state["workflows"]:
        await db["workflow_specs"].delete_one({"_id": slug})
        await db["workflow_revisions"].delete_many({"slug": slug})
    for task_id in state["verifications"]:
        await db["verification_tasks"].delete_one({"task_id": task_id})
    for task_id in state["analyses"]:
        await db["analysis_tasks"].delete_one({"task_id": task_id})
    store.invalidate_store_cache()
    clear_workflow_cache()


async def _create_verification(env, *, workflow_slug, horizon, selected_nodes=None):
    params = {
        "workflow_slug": workflow_slug,
        "analyst_model": ANALYST_MODEL,
        "debate_model": DEBATE_MODEL,
    }
    if selected_nodes is not None:
        params["selected_nodes"] = selected_nodes
    request = CreateVerificationRequest.model_validate(
        {
            "symbol": "999781",
            "market": "CN",
            "as_of_date": "2026-11-09",
            "horizon": horizon,
            "parameters": params,
        }
    )
    out = await VerificationService().create_task(request, f"vt-sel-{uuid.uuid4().hex}")
    env["verifications"].append(out["task_id"])
    env["analyses"].append(out["analysis_task_id"])
    return out


def _compiled_batch_slugs(spec, selected_nodes):
    plan = compile_workflow(spec, CompileParams(selected_nodes=tuple(selected_nodes)))
    return [list(stage.slugs) for stage in plan.stages if isinstance(stage, PlannedBatch)]


async def _assert_consistent(db, out, *, workflow_slug, expected, expected_batches=None):
    assert out["parameters"]["selected_nodes"] == expected
    assert out["parameters"]["workflow_slug"] == workflow_slug
    assert out["parameters"]["analyst_model"] == ANALYST_MODEL
    assert out["parameters"]["debate_model"] == DEBATE_MODEL

    verification_doc = await db["verification_tasks"].find_one({"task_id": out["task_id"]})
    assert verification_doc["status"] == "pending"
    assert verification_doc["parameters"]["selected_nodes"] == expected
    assert verification_doc["parameters"]["workflow_slug"] == workflow_slug

    analysis_doc = await db["analysis_tasks"].find_one({"task_id": verification_doc["analysis_task_id"]})
    assert analysis_doc["status"] == "pending"
    assert analysis_doc["parameters"]["selected_nodes"] == expected
    assert analysis_doc["parameters"]["workflow_slug"] == workflow_slug
    assert analysis_doc["parameters"]["analyst_model"] == ANALYST_MODEL
    assert analysis_doc["parameters"]["debate_model"] == DEBATE_MODEL

    spec, _ = load_analysis_workflow(workflow_slug)
    assert _compiled_batch_slugs(spec, verification_doc["parameters"]["selected_nodes"]) == (
        expected_batches if expected_batches is not None else [expected]
    )


@pytest.mark.asyncio
async def test_fixed_quick_workflow_uses_spec_members(workflow_selection_env, real_mongo_db):
    out = await _create_verification(workflow_selection_env, workflow_slug="quick-2stage", horizon="short")
    expected = ["market-analyst", "short-term-capital-analyst"]
    await _assert_consistent(
        real_mongo_db,
        out,
        workflow_slug="quick-2stage",
        expected=expected,
    )


@pytest.mark.asyncio
async def test_explicit_selected_nodes_subset_takes_priority(workflow_selection_env, real_mongo_db):
    explicit = ["fundamentals-analyst", "market-analyst"]
    out = await _create_verification(
        workflow_selection_env,
        workflow_slug="default-4stage",
        horizon="short",
        selected_nodes=explicit,
    )
    await _assert_consistent(
        real_mongo_db,
        out,
        workflow_slug="default-4stage",
        expected=explicit,
    )


@pytest.mark.asyncio
async def test_horizon_default_pools_short_mid_long(workflow_selection_env, real_mongo_db):
    for horizon in ("short", "mid", "long"):
        out = await _create_verification(workflow_selection_env, workflow_slug="default-4stage", horizon=horizon)
        expected = list(HORIZON_DEFAULT_POOL[horizon])
        assert out["horizon"] == horizon
        await _assert_consistent(
            real_mongo_db,
            out,
            workflow_slug="default-4stage",
            expected=expected,
        )


@pytest.mark.asyncio
async def test_custom_fixed_node_outside_horizon_pool(workflow_selection_env, real_mongo_db):
    slug = workflow_selection_env["add_workflow"](
        [
            {
                "id": "analysts",
                "optional": False,
                "mode": "parallel_batch",
                "nodes": [{"ref": "fundamentals-analyst"}],
                "pool": None,
                "concurrency": 1,
            }
        ]
    )
    out = await _create_verification(workflow_selection_env, workflow_slug=slug, horizon="short")
    await _assert_consistent(
        real_mongo_db,
        out,
        workflow_slug=slug,
        expected=["fundamentals-analyst"],
    )


@pytest.mark.asyncio
async def test_mixed_batch_default_selection_pool_then_explicit(workflow_selection_env, real_mongo_db):
    slug = workflow_selection_env["add_workflow"](
        [
            {
                "id": "analysts_pool",
                "optional": False,
                "mode": "parallel_batch",
                "nodes": [],
                "pool": "phase1_analysts",
                "concurrency": 5,
            },
            {
                "id": "analysts_fixed",
                "optional": False,
                "mode": "parallel_batch",
                "nodes": [
                    {"ref": "market-analyst"},
                    {"ref": "social-media-analyst", "disabled": True},
                    {"ref": "fundamentals-analyst"},
                ],
                "pool": None,
                "concurrency": 2,
            },
        ]
    )
    out = await _create_verification(workflow_selection_env, workflow_slug=slug, horizon="short")
    expected = list(HORIZON_DEFAULT_POOL["short"]) + ["fundamentals-analyst"]
    await _assert_consistent(
        real_mongo_db,
        out,
        workflow_slug=slug,
        expected=expected,
        expected_batches=[
            expected,
            ["market-analyst", "fundamentals-analyst"],
        ],
    )


@pytest.mark.asyncio
async def test_single_stage_keeps_executor_parameters_without_inventing_batch(
    workflow_selection_env, real_mongo_db
):
    """无批次的自定义流程沿用执行器的非空名单约束，但不能凭空增加分析师阶段。"""
    trader = next(n for n in store.get_workflow_spec("quick-2stage")["nodes"] if n["slug"] == "trader")
    slug = workflow_selection_env["add_workflow"](
        [{"mode": "single", "id": "trader", "node": "trader"}], nodes=[trader]
    )
    out = await _create_verification(workflow_selection_env, workflow_slug=slug, horizon="short")
    await _assert_consistent(
        real_mongo_db,
        out,
        workflow_slug=slug,
        expected=list(HORIZON_DEFAULT_POOL["short"]),
        expected_batches=[],
    )
