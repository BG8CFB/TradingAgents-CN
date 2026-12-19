"""报告接口归属（越权）测试 — 真实 MongoDB + 真实 JWT 鉴权路径。

契约（与任务接口同口径）：
- 管理员（is_admin）不受限；
- 普通用户只能读 / 删 / 下载自己的报告；
- 归属缺失（无 user_id）的存量记录对普通用户默认拒绝（404），管理员可见，
  由 scripts/backfill_report_ownership.py 补归属。

「越权访问」指：拿到别人的资源 id 就直接操作。修复前读 / 删 / 下载均可用
他人 id 成功（校验字段在格式化输出里根本不存在）。
"""
import uuid

import pytest
from bson import ObjectId

pytestmark = pytest.mark.requires_db

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.routers.reports import router as reports_router
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

USER_A = "reports_owner_a"
USER_B = "reports_owner_b"
USER_ADMIN = "reports_admin"
UID_A = "507f1f77bcf86cd7994300a1"
UID_B = "507f1f77bcf86cd7994300a2"
UID_ADMIN = "507f1f77bcf86cd7994300a3"


@pytest.fixture
async def reports_env(real_mongo_db):
    """真实库 + 三个真实用户（A/B 普通用户、管理员）+ 报告种子数据。"""
    from app.services.auth_service import AuthService
    from app.services.user_service import user_service
    import app.services.reports_service as reports_service_module

    db = real_mongo_db
    # ReportsService 单例可能绑定在已关闭的事件循环上，重置后按当前库重建
    reports_service_module._service = None

    original_user_db = user_service.db
    user_service.set_database(db)

    usernames = (USER_A, USER_B, USER_ADMIN)
    await db.users.delete_many({"username": {"$in": list(usernames)}})
    for username, uid, is_admin in (
        (USER_A, UID_A, False),
        (USER_B, UID_B, False),
        (USER_ADMIN, UID_ADMIN, True),
    ):
        await db.users.insert_one({
            "_id": uid,
            "username": username,
            "email": f"{username}@test.com",
            "hashed_password": hash_password("Test@1234"),
            "is_admin": is_admin,
            "is_active": True,
            "created_at": now_utc(),
            "preferences": {},
        })
    tokens = {
        name: AuthService.create_access_token(sub=name) for name in usernames
    }

    suffix = uuid.uuid4().hex[:8]
    task_a1 = f"task-a1-{suffix}"
    aid_a1 = f"aid-a1-{suffix}"
    report_a1 = await db.analysis_reports.insert_one({
        "analysis_id": aid_a1,
        "task_id": task_a1,
        "user_id": UID_A,
        "stock_symbol": "000001",
        "stock_name": "平安银行",
        "analysis_date": "2026-12-01",
        "market_type": "A股",
        "status": "completed",
        "reports": {"market_report": "市场分析内容"},
        "analysts": ["market-analyst", "news-analyst"],
        "workflow_snapshot": {"executed_analysts": ["market-analyst"]},
        "summary": "摘要",
        "created_at": now_utc(),
        "updated_at": now_utc(),
    })
    report_legacy = await db.analysis_reports.insert_one({
        "analysis_id": f"aid-legacy-{suffix}",
        "task_id": f"task-legacy-{suffix}",
        # 存量无主报告：没有 user_id 字段
        "stock_symbol": "600000",
        "analysis_date": "2026-11-01",
        "market_type": "A股",
        "status": "completed",
        "reports": {"market_report": "旧报告"},
        "created_at": now_utc(),
        "updated_at": now_utc(),
    })

    # 任务侧兜底数据：analysis_reports 无对应文档，仅 analysis_tasks 有 result
    task_restore = f"task-restore-{suffix}"
    aid_restore = f"aid-restore-{suffix}"
    await db.analysis_tasks.insert_one({
        "task_id": task_restore,
        "user_id": UID_A,
        "stock_code": "000002",
        "status": "completed",
        "created_at": now_utc(),
        "completed_at": now_utc(),
        "result": {
            "analysis_id": aid_restore,
            "stock_symbol": "000002",
            "analysis_date": "2026-12-02",
            "status": "completed",
            "reports": {"market_report": "从任务还原的报告"},
            "summary": "任务侧摘要",
        },
    })

    app = FastAPI()
    app.include_router(reports_router)

    yield {
        "db": db,
        "app": app,
        "tokens": tokens,
        "report_a1_id": str(report_a1.inserted_id),
        "task_a1": task_a1,
        "aid_a1": aid_a1,
        "report_legacy_id": str(report_legacy.inserted_id),
        "task_restore": task_restore,
        "aid_restore": aid_restore,
    }

    await db.analysis_reports.delete_many({
        "$or": [{"task_id": task_a1}, {"task_id": f"task-legacy-{suffix}"}]
    })
    await db.analysis_tasks.delete_many({"task_id": task_restore})
    await db.users.delete_many({"username": {"$in": list(usernames)}})
    user_service.set_database(original_user_db)
    reports_service_module._service = None


def _client(env, username: str) -> AsyncClient:
    transport = ASGITransport(app=env["app"])
    client = AsyncClient(transport=transport, base_url="http://testserver")
    client.headers.update({"Authorization": f"Bearer {env['tokens'][username]}"})
    return client


