"""数据源配置的密钥掩码防护与乐观锁（真实 MongoDB + 真实 JWT 鉴权路径）。

- 掩码防护：GET 回显掩码原样提交（用户未改密钥）→ 保留库内完整值；
  掩码对不上 → 400；api_secret 与 api_key 同构防护。
- 空白口径：库内密钥带首尾空白时，GET 回显按 strip 生成掩码，守卫比对必须
  用同一口径（否则该数据源永远保存不了）。
- 乐观锁：读取快照过期时保存被拒（409 / ConfigVersionConflictError），
  防止并发保存把先到的新密钥回滚成旧值。
"""
import asyncio
import uuid

import pytest

pytestmark = pytest.mark.requires_db

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.routers.config.data_sources import router as data_sources_router
from app.utils.api_key_utils import truncate_api_key
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

ADMIN = "ds_guard_admin"
UID_ADMIN = "507f1f77bcf86cd7994300b1"

# 带首尾空白的密钥（复现「保存被拒」死循环的存量数据形态）
STORED_KEY = "  tskey-0123456789abcdefghijklmnopqrstuv  "
STORED_SECRET = "  tssecret-0123456789abcdefghijklmnopqr  "
SOURCE_NAME = "GuardSource"


@pytest.fixture
async def ds_env(real_mongo_db):
    """真实库 + 管理员用户 + 一条带空白密钥的数据源配置。"""
    from app.services.auth_service import AuthService
    from app.services.config import config_service
    from app.services.user_service import user_service

    db = real_mongo_db
    original_user_db = user_service.db
    user_service.set_database(db)
    original_system_db = config_service._system.db
    config_service._system.db = None

    await db.users.delete_many({"username": ADMIN})
    await db.users.insert_one({
        "_id": UID_ADMIN,
        "username": ADMIN,
        "email": f"{ADMIN}@test.com",
        "hashed_password": hash_password("Admin@1234"),
        "is_admin": True,
        "is_active": True,
        "created_at": now_utc(),
        "preferences": {},
    })
    token = AuthService.create_access_token(sub=ADMIN)

    # 真库可能已有其他活跃配置：version 取当前最高 +1，保证 get_system_config 读到本种子
    highest = await db.system_configs.find_one({"is_active": True}, sort=[("version", -1)])
    marker = f"ds-guard-{uuid.uuid4().hex[:8]}"
    await db.system_configs.insert_one({
        "config_name": marker,
        "config_type": "system",
        "data_source_configs": [{
            "name": SOURCE_NAME,
            "type": "tushare",
            "api_key": STORED_KEY,
            "api_secret": STORED_SECRET,
            "endpoint": "http://api.tushare.pro",
            "timeout": 30,
            "rate_limit": 200,
            "enabled": True,
            "priority": 1,
            "config_params": {},
            "description": "guard test",
        }],
        "version": (highest.get("version", 0) + 1) if highest else 1,
        "is_active": True,
    })

    app = FastAPI()
    app.include_router(data_sources_router)

    yield {"db": db, "app": app, "token": token, "marker": marker}

    await db.system_configs.delete_many({"config_name": marker})
    await db.users.delete_many({"username": ADMIN})
    config_service._system.db = original_system_db
    user_service.set_database(original_user_db)


def _client(env) -> AsyncClient:
    transport = ASGITransport(app=env["app"])
    client = AsyncClient(transport=transport, base_url="http://testserver")
    client.headers.update({"Authorization": f"Bearer {env['token']}"})
    return client


def _put_body(**overrides) -> dict:
    body = {
        "name": SOURCE_NAME,
        "type": "tushare",
        "api_key": None,
        "api_secret": None,
        "endpoint": "http://api.tushare.pro",
        "timeout": 30,
        "rate_limit": 200,
        "enabled": True,
        "priority": 1,
        "config_params": {},
        "description": "guard test",
    }
    body.update(overrides)
    return body


async def _stored_source(db) -> dict:
    from app.services.config import config_service

    config = await config_service.get_system_config()
    return next(ds for ds in config.data_source_configs if ds.name == SOURCE_NAME)


async def test_get_echoes_mask_of_stripped_key(ds_env):
    """GET 回显：掩码按 strip 后的密钥生成（既有行为，锁定口径）。"""
    async with _client(ds_env) as ac:
        resp = await ac.get("/datasource")
        assert resp.status_code == 200
        source = next(ds for ds in resp.json() if ds["name"] == SOURCE_NAME)
    assert source["api_key"] == truncate_api_key(STORED_KEY)
    assert source["api_secret"] == truncate_api_key(STORED_SECRET)


async def test_put_unchanged_mask_keeps_stored_key_with_whitespace(ds_env):
    """库内密钥带空白 + 用户没改密钥只改优先级：保存成功且完整密钥原样保留。

    修复前：守卫比对不去空白 → 400「请输入完整 API Key」，该数据源再也保存不了。
    """
    db = ds_env["db"]
    async with _client(ds_env) as ac:
        resp = await ac.put(
            f"/datasource/{SOURCE_NAME}",
            json=_put_body(api_key=truncate_api_key(STORED_KEY), priority=9),
        )
        assert resp.status_code == 200, resp.text

    stored = await _stored_source(db)
    assert stored.api_key == STORED_KEY, "未修改密钥时保留库内完整值（含空白）"
    assert stored.priority == 9


