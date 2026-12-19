"""知识库经验条目 API 测试（真实 MongoDB + 真实 JWT 鉴权路径，无 mock 库）。

覆盖：鉴权（未登录 401 / 普通用户写操作 403 / 管理员 200）、CRUD 与字段校验（422）、
过滤分页、审核流转（submit/approve/reject/reopen）、失效/合并/冲突、修订历史、
检索（语义/过滤 + as-of 防前视 + 注入长度控制）与效果评估 GET /api/knowledge/eval。
"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.data.knowledge import entries as kb_entries
from app.models.verification import today_shanghai
from app.routers.knowledge import router as knowledge_router
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

USER_NORMAL = "kb_api_user"
USER_ADMIN = "kb_api_admin"
UID_NORMAL = "507f1f77bcf86cd7994302a1"
UID_ADMIN = "507f1f77bcf86cd7994302a2"
EVAL_SYMBOL = "888804"
CLEANUP_COLLECTIONS = (
    "knowledge_entries",
    "knowledge_entry_revisions",
    "knowledge_injection_logs",
)


@pytest.fixture
async def kb_api_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings
    from app.services.auth_service import AuthService
    from app.services.user_service import user_service

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": EVAL_SYMBOL})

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
    app.include_router(knowledge_router)
    yield {"db": db, "app": app, "tokens": tokens}

    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": EVAL_SYMBOL})
    await db.users.delete_many({"username": {"$in": [USER_NORMAL, USER_ADMIN]}})
    user_service.set_database(original_user_db)


def _headers(env, role: str) -> dict:
    return {"Authorization": f"Bearer {env['tokens'][role]}"}


def _entry_body(**overrides) -> dict:
    body = {
        "source": {
            "type": "verification", "task_id": "task-api-1", "verification_id": "vt-api-1",
            "symbol": "000001", "market": "CN", "as_of_date": "2024-01-05",
        },
        "scene": {"industry": "银行", "horizon": "short", "strategy": "趋势", "tags": ["银行"]},
        "attribution": {"category": "data_missing", "sub_category": "财报缺失", "detail": "财报滞后"},
        "lesson": "数据缺失 复盘 经验 教训",
        "applicability": {"markets": ["CN"], "industries": ["银行"], "horizons": ["short"], "strategies": []},
        "valid_from": "2024-01-06",
        "valid_until": None,
        "confidence": 0.8,
        "tags": ["复盘", "数据缺失"],
        "origin": "human",
    }
    body.update(overrides)
    return body


class TestKnowledgeApiEntries:
    async def test_auth_crud_validation_and_revisions(self, kb_api_env):
        env = kb_api_env
        admin = _headers(env, "admin")
        normal = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            # 未登录
            r = await client.get("/api/knowledge/entries")
            assert r.status_code == 401
            r = await client.get("/api/knowledge/eval")
            assert r.status_code == 401
            r = await client.post("/api/knowledge/entries/search", json={"query": "x"})
            assert r.status_code == 401

            # 普通用户写操作 → 403
            r = await client.post("/api/knowledge/entries", json=_entry_body(), headers=normal)
            assert r.status_code == 403

            # 管理员创建
            r = await client.post("/api/knowledge/entries", json=_entry_body(), headers=admin)
            assert r.status_code == 200, r.text
            entry = r.json()["data"]
            eid = entry["entry_id"]
            assert eid.startswith("kb-")
            assert entry["review_status"] == "draft"
            assert entry["version"] == 1
            assert entry["citation_count"] == 0
            assert entry["origin"] == "human"
            assert entry["conflict_with"] == []
            assert entry["created_at"] and entry["updated_at"]

            # 字段校验 → 422
            for bad in (
                _entry_body(confidence=1.5),
                _entry_body(attribution={"category": "not_a_category"}),
                _entry_body(valid_from="2024-05-01", valid_until="2024-04-01"),
                _entry_body(lesson="   "),
                _entry_body(tags=[""]),
                _entry_body(source={"type": "invalid"}),
            ):
                r = await client.post("/api/knowledge/entries", json=bad, headers=admin)
                assert r.status_code == 422, f"expected 422, got {r.status_code}: {bad}"

            # 列表过滤
            r = await client.get(
                "/api/knowledge/entries",
                params={"status": "draft", "symbol": "000001", "tag": "复盘", "attribution_category": "data_missing"},
                headers=normal,
            )
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["total"] == 1 and data["items"][0]["entry_id"] == eid
            assert data["page"] == 1 and data["page_size"] == 20
            r = await client.get(
                "/api/knowledge/entries",
                params={"industry": "银行", "horizon": "short", "source_type": "verification",
                        "date_from": "2020-01-01", "date_to": "2099-12-31"},
                headers=normal,
            )
            assert r.json()["data"]["total"] == 1
            r = await client.get(
                "/api/knowledge/entries",
                params={"date_to": "2020-01-01"},
                headers=normal,
            )
            assert r.json()["data"]["total"] == 0
            r = await client.get("/api/knowledge/entries", params={"status": "bogus"}, headers=normal)
            assert r.status_code == 422

            # 详情
            r = await client.get(f"/api/knowledge/entries/{eid}", headers=normal)
            assert r.status_code == 200 and r.json()["data"]["lesson"] == "数据缺失 复盘 经验 教训"
            r = await client.get("/api/knowledge/entries/kb-missing-xyz", headers=normal)
            assert r.status_code == 404

            # 更新（版本递增 + 修订快照）；普通用户 403
            r = await client.put(f"/api/knowledge/entries/{eid}", json={"lesson": "新版教训"}, headers=normal)
            assert r.status_code == 403
            r = await client.put(
                f"/api/knowledge/entries/{eid}",
                json={"lesson": "新版教训：规则缺陷", "confidence": 0.9},
                headers=admin,
            )
            assert r.status_code == 200, r.text
            updated = r.json()["data"]
            assert updated["version"] == 2
            assert updated["lesson"] == "新版教训：规则缺陷"
            assert updated["confidence"] == 0.9
            r = await client.put(
                f"/api/knowledge/entries/{eid}", json={"confidence": 9.9}, headers=admin
            )
            assert r.status_code == 422
            r = await client.put(
                "/api/knowledge/entries/kb-missing-xyz", json={"lesson": "x"}, headers=admin
            )
            assert r.status_code == 404

            r = await client.get(f"/api/knowledge/entries/{eid}/revisions", headers=normal)
            assert r.status_code == 200
            rev_data = r.json()["data"]
            assert rev_data["count"] == 2
            assert [rv["version"] for rv in rev_data["revisions"]] == [1, 2]
            assert rev_data["revisions"][0]["snapshot"]["lesson"] == "数据缺失 复盘 经验 教训"
            assert rev_data["revisions"][1]["snapshot"]["lesson"] == "新版教训：规则缺陷"
            assert rev_data["revisions"][1]["actor"] == USER_ADMIN
            r = await client.get("/api/knowledge/entries/kb-missing-xyz/revisions", headers=normal)
            assert r.status_code == 404

    async def test_review_lifecycle_and_expire(self, kb_api_env):
        env = kb_api_env
        admin = _headers(env, "admin")
        normal = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            r = await client.post("/api/knowledge/entries", json=_entry_body(), headers=admin)
            eid = r.json()["data"]["entry_id"]

            # draft 直接 approve → 409；普通用户 submit → 403；非法 action → 422
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "approve"}, headers=admin
            )
            assert r.status_code == 409
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "submit"}, headers=normal
            )
            assert r.status_code == 403
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "bogus"}, headers=admin
            )
            assert r.status_code == 422
            r = await client.post(
                "/api/knowledge/entries/kb-missing/review", json={"action": "submit"}, headers=admin
            )
            assert r.status_code == 404

            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "submit"}, headers=admin
            )
            assert r.status_code == 200 and r.json()["data"]["review_status"] == "pending_review"
            # reopen 仅 rejected 可做 → 409
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "reopen"}, headers=admin
            )
            assert r.status_code == 409
            # 驳回 → 重开 → 编辑 → 提交 → 通过
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review",
                json={"action": "reject", "comment": "证据不足"}, headers=admin,
            )
            assert r.status_code == 200
            rejected = r.json()["data"]
            assert rejected["review_status"] == "rejected"
            assert rejected["reviewed_by"] == USER_ADMIN
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "reopen"}, headers=admin
            )
            assert r.json()["data"]["review_status"] == "draft"
            r = await client.put(
                f"/api/knowledge/entries/{eid}", json={"lesson": "补充证据后的教训"}, headers=admin
            )
            assert r.json()["data"]["version"] == 2
            await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "submit"}, headers=admin
            )
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "approve"}, headers=admin
            )
            assert r.status_code == 200
            approved = r.json()["data"]
            assert approved["review_status"] == "approved"
            assert approved["reviewed_by"] == USER_ADMIN
            assert approved["reviewed_at"]

            # 手动失效
            r = await client.post(
                f"/api/knowledge/entries/{eid}/expire", json={"reason": "证据过时"}, headers=admin
            )
            assert r.status_code == 200
            assert r.json()["data"]["review_status"] == "expired"
            r = await client.post(
                f"/api/knowledge/entries/{eid}/expire", json={"reason": "再次"}, headers=admin
            )
            assert r.status_code == 200  # 幂等
            r = await client.post("/api/knowledge/entries/kb-missing/expire", headers=admin)
            assert r.status_code == 404
            r = await client.post(
                f"/api/knowledge/entries/{eid}/review", json={"action": "approve"}, headers=admin
            )
            assert r.status_code == 409

    async def test_merge_and_conflict(self, kb_api_env):
        env = kb_api_env
        admin = _headers(env, "admin")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            a = (await client.post("/api/knowledge/entries", json=_entry_body(lesson="条目A"), headers=admin)).json()["data"]
            b = (await client.post("/api/knowledge/entries", json=_entry_body(lesson="条目B"), headers=admin)).json()["data"]
            c = (await client.post("/api/knowledge/entries", json=_entry_body(lesson="条目C"), headers=admin)).json()["data"]
            aid, bid, cid = a["entry_id"], b["entry_id"], c["entry_id"]

            # 冲突标记：双向
            r = await client.post(
                f"/api/knowledge/entries/{aid}/conflict",
                json={"other_entry_id": cid}, headers=admin,
            )
            assert r.status_code == 200
            assert r.json()["data"]["conflict_with"] == [cid]
            r = await client.get(f"/api/knowledge/entries/{cid}", headers=admin)
            assert r.json()["data"]["conflict_with"] == [aid]
            r = await client.post(
                f"/api/knowledge/entries/{aid}/conflict",
                json={"other_entry_id": aid}, headers=admin,
            )
            assert r.status_code == 400
            r = await client.post(
                f"/api/knowledge/entries/{aid}/conflict",
                json={"other_entry_id": "kb-missing"}, headers=admin,
            )
            assert r.status_code == 404
            r = await client.post(
                "/api/knowledge/entries/kb-missing/conflict",
                json={"other_entry_id": cid}, headers=admin,
            )
            assert r.status_code == 404

            # 合并：a → b
            r = await client.post(
                f"/api/knowledge/entries/{aid}/merge",
                json={"target_entry_id": bid}, headers=admin,
            )
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            assert data["source"]["review_status"] == "merged"
            assert data["source"]["superseded_by"] == bid
            assert data["target"]["entry_id"] == bid
            # 已合并条目编辑 → 409；自合并 → 400；目标不存在 → 404
            r = await client.put(f"/api/knowledge/entries/{aid}", json={"lesson": "x"}, headers=admin)
            assert r.status_code == 409
            r = await client.post(
                f"/api/knowledge/entries/{bid}/merge",
                json={"target_entry_id": bid}, headers=admin,
            )
            assert r.status_code == 400
            r = await client.post(
                f"/api/knowledge/entries/{bid}/merge",
                json={"target_entry_id": "kb-missing"}, headers=admin,
            )
            assert r.status_code == 404

    async def test_search_and_eval_endpoints(self, kb_api_env):
        env = kb_api_env
        db = env["db"]
        admin = _headers(env, "admin")
        normal = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            # 草稿（不可检索）
            r = await client.post("/api/knowledge/entries", json=_entry_body(lesson="数据缺失 复盘 经验 草稿"), headers=admin)
            assert r.status_code == 200
            # 审核通过条目
            r = await client.post("/api/knowledge/entries", json=_entry_body(), headers=admin)
            eid = r.json()["data"]["entry_id"]
            await client.post(f"/api/knowledge/entries/{eid}/review", json={"action": "submit"}, headers=admin)
            r = await client.post(f"/api/knowledge/entries/{eid}/review", json={"action": "approve"}, headers=admin)
            assert r.status_code == 200

            # 审批可能在测试收集的次日完成，以下检索共享审批后的上海自然日。
            search_day = today_shanghai().isoformat()
            r = await client.post(
                "/api/knowledge/entries/search",
                json={"query": "数据缺失 复盘 经验", "as_of": search_day, "top_k": 3, "max_chars": 1500},
                headers=normal,
            )
            assert r.status_code == 200, r.text
            result = r.json()["data"]
            assert result["semantic"] is False
            assert [e["entry_id"] for e in result["entries"]] == [eid]
            assert result["injected_chars"] == len(result["injected_text"])
            assert result["injected_chars"] <= 1500
            assert eid in result["injected_text"]

            # as-of 防前视：历史时点在条目创建/生效之前 → 空
            r = await client.post(
                "/api/knowledge/entries/search",
                json={"query": "数据缺失 复盘 经验", "as_of": "2024-01-01"},
                headers=normal,
            )
            assert r.json()["data"]["entries"] == []
            # 过滤不匹配 → 空
            r = await client.post(
                "/api/knowledge/entries/search",
                json={"query": "数据缺失 复盘 经验", "as_of": search_day, "symbol": "600000"},
                headers=normal,
            )
            assert r.json()["data"]["entries"] == []
            # max_chars 控制
            r = await client.post(
                "/api/knowledge/entries/search",
                json={"query": "数据缺失 复盘 经验", "as_of": search_day, "max_chars": 80},
                headers=normal,
            )
            assert r.json()["data"]["injected_chars"] <= 80
            # 参数校验 → 422
            for bad in (
                {"query": "x", "top_k": 0},
                {"query": "x", "min_score": 2.0},
                {"query": "x", "market": "JP"},
                {"query": "x", "as_of": "not-a-date"},
                {"query": "x", "attribution_category": "bogus"},
            ):
                r = await client.post("/api/knowledge/entries/search", json=bad, headers=normal)
                assert r.status_code == 422, f"expected 422 got {r.status_code} for {bad}"

            # GET /entries?search=...
            r = await client.get(
                "/api/knowledge/entries",
                params={"search": "数据缺失 复盘 经验", "as_of": search_day, "top_k": 5},
                headers=normal,
            )
            assert r.status_code == 200, r.text
            listed = r.json()["data"]
            assert listed["total"] == 1
            assert listed["items"][0]["entry_id"] == eid
            assert listed["semantic"] is False
            assert listed["injected_chars"] <= 1500

            # GET /eval 无日志 → 空数据集 + note
            r = await client.get("/api/knowledge/eval", headers=normal)
            assert r.status_code == 200
            ev = r.json()["data"]
            assert ev["has_data"] is False
            assert ev["note"]
            assert ev["entries"] == []
            assert ev["injected"]["n"] == 0

            # 注入记录 + 验证结果 → eval 统计
            task_id = f"at-know-eval-{uuid.uuid4().hex[:8]}"
            svc = KnowledgeEntryService()
            injection_day = today_shanghai().isoformat()
            log = await svc.record_injection(
                task_id=task_id, entry_ids=[eid], scores=[0.9], injected_chars=40,
                symbol="000001", as_of=injection_day,
            )
            assert log is not None
            assert log["as_of"] == injection_day
            await db["verification_tasks"].insert_one({
                "task_id": f"vt-know-eval-{uuid.uuid4().hex[:8]}",
                "user_id": "u1",
                "symbol": EVAL_SYMBOL,
                "market": "CN",
                "as_of_date": "2024-05-01",
                "horizon": "short",
                "analysis_task_id": task_id,
                "status": "scored",
                "prelim_score": {"direction_hit": True, "range_hit": True},
                "outcome": {"settlement_status": "settled", "return_pct": 3.0},
            })
            r = await client.get("/api/knowledge/eval", headers=normal)
            assert r.status_code == 200, r.text
            ev2 = r.json()["data"]
            assert ev2["has_data"] is True
            assert ev2["log_count"] == 1
            assert ev2["injected"]["n"] == 1
            assert ev2["injected"]["hit_rate"] == pytest.approx(1.0)
            assert ev2["injected"]["avg_return_pct"] == pytest.approx(3.0)
            assert ev2["entries"][0]["entry_id"] == eid
            assert ev2["entries"][0]["injection_count"] == 1
            assert ev2["entries"][0]["cited_count"] == 1

    async def test_search_invalid_as_of_returns_4xx(self, kb_api_env):
        env = kb_api_env
        normal = _headers(env, "normal")
        async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as client:
            for bad in ("not-a-date", "2024-02-30"):
                r = await client.get(
                    "/api/knowledge/entries",
                    params={"search": "数据缺失 复盘", "as_of": bad},
                    headers=normal,
                )
                assert r.status_code in (400, 422), f"GET got {r.status_code}: {r.text}"
            r = await client.post(
                "/api/knowledge/entries/search",
                json={"query": "数据缺失 复盘", "as_of": "not-a-date"},
                headers=normal,
            )
            assert r.status_code in (400, 422), f"POST got {r.status_code}: {r.text}"