async def test_list_scoped_by_owner(reports_env):
    """列表只看自己的：A 看到 1 条，B 看到 0 条，管理员看到全部（含无主存量）。"""
    env = reports_env
    async with _client(env, USER_A) as ac:
        resp = await ac.get("/api/reports/list")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["total"] == 1
        assert data["reports"][0]["task_id"] == env["task_a1"]

    async with _client(env, USER_B) as ac:
        resp = await ac.get("/api/reports/list")
        assert resp.status_code == 200
        assert resp.json()["data"]["total"] == 0

    async with _client(env, USER_ADMIN) as ac:
        resp = await ac.get("/api/reports/list")
        assert resp.status_code == 200
        assert resp.json()["data"]["total"] == 2


async def test_detail_owner_can_read_others_get_404(reports_env):
    """详情：A 读自己 200；B 读 A 的（ObjectId / analysis_id / task_id 三种 id）均 404。"""
    env = reports_env
    for report_id in (env["report_a1_id"], env["aid_a1"], env["task_a1"]):
        async with _client(env, USER_A) as ac:
            resp = await ac.get(f"/api/reports/{report_id}/detail")
            assert resp.status_code == 200, report_id
            assert resp.json()["data"]["task_id"] == env["task_a1"]

        async with _client(env, USER_B) as ac:
            resp = await ac.get(f"/api/reports/{report_id}/detail")
            assert resp.status_code == 404, report_id

    async with _client(env, USER_ADMIN) as ac:
        resp = await ac.get(f"/api/reports/{env['report_a1_id']}/detail")
        assert resp.status_code == 200


async def test_detail_legacy_ownerless_report_default_deny(reports_env):
    """无主存量报告：普通用户默认拒绝（404），管理员可见。"""
    env = reports_env
    async with _client(env, USER_A) as ac:
        resp = await ac.get(f"/api/reports/{env['report_legacy_id']}/detail")
        assert resp.status_code == 404

    async with _client(env, USER_ADMIN) as ac:
        resp = await ac.get(f"/api/reports/{env['report_legacy_id']}/detail")
        assert resp.status_code == 200


async def test_delete_scoped_by_owner(reports_env):
    """删除：B 删 A 的报告 → 404 且报告仍在；A 删自己的 → 200 且确实删除。"""
    env = reports_env
    db = env["db"]

    async with _client(env, USER_B) as ac:
        resp = await ac.delete(f"/api/reports/{env['report_a1_id']}")
        assert resp.status_code == 404
    assert await db.analysis_reports.count_documents({"_id": ObjectId(env["report_a1_id"])}) == 1

    async with _client(env, USER_A) as ac:
        resp = await ac.delete(f"/api/reports/{env['task_a1']}")
        assert resp.status_code == 200
    assert await db.analysis_reports.count_documents({"task_id": env["task_a1"]}) == 0


async def test_download_scoped_by_owner(reports_env):
    """下载：B 下 A 的报告 404；A 下自己的 200（markdown）。"""
    env = reports_env
    async with _client(env, USER_B) as ac:
        resp = await ac.get(f"/api/reports/{env['report_a1_id']}/download")
        assert resp.status_code == 404

    async with _client(env, USER_A) as ac:
        resp = await ac.get(f"/api/reports/{env['report_a1_id']}/download")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/markdown")
        assert "**实际执行的分析师**: market-analyst" in resp.text
        assert "news-analyst" not in resp.text
        exported = await ac.get(f"/api/reports/{env['report_a1_id']}/download?format=json")
        assert exported.status_code == 200
        assert exported.json()["analysts"] == ["market-analyst"]
        assert exported.json()["analysts_basis"] == "executed"


async def test_detail_restore_from_tasks_scoped_by_owner(reports_env):
    """任务兜底还原路径：A（任务归属者）按 task_id / analysis_id 可读，B 404。"""
    env = reports_env
    for report_id in (env["task_restore"], env["aid_restore"]):
        async with _client(env, USER_A) as ac:
            resp = await ac.get(f"/api/reports/{report_id}/detail")
            assert resp.status_code == 200, report_id
            assert resp.json()["data"]["source"] == "analysis_tasks"

        async with _client(env, USER_B) as ac:
            resp = await ac.get(f"/api/reports/{report_id}/detail")
            assert resp.status_code == 404, report_id


async def test_pdf_download_missing_dep_message_matches_real_chain(reports_env):
    """PDF 能力检查与真实链路一致：缺的只报 wkhtmltopdf，不再误报 pandoc。

    本机开发环境未装 wkhtmltopdf 时生效（装了则该用例验证 200 生成路径）。
    修复前：有 wkhtmltopdf、没 pandoc 的环境被误拒且文案写「缺少 pandoc」。
    """
    from app.utils.report_exporter import report_exporter

    env = reports_env
    async with _client(env, USER_A) as ac:
        resp = await ac.get(f"/api/reports/{env['report_a1_id']}/download", params={"format": "pdf"})
        if report_exporter.pdfkit_available:
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "application/pdf"
        else:
            assert resp.status_code == 400
            detail = resp.json()["detail"]
            assert "wkhtmltopdf" in detail
            assert "pandoc" not in detail
