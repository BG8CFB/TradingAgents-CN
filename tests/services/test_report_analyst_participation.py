"""报告参与分析师核定：候选 / 计划 / 实际执行的持久化与读取语义（真实 Mongo I/O）。"""

import uuid

import pytest

from app.services.reports_service import ReportsService, resolve_report_analysts

pytestmark = pytest.mark.requires_db

CANDIDATES = [
    "market-analyst",
    "short-term-capital-analyst",
    "news-analyst",
    "fundamentals-analyst",
    "social-media-analyst",
]


def _explicit_snapshot(
    refs,
    *,
    selected_nodes=None,
    disabled_refs=(),
    stages=None,
    stage_overrides=None,
):
    if stages is None:
        stages = [
            {
                "id": "analysts",
                "mode": "parallel_batch",
                "pool": None,
                "nodes": [
                    {"ref": ref, "disabled": ref in disabled_refs}
                    for ref in refs
                ],
            }
        ]
    return {
        "workflow_slug": "default-4stage",
        "spec_version": 1,
        "spec_hash": "sha256:test",
        "params": {
            "selected_nodes": list(CANDIDATES if selected_nodes is None else selected_nodes),
            "stage_overrides": stage_overrides or {},
        },
        "spec": {"stages": stages},
    }


def test_executed_participants_override_candidates():
    doc = {
        "analysts": CANDIDATES,
        "workflow_snapshot": {
            **_explicit_snapshot(CANDIDATES),
            "executed_analysts": ["market-analyst", "short-term-capital-analyst"],
        },
    }
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "executed"
    assert analysts == ["market-analyst", "short-term-capital-analyst"]


def test_executed_empty_does_not_fall_back_to_candidates():
    doc = {
        "analysts": CANDIDATES,
        "workflow_snapshot": {**_explicit_snapshot(CANDIDATES), "executed_analysts": []},
    }
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "executed"
    assert analysts == []


def test_legacy_snapshot_filters_by_selection_disabled_and_alias():
    snapshot = _explicit_snapshot(
        CANDIDATES + ["macro-custom"],
        selected_nodes=["market_analyst", "short-term-capital-analyst", "macro-custom"],
        disabled_refs={"short-term-capital-analyst"},
    )

    doc = {
        "analysts": ["market_analyst"] + CANDIDATES[1:] + ["macro-custom"],
        "workflow_snapshot": snapshot,
    }
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "planned"
    # 保留候选名单里的原始别名写法，只做过滤
    assert analysts == ["market_analyst", "macro-custom"]


def test_legacy_snapshot_multiple_batches_and_disabled_stage():
    stages = [
        {
            "id": "batch_a",
            "mode": "parallel_batch",
            "nodes": [{"ref": "market-analyst"}, {"ref": "news-analyst"}],
        },
        {
            "id": "batch_b",
            "mode": "parallel_batch",
            "nodes": [{"ref": "news-analyst"}, {"ref": "short-term-capital-analyst"}],
        },
        {
            "id": "batch_c",
            "mode": "parallel_batch",
            "nodes": [{"ref": "fundamentals-analyst"}],
        },
    ]
    snapshot = _explicit_snapshot(
        CANDIDATES,
        selected_nodes=["market-analyst", "news-analyst", "short-term-capital-analyst"],
        stages=stages,
        stage_overrides={"batch_c": {"enabled": False}},
    )
    doc = {"analysts": CANDIDATES, "workflow_snapshot": snapshot}
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "planned"
    assert analysts == ["market-analyst", "short-term-capital-analyst", "news-analyst"]


def test_legacy_dynamic_pool_falls_back_to_selected():
    snapshot = {
        "params": {"selected_nodes": CANDIDATES, "stage_overrides": {}},
        "spec": {
            "stages": [
                {
                    "id": "analysts",
                    "mode": "parallel_batch",
                    "pool": "phase1_analysts",
                    "nodes": [],
                }
            ]
        },
    }
    doc = {"analysts": CANDIDATES, "workflow_snapshot": snapshot}
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "selected"
    assert analysts == CANDIDATES


def test_frozen_participants_override_stale_selection_and_preserve_empty_execution():
    doc = {
        "analysts": CANDIDATES,
        "analysts_basis": "selected",
        "workflow_snapshot": {"executed_analysts": []},
    }
    assert resolve_report_analysts(doc) == ([], "executed")


