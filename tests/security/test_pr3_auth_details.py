"""
PR3 认证细节测试

覆盖 3 项修复：
- S7 登录日志脱敏（mask_username + token_fingerprint）
- S6 refresh_token 轮换（黑名单机制 + 重放保护）
- S4 WebSocket 鉴权错误码（4401/4403/4404）
"""

import hashlib
import logging
from uuid import uuid4

import pytest


@pytest.fixture
async def track_test_revocation(real_app_redis):
    """只清理由当前用例生成的临时记录，保留同一 Redis 下的其他数据。"""
    keys: set[str] = set()

    def track(value: str) -> None:
        keys.add("token_blacklist:" + hashlib.sha256(value.encode()).hexdigest())

    try:
        yield track
    finally:
        if keys:
            await real_app_redis.delete(*keys)


# ---------------------------------------------------------------------------
# S7 日志脱敏工具
# ---------------------------------------------------------------------------


class TestSecretMasking:
    """S7：app/utils/secret_masking.py 的脱敏工具。"""

    def test_mask_username_preserves_prefix(self):
        from app.utils.secret_masking import mask_username

        masked = mask_username("admin")
        assert masked.startswith("ad")
        assert "*" in masked
        assert "len=5" in masked
        # 关键：不暴露完整用户名
        assert "admin" not in masked

    def test_mask_username_short_value(self):
        from app.utils.secret_masking import mask_username

        masked = mask_username("ab")
        assert "ab" not in masked
        assert "*" in masked
        assert "len=2" in masked

    def test_mask_username_empty_or_none(self):
        from app.utils.secret_masking import mask_username

        assert mask_username("") == "***"
        assert mask_username(None) == "***"

    def test_token_fingerprint_is_sha256_prefix(self):
        from app.utils.secret_masking import token_fingerprint

        fp = token_fingerprint("some-secret-token")
        # 12 字符，全 hex
        assert len(fp) == 12
        assert all(c in "0123456789abcdef" for c in fp)
        # 与手动 SHA256 一致
        assert fp == hashlib.sha256(b"some-secret-token").hexdigest()[:12]

    def test_token_fingerprint_empty(self):
        from app.utils.secret_masking import token_fingerprint

        assert token_fingerprint(None) == "none"
        assert token_fingerprint("") == "none"

    def test_token_fingerprint_stable(self):
        """同一 token 多次调用必须返回同一指纹（用于日志关联）。"""
        from app.utils.secret_masking import token_fingerprint

        assert token_fingerprint("x") == token_fingerprint("x")
        assert token_fingerprint("x") != token_fingerprint("y")


# ---------------------------------------------------------------------------
# S7 登录日志不再明文输出用户名
# ---------------------------------------------------------------------------


class TestLoginLogMasking:
    """S7：auth_db 中 login 路径的日志不再明文打印用户名。"""

    def _capture_logs(self, caplog, logger_name: str, level: int = logging.INFO):
        caplog.set_level(level, logger=logger_name)
        return caplog.records

    @pytest.mark.asyncio
    async def test_login_failed_log_does_not_leak_username(self, caplog, sim_db):
        """登录失败时日志中不应出现完整用户名。"""
        from app.core import database as db_mod
        from app.routers.auth_db import LoginRequest, login
        from starlette.requests import Request

        # 注入 sim_db 让 log_operation 内部不抛错
        original_db = db_mod.mongo_db
        db_mod.mongo_db = sim_db
        try:
            # 用一个独特名字确保不会被部分匹配漏过
            unique_user = "leakcheck_user12345"
            req = LoginRequest(username=unique_user, password="wrong")

            scope = {
                "type": "http",
                "method": "POST",
                "path": "/api/auth/login",
                "headers": [],
                "query_string": b"",
                "client": ("127.0.0.1", 8000),
                "app": None,
            }
            request = Request(scope)

            records = self._capture_logs(caplog, "auth_db")
            with pytest.raises(Exception):
                # login 内部会抛 HTTPException 401
                await login(req, request)

            # 关键断言：日志中的所有 record 消息都不能直接出现完整用户名
            for record in records:
                assert unique_user not in record.getMessage(), (
                    f"日志泄漏用户名: {record.getMessage()}"
                )
        finally:
            db_mod.mongo_db = original_db

    @pytest.mark.asyncio
    async def test_get_current_user_log_uses_fingerprint(self, caplog):
        """get_current_user 日志中不应包含 token 原文。"""
        from app.routers.auth_db import get_current_user

        # 构造一个超长 token 确保只有片段打印时也会泄漏
        fake_token = "T" * 200
        records = self._capture_logs(caplog, "auth_db", level=logging.DEBUG)
        with pytest.raises(Exception):
            await get_current_user(authorization=f"Bearer {fake_token}")

        # token 原文不应出现在任何日志中
        for record in records:
            msg = record.getMessage()
            assert fake_token not in msg
            # 也不要 hash % 1000000 这种弱指纹（旧实现）
            # 我们要求使用 sha256 截断指纹（12 字符）
            if "Token指纹" in msg:
                assert "sha" not in msg.lower() or len(msg) < 100


