"""报告详情预取状态可见性：真实 MongoDB I/O，覆盖两条详情拼装路径与脱敏。"""

import json
import uuid

import pytest

from app.services.reports_service import ReportsService

pytestmark = pytest.mark.requires_db

RAW_ERROR = (
    "Traceback (most recent call last): "
    "_id=507f1f77bcf86cd799439011 user_id=user-123 "
    "https://internal.example/report?token=secret"
)


def _base_report(task_id: str) -> dict:
    return {
        "task_id": task_id,
        "analysis_id": f"000001_{task_id}",
        "user_id": "user-123",
        "stock_symbol": "000001",
        "stock_name": "平安银行",
        "analysis_date": "2026-12-19",
        "status": "completed",
        "summary": "摘要",
        "reports": {"market_report": "市场报告"},
    }


def _assert_redacted(detail: dict) -> None:
    dumped = json.dumps(detail, ensure_ascii=False, default=str)
    for forbidden in (
        "Traceback",
        "internal.example",
        "token=secret",
        "user-123",
        "507f1f77bcf86cd799439011",
    ):
        assert forbidden not in dumped


@pytest.mark.asyncio
async def test_report_detail_exposes_status_redacts_errors_and_distinguishes_reasons(real_mongo_db):
    db = real_mongo_db
    task_id = f"t-prefetch-normal-{uuid.uuid4().hex[:10]}"
    report_id = None
    try:
        inserted = await db.analysis_reports.insert_one({
            **_base_report(task_id),
            "prefetch_status": {
                "enabled": True,
                "status": "completed",
                "error": None,
                "checked_at": "2026-12-19T01:02:03+00:00",
                "domains": {
                    "daily_quotes": {"status": "refreshed", "record_count": 120, "error": None},
                    "basic_info": {
                        "status": "skipped",
                        "record_count": 0,
                        "error": "as_of 历史模式跳过无时点字段的数据域: basic_info",
                    },
                    "financial_data": {
                        "status": "skipped",
                        "record_count": 0,
                        "error": "另一刷新正在进行",
                    },
                    "money_flow": {"status": "timeout", "record_count": 0, "error": RAW_ERROR},
                    "announcements": {"status": "failed", "record_count": 0, "error": RAW_ERROR},
                    "_id": {"status": "failed", "record_count": 1, "error": RAW_ERROR},
                    "bad-domain": {"status": "failed", "record_count": 1, "error": RAW_ERROR},
                    "user_id": {"status": "refreshed", "record_count": 1, "error": RAW_ERROR},
                },
                "degraded_domains": ["basic_info", "financial_data", "money_flow", "announcements"],
            },
        })
        report_id = inserted.inserted_id
        detail = await ReportsService(db).get_report(str(report_id), user_id=None)
        assert detail is not None
        _assert_redacted(detail)

        prefetch = detail["prefetch_status"]
        assert prefetch["enabled"] is True
        assert prefetch["status"] == "completed"
        assert prefetch["checked_at"] == "2026-12-19T01:02:03+00:00"
        assert set(prefetch["domains"]) == {
            "daily_quotes",
            "basic_info",
            "financial_data",
            "money_flow",
            "announcements",
        }
        assert prefetch["degraded_domains"] == [
            "basic_info",
            "financial_data",
            "money_flow",
            "announcements",
        ]
        assert prefetch["domains"]["daily_quotes"]["status"] == "refreshed"
        assert prefetch["domains"]["daily_quotes"]["record_count"] == 120
        assert prefetch["domains"]["basic_info"]["reason"] == "historical_skip"
        assert prefetch["domains"]["financial_data"]["reason"] == "in_progress"
        assert prefetch["domains"]["money_flow"]["reason"] == "timeout"
        assert prefetch["domains"]["announcements"]["reason"] == "failed"
        assert prefetch["domains"]["basic_info"]["error"] == "历史模式跳过（不刷新当前快照）"
        assert prefetch["domains"]["financial_data"]["error"] == "未执行（另一刷新正在进行）"
        assert prefetch["domains"]["money_flow"]["error"] == "刷新超时"
        assert prefetch["domains"]["announcements"]["error"] == "上游刷新失败"
    finally:
        if report_id is not None:
            await db.analysis_reports.delete_many({"_id": {"$in": [report_id]}})


