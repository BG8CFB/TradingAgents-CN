"""workflows 路由：CRUD / 内置保护 / 校验 / 设默认（真实路由 + 真实 Mongo，无 mock）。

覆盖设计文档 §7 API 表的 workflows 半区：
- 列表（内置 + 校验状态 + 默认标记）、新建（409 / 校验 400）、详情 404
- 内置 403（PUT/DELETE）、自定义软删除、slug 一致性
- validate（编辑器保存前）、validate-run（裁剪可行性 + required fail-fast）
- 设默认（system_configs 持久化 + 删除默认回落）
"""

import copy

import pytest

from app.engine.orchestrator.workflow import store
from app.engine.orchestrator.workflow.loader import default_workflow_slug

BUILTIN_SLUG = "default-4stage"
PHASE1_SLUGS = (
    "financial-news-analyst",
    "china-market-analyst",
    "market-analyst",
    "social-media-analyst",
    "fundamentals-analyst",
    "short-term-capital-analyst",
)


@pytest.fixture
def workflow_env(real_mongo_db):
    """种子内置工作流 + 清默认设置残留（agents/workflows 双种子对齐生产 seeder）。"""
    from app.engine.orchestrator.workflow.loader import clear_workflow_cache
    from app.engine.orchestrator.workflow.seeder import sync_agent_specs, sync_workflow_specs

    def _purge_test_artifacts():
        """清自定义工作流、其修订历史与默认设置残留（builtin 文档归 seeder 管理）"""
        builtin_slugs = [d["_id"] for d in store._seed_workflow_docs()]
        store._db()[store.WORKFLOW_SPECS_COLLECTION].delete_many({"builtin": {"$ne": True}})
        store._db()[store.WORKFLOW_REVISIONS_COLLECTION].delete_many({"slug": {"$nin": builtin_slugs}})
        store.clear_default_workflow_slug()
        store.invalidate_store_cache()

    _purge_test_artifacts()
    sync_agent_specs()
    sync_workflow_specs()
    clear_workflow_cache()
    yield store
    _purge_test_artifacts()
    clear_workflow_cache()


def _custom_spec(slug: str = "my-custom-flow") -> dict:
    """内置种子 spec 的自定义副本（slug/name 换新、builtin 翻 false）"""
    seed = store._seed_workflow_docs()[0]["spec"]
    spec = copy.deepcopy(seed)
    spec["slug"] = slug
    spec["name"] = "我的自定义工作流"
    spec["builtin"] = False
    return spec


async def _create_custom(authed_client, slug: str = "my-custom-flow") -> dict:
    resp = await authed_client.post("/api/workflows", json=_custom_spec(slug))
    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is True
    return resp.json()["data"]["workflow"]


def _service_spec(slug: str, source: str = "flow-screening") -> dict:
    """复制内置 service 工作流 spec 为自定义副本（slug/name 换新、builtin 翻 false）。"""
    seed = next(d["spec"] for d in store._seed_workflow_docs() if d["_id"] == source)
    spec = copy.deepcopy(seed)
    spec["slug"] = slug
    spec["name"] = "服务工作流测试"
    spec["builtin"] = False
    return spec


# ── 列表与鉴权 ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_requires_auth(client):
    resp = await client.get("/api/workflows")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_list_includes_builtin_with_default_flag(authed_client, workflow_env):
    resp = await authed_client.get("/api/workflows")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    items = {w["slug"]: w for w in body["data"]["workflows"]}
    assert BUILTIN_SLUG in items
    builtin = items[BUILTIN_SLUG]
    assert builtin["builtin"] is True
    assert builtin["valid"] is True
    assert builtin["is_default"] is True  # 未显式设置时回落内置默认
    assert body["data"]["default_slug"] == BUILTIN_SLUG
    assert [s["id"] for s in builtin["stages"]] == [
        "analysts",
        "research_debate",
        "trader",
        "risk_debate",
        "summary",
    ]


@pytest.mark.asyncio
async def test_list_marks_broken_spec_invalid(authed_client, workflow_env):
    """DB 中被改坏的 spec 不阻断列表，标 valid=false + 错误信息"""
    coll = workflow_env._db()[workflow_env.WORKFLOW_SPECS_COLLECTION]
    coll.insert_one(
        {
            "_id": "broken-flow",
            "builtin": False,
            "deleted": False,
            "spec": {"slug": "broken-flow", "name": "坏工作流"},  # 缺 stages/terminal
        }
    )
    workflow_env.invalidate_store_cache()

    resp = await authed_client.get("/api/workflows")
    items = {w["slug"]: w for w in resp.json()["data"]["workflows"]}
    broken = items["broken-flow"]
    assert broken["valid"] is False
    assert broken["validation_errors"]
    assert broken["stages"] == []


# ── 新建 ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_custom_then_conflict(authed_client, workflow_env):
    created = await _create_custom(authed_client)
    assert created["slug"] == "my-custom-flow"
    assert created["builtin"] is False

    resp = await authed_client.post("/api/workflows", json=_custom_spec())
    assert resp.status_code == 409

    doc = workflow_env.get_workflow_doc("my-custom-flow")
    assert doc is not None and doc["builtin"] is False


@pytest.mark.asyncio
async def test_create_forces_builtin_false(authed_client, workflow_env):
    """payload 声称 builtin=true 也不能伪装内置（内置由 seeder 独占管理）"""
    payload = _custom_spec("imposter-flow")
    payload["builtin"] = True
    resp = await authed_client.post("/api/workflows", json=payload)
    assert resp.status_code == 200
    assert workflow_env.get_workflow_doc("imposter-flow")["builtin"] is False


@pytest.mark.asyncio
async def test_create_invalid_spec_returns_field_errors(authed_client, workflow_env):
    payload = _custom_spec("bad-flow")
    del payload["terminal"]
    payload.pop("stages")
    resp = await authed_client.post("/api/workflows", json=payload)
    assert resp.status_code == 400
    errors = resp.json()["detail"]["errors"]
    assert errors and any("terminal" in e or "stages" in e for e in errors)
    assert workflow_env.get_workflow_doc("bad-flow") is None


@pytest.mark.asyncio
async def test_create_builtin_slug_conflict(authed_client, workflow_env):
    resp = await authed_client.post("/api/workflows", json=_custom_spec(BUILTIN_SLUG))
    assert resp.status_code == 409