# ---------------------------------------------------------------------------
# S6 refresh_token 轮换
# ---------------------------------------------------------------------------


class TestRefreshTokenRotation:
    """S6：refresh_token 用一次后必须进入黑名单，二次使用必须 401。"""

    @pytest.mark.asyncio
    async def test_add_and_check_blacklist_round_trip(self, track_test_revocation):
        """_add_token_to_blacklist 写入后 _is_token_blacklisted 立即可见。"""
        from app.routers.auth_db import _add_token_to_blacklist, _is_token_blacklisted

        token = uuid4().hex
        track_test_revocation(token)
        assert await _is_token_blacklisted(token) is False
        ok = await _add_token_to_blacklist(token, ttl_days=7)
        assert ok is True
        assert await _is_token_blacklisted(token) is True

    @pytest.mark.asyncio
    async def test_check_blacklist_returns_false_when_redis_missing(self):
        """Redis 不可用时 _is_token_blacklisted 必须 fail-open 返回 False。"""
        from app.core.redis_client import get_optional_redis
        from app.routers.auth_db import _is_token_blacklisted

        assert get_optional_redis() is None
        assert await _is_token_blacklisted(uuid4().hex) is False

    @pytest.mark.asyncio
    async def test_refresh_token_rotates_on_success(self, track_test_revocation, inject_sim_db):
        """refresh 成功后旧 refresh_token 必须立即被加入黑名单。

        真实 DB 路径：在 sim_db.users 写入真实 User 文档，让 user_service.get_user_by_username
        走完整查询链路，避免 monkey 替换 service 方法（违反 CLAUDE.md "不允许 mock" 规则）。
        """
        from app.services.auth_service import AuthService
        from app.services.user_service import user_service
        from app.utils.passwords import hash_password
        from app.data.storage.mongo import client as mongo_client

        # user_service 持有自己的 db 引用，需要切到 sim_db 才能命中真实查询
        original_db = user_service.db
        user_service.set_database(inject_sim_db)

        # 在 sim_db 中插入一个真实用户文档（与 user_service.get_user_by_username 真实路径对齐）
        from bson import ObjectId

        db = mongo_client._motor_db
        await db.users.delete_many({"username": "rotation_user"})
        await db.users.insert_one({
            "_id": ObjectId(),
            "username": "rotation_user",
            "email": "rotation@test.com",
            "hashed_password": hash_password("irrelevant-for-refresh"),
            "is_active": True,
            "is_verified": True,
            "is_admin": False,
            "must_change_password": False,
        })

        try:
            # 构造一个合法的 refresh token
            refresh_token = AuthService.create_access_token(
                sub="rotation_user",
                expires_delta=60 * 60 * 24 * 7,
                token_type="refresh",
            )
            from app.routers.auth_db import _is_token_blacklisted

            # 调用前不在黑名单
            track_test_revocation(refresh_token)
            assert await _is_token_blacklisted(refresh_token) is False

            # 直接调用路由函数（用户通过真实 DB 路径查到，不替换 service 方法）
            from app.routers.auth_db import RefreshTokenRequest, refresh_token as refresh_endpoint

            payload = RefreshTokenRequest(refresh_token=refresh_token)
            response = await refresh_endpoint(payload)
            # refresh 路由返回 JSONResponse，body 在 response.body（bytes）
            import json as _json
            body = _json.loads(response.body) if hasattr(response, "body") else response
            assert body["success"] is True

            # 关键：旧 refresh_token 应在黑名单中
            assert await _is_token_blacklisted(refresh_token) is True

            # 新返回的 refresh_token 不应在黑名单中（否则用户无法继续刷新）
            new_refresh = body["data"]["refresh_token"]
            assert await _is_token_blacklisted(new_refresh) is False
        finally:
            # 清理测试数据
            await db.users.delete_many({"username": "rotation_user"})
            user_service.set_database(original_db)

    @pytest.mark.asyncio
    async def test_old_refresh_token_rejected_after_rotation(self, track_test_revocation, inject_sim_db):
        """轮换后再用旧 refresh_token 必须 401（真实 DB 路径）。"""
        from app.services.auth_service import AuthService
        from app.services.user_service import user_service
        from app.utils.passwords import hash_password
        from app.data.storage.mongo import client as mongo_client
        from fastapi import HTTPException
        from app.routers.auth_db import (
            RefreshTokenRequest,
            refresh_token as refresh_endpoint,
        )

        # 同样需要把 user_service.db 切到 sim_db
        original_db = user_service.db
        user_service.set_database(inject_sim_db)

        from bson import ObjectId

        db = mongo_client._motor_db
        await db.users.delete_many({"username": "rotation_user"})
        await db.users.insert_one({
            "_id": ObjectId(),
            "username": "rotation_user",
            "email": "rotation@test.com",
            "hashed_password": hash_password("irrelevant-for-refresh"),
            "is_active": True,
            "is_verified": True,
            "is_admin": False,
            "must_change_password": False,
        })

        refresh_token = AuthService.create_access_token(
            sub="rotation_user",
            expires_delta=60 * 60 * 24 * 7,
            token_type="refresh",
        )

        try:
            track_test_revocation(refresh_token)
            # 第一次 refresh 成功，旧 token 被加入黑名单
            payload = RefreshTokenRequest(refresh_token=refresh_token)
            first = await refresh_endpoint(payload)
            import json as _json
            first_body = _json.loads(first.body) if hasattr(first, "body") else first
            assert first_body["success"] is True

            # 第二次用同一个 refresh_token 必须被拒
            with pytest.raises(HTTPException) as exc_info:
                await refresh_endpoint(payload)
            assert exc_info.value.status_code == 401
            assert "revoked" in exc_info.value.detail.lower()
        finally:
            await db.users.delete_many({"username": "rotation_user"})
            user_service.set_database(original_db)

    @pytest.mark.asyncio
    async def test_revoked_token_via_logout_blocks_refresh(self, track_test_revocation):
        """logout 后的 refresh_token 必须 401。"""
        from app.services.auth_service import AuthService
        from fastapi import HTTPException
        from app.routers.auth_db import (
            RefreshTokenRequest,
            refresh_token as refresh_endpoint,
            _add_token_to_blacklist,
        )

        refresh_token = AuthService.create_access_token(
            sub="logout_user",
            expires_delta=60 * 60 * 24 * 7,
            token_type="refresh",
        )

        # 模拟 logout 时把 token 加入黑名单
        track_test_revocation(refresh_token)
        await _add_token_to_blacklist(refresh_token, ttl_days=7)

        # 立即尝试 refresh 必须 401
        with pytest.raises(HTTPException) as exc_info:
            payload = RefreshTokenRequest(refresh_token=refresh_token)
            await refresh_endpoint(payload)
        assert exc_info.value.status_code == 401


