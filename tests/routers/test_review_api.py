"""复盘/改进与知识条目 API 测试（真实 MongoDB + 真实 JWT 鉴权路径，无 mock 库）。

覆盖：鉴权（未登录 401 / 普通用户操作审核 403 / 管理员 200）、复盘草稿生成与幂等、
CRUD/审核流转/错误码（404/409/422/400）、改进动作 CRUD、promote 生成知识条目
并回填 knowledge_entry_ids、知识条目审核通过闭环。
"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.data.knowledge import entries as kb_entries
from app.routers.knowledge import router as knowledge_router
from app.routers.review import router as review_router
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

USER_NORMAL = "review_api_user"
USER_ADMIN = "review_api_admin"
UID_NORMAL = "507f1f77bcf86cd7994301a1"
UID_ADMIN = "507f1f77bcf86cd7994301a2"
SYMBOL = "888803"
CLEANUP_COLLECTIONS = (
    "review_records",
    "improvement_actions",
    "knowledge_entries",
    "knowledge_entry_revisions",
    "knowledge_injection_logs",
)


@pytest.fixture
async def review_api_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings
    from app.services.auth_service import AuthService
    from app.services.user_service import user_service

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": SYMBOL})

    original_user_db = user_service.db
    user_service.set_database(db)
    await db.users.delete_many({"username": {"$in": [USER_NORMAL, USER_ADMIN]}})
    for username, uid, is_admin in (
        (USER_NORMAL, UID_NORMAL, False),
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
        "normal": AuthService.create_access_token(sub=USER_NORMAL),
        "admin": AuthService.create_access_token(sub=USER_ADMIN),
    }

    app = FastAPI()
    app.include_router(review_router)
    app.include_router(knowledge_router)

    yield {"db": db, "app": app, "tokens": tokens}

    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": SYMBOL})
    await db.users.delete_many({"username": {"$in": [USER_NORMAL, USER_ADMIN]}})
    user_service.set_database(original_user_db)


def _headers(env, role: str) -> dict:
    return {"Authorization": f"Bearer {env['tokens'][role]}"}


async def _seed_verification(db, task_id: str, analysis_task_id: str) -> None:
    await db["verification_tasks"].insert_one({
        "task_id": task_id,
        "user_id": "user-v1",
        "symbol": SYMBOL,
        "market": "CN",
        "as_of_date": "2024-05-01",
        "horizon": "short",
        "horizon_days": 7,
        "parameters": {},
        "status": "scored",
        "analysis_task_id": analysis_task_id,
        "decision": {"signal": "Buy", "confidence": 75.0, "summary": "当时看多"},
        "outcome": {
            "settlement_status": "settled",
            "return_pct": -2.5,
            "benchmark_return_pct": 0.5,
            "alpha_pct": -3.0,
            "actual_direction": "down",
            "failure_reason": "方向相反",
            "events": [],
        },
        "prelim_score": {"direction_hit": False, "range_hit": False, "confidence_calibrated": False},
        "review": {
            "verdict": "inaccurate",
            "reason": "方向判断错误",
            "controllable_factors": ["reasoning_bias"],
            "uncontrollable_factors": ["监管政策突发"],
            "review_status": "reviewed",
        },
        "channel": "backtest",
        "created_at": now_utc(),
        "updated_at": now_utc(),
    })


class TestReviewAuthAndFlow:
    async def test_requires_auth_and_admin_for_approve(self, review_api_env):
        env = review_api_env
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            r = await client.get("/api/review/records")
            assert r.status_code == 401
            r = await client.post("/api/review/records", json={"symbol": "600000"})
            assert r.status_code == 401
            # 普通用户可创建与提交
            r = await client.post(
                "/api/review/records",
                json={
                    "symbol": "600000", "market": "CN", "as_of_date": "2024-05-01",
                    "horizon": "short", "verdict": "partial", "summary": "复盘摘要",
                    "controllable_factors": ["rule"], "uncontrollable_factors": ["market_regime"],
                },
                headers=_headers(env, "normal"),
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["success"] is True
            rid = body["data"]["record_id"]
            assert body["data"]["created_by"] == USER_NORMAL
            r = await client.post(f"/api/review/records/{rid}/submit", headers=_headers(env, "normal"))
            assert r.status_code == 200
            assert r.json()["data"]["status"] == "submitted"
            # 普通用户 approve → 403；未登录 → 401
            r = await client.post(f"/api/review/records/{rid}/approve", headers=_headers(env, "normal"))
            assert r.status_code == 403
            r = await client.post(f"/api/review/records/{rid}/approve")
            assert r.status_code == 401
            # 管理员 approve → 200
            r = await client.post(f"/api/review/records/{rid}/approve", headers=_headers(env, "admin"))
            assert r.status_code == 200
            assert r.json()["data"]["status"] == "approved"

    async def test_both_ingresses_require_an_explicitly_confirmed_review(self, review_api_env):
        env = review_api_env
        vt = f"vt-api-{uuid.uuid4().hex}"
        await _seed_verification(env["db"], vt, f"at-{vt}")
        await env["db"].verification_tasks.update_one(
            {"task_id": vt}, {"$set": {"review.review_status": "pending"}}
        )
        headers = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            endpoint = f"/api/review/records/from-verification/{vt}"
            for route, body in ((endpoint, {}), ("/api/review/records", {"verification_id": vt})):
                response = await client.post(route, headers=headers, json=body)
                assert response.status_code == 409
                assert "确认" in response.text
            assert await env["db"].review_records.count_documents({"verification_id": vt}) == 0
            await env["db"].verification_tasks.update_one(
                {"task_id": vt}, {"$set": {"review.review_status": "reviewed"}}
            )
            generated = await client.post(endpoint, headers=headers)
            assert generated.status_code == 200
            data = generated.json()["data"]
            assert data["source_reviewed_at"] is None
            assert len(data["source_review_version"]) == 64
            # 外层仍为 scored 的旧记录也尊重内层已确认判定。
            assert data["verdict"] == "inaccurate"

    async def test_from_verification_draft_idempotent_and_crud(self, review_api_env):
        env = review_api_env
        db = env["db"]
        vt = f"vt-api-{uuid.uuid4().hex[:8]}"
        at = f"at-api-{uuid.uuid4().hex[:8]}"
        await _seed_verification(db, vt, at)
        headers = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            r = await client.post(f"/api/review/records/from-verification/{vt}", headers=headers)
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            rid = data["record_id"]
            assert data["status"] == "draft"
            assert data["verification_id"] == vt
            assert data["task_id"] == at
            assert data["verdict"] == "inaccurate"
            assert data["controllable_factors"] == ["prompt"]  # reasoning_bias → prompt
            assert data["uncontrollable_factors"] == ["external_event"]  # 监管政策突发 → external_event
            assert "方向判断偏离" in data["why_wrong"]
            assert data["created_by"] == USER_NORMAL

            # 幂等
            r2 = await client.post(f"/api/review/records/from-verification/{vt}", headers=headers)
            assert r2.status_code == 200
            assert r2.json()["data"]["record_id"] == rid

            # 不存在 → 404
            r = await client.post("/api/review/records/from-verification/vt-missing-xyz", headers=headers)
            assert r.status_code == 404

            # 列表过滤分页
            r = await client.get(
                "/api/review/records",
                params={"symbol": SYMBOL, "status": "draft", "page": 1, "page_size": 10},
                headers=headers,
            )
            assert r.status_code == 200
            listing = r.json()["data"]
            assert listing["total"] == 1
            assert listing["items"][0]["record_id"] == rid
            r = await client.get("/api/review/records", params={"status": "bogus"}, headers=headers)
            assert r.status_code == 422
            r = await client.get("/api/review/records", params={"verdict": "bogus"}, headers=headers)
            assert r.status_code == 422

            # 详情 / 不存在 404
            r = await client.get(f"/api/review/records/{rid}", headers=headers)
            assert r.status_code == 200 and r.json()["data"]["record_id"] == rid
            r = await client.get("/api/review/records/rr-missing-xyz", headers=headers)
            assert r.status_code == 404

            # 编辑 + 校验失败
            r = await client.put(
                f"/api/review/records/{rid}", json={"why_wrong": "更新后的原因"}, headers=headers
            )
            assert r.status_code == 200
            assert r.json()["data"]["why_wrong"] == "更新后的原因"
            r = await client.put(f"/api/review/records/{rid}", json={"verdict": "bad"}, headers=headers)
            assert r.status_code == 422
            r = await client.put("/api/review/records/rr-missing-xyz", json={"summary": "x"}, headers=headers)
            assert r.status_code == 404

            # POST /records 带 verification_id → 幂等返回既有记录
            r = await client.post("/api/review/records", json={"verification_id": vt}, headers=headers)
            assert r.status_code == 200
            assert r.json()["data"]["record_id"] == rid

    async def test_state_errors_and_promote_actions_flow(self, review_api_env):
        env = review_api_env
        headers = _headers(env, "normal")
        admin = _headers(env, "admin")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            r = await client.post(
                "/api/review/records",
                json={
                    "symbol": "600000", "market": "CN", "as_of_date": "2024-05-01",
                    "horizon": "short", "verdict": "inaccurate",
                    "why_wrong": "规则缺陷导致误判", "summary": "复盘摘要：规则缺陷",
                    "controllable_factors": ["rule"], "uncontrollable_factors": ["market_regime"],
                },
                headers=headers,
            )
            assert r.status_code == 200
            rid = r.json()["data"]["record_id"]

            # draft 直接 approve → 409
            r = await client.post(f"/api/review/records/{rid}/approve", headers=admin)
            assert r.status_code == 409

            # 改进动作 CRUD
            r = await client.post(
                f"/api/review/records/{rid}/actions",
                json={
                    "type": "rule", "target": "app/engine/rules.py",
                    "description": "补齐规则校验", "acceptance": "pytest -q",
                },
                headers=headers,
            )
            assert r.status_code == 200, r.text
            aid = r.json()["data"]["action_id"]
            assert r.json()["data"]["status"] == "open"
            r = await client.get(f"/api/review/records/{rid}", headers=headers)
            assert r.json()["data"]["improvement_action_ids"] == [aid]
            actions = r.json()["data"]["actions"]
            assert [a["action_id"] for a in actions] == [aid]
            assert actions[0]["review_record_id"] == rid
            assert actions[0]["status"] == "open" and "_id" not in actions[0]

            r = await client.get(f"/api/review/actions/{aid}", headers=headers)
            assert r.status_code == 200 and r.json()["data"]["action_id"] == aid
            r = await client.put(
                f"/api/review/actions/{aid}",
                json={
                    "status": "done", "linked_commit": "deadbeef",
                    "linked_file": "app/engine/rules.py", "verified_at": "2026-12-17T10:00:00+08:00",
                },
                headers=headers,
            )
            assert r.status_code == 200
            assert r.json()["data"]["status"] == "done"
            assert r.json()["data"]["linked_commit"] == "deadbeef"
            refreshed = await client.get(f"/api/review/records/{rid}", headers=headers)
            saved = refreshed.json()["data"]["actions"][0]
            assert saved["status"] == "done" and saved["linked_commit"] == "deadbeef"
            assert saved["linked_file"] == "app/engine/rules.py"
            r = await client.put(f"/api/review/actions/{aid}", json={"status": "bogus"}, headers=headers)
            assert r.status_code == 422
            r = await client.get("/api/review/actions/act-missing", headers=headers)
            assert r.status_code == 404
            r = await client.post(
                "/api/review/records/rr-missing/actions",
                json={"type": "rule", "description": "x"},
                headers=headers,
            )
            assert r.status_code == 404
            r = await client.post(
                f"/api/review/records/{rid}/actions",
                json={"type": "bogus", "description": "x"},
                headers=headers,
            )
            assert r.status_code == 422

            # promote → 知识条目（pending_review）+ 回填
            r = await client.post(
                f"/api/review/records/{rid}/promote",
                json={"lesson": "复盘教训：规则缺陷导致误判，应先校验规则", "tags": ["规则"], "confidence": 0.7},
                headers=headers,
            )
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            entry = data["entry"]
            eid = entry["entry_id"]
            assert entry["review_status"] == "pending_review"
            assert entry["source"]["review_record_id"] == rid
            assert entry["attribution"]["category"] == "rule_defect"
            assert eid in data["review_record"]["knowledge_entry_ids"]

            # 通过 knowledge API 管理员审核通过（跨路由闭环）
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review",
                json={"action": "approve"},
                headers=admin,
            )
            assert r.status_code == 200, r.text
            assert r.json()["data"]["review_status"] == "approved"

            # 提交 → 通过 → 重复提交/编辑冲突 409
            r = await client.post(f"/api/review/records/{rid}/submit", headers=headers)
            assert r.status_code == 200
            r = await client.post(f"/api/review/records/{rid}/approve", headers=admin)
            assert r.status_code == 200
            r = await client.post(f"/api/review/records/{rid}/submit", headers=headers)
            assert r.status_code == 409
            r = await client.put(f"/api/review/records/{rid}", json={"summary": "改"}, headers=headers)
            assert r.status_code == 409

            # promote 不存在 → 404；空内容 → 400
            r = await client.post("/api/review/records/rr-missing/promote", json={}, headers=headers)
            assert r.status_code == 404
            r = await client.post(
                "/api/review/records",
                json={"symbol": "600000", "market": "CN", "as_of_date": "2024-05-01"},
                headers=headers,
            )
            empty_rid = r.json()["data"]["record_id"]
            r = await client.post(f"/api/review/records/{empty_rid}/promote", json={}, headers=headers)
            assert r.status_code == 400