# ── 详情 / 更新 / 删除 ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_detail_and_404(authed_client, workflow_env):
    resp = await authed_client.get(f"/api/workflows/{BUILTIN_SLUG}")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["builtin"] is True
    assert data["workflow"]["slug"] == BUILTIN_SLUG
    assert data["workflow"]["terminal"]["decision_field"] == "final_trade_decision"

    resp = await authed_client.get("/api/workflows/no-such-flow")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_builtin_403(authed_client, workflow_env):
    resp = await authed_client.put(f"/api/workflows/{BUILTIN_SLUG}", json=_custom_spec(BUILTIN_SLUG))
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_update_custom_and_slug_mismatch(authed_client, workflow_env):
    await _create_custom(authed_client)
    payload = _custom_spec("my-custom-flow")
    payload["description"] = "改了描述"
    resp = await authed_client.put("/api/workflows/my-custom-flow", json=payload)
    assert resp.status_code == 200
    assert workflow_env.get_workflow_spec("my-custom-flow")["description"] == "改了描述"

    mismatch = _custom_spec("another-slug")
    resp = await authed_client.put("/api/workflows/my-custom-flow", json=mismatch)
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_delete_builtin_403(authed_client, workflow_env):
    resp = await authed_client.delete(f"/api/workflows/{BUILTIN_SLUG}")
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_delete_custom_is_soft(authed_client, workflow_env):
    """软删除：列表/消费视图消失，文档保留（历史任务回放 + 同名重建可复活）"""
    await _create_custom(authed_client)
    resp = await authed_client.delete("/api/workflows/my-custom-flow")
    assert resp.status_code == 200

    assert workflow_env.get_workflow_spec("my-custom-flow") is None
    doc = workflow_env.get_workflow_doc("my-custom-flow")
    assert doc is not None and doc.get("deleted") is True

    # tombstone 不阻断同名重建（用户显式重建 ≠ seed 复活）
    resp = await authed_client.post("/api/workflows", json=_custom_spec())
    assert resp.status_code == 200
    assert workflow_env.get_workflow_spec("my-custom-flow") is not None


# ── 设默认 ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_set_default_persists_and_reflects(authed_client, workflow_env):
    await _create_custom(authed_client)
    resp = await authed_client.post("/api/workflows/my-custom-flow/default")
    assert resp.status_code == 200
    assert resp.json()["data"]["default_slug"] == "my-custom-flow"

    # system_configs 持久化 + 生效解析同口径
    assert workflow_env.get_default_workflow_slug() == "my-custom-flow"
    assert default_workflow_slug() == "my-custom-flow"

    items = {w["slug"]: w for w in (await authed_client.get("/api/workflows")).json()["data"]["workflows"]}
    assert items["my-custom-flow"]["is_default"] is True
    assert items[BUILTIN_SLUG]["is_default"] is False


@pytest.mark.asyncio
async def test_set_default_404_and_disabled_400(authed_client, workflow_env):
    resp = await authed_client.post("/api/workflows/no-such-flow/default")
    assert resp.status_code == 404

    payload = _custom_spec("disabled-flow")
    payload["enabled"] = False
    await authed_client.post("/api/workflows", json=payload)
    resp = await authed_client.post("/api/workflows/disabled-flow/default")
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_delete_default_falls_back_to_builtin(authed_client, workflow_env):
    await _create_custom(authed_client)
    await authed_client.post("/api/workflows/my-custom-flow/default")
    resp = await authed_client.delete("/api/workflows/my-custom-flow")
    assert resp.status_code == 200
    assert workflow_env.get_default_workflow_slug() is None
    assert default_workflow_slug() == BUILTIN_SLUG


# ── validate / validate-run ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_validate_ok_and_errors(authed_client, workflow_env):
    resp = await authed_client.post("/api/workflows/validate", json=_custom_spec())
    assert resp.status_code == 200
    assert resp.json()["data"] == {"valid": True, "errors": []}

    broken = _custom_spec("broken-flow")
    broken["stages"][1].pop("judge")  # 辩论组缺 judge
    resp = await authed_client.post("/api/workflows/validate", json=broken)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is False
    assert data["errors"]