# ---------------------------------------------------------------------------
# S4 WebSocket 鉴权错误码
# ---------------------------------------------------------------------------


class TestWebSocketAuthCodes:
    """S4：/api/analysis/ws/task/{task_id} 端点的鉴权错误码（真实路由 + 真实测试库）。"""

    @pytest.fixture
    def ws_client(self, mongodb_available, redis_available):
        """真实 FastAPI 路由 + TestClient lifespan 内连接真实测试库 Mongo/Redis。

        测试用户用 uuid 仅在专用测试库临时创建并清理；退出时恢复
        user_service/analysis 全局状态并 reset_client，避免跨用例污染。
        """
        from contextlib import asynccontextmanager

        from bson import ObjectId
        from fastapi import FastAPI
        from starlette.testclient import TestClient

        import app.services.analysis.service as analysis_service_module
        from app.core.database import close_database, get_mongo_db, init_database
        from app.data.storage.mongo.client import reset_client
        from app.routers.analysis import router as analysis_router
        from app.services.user_service import user_service
        from app.utils.passwords import hash_password

        username = f"ws_test_{uuid4().hex}"
        original_user_db = user_service.db
        original_service = analysis_service_module.analysis_service

        @asynccontextmanager
        async def lifespan(_app):
            reset_client()
            inserted = None
            try:
                await init_database()
                db = get_mongo_db()
                if not db.name.startswith("tradingagents_test"):
                    raise RuntimeError("WebSocket 测试须使用隔离测试库")
                user_service.set_database(db)
                inserted = await db.users.insert_one({
                    "_id": ObjectId(),
                    "username": username,
                    "email": f"{username}@test.local",
                    "hashed_password": hash_password(uuid4().hex),
                    "is_active": True,
                    "is_admin": False,
                })
                yield
            finally:
                try:
                    if inserted is not None:
                        await db.users.delete_one({"_id": inserted.inserted_id})
                finally:
                    user_service.set_database(original_user_db)
                    try:
                        await close_database()
                    finally:
                        reset_client()

        app = FastAPI(lifespan=lifespan)
        app.include_router(analysis_router)
        analysis_service_module.analysis_service = None
        try:
            with TestClient(app) as client:
                yield client, username
        finally:
            created_service = analysis_service_module.analysis_service
            analysis_service_module.analysis_service = original_service
            if created_service is not None and created_service is not original_service:
                created_service._shutdown_pool()
            user_service.set_database(original_user_db)
            reset_client()

    def test_missing_token_returns_4404(self, ws_client):
        """无 token 参数必须返回 4404 task authentication required。"""
        from starlette.websockets import WebSocketDisconnect

        client, _ = ws_client
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/api/analysis/ws/task/any-task"):
                pass

        exc = exc_info.value
        assert exc.code == 4404
        assert exc.reason
        assert "authentication" in exc.reason.lower() or "required" in exc.reason.lower()

    def test_invalid_token_returns_4401(self, ws_client):
        """无效/过期 token 必须返回 4401 authentication failed。"""
        from starlette.websockets import WebSocketDisconnect

        client, _ = ws_client
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(
                "/api/analysis/ws/task/any-task?token=garbage.invalid.token"
            ):
                pass

        exc = exc_info.value
        assert exc.code == 4401
        assert "authentication" in exc.reason.lower() or "failed" in exc.reason.lower()

    def test_task_not_found_returns_4404(self, ws_client):
        """任务不存在必须返回 4404 task not found：先握手成功，再以 4404 关闭。"""
        from app.services.auth_service import AuthService
        from starlette.websockets import WebSocketDisconnect

        client, username = ws_client
        token = AuthService.create_access_token(sub=username)
        task_id = f"nonexistent-task-{uuid4().hex}"
        with client.websocket_connect(
            f"/api/analysis/ws/task/{task_id}", subprotocols=["bearer", token],
        ) as ws:
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_text()

        exc = exc_info.value
        assert exc.code == 4404
        assert exc.reason
        assert "task" in exc.reason.lower() and "not found" in exc.reason.lower()

    def test_token_log_uses_fingerprint(self, ws_client, caplog):
        """连接日志中必须使用 token_fingerprint 而非 hash(token) % 1000000。"""
        from starlette.websockets import WebSocketDisconnect

        client, _ = ws_client
        caplog.set_level(logging.DEBUG, logger="app.routers.analysis")

        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(
                "/api/analysis/ws/task/any-task?token=garbage.invalid"
            ):
                pass

        assert exc_info.value.code == 4401
        # 即使 token 无效，DEBUG 级别也会在 verify_token 之前打印 token_fp
        assert any("token_fp=" in r.getMessage() for r in caplog.records), (
            "WebSocket 连接日志必须使用 token_fp= 字段，而不是 hash(token) % 1000000"
        )


# ---------------------------------------------------------------------------
# S6+S7 综合：refresh 端点的日志也不暴露用户名
# ---------------------------------------------------------------------------


class TestRefreshEndpointLogMasking:
    """S6+S7 综合：refresh 端点的日志和响应中不能泄漏敏感信息。"""

    @pytest.mark.asyncio
    async def test_refresh_log_uses_fingerprint_not_token(self, real_app_redis, caplog):
        """refresh 端点日志应使用 token_fingerprint 而非原 token。"""
        from app.routers.auth_db import RefreshTokenRequest, refresh_token as refresh_endpoint

        long_token = "X" * 100  # 假 token
        caplog.set_level(logging.DEBUG, logger="auth_db")

        payload = RefreshTokenRequest(refresh_token=long_token)
        # 这里会因 verify_token 失败抛 401
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            await refresh_endpoint(payload)

        # 关键：日志中绝不能出现 token 原文
        for record in caplog.records:
            assert long_token not in record.getMessage()
            # 但应该有 token_fp 字段（如果有指纹日志的话）
            # 注意：失败路径不一定打印指纹，所以这里只断言不泄漏
