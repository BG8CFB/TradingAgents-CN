"""
测试 DELETE /api/cache/items/{key} 端点

按 CLAUDE.md 规则：
- 使用 conda 环境 tradingagents
- 不使用 mock
- 真实调用 FastAPI 应用（authed_client fixture）
- Redis 不可用时优雅降级；可用时验证真实删除
"""

from uuid import uuid4

import pytest

from app.data.storage.cache.memory_cache import TTLCache
from app.routers.cache import set_memory_cache


@pytest.mark.asyncio
async def test_delete_cache_item_from_memory(authed_client):
    """验证 DELETE 端点删除内存 TTLCache 中的项"""
    cache = TTLCache(default_ttl=60)
    set_memory_cache(cache)
    try:
        cache.set("test:memory:key", {"foo": "bar"}, ttl=60)
        assert cache.get("test:memory:key") is not None

        resp = await authed_client.delete("/api/cache/items/test:memory:key")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["data"]["key"] == "test:memory:key"
        assert body["data"]["existed"] is True
        assert body["data"]["memory_deleted"] is True
        assert cache.get("test:memory:key") is None
    finally:
        set_memory_cache(None)


@pytest.mark.asyncio
async def test_delete_cache_item_nonexistent(authed_client):
    """验证删除不存在的键返回 existed=False 而非 404"""
    cache = TTLCache(default_ttl=60)
    set_memory_cache(cache)
    try:
        resp = await authed_client.delete("/api/cache/items/definitely:nonexistent:key")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["data"]["existed"] is False
    finally:
        set_memory_cache(None)


@pytest.mark.asyncio
async def test_delete_cache_item_with_slash_in_key(authed_client):
    """验证含斜杠的 key 通过 path 参数正确传递"""
    cache = TTLCache(default_ttl=60)
    set_memory_cache(cache)
    try:
        complex_key = "foreign_stock:US/AAPL/2024-01-01"
        cache.set(complex_key, "data", ttl=60)

        # key 使用 {key:path} 转换器，可包含 /
        resp = await authed_client.delete(f"/api/cache/items/{complex_key}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["key"] == complex_key
        assert body["data"]["existed"] is True
        assert cache.get(complex_key) is None
    finally:
        set_memory_cache(None)


@pytest.mark.asyncio
async def test_delete_cache_item_requires_admin(user_client):
    """验证 DELETE 端点要求管理员权限。

    使用真实普通用户 token（user_client fixture）：get_current_user 走真实流程，
    require_admin 校验 is_admin=False，应返回 403。不使用 dependency_overrides。
    """
    resp = await user_client.delete("/api/cache/items/any:key")
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_delete_cache_item_from_redis(authed_client, real_app_redis):
    """通过真实应用连接写入测试键，再经 API 删除并读回确认。"""
    redis = real_app_redis
    test_key = f"test:redis:delete:item:{uuid4().hex}"
    try:
        await redis.set(test_key, "value", ex=60)
        assert await redis.exists(test_key) == 1

        resp = await authed_client.delete(f"/api/cache/items/{test_key}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["existed"] is True
        assert body["data"]["redis_deleted"] is True

        assert await redis.exists(test_key) == 0
    finally:
        await redis.delete(test_key)


def test_ttl_cache_invalidate_returns_bool():
    """验证 TTLCache.invalidate 返回值能反映键是否存在（消除竞态修复）"""
    cache = TTLCache(default_ttl=60)
    cache.set("exists:key", "v", ttl=60)

    assert cache.invalidate("exists:key") is True     # 存在 → True
    assert cache.invalidate("exists:key") is False    # 再次删除（不存在）→ False
    assert cache.invalidate("never:existed") is False  # 从未存在 → False