@pytest.mark.asyncio
async def test_validate_run_full_selection_ok(authed_client, workflow_env):
    resp = await authed_client.post(
        "/api/workflows/validate-run",
        json={"workflow_slug": BUILTIN_SLUG, "selected_nodes": list(PHASE1_SLUGS)},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    assert data["plan"]["total_units"] > 0
    stage_ids = [s["stage_id"] for s in data["plan"]["stages"]]
    assert stage_ids == ["analysts", "research_debate", "trader", "risk_debate", "summary"]


@pytest.mark.asyncio
async def test_validate_run_missing_required_source_is_warning(authed_client, workflow_env):
    """裁掉 market-analyst 不再拦截：valid=True，market_report 缺失降级为 warnings"""
    selected = [s for s in PHASE1_SLUGS if s != "market-analyst"]
    resp = await authed_client.post(
        "/api/workflows/validate-run",
        json={"workflow_slug": BUILTIN_SLUG, "selected_nodes": selected},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True
    assert data["errors"] == []
    assert any("market_report" in w for w in data["warnings"])
    assert data["plan"]["total_units"] > 0


@pytest.mark.asyncio
async def test_validate_run_disable_optional_like_stages(authed_client, workflow_env):
    """非 optional 阶段（trader / summary）也能按用户选择关闭，编译结果不含该阶段"""
    resp = await authed_client.post(
        "/api/workflows/validate-run",
        json={
            "workflow_slug": BUILTIN_SLUG,
            "selected_nodes": list(PHASE1_SLUGS),
            "stage_overrides": {"trader": {"enabled": False}, "summary": {"enabled": False}},
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    stage_ids = [s["stage_id"] for s in data["plan"]["stages"]]
    assert "trader" not in stage_ids
    assert "summary" not in stage_ids
    assert "analysts" in stage_ids


@pytest.mark.asyncio
async def test_validate_run_disable_all_stages_rejected(authed_client, workflow_env):
    resp = await authed_client.post(
        "/api/workflows/validate-run",
        json={
            "workflow_slug": BUILTIN_SLUG,
            "selected_nodes": list(PHASE1_SLUGS),
            "stage_overrides": {
                "analysts": {"enabled": False},
                "research_debate": {"enabled": False},
                "trader": {"enabled": False},
                "risk_debate": {"enabled": False},
                "summary": {"enabled": False},
            },
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is False
    assert any("至少" in e for e in data["errors"])


@pytest.mark.asyncio
async def test_validate_run_unknown_workflow(authed_client, workflow_env):
    resp = await authed_client.post("/api/workflows/validate-run", json={"workflow_slug": "no-such-flow"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is False
    assert data["errors"]

# ── 修订历史 / 回滚 ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_revisions_created_on_create_and_update(authed_client, workflow_env):
    created = await _create_custom(authed_client)
    assert created["revision"] == 1

    resp = await authed_client.get("/api/workflows/my-custom-flow/revisions")
    assert resp.status_code == 200
    revs = resp.json()["data"]["revisions"]
    assert len(revs) == 1
    assert revs[0]["revision"] == 1
    assert revs[0]["note"] == "create"
    assert revs[0]["spec"]["description"] == created["description"]
    assert revs[0]["created_at"]
    from datetime import datetime, timedelta

    detail = (await authed_client.get("/api/workflows/my-custom-flow")).json()["data"]
    listing = (await authed_client.get("/api/workflows")).json()["data"]["workflows"]
    current = next(item for item in listing if item["slug"] == "my-custom-flow")
    for stamp in (revs[0]["created_at"], detail["created_at"], detail["updated_at"], current["updated_at"]):
        assert datetime.fromisoformat(stamp.replace("Z", "+00:00")).utcoffset() == timedelta(0)

    payload = _custom_spec("my-custom-flow")
    payload["description"] = "第二版描述"
    resp = await authed_client.put("/api/workflows/my-custom-flow", json=payload)
    assert resp.status_code == 200
    assert resp.json()["data"]["workflow"]["revision"] == 2

    revs = (await authed_client.get("/api/workflows/my-custom-flow/revisions")).json()["data"]["revisions"]
    assert [r["revision"] for r in revs] == [2, 1]
    assert revs[0]["spec"]["description"] == "第二版描述"
    assert revs[0]["note"] == "update"
    assert revs[1]["spec"]["description"] == created["description"]

    # 相同内容再次 PUT 也按保存动作递增
    resp = await authed_client.put("/api/workflows/my-custom-flow", json=payload)
    assert resp.status_code == 200
    assert resp.json()["data"]["workflow"]["revision"] == 3


@pytest.mark.asyncio
async def test_revisions_unknown_workflow_404(authed_client, workflow_env):
    resp = await authed_client.get("/api/workflows/no-such-flow/revisions")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_rollback_restores_and_creates_new_revision(authed_client, workflow_env):
    created = await _create_custom(authed_client)
    payload = _custom_spec("my-custom-flow")
    payload["description"] = "改坏了"
    resp = await authed_client.put("/api/workflows/my-custom-flow", json=payload)
    assert resp.status_code == 200
    assert resp.json()["data"]["workflow"]["revision"] == 2

    resp = await authed_client.post("/api/workflows/my-custom-flow/rollback/1")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["revision"] == 3
    assert data["workflow"]["description"] == created["description"]
    assert data["workflow"]["revision"] == 3
    assert workflow_env.get_workflow_spec("my-custom-flow")["description"] == created["description"]

    revs = (await authed_client.get("/api/workflows/my-custom-flow/revisions")).json()["data"]["revisions"]
    assert [r["revision"] for r in revs] == [3, 2, 1]
    assert revs[0]["note"] == "rollback to revision 1"
    # 历史快照不可变：rev2 仍是改坏后的内容
    assert revs[1]["spec"]["description"] == "改坏了"


@pytest.mark.asyncio
async def test_rollback_errors(authed_client, workflow_env):
    # 内置不可回滚
    resp = await authed_client.post(f"/api/workflows/{BUILTIN_SLUG}/rollback/1")
    assert resp.status_code == 403
    # 工作流不存在
    resp = await authed_client.post("/api/workflows/no-such-flow/rollback/1")
    assert resp.status_code == 404
    # 修订不存在
    await _create_custom(authed_client)
    resp = await authed_client.post("/api/workflows/my-custom-flow/rollback/99")
    assert resp.status_code == 404


# ── 克隆 ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_clone_builtin_to_custom(authed_client, workflow_env):
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/clone",
        json={"slug": "cloned-flow", "name": "克隆工作流"},
    )
    assert resp.status_code == 200, resp.text
    wf = resp.json()["data"]["workflow"]
    assert wf["slug"] == "cloned-flow"
    assert wf["name"] == "克隆工作流"
    assert wf["builtin"] is False
    assert wf["revision"] == 1
    assert [s["id"] for s in wf["stages"]] == [s["id"] for s in _custom_spec()["stages"]]

    doc = workflow_env.get_workflow_doc("cloned-flow")
    assert doc is not None and doc["builtin"] is False
    revs = workflow_env.list_workflow_revisions("cloned-flow")
    assert len(revs) == 1 and revs[0]["revision"] == 1
    assert revs[0]["note"] == f"clone from {BUILTIN_SLUG}"

    # 新工作流可正常加载/编译/试运行
    resp = await authed_client.post(
        "/api/workflows/cloned-flow/dry-run",
        json={"selected_nodes": list(PHASE1_SLUGS)},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    assert data["plan"]["workflow_slug"] == "cloned-flow"


@pytest.mark.asyncio
async def test_clone_conflicts_and_invalid_slug(authed_client, workflow_env):
    await _create_custom(authed_client)
    # 已存在（自定义）
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/clone",
        json={"slug": "my-custom-flow", "name": "重复"},
    )
    assert resp.status_code == 409
    # 与内置 slug 冲突
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/clone",
        json={"slug": BUILTIN_SLUG, "name": "重复"},
    )
    assert resp.status_code == 409
    # 非法 slug
    for bad in ("Bad Slug", "UPPER", "-leading", "中文", "a/b"):
        resp = await authed_client.post(
            f"/api/workflows/{BUILTIN_SLUG}/clone",
            json={"slug": bad, "name": "坏 slug"},
        )
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)
    # 源不存在
    resp = await authed_client.post(
        "/api/workflows/no-such-flow/clone",
        json={"slug": "new-flow", "name": "新流"},
    )
    assert resp.status_code == 404


# ── 启停 ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_enable_disable_custom_and_default_interaction(authed_client, workflow_env):
    await _create_custom(authed_client)
    resp = await authed_client.post("/api/workflows/my-custom-flow/disable")
    assert resp.status_code == 200
    wf = resp.json()["data"]["workflow"]
    assert wf["enabled"] is False
    assert wf["revision"] == 2
    assert workflow_env.get_workflow_spec("my-custom-flow")["enabled"] is False

    items = {w["slug"]: w for w in (await authed_client.get("/api/workflows")).json()["data"]["workflows"]}
    assert items["my-custom-flow"]["enabled"] is False

    # 停用后不可设为默认
    resp = await authed_client.post("/api/workflows/my-custom-flow/default")
    assert resp.status_code == 400

    resp = await authed_client.post("/api/workflows/my-custom-flow/enable")
    assert resp.status_code == 200
    wf = resp.json()["data"]["workflow"]
    assert wf["enabled"] is True
    assert wf["revision"] == 3

    resp = await authed_client.post("/api/workflows/my-custom-flow/default")
    assert resp.status_code == 200

    revs = workflow_env.list_workflow_revisions("my-custom-flow")
    assert [(r["revision"], r["note"]) for r in revs] == [(3, "enable"), (2, "disable"), (1, "create")]


@pytest.mark.asyncio
async def test_disable_current_default_clears_default(authed_client, workflow_env):
    await _create_custom(authed_client)
    assert (await authed_client.post("/api/workflows/my-custom-flow/default")).status_code == 200
    assert workflow_env.get_default_workflow_slug() == "my-custom-flow"

    resp = await authed_client.post("/api/workflows/my-custom-flow/disable")
    assert resp.status_code == 200
    assert workflow_env.get_default_workflow_slug() is None
    assert default_workflow_slug() == BUILTIN_SLUG


@pytest.mark.asyncio
async def test_enable_disable_builtin_403(authed_client, workflow_env):
    assert (await authed_client.post(f"/api/workflows/{BUILTIN_SLUG}/enable")).status_code == 403
    assert (await authed_client.post(f"/api/workflows/{BUILTIN_SLUG}/disable")).status_code == 403


# ── 试运行 ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_dry_run_builtin_valid_and_plan_shape(authed_client, workflow_env):
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/dry-run",
        json={"selected_nodes": list(PHASE1_SLUGS)},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    plan = data["plan"]
    assert plan["workflow_slug"] == BUILTIN_SLUG
    assert plan["revision"] == 1
    assert plan["spec_hash"]
    assert plan["total_units"] > 0
    stages = {s["stage_id"]: s for s in plan["stages"]}
    assert stages["analysts"]["kind"] == "batch"
    assert stages["analysts"]["nodes"] == list(PHASE1_SLUGS)
    assert stages["analysts"]["concurrency"] == 5
    assert stages["research_debate"]["kind"] == "debate"
    assert stages["research_debate"]["rounds"] == 1
    assert stages["research_debate"]["nodes"][-1] == "research-manager"


@pytest.mark.asyncio
async def test_dry_run_stage_overrides_and_params(authed_client, workflow_env):
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/dry-run",
        json={
            "selected_nodes": list(PHASE1_SLUGS),
            "stage_overrides": {"research_debate": {"enabled": False}, "analysts": {"concurrency": 2}},
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    stages = {s["stage_id"]: s for s in data["plan"]["stages"]}
    assert "research_debate" not in stages
    assert stages["analysts"]["concurrency"] == 2

    # legacy params 映射：关闭 phase2、调整并发
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/dry-run",
        json={
            "selected_nodes": list(PHASE1_SLUGS),
            "params": {"phase2_enabled": False, "phase3_enabled": True, "analyst_concurrency": 3},
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    stages = {s["stage_id"]: s for s in data["plan"]["stages"]}
    assert "research_debate" not in stages
    assert "risk_debate" in stages
    assert stages["analysts"]["concurrency"] == 3


@pytest.mark.asyncio
async def test_dry_run_required_conflict_and_no_body(authed_client, workflow_env):
    selected = [s for s in PHASE1_SLUGS if s != "market-analyst"]
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/dry-run",
        json={"selected_nodes": selected},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is False
    assert any("market_report" in e for e in data["errors"])

    # 无 body / 留空分析师：使用默认选中集合（default_selected 声明项）→ 试运行合法
    resp = await authed_client.post(f"/api/workflows/{BUILTIN_SLUG}/dry-run")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    assert data["plan"]["workflow_slug"] == BUILTIN_SLUG
    analysts_stage = next(s for s in data["plan"]["stages"] if s["stage_id"] == "analysts")
    assert "market-analyst" in analysts_stage["nodes"]


@pytest.mark.asyncio
async def test_dry_run_unknown_workflow_404_and_broken_spec(authed_client, workflow_env):
    resp = await authed_client.post("/api/workflows/no-such-flow/dry-run", json={})
    assert resp.status_code == 404

    coll = workflow_env._db()[workflow_env.WORKFLOW_SPECS_COLLECTION]
    coll.insert_one(
        {
            "_id": "broken-dry-flow",
            "builtin": False,
            "deleted": False,
            "spec": {"slug": "broken-dry-flow", "name": "坏工作流"},
        }
    )
    workflow_env.invalidate_store_cache()
    resp = await authed_client.post("/api/workflows/broken-dry-flow/dry-run", json={})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["valid"] is False
    assert data["errors"]

    assert (await authed_client.post("/api/workflows/no-such-flow/run")).status_code == 404
    invalid = await authed_client.post("/api/workflows/broken-dry-flow/run")
    assert invalid.status_code == 422 and "试运行" in invalid.text
    assert "坏工作流" not in invalid.text


@pytest.mark.asyncio
async def test_dry_run_does_not_create_tasks(authed_client, workflow_env):
    coll = workflow_env._db()["analysis_tasks"]
    before = coll.count_documents({})
    resp = await authed_client.post(
        f"/api/workflows/{BUILTIN_SLUG}/dry-run",
        json={"selected_nodes": list(PHASE1_SLUGS)},
    )
    assert resp.status_code == 200
    assert coll.count_documents({}) == before


# ── 按工作流运行记录 ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_workflow_runs_aggregation_filter_and_pagination(authed_client, workflow_env):
    from datetime import datetime, timedelta, timezone

    slug = "runs-test-flow"
    payload = _custom_spec(slug)
    resp = await authed_client.post("/api/workflows", json=payload)
    assert resp.status_code == 200, resp.text

    coll = workflow_env._db()["analysis_tasks"]
    task_ids = [f"wf-runs-test-{i}" for i in range(6)]
    coll.delete_many({"task_id": {"$in": task_ids + ["wf-runs-other-1", "wf-runs-legacy-1"]}})
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    def snap(s):
        return {"workflow_slug": s}

    docs = [
        {
            "task_id": task_ids[0],
            "user_id": "user-1",
            "symbol": "000001",
            "stock_code": "000001",
            "status": "completed",
            "created_at": base,
            "started_at": base + timedelta(seconds=1),
            "completed_at": base + timedelta(seconds=61),
            "workflow_snapshot": snap(slug),
        },
        {
            "task_id": task_ids[1],
            "user_id": "user-2",
            "symbol": "000002",
            "status": "running",
            "created_at": base + timedelta(minutes=1),
            "started_at": base + timedelta(minutes=1, seconds=2),
            "workflow_snapshot": snap(slug),
        },
        {
            "task_id": task_ids[2],
            "user_id": "user-1",
            "symbol": "000003",
            "status": "failed",
            "created_at": base + timedelta(minutes=2),
            "started_at": base + timedelta(minutes=2, seconds=1),
            "completed_at": base + timedelta(minutes=2, seconds=6),
            "last_error": "LLM 调用超时",
            "workflow_snapshot": snap(slug),
        },
        {
            "task_id": task_ids[3],
            "user_id": "user-2",
            "symbol": "000004",
            "status": "cancelled",
            "created_at": base + timedelta(minutes=3),
            "workflow_snapshot": snap(slug),
        },
        {
            "task_id": task_ids[4],
            "user_id": "user-3",
            "symbol": "000005",
            "status": "pending",
            "created_at": base + timedelta(minutes=4),
            "workflow_snapshot": snap(slug),
        },
        # 其他工作流的任务：不应计入
        {
            "task_id": "wf-runs-other-1",
            "user_id": "user-1",
            "symbol": "000006",
            "status": "completed",
            "created_at": base + timedelta(minutes=5),
            "workflow_snapshot": snap("other-flow"),
        },
        # 旧任务没有 workflow_snapshot：不应计入也不报错
        {
            "task_id": "wf-runs-legacy-1",
            "user_id": "user-1",
            "symbol": "000007",
            "status": "completed",
            "created_at": base + timedelta(minutes=6),
        },
    ]
    coll.insert_many(docs)
    try:
        resp = await authed_client.get(f"/api/workflows/{slug}/runs")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["summary"] == {
            "total": 5,
            "running": 2,
            "completed": 1,
            "failed": 1,
            "cancelled": 1,
        }
        assert data["pagination"]["total"] == 5
        assert data["pagination"]["total_pages"] == 1
        runs = data["runs"]
        assert len(runs) == 5
        assert [r["task_id"] for r in runs] == list(reversed(task_ids[:5]))
        by_id = {r["task_id"]: r for r in runs}
        completed = by_id[task_ids[0]]
        assert completed["user_id"] == "user-1"
        assert completed["symbol"] == "000001"
        assert completed["stock_code"] == "000001"
        assert completed["status"] == "completed"
        assert completed["created_at"]
        assert completed["started_at"]
        assert completed["completed_at"]
        assert completed["duration_ms"] == 60000
        failed = by_id[task_ids[2]]
        assert failed["error"] == "LLM 调用超时"
        assert failed["status_message"] == "LLM 调用超时"
        assert failed["duration_ms"] == 5000
        assert by_id[task_ids[1]]["duration_ms"] is None

        # status 过滤：汇总仍为全量，分页 total 为过滤后结果
        resp = await authed_client.get(f"/api/workflows/{slug}/runs", params={"status": "failed"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert [r["task_id"] for r in data["runs"]] == [task_ids[2]]
        assert data["pagination"]["total"] == 1
        assert data["summary"]["total"] == 5

        # 分页
        resp = await authed_client.get(f"/api/workflows/{slug}/runs", params={"page": 2, "page_size": 2})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["pagination"] == {"page": 2, "page_size": 2, "total": 5, "total_pages": 3}
        assert [r["task_id"] for r in data["runs"]] == [task_ids[2], task_ids[1]]
    finally:
        coll.delete_many({"task_id": {"$in": task_ids + ["wf-runs-other-1", "wf-runs-legacy-1"]}})


@pytest.mark.asyncio
async def test_workflow_runs_empty_and_unknown(authed_client, workflow_env):
    await _create_custom(authed_client)
    resp = await authed_client.get("/api/workflows/my-custom-flow/runs")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["runs"] == []
    assert data["summary"] == {"total": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
    assert data["pagination"] == {"page": 1, "page_size": 20, "total": 0, "total_pages": 0}

    resp = await authed_client.get("/api/workflows/no-such-flow/runs")
    assert resp.status_code == 404


# ── service 节点工作流运行 ─────────────────────────────────────────────


async def test_analysis_and_service_entry_points_are_distinct(workflow_env, authed_client):
    """业务流程可在管理页试跑，但不可用作缺省股票分析。"""
    from app.engine.orchestrator.workflow.loader import WorkflowLoadError, load_analysis_workflow

    response = await authed_client.get("/api/workflows")
    entries = {item["slug"]: item for item in response.json()["data"]["workflows"]}
    for slug in ["default-4stage", "quick-2stage"]:
        assert entries[slug]["service_only"] is False
        assert load_analysis_workflow(slug)[0].slug == slug

    for slug in ("flow-screening", "flow-verification", "flow-review-learning"):
        assert entries[slug]["service_only"] is True
        with pytest.raises(WorkflowLoadError, match="业务工作流"):
            load_analysis_workflow(slug)
        preview = await authed_client.post("/api/workflows/validate-run", json={"workflow_slug": slug})
        assert preview.status_code == 200
        assert preview.json()["data"]["valid"] is False
        assert "业务工作流" in preview.json()["data"]["errors"][0]
        assert (await authed_client.post(f"/api/workflows/{slug}/default")).status_code == 400
        assert (await authed_client.post(f"/api/workflows/{slug}/dry-run", json={})).json()["data"]["valid"]
    assert default_workflow_slug() == BUILTIN_SLUG


async def test_service_workflow_rejected_before_queuing_stock_analysis(workflow_env, authed_client):
    """单股、批量和历史验证都在创建任务前拒绝不兼容的业务流程。"""
    slug = "flow-screening"
    for path, payload in [
        ("/api/analysis/single", {"symbol": "600519", "workflow_slug": slug}),
        ("/api/analysis/batch", {"title": "工作流校验", "symbols": ["600519"], "workflow_slug": slug}),
        ("/api/verification/tasks", {"symbol": "600519", "as_of_date": "2025-10-10",
                                     "parameters": {"workflow_slug": slug}}),
    ]:
        response = await authed_client.post(path, json=payload)
        assert response.status_code == 400, (path, response.text)
        assert "业务工作流" in response.text


async def test_run_service_workflow_endpoint(workflow_env, authed_client):
    """POST /api/workflows/{slug}/run 执行纯 service 流程并返回报告/结构化结果与 run_id。"""
    from uuid import UUID

    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    db = workflow_env._db()
    coll = db[SERVICE_RUNS_COLLECTION]
    resp = await authed_client.post(
        "/api/workflows/flow-screening/run",
        json={
            "service_params": {
                "conditions": {
                    "logic": "AND",
                    "children": [{"field": "pe_ttm", "operator": "<=", "value": 20}],
                },
                "limit": 3,
            }
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert data["workflow_slug"] == "flow-screening"
    assert "筛选完成" in data["reports"]["screening_result"]
    assert "total" in data["service_results"]["screening-run"]
    run_id = data["run_id"]
    UUID(run_id)
    screening_run_id = (data["service_results"].get("screening-run") or {}).get("run_id")
    try:
        doc = coll.find_one({"task_id": run_id})
        assert doc is not None and doc["status"] == "completed"
    finally:
        coll.delete_many({"task_id": run_id})
        if screening_run_id:
            db["screening_runs"].delete_many({"run_id": screening_run_id})


async def test_run_service_workflow_rejects_llm_flow(workflow_env, authed_client):
    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    coll = workflow_env._db()[SERVICE_RUNS_COLLECTION]
    before = coll.count_documents({"workflow_slug": "default-4stage"})
    resp = await authed_client.post("/api/workflows/default-4stage/run", json={"service_params": {}})
    assert resp.status_code == 422
    assert coll.count_documents({"workflow_slug": "default-4stage"}) == before


@pytest.mark.asyncio
async def test_service_run_records_identity_and_merges_into_runs(workflow_env, authed_client):
    """成功执行业务流：服务端派生身份、UUID 记录可见、与旧分析任务合并分页过滤。"""
    from datetime import timedelta
    from uuid import UUID

    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "service-runs-merge-flow"
    resp = await authed_client.post("/api/workflows", json=_service_spec(slug))
    assert resp.status_code == 200, resp.text
    db = workflow_env._db()
    service_coll = db[SERVICE_RUNS_COLLECTION]
    analysis_coll = db["analysis_tasks"]
    analysis_id = "wf-svc-merge-analysis-1"
    marker = "raw-secret-param-should-not-persist"
    screening_run_id = None
    try:
        resp = await authed_client.post(
            f"/api/workflows/{slug}/run",
            json={
                "service_params": {
                    "conditions": {
                        "logic": "AND",
                        "children": [{"field": "pe_ttm", "operator": "<=", "value": 20}],
                    },
                    "limit": 1,
                    "user_id": "client-user",
                    "actor": "client-actor",
                    "owner_id": "client-owner",
                    "reviewer": "client-reviewer",
                    "memo": marker,
                },
                "ticker": "000001",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        run_id = data["run_id"]
        UUID(run_id)
        screening_run_id = (data["service_results"].get("screening-run") or {}).get("run_id")
        doc = service_coll.find_one({"task_id": run_id})
        assert doc is not None
        assert doc["workflow_slug"] == slug
        assert doc["kind"] == "service"
        assert doc["status"] == "completed"
        assert doc["spec_hash"] == data["spec_hash"]
        assert doc["user_id"] == "507f1f77bcf86cd799439011"
        assert doc["owner_id"] == "507f1f77bcf86cd799439011"
        assert doc["actor"] == "test_admin"
        assert doc["reviewer"] == "test_admin"
        assert doc["created_at"] and doc["completed_at"]
        assert marker not in str(doc)
        assert "筛选完成" not in str(doc)

        base = doc["created_at"] - timedelta(minutes=5)
        analysis_coll.insert_one(
            {
                "task_id": analysis_id,
                "user_id": "other-user",
                "symbol": "000002",
                "stock_code": "000002",
                "status": "failed",
                "created_at": base,
                "started_at": base,
                "completed_at": base + timedelta(seconds=2),
                "last_error": "分析失败",
                "workflow_snapshot": {"workflow_slug": slug, "spec_hash": "analysis-spec-hash"},
            }
        )
        listed_resp = await authed_client.get(f"/api/workflows/{slug}/runs")
        assert listed_resp.status_code == 200, listed_resp.text
        listed = listed_resp.json()["data"]
        assert [r["task_id"] for r in listed["runs"][:2]] == [run_id, analysis_id]
        by_id = {r["task_id"]: r for r in listed["runs"]}
        assert by_id[run_id]["kind"] == "service"
        assert by_id[run_id]["spec_hash"] == data["spec_hash"]
        assert by_id[analysis_id]["kind"] == "analysis"
        assert by_id[analysis_id]["spec_hash"] == "analysis-spec-hash"
        assert listed["summary"] == {
            "total": 2,
            "running": 0,
            "completed": 1,
            "failed": 1,
            "cancelled": 0,
        }

        filtered_resp = await authed_client.get(
            f"/api/workflows/{slug}/runs", params={"status": "completed"}
        )
        filtered = filtered_resp.json()["data"]
        assert [r["task_id"] for r in filtered["runs"]] == [run_id]
        assert filtered["pagination"]["total"] == 1
        assert filtered["summary"] == listed["summary"]

        paged_resp = await authed_client.get(
            f"/api/workflows/{slug}/runs", params={"page": 2, "page_size": 1}
        )
        paged = paged_resp.json()["data"]
        assert [r["task_id"] for r in paged["runs"]] == [analysis_id]
        assert paged["pagination"] == {
            "page": 2,
            "page_size": 1,
            "total": 2,
            "total_pages": 2,
        }
    finally:
        service_coll.delete_many({"workflow_slug": slug})
        analysis_coll.delete_many({"task_id": analysis_id})
        if screening_run_id:
            db["screening_runs"].delete_many({"run_id": screening_run_id})


@pytest.mark.asyncio
async def test_service_run_failure_recorded_without_leaking_error(workflow_env, authed_client):
    """业务节点抛错：重抛且记 failed，不泄露原始参数与异常详情。"""
    from uuid import UUID

    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "service-runs-fail-flow"
    resp = await authed_client.post(
        "/api/workflows", json=_service_spec(slug, source="flow-verification")
    )
    assert resp.status_code == 200, resp.text
    coll = workflow_env._db()[SERVICE_RUNS_COLLECTION]
    marker = "secret-param-marker"
    try:
        resp = await authed_client.post(
            f"/api/workflows/{slug}/run",
            json={"service_params": {"task_id": "", "memo": marker}},
        )
        assert resp.status_code == 422
        assert "缺少 params.task_id" not in resp.text
        assert marker not in resp.text
        docs = list(coll.find({"workflow_slug": slug}))
        assert len(docs) == 1
        doc = docs[0]
        UUID(doc["task_id"])
        assert doc["status"] == "failed"
        assert doc["completed_at"] is not None
        assert "缺少 params.task_id" not in str(doc)
        assert marker not in str(doc)

        listed_resp = await authed_client.get(
            f"/api/workflows/{slug}/runs", params={"status": "failed"}
        )
        data = listed_resp.json()["data"]
        assert [r["task_id"] for r in data["runs"]] == [doc["task_id"]]
        assert data["runs"][0]["kind"] == "service"
        assert data["runs"][0]["spec_hash"]
        assert data["summary"] == {
            "total": 1,
            "running": 0,
            "completed": 0,
            "failed": 1,
            "cancelled": 0,
        }

        other_resp = await authed_client.get(
            f"/api/workflows/{slug}/runs", params={"status": "completed"}
        )
        other = other_resp.json()["data"]
        assert other["runs"] == []
        assert other["pagination"]["total"] == 0
        assert other["summary"] == data["summary"]
    finally:
        coll.delete_many({"workflow_slug": slug})


@pytest.mark.asyncio
async def test_analysis_runs_include_persisted_result_and_precompile_requests(workflow_env):
    """真实提交先写 parameters，报告完成后快照位于 result。两者均只计一次。"""
    from uuid import uuid4

    from app.services.workflow_run_service import list_workflow_runs

    slug = "analysis-history-" + uuid4().hex
    own = "workflow-owner"
    tasks = workflow_env._db()["analysis_tasks"]
    actual = {"workflow_slug": slug, "spec_hash": "compiled"}
    other = {"workflow_slug": "different", "spec_hash": "different-spec"}
    rows = [
        {"status": "completed", "result": {"workflow_snapshot": actual}},
        {"status": "processing"},
        {"status": "queued"},
        {"status": "failed"},
        {"status": "completed", "result": {"workflow_snapshot": other}},
        {"status": "completed", "workflow_snapshot": other, "result": {"workflow_snapshot": actual}},
        {"status": "completed", "workflow_snapshot": {"workflow_slug": slug},
         "result": {"workflow_snapshot": other}},
        {"status": "completed", "user_id": "another-owner", "result": {"workflow_snapshot": actual}},
    ]
    ids = [str(uuid4()) for _ in rows]
    docs = [
        {"task_id": tid, "parameters": {"workflow_slug": slug}, "user_id": own, **row}
        for tid, row in zip(ids, rows, strict=True)
    ]
    try:
        tasks.insert_many(docs)
        response = await list_workflow_runs(slug, user_id=own)
        runs = {item["task_id"]: item for item in response["runs"]}
        assert set(runs) == {*ids[:4], ids[6]}
        assert response["summary"] == {"total": 5, "running": 2, "completed": 2, "failed": 1, "cancelled": 0}
        assert runs[ids[0]]["spec_hash"] == "compiled"
        assert runs[ids[6]]["spec_hash"] is None
        assert runs[ids[1]]["spec_hash"] is None
        for label, tid in (("running", ids[1]), ("pending", ids[2])):
            filtered = await list_workflow_runs(slug, status=label, user_id=own)
            assert [r["task_id"] for r in filtered["runs"]] == [tid]
            assert filtered["summary"] == response["summary"]
        assert (await list_workflow_runs(slug, is_admin=True))["summary"]["total"] == 6
    finally:
        tasks.delete_many({"task_id": {"$in": ids}})


@pytest.mark.asyncio
async def test_service_run_state_is_final_and_personal_history_is_scoped(workflow_env):
    """同一工作流混用两类运行时，汇总和明细均遵守用户范围，终态只能写一次。"""
    from uuid import uuid4

    from app.services.workflow_run_service import (
        SERVICE_RUNS_COLLECTION, create_service_run, list_workflow_runs, mark_service_run_finished,
    )

    slug = "scope-" + uuid4().hex
    a, b = "history-owner-a", "history-owner-b"
    db = workflow_env._db()
    collection = db[SERVICE_RUNS_COLLECTION]
    try:
        own = await create_service_run(slug, "v1", user_id=a)
        other = await create_service_run(slug, "v2", user_id=b)
        await mark_service_run_finished(own, "cancelled")
        await mark_service_run_finished(other, "completed")
        before = collection.find_one({"_id": own})
        await mark_service_run_finished(own, "completed")
        assert collection.find_one({"_id": own}) == before
        assert before["status"] == "cancelled" and before["completed_at"]
        db["analysis_tasks"].insert_many([
            {"task_id": f"{slug}-{user}", "user_id": user, "status": "completed",
             "workflow_snapshot": {"workflow_slug": slug}, "created_at": before["created_at"]}
            for user in (a, b)
        ])
        visible = await list_workflow_runs(slug, user_id=a)
        assert visible["summary"] == {
            "total": 2, "running": 0, "completed": 1, "cancelled": 1, "failed": 0,
        }
        assert {row["task_id"] for row in visible["runs"]} == {own, f"{slug}-{a}"}
        assert (await list_workflow_runs(slug, is_admin=True))["summary"]["total"] == 4
        with pytest.raises(ValueError, match="user_id"):
            await list_workflow_runs(slug)
    finally:
        collection.delete_many({"workflow_slug": slug})
        db["analysis_tasks"].delete_many({"workflow_snapshot.workflow_slug": slug})


@pytest.mark.asyncio
async def test_service_run_reports_invalid_screening_input(workflow_env, authed_client):
    """非法业务入参是请求错误，不得包装为服务器故障或把参数回显给客户端。"""
    from uuid import uuid4

    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "bad-screen-" + uuid4().hex
    response = await authed_client.post("/api/workflows", json=_service_spec(slug))
    assert response.status_code == 200
    records = workflow_env._db()[SERVICE_RUNS_COLLECTION]
    try:
        url = f"/api/workflows/{slug}/run"
        response = await authed_client.post(url, json={"service_params": {"date": "invalid-cutoff"}})
        assert response.status_code == 422
        assert "invalid-cutoff" not in response.text
        row = records.find_one({"workflow_slug": slug})
        assert row["status"] == "failed"
        assert "invalid-cutoff" not in str(row)
    finally:
        records.delete_many({"workflow_slug": slug})
        await authed_client.delete(f"/api/workflows/{slug}")


@pytest.mark.asyncio
async def test_service_run_stale_preview_creates_no_record(workflow_env, authed_client):
    """预览后工作流被修改，旧规格指纹不能触发新流程。"""
    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "service-stale-preview"
    spec = _service_spec(slug)
    base = f"/api/workflows/{slug}"
    assert (await authed_client.post("/api/workflows", json=spec)).status_code == 200
    current = (await authed_client.get(base)).json()["data"]
    previous = current["spec_hash"]
    spec["name"] += "（更新）"
    assert (await authed_client.put(base, json=spec)).status_code == 200
    assert (await authed_client.get(base)).json()["data"]["spec_hash"] != previous
    resp = await authed_client.post(base + "/run", json={"expected_spec_hash": previous})
    assert resp.status_code == 409, resp.text
    coll = workflow_env._db()[SERVICE_RUNS_COLLECTION]
    assert coll.count_documents({"workflow_slug": slug}) == 0


@pytest.mark.asyncio
async def test_service_run_disabled_creates_no_record(workflow_env, authed_client):
    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "service-runs-disabled-flow"
    spec = _service_spec(slug)
    spec["enabled"] = False
    resp = await authed_client.post("/api/workflows", json=spec)
    assert resp.status_code == 200, resp.text
    coll = workflow_env._db()[SERVICE_RUNS_COLLECTION]
    try:
        before = coll.count_documents({"workflow_slug": slug})
        resp = await authed_client.post(f"/api/workflows/{slug}/run", json={"service_params": {}})
        assert resp.status_code == 422
        assert coll.count_documents({"workflow_slug": slug}) == before
    finally:
        coll.delete_many({"workflow_slug": slug})


# ── 新增内置分析工作流种子 / service 内置只读一致性 ────────────────────────


@pytest.mark.asyncio
async def test_quick_2stage_seed_dry_run_plan(authed_client, workflow_env):
    """quick-2stage 种子经 seeder 入库后可加载/校验/编译，计划含固定分析师与 trader/summary。"""
    resp = await authed_client.post(
        "/api/workflows/quick-2stage/dry-run", json={}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["valid"] is True, data["errors"]
    stages = {s["stage_id"]: s for s in data["plan"]["stages"]}
    assert list(stages) == ["analysts", "trader", "summary"]
    assert stages["analysts"]["nodes"] == ["market-analyst", "short-term-capital-analyst"]
    assert stages["analysts"]["concurrency"] == 2
    assert stages["trader"]["nodes"] == ["trader"]
    assert stages["summary"]["nodes"] == ["summary"]
    assert data["plan"]["total_units"] == 4


@pytest.mark.asyncio
async def test_service_flows_builtin_readonly_after_unification(authed_client, workflow_env):
    """flow-* 顶层 builtin=true 与 doc.builtin 一致，PUT/DELETE 仍 403。"""
    for slug in ("flow-screening", "flow-verification", "flow-review-learning"):
        spec = workflow_env.get_workflow_spec(slug)
        assert spec["builtin"] is True
        assert all(n["builtin"] is True for n in spec["nodes"])
        doc = workflow_env.get_workflow_doc(slug)
        assert doc is not None and doc["builtin"] is True
        resp = await authed_client.put(f"/api/workflows/{slug}", json=spec)
        assert resp.status_code == 403, slug
        resp = await authed_client.delete(f"/api/workflows/{slug}")
        assert resp.status_code == 403, slug


@pytest.mark.asyncio
async def test_dry_run_fixed_analysts_outside_default_pool(authed_client, workflow_env):
    """固定批次未选子集时以规格为准，显式与旧式筛选参数仍可裁剪。"""
    spec = copy.deepcopy(workflow_env.get_workflow_spec("quick-2stage"))
    spec.update(slug="fixed-fundamentals-check", name="固定基本面与快速研判", builtin=False)
    # 交易员仍要求市场与短线两份上游输入，增补一个不在默认池内的固定成员。
    required = ["market-analyst", "short-term-capital-analyst"]
    all_members = [*required, "fundamentals-analyst"]
    spec["stages"][0]["nodes"].append({"ref": "fundamentals-analyst"})
    for stage in spec["stages"][1:]:
        stage["inputs"]["analyst_reports"].append("fundamentals_report")
    created = await authed_client.post("/api/workflows", json=spec)
    assert created.status_code == 200, created.text
    endpoint = f"/api/workflows/{spec['slug']}/dry-run"
    for payload, expected in [
        (None, all_members),
        ({}, all_members),
        ({"params": {"analyst_concurrency": 2}}, all_members),
        ({"selected_nodes": required}, required),
        ({"params": {"selected_analysts": required}}, required),
        ({"params": {"selected_nodes": required}}, required),
    ]:
        response = await authed_client.post(endpoint, **({"json": payload} if payload is not None else {}))
        assert response.status_code == 200, response.text
        result = response.json()["data"]
        assert result["valid"], result["errors"]
        assert result["plan"]["stages"][0]["nodes"] == expected

    omitted = await authed_client.post(endpoint, json={"selected_nodes": ["fundamentals-analyst"]})
    assert omitted.status_code == 200, omitted.text
    result = omitted.json()["data"]
    assert result["plan"]["stages"][0]["nodes"] == ["fundamentals-analyst"]
    assert not result["valid"]
    assert any("short_term_capital_report" in error for error in result["errors"])


@pytest.mark.asyncio
async def test_service_score_no_signal_returns_actionable_error(workflow_env, authed_client):
    """无方向信号不能伪作评分成功，未评分的原记录和失败审计都须可追溯。"""
    from datetime import datetime, timezone
    from uuid import uuid4

    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    slug = "score-only-" + uuid4().hex
    spec = _service_spec(slug, source="flow-verification")
    spec["stages"].pop()
    assert (await authed_client.post("/api/workflows", json=spec)).status_code == 200
    db = workflow_env._db()
    task_id = uuid4().hex
    tasks, runs = db.verification_tasks, db[SERVICE_RUNS_COLLECTION]
    selector = {"task_id": task_id}
    try:
        tasks.insert_one({
            **selector, "user_id": "analysis-owner", "symbol": "000001", "market": "CN",
            "as_of_date": "2026-06-01", "horizon": "short", "horizon_days": 7,
            "status": "analyzed", "decision": {}, "updated_at": datetime.now(timezone.utc),
        })
        before = tasks.find_one(selector)
        response = await authed_client.post(
            f"/api/workflows/{slug}/run", json={"service_params": selector},
        )
        assert response.status_code == 422
        assert "方向信号" in response.text and task_id not in response.text
        assert tasks.find_one(selector) == before
        assert runs.find_one({"workflow_slug": slug})["status"] == "failed"
    finally:
        tasks.delete_one(selector)
        runs.delete_many({"workflow_slug": slug})


@pytest.mark.asyncio
async def test_review_before_score_rejected_in_preview_and_execution(workflow_env, authed_client):
    """服务计划的同一版本约束须在预览时可见，执行时不能留下半次写入。"""
    from app.services.workflow_run_service import SERVICE_RUNS_COLLECTION

    spec = _service_spec("invalid-verification-order", source="flow-verification")
    spec["stages"].reverse()
    assert (await authed_client.post("/api/workflows", json=spec)).status_code == 200
    url = f"/api/workflows/{spec['slug']}"
    preview = (await authed_client.post(url + "/dry-run")).json()["data"]
    assert not preview["valid"] and "复核" in str(preview["errors"])
    response = await authed_client.post(url + "/run")
    assert response.status_code == 422 and "复核" in response.text
    assert workflow_env._db()[SERVICE_RUNS_COLLECTION].count_documents({"workflow_slug": spec["slug"]}) == 0