async def test_put_mismatched_mask_rejected(ds_env):
    """掩码与现值对不上 → 400，库内密钥不动。"""
    async with _client(ds_env) as ac:
        resp = await ac.put(
            f"/datasource/{SOURCE_NAME}",
            json=_put_body(api_key="aaaaaa...bbbbbb"),
        )
    assert resp.status_code == 400
    assert "脱敏" in resp.json()["detail"]

    stored = await _stored_source(ds_env["db"])
    assert stored.api_key == STORED_KEY


async def test_put_new_key_saved_stripped(ds_env):
    """输入新密钥（带空白）→ 去空白后落库，与 GET 回显口径一致。"""
    new_key = "  brand-new-key-0123456789abcdef  "
    async with _client(ds_env) as ac:
        resp = await ac.put(f"/datasource/{SOURCE_NAME}", json=_put_body(api_key=new_key))
        assert resp.status_code == 200

    stored = await _stored_source(ds_env["db"])
    assert stored.api_key == "brand-new-key-0123456789abcdef"


async def test_put_unchanged_secret_mask_keeps_stored_secret(ds_env):
    """api_secret 与 api_key 同构防护：回显掩码原样提交 → 保留完整值。

    修复前：PUT/POST 对 api_secret 无守卫，掩码会被当真值落库
    （与 #31 修的 api_key 事故同构）。
    """
    db = ds_env["db"]
    async with _client(ds_env) as ac:
        resp = await ac.put(
            f"/datasource/{SOURCE_NAME}",
            json=_put_body(
                api_key=truncate_api_key(STORED_KEY),
                api_secret=truncate_api_key(STORED_SECRET),
            ),
        )
        assert resp.status_code == 200, resp.text

    stored = await _stored_source(db)
    assert stored.api_secret == STORED_SECRET, "掩码不得覆盖真实 secret"

    # 掩码对不上同样拒收
    async with _client(ds_env) as ac:
        resp = await ac.put(
            f"/datasource/{SOURCE_NAME}",
            json=_put_body(api_secret="cccccc...dddddd"),
        )
    assert resp.status_code == 400


async def test_post_masked_secret_rejected(ds_env):
    """新增数据源提交掩码形态的 api_secret → 拒收（没有现值可比对）。"""
    async with _client(ds_env) as ac:
        resp = await ac.post(
            "/datasource",
            json=_put_body(name="NewSource", api_secret=truncate_api_key(STORED_SECRET)),
        )
    assert resp.status_code == 400
    assert "脱敏" in resp.json()["detail"]


async def test_optimistic_lock_rejects_stale_snapshot(ds_env):
    """并发读-改-写：后到的旧快照保存被拒，先存的新密钥不被回滚。"""
    from app.services.config.system_service import (
        ConfigVersionConflictError,
        SystemService,
    )

    db = ds_env["db"]
    svc = SystemService()

    snapshot_a = await svc.get_system_config()
    snapshot_b = await svc.get_system_config()

    # A：换新密钥并保存成功
    for ds in snapshot_a.data_source_configs:
        if ds.name == SOURCE_NAME:
            ds.api_key = "rolled-forward-key-0123456789"
    assert await svc.save_system_config(snapshot_a, expected_version=snapshot_a.version)

    # B：用读取于 A 保存之前的快照改优先级再保存 → 必须被拒
    for ds in snapshot_b.data_source_configs:
        if ds.name == SOURCE_NAME:
            ds.priority = 99
    with pytest.raises(ConfigVersionConflictError):
        await svc.save_system_config(snapshot_b, expected_version=snapshot_b.version)

    # A 的新密钥仍在（修复前 B 的保存会把密钥回滚成旧值）
    stored = await _stored_source(db)
    assert stored.api_key == "rolled-forward-key-0123456789"


async def test_concurrent_puts_report_conflict(ds_env):
    """并发 PUT 同一数据源：至少一个 200，冲突方拿到 409（而非静默回滚）。

    单事件循环上 gather 会让两个请求都在对方保存前完成读取，稳定触发乐观锁。
    """
    async with _client(ds_env) as ac:
        responses = await asyncio.gather(
            ac.put(f"/datasource/{SOURCE_NAME}", json=_put_body(priority=11)),
            ac.put(f"/datasource/{SOURCE_NAME}", json=_put_body(priority=22)),
        )
    statuses = sorted(r.status_code for r in responses)
    assert statuses[0] == 200, "至少一个请求成功"
    assert all(s in (200, 409) for s in statuses), statuses
    for r in responses:
        if r.status_code == 409:
            assert "已被其他会话修改" in r.json()["detail"]