@pytest.mark.asyncio
async def test_task_fallback_marks_legacy_enabled_empty_domains_unconfirmed(real_mongo_db):
    db = real_mongo_db
    task_id = f"t-prefetch-fallback-{uuid.uuid4().hex[:10]}"
    try:
        await db.analysis_tasks.insert_one({
            "task_id": task_id,
            "user_id": "user-123",
            "stock_code": "000001",
            "result": {
                "analysis_id": f"000001_{task_id}",
                "stock_symbol": "000001",
                "stock_name": "平安银行",
                "analysis_date": "2026-12-19",
                "status": "completed",
                "reports": {"market_report": "市场报告"},
                "prefetch_status": {
                    "enabled": True,
                    "status": "completed",
                    "error": RAW_ERROR,
                    "checked_at": "not-a-timestamp https://internal.example/x",
                    "domains": {},
                    "degraded_domains": ["daily_quotes"],
                },
            },
        })
        detail = await ReportsService(db).get_report_by_task_id(task_id, user_id=None)
        assert detail is not None
        assert detail["source"] == "analysis_tasks"
        _assert_redacted(detail)

        prefetch = detail["prefetch_status"]
        assert prefetch["enabled"] is True
        assert prefetch["status"] == "failed"
        assert prefetch["reason"] == "unconfirmed"
        assert prefetch["domains"] == {}
        assert prefetch["degraded_domains"] == []
        assert prefetch["checked_at"] == ""
        assert prefetch["error"]
    finally:
        await db.analysis_tasks.delete_many({"task_id": {"$in": [task_id]}})


@pytest.mark.asyncio
async def test_missing_status_is_not_fabricated_on_either_path(real_mongo_db):
    db = real_mongo_db
    suffix = uuid.uuid4().hex[:10]
    report_task_id = f"t-prefetch-missing-report-{suffix}"
    fallback_task_id = f"t-prefetch-missing-task-{suffix}"
    report_id = None
    try:
        inserted = await db.analysis_reports.insert_one(_base_report(report_task_id))
        report_id = inserted.inserted_id
        await db.analysis_tasks.insert_one({
            "task_id": fallback_task_id,
            "user_id": "user-123",
            "stock_code": "000001",
            "result": {
                "analysis_id": f"000001_{fallback_task_id}",
                "stock_symbol": "000001",
                "stock_name": "平安银行",
                "analysis_date": "2026-12-19",
                "status": "completed",
                "reports": {"market_report": "市场报告"},
            },
        })
        service = ReportsService(db)
        report_detail = await service.get_report(str(report_id), user_id=None)
        task_detail = await service.get_report_by_task_id(fallback_task_id, user_id=None)
        assert report_detail is not None and task_detail is not None
        assert "prefetch_status" not in report_detail
        assert "prefetch_status" not in task_detail
    finally:
        if report_id is not None:
            await db.analysis_reports.delete_many({"_id": {"$in": [report_id]}})
        await db.analysis_tasks.delete_many({"task_id": {"$in": [fallback_task_id]}})


@pytest.mark.asyncio
async def test_all_timeout_without_error_text_is_not_marked_completed(real_mongo_db):
    db = real_mongo_db
    task_id = f"t-prefetch-timeout-{uuid.uuid4().hex[:10]}"
    report_id = None
    try:
        inserted = await db.analysis_reports.insert_one({
            **_base_report(task_id),
            "prefetch_status": {
                "enabled": True,
                "status": "completed",
                "error": None,
                "checked_at": "2026-12-19T01:02:03+00:00",
                "domains": {
                    "daily_quotes": {"status": "timeout", "record_count": 0, "error": None},
                    "basic_info": {"status": "timeout", "record_count": 0, "error": None},
                },
                "degraded_domains": ["daily_quotes", "basic_info"],
            },
        })
        report_id = inserted.inserted_id
        detail = await ReportsService(db).get_report(str(report_id), user_id=None)
        assert detail is not None
        prefetch = detail["prefetch_status"]
        assert prefetch["status"] == "failed"
        assert prefetch["reason"] == "all_timeout"
        assert prefetch["error"]
        assert prefetch["degraded_domains"] == ["daily_quotes", "basic_info"]
    finally:
        if report_id is not None:
            await db.analysis_reports.delete_many({"_id": {"$in": [report_id]}})