def test_plan_does_not_require_candidate_list_or_nonempty_selection():
    snapshot = _explicit_snapshot(CANDIDATES[:2], selected_nodes=[])
    assert resolve_report_analysts({"workflow_snapshot": snapshot}) == (CANDIDATES[:2], "planned")


def test_string_analyst_is_one_legacy_candidate_and_unknown_basis_is_not_execution():
    assert resolve_report_analysts({"analysts": "market", "analysts_basis": "old"}) == (["market"], "selected")


def test_no_snapshot_falls_back_to_selected():
    doc = {"analysts": CANDIDATES}
    analysts, basis = resolve_report_analysts(doc)
    assert basis == "selected"
    assert analysts == CANDIDATES


@pytest.mark.asyncio
async def test_save_persists_executed_participants_and_api_returns_them(real_mongo_db):
    from app.services.analysis import AnalysisService

    db = real_mongo_db
    task_id = f"t-participation-{uuid.uuid4().hex[:8]}"
    snapshot = {
        **_explicit_snapshot(CANDIDATES),
        "executed_analysts": ["market-analyst", "short-term-capital-analyst"],
    }
    result = {
        "stock_symbol": "000001",
        "stock_name": "平安银行",
        "analysis_date": "2026-12-19",
        "selected_analysts": CANDIDATES,
        "analysts": CANDIDATES,
        "reports": {"market_report": "市场报告内容", "short_term_capital_report": "短线资金报告内容"},
        "state": {"final_trade_decision": "hold", "_plan_snapshot": snapshot},
    }
    await db.analysis_tasks.insert_one({"task_id": task_id, "status": "running"})
    try:
        await AnalysisService()._save_analysis_result_web_style(task_id, None, result)
        report_doc = await db.analysis_reports.find_one({"task_id": task_id})
        assert report_doc is not None
        assert report_doc["analysts"] == ["market-analyst", "short-term-capital-analyst"]
        assert report_doc["analysts_basis"] == "executed"
        assert report_doc["workflow_snapshot"]["params"]["selected_nodes"] == CANDIDATES

        service = ReportsService(db)
        listed = await service.list_reports(user_id=None)
        item = next(r for r in listed["reports"] if r["task_id"] == task_id)
        assert item["analysts"] == ["market-analyst", "short-term-capital-analyst"]
        assert item["analysts_basis"] == "executed"

        detail = await service.get_report_by_task_id(task_id, user_id=None)
        assert detail is not None
        assert detail["analysts"] == ["market-analyst", "short-term-capital-analyst"]
        assert detail["analysts_basis"] == "executed"
    finally:
        await db.analysis_reports.delete_many({"task_id": task_id})
        await db.analysis_tasks.delete_many({"task_id": task_id})


@pytest.mark.asyncio
async def test_legacy_report_read_semantics_without_migration(real_mongo_db):
    db = real_mongo_db
    task_id = f"t-legacy-{uuid.uuid4().hex[:8]}"
    snapshot = _explicit_snapshot(
        CANDIDATES,
        selected_nodes=["market-analyst", "short-term-capital-analyst"],
    )
    inserted = await db.analysis_reports.insert_one(
        {
            "task_id": task_id,
            "analysis_id": f"000001_{task_id}",
            "stock_symbol": "000001",
            "stock_name": "平安银行",
            "analysis_date": "2026-12-18",
            "summary": "旧报告",
            "reports": {"market_report": "内容"},
            "analysts": CANDIDATES,
            "workflow_snapshot": snapshot,
            "created_at": "2026-12-18",
        }
    )
    try:
        service = ReportsService(db)
        listed = await service.list_reports(user_id=None)
        item = next(r for r in listed["reports"] if r["task_id"] == task_id)
        assert item["analysts"] == ["market-analyst", "short-term-capital-analyst"]
        assert item["analysts_basis"] == "planned"
        assert item["created_at"] == "2026-12-18"

        detail = await service.get_report(str(inserted.inserted_id), user_id=None)
        assert detail is not None
        assert detail["analysts"] == ["market-analyst", "short-term-capital-analyst"]
        assert detail["analysts_basis"] == "planned"
        assert detail["created_at"] == "2026-12-18"
        assert detail["updated_at"] == ""

        download = await service.download_report(task_id, user_id=None)
        assert download["analysts_basis"] == "planned"
        assert download["analysts"] == item["analysts"]

        stored = await db.analysis_reports.find_one({"_id": inserted.inserted_id})
        assert "analysts_basis" not in stored
        assert stored["analysts"] == CANDIDATES
    finally:
        await db.analysis_reports.delete_many({"task_id": task_id})
