"""代码审查第二轮修复的单元测试。

覆盖 6 项问题：
- P0-5: SlidingWindowCounter.get_count Redis-aware（预检读到的是真实计数）
- P0-3: SecretService 并发竞争 → DuplicateKeyError 容错
- P0-4: WebSocket fail-closed 在 accept 之后 close
- P1-1: circuit_breaker 添加 SERVICE_UNAVAILABLE 冷却倍率
- L1: operation_log_middleware 移除 operation_log_user 死代码
- L2: rate_limiter 在 Redis 初次故障时拒绝请求并返回退避时间
"""

import time
from uuid import uuid4

import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def quota_source(real_app_redis):
    """每次只允许占用和清理独立的分钟配额桶。"""
    source = f"review_{uuid4().hex}"
    key = f"ratelimit:{source}"
    assert not await real_app_redis.exists(key)
    try:
        yield source
    finally:
        await real_app_redis.delete(key)


class TestSlidingWindowCounterRedisAware:
    """P0-5：预检与递增读到同一个 Redis 视图。"""

    @pytest.mark.asyncio
    async def test_get_count_zero_on_fresh_key(self, real_app_redis, quota_source):
        from app.data.storage.redis.counters import SlidingWindowCounter

        counter = SlidingWindowCounter(window_seconds=60)
        key = f"ratelimit:{quota_source}"
        assert await counter.get_count(key) == 0
        assert not await real_app_redis.exists(key)

    @pytest.mark.asyncio
    async def test_get_count_reflects_increment(self, real_app_redis, quota_source):
        from app.data.storage.redis.counters import SlidingWindowCounter

        counter = SlidingWindowCounter(window_seconds=60)
        key = f"ratelimit:{quota_source}"
        assert await counter.increment(key) == 1
        assert await counter.increment(key) == 2
        assert await counter.get_count(key) == 2
        assert await real_app_redis.zcard(key) == 2

    @pytest.mark.asyncio
    async def test_get_count_after_window_expiry(self, real_app_redis, quota_source):
        """清除实际有序集合中的过期成员，保留窗口内记录。"""
        from app.data.storage.redis.counters import SlidingWindowCounter

        counter = SlidingWindowCounter(window_seconds=60)
        key = f"ratelimit:{quota_source}"
        assert await counter.increment(key) == 1
        await real_app_redis.zadd(key, {"ancient": time.time() - 120})
        assert await real_app_redis.zcard(key) == 2
        assert await counter.get_count(key) == 1
        assert await real_app_redis.zscore(key, "ancient") is None
        assert await real_app_redis.zcard(key) == 1

    @pytest.mark.asyncio
    async def test_get_count_without_redis_falls_back_to_memory(self):
        """应用未初始化时直接读取本地窗口。"""
        from app.data.storage.redis.client import get_redis
        from app.data.storage.redis.counters import SlidingWindowCounter, _memory_counters

        assert get_redis() is None
        key = f"ratelimit:mem_{uuid4().hex}"
        counter = SlidingWindowCounter(window_seconds=60)
        try:
            assert await counter.increment(key) == 1
            assert await counter.get_count(key) == 1
            assert len(_memory_counters[key]) == 1
        finally:
            _memory_counters.pop(key, None)


# ---------------------------------------------------------------------------
# P0-3: SecretService 并发竞争容错
# ---------------------------------------------------------------------------


class TestSecretServiceRaceRecovery:
    """P0-3：并发首启下 DuplicateKeyError 后仍读到权威值。"""

    @pytest.mark.asyncio
    async def test_duplicate_key_recovers_from_db(self, isolated_mongo_db, isolated_service_files):
        """两个真正的写冲突后，读取另一连接落库的值，进程环境与库保持一致。"""
        import os

        from motor.motor_asyncio import AsyncIOMotorClient
        from pymongo.monitoring import CommandListener

        from app.core import database
        from app.core.config import settings
        from app.services import secret_service as service

        name = isolated_mongo_db.name
        assert name.startswith("tradingagents_test_case_")
        table = isolated_mongo_db.system_secrets
        await table.create_index("name", unique=True)
        # 占用唯一索引的缺失值，实际 upsert 由服务端返回 E11000。另一写入者有独立序号。
        await table.create_index("writer", unique=True)
        await table.insert_one({"name": "reserved"})
        other = database.get_mongo_db_sync().client[name].system_secrets
        winners = {}

        class Writer(CommandListener):
            """仅订阅本例客户端，在写入失败和服务重读之间提交另一连接的真实记录。"""

            def started(self, event):
                if event.command_name == "update":
                    self.pending = event.command["updates"][0]["q"]["name"]

            def succeeded(self, event):
                if event.command_name != "update":
                    return
                errors = event.reply.get("writeErrors", [])
                if errors and errors[0]["code"] == 11000:
                    value = uuid4().hex
                    other.insert_one({"name": self.pending, "value": value, "writer": self.pending})
                    winners[self.pending] = value

            def failed(self, event):
                # 命令级失败不等于唯一键冲突，不安排另一写入。
                return

        client = AsyncIOMotorClient(settings.MONGO_URI, event_listeners=[Writer()])
        previous = database.mongo_db
        try:
            database.mongo_db = client[name]
            result = await service.SecretService.ensure_secrets()
        finally:
            database.mongo_db = previous
            client.close()

        assert set(winners) == set(service._MANAGED_SECRETS)
        assert all(result[key] == value for key, value in winners.items())
        assert all(os.environ[service._ENV_MAP[key]] == value for key, value in winners.items())


# ---------------------------------------------------------------------------
# P0-4: WebSocket fail-closed 顺序
# ---------------------------------------------------------------------------


class TestWebSocketFailClosedOrder:
    """P0-4：权限异常时 accept → close(1011) 顺序。"""

    @pytest.mark.asyncio
    async def test_close_called_after_accept_on_permission_error(self, monkeypatch):
        """任务权限检查抛异常时，先 accept 再 close。"""
        call_order = []

        class _StubWebSocket:
            async def accept(self):
                call_order.append("accept")

            async def close(self, code=None, reason=None):
                call_order.append(("close", code, reason))

            @property
            def query_params(self):
                # 提供 token 让鉴权通过，进入任务查询阶段
                from app.services.auth_service import AuthService
                token = AuthService.create_access_token(sub="test_user")
                return {"token": token}

        from app.services import analysis as svc_mod

        # 用 monkeypatch 让 analysis.get_analysis_service 抛异常
        # （函数内导入路径）
        class _BoomAnalysisService:
            async def get_task_with_status_fallback(self, task_id):
                raise RuntimeError("DB down")

        monkeypatch.setattr(
            svc_mod, "get_analysis_service", lambda: _BoomAnalysisService()
        )

        from app.routers import analysis as analysis_mod
        from app.services.user_service import user_service

        # user_service 依赖 DB，让它也能找到 test_user（避免 401 提前返回）
        async def _fake_get_user_by_username(username):
            class _U:
                id = "507f1f77bcf86cd799439099"
            return _U()

        monkeypatch.setattr(
            user_service, "get_user_by_username", _fake_get_user_by_username
        )

        ws = _StubWebSocket()
        await analysis_mod.websocket_task_progress(ws, task_id="t123")

        # 验证：先 accept 再 close(1011)
        assert "accept" in call_order
        close_calls = [c for c in call_order if isinstance(c, tuple) and c[0] == "close"]
        assert close_calls, "应该至少调用一次 close"
        assert close_calls[-1][1] == 1011
        accept_idx = call_order.index("accept")
        last_close_idx = call_order.index(close_calls[-1])
        assert accept_idx < last_close_idx


# ---------------------------------------------------------------------------
# P1-1: circuit_breaker SERVICE_UNAVAILABLE 冷却倍率
# ---------------------------------------------------------------------------


class TestCircuitBreakerServiceUnavailable:
    """P1-1：SERVICE_UNAVAILABLE 错误码纳入冷却倍率表。"""

    def test_service_unavailable_has_multiplier(self):
        from app.data.processor.circuit_breaker import _ERROR_COOLDOWN_MULTIPLIERS
        from app.data.sources.base.error_codes import DataErrorCode

        assert DataErrorCode.SERVICE_UNAVAILABLE in _ERROR_COOLDOWN_MULTIPLIERS
        assert _ERROR_COOLDOWN_MULTIPLIERS[DataErrorCode.SERVICE_UNAVAILABLE] == 1.5

    def test_trip_with_service_unavailable_uses_multiplier(self):
        """连续失败触发熔断时，SERVICE_UNAVAILABLE 的冷却时间应乘以 1.5。"""
        from app.data.processor.circuit_breaker import CircuitBreaker, COOLDOWN_STEPS
        from app.data.schema.base.enums import CircuitState
        from app.data.sources.base.error_codes import DataErrorCode

        cb = CircuitBreaker()
        source, domain = "finnhub", "market_quotes"

        # 触发 FAILURE_THRESHOLD 次 SERVICE_UNAVAILABLE
        for _ in range(3):
            cb.record_failure(source, domain, error_code=DataErrorCode.SERVICE_UNAVAILABLE)

        assert cb.get_state(source, domain) == CircuitState.OPEN
        state = cb._states[(source, domain, "")]
        expected = min(int(COOLDOWN_STEPS[0] * 1.5), 3600)
        assert state["cooldown"] == expected

    def test_service_unavailable_same_tier_as_server_error(self):
        from app.data.processor.circuit_breaker import _ERROR_COOLDOWN_MULTIPLIERS
        from app.data.sources.base.error_codes import DataErrorCode

        # SERVICE_UNAVAILABLE 与 SERVER_ERROR 同档（上游 5xx）
        assert (
            _ERROR_COOLDOWN_MULTIPLIERS[DataErrorCode.SERVICE_UNAVAILABLE]
            == _ERROR_COOLDOWN_MULTIPLIERS[DataErrorCode.SERVER_ERROR]
        )


# ---------------------------------------------------------------------------
# L1: operation_log_middleware 死代码移除
# ---------------------------------------------------------------------------


class TestOperationLogMiddlewareNoDeadCode:
    """L1：operation_log_user fallback 已移除，仅走 JWT 解析。"""

    def _make_request(self, auth_header=""):
        from starlette.requests import Request

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/test",
            "headers": [(b"authorization", auth_header.encode())] if auth_header else [],
            "query_string": b"",
            "client": ("127.0.0.1", 8000),
            "app": None,
        }
        return Request(scope)

    @pytest.mark.asyncio
    async def test_state_operation_log_user_ignored(self):
        """注入 request.state.operation_log_user 不应再影响结果。"""
        from app.middleware.operation_log_middleware import OperationLogMiddleware

        mw = OperationLogMiddleware.__new__(OperationLogMiddleware)
        request = self._make_request()
        # 显式注入旧的 fallback 字段
        request.state.operation_log_user = {"id": "ghost", "username": "ghost"}

        # 没有 Authorization header，应返回 None（不应返回 ghost）
        info = await mw._get_user_info(request)
        assert info is None

    @pytest.mark.asyncio
    async def test_state_user_ignored(self):
        """注入 request.state.user 也不应影响结果。"""
        from app.middleware.operation_log_middleware import OperationLogMiddleware

        mw = OperationLogMiddleware.__new__(OperationLogMiddleware)
        request = self._make_request()
        request.state.user = {"id": "u123", "username": "ghost2"}

        info = await mw._get_user_info(request)
        assert info is None


# ---------------------------------------------------------------------------
# L2: rate_limiter 初次 Redis 故障退避
# ---------------------------------------------------------------------------


class TestRateLimiterFailClosed:
    """L2：初次 Redis 故障、配额耗尽都不能消耗额外额度。"""

    @pytest.mark.asyncio
    async def test_redis_exception_returns_false(self, real_app_redis, quota_source):
        """独立键中的值类型错误会使真实 Redis 拒绝 ZSET 操作。"""
        from redis.exceptions import ResponseError

        from app.data.processor.rate_limiter import RateLimiter
        from app.data.storage.redis.counters import SlidingWindowCounter, _memory_counters

        key = f"ratelimit:{quota_source}"
        assert await real_app_redis.set(key, "invalid-type", nx=True, ex=120)
        with pytest.raises(ResponseError, match="WRONGTYPE"):
            await SlidingWindowCounter().try_increment(key, 60)

        limiter = RateLimiter()
        limiter.configure(source=quota_source, rate_per_minute=60, polite_interval_ms=0)
        allowed, wait = await limiter.acquire(quota_source, domain="daily_quotes", token="")
        assert allowed is False
        assert wait == 5
        assert key not in _memory_counters
        assert await real_app_redis.get(key) == "invalid-type"

    @pytest.mark.asyncio
    async def test_quota_pre_check_blocks_when_full(self, real_app_redis, quota_source):
        """配额用满后，第三次被拒绝且不写入 Redis。"""
        from app.data.processor.rate_limiter import RateLimiter

        limiter = RateLimiter()
        limiter.configure(source=quota_source, rate_per_minute=2, polite_interval_ms=0)
        results = [await limiter.acquire(quota_source, domain="daily_indicators", token="") for _ in range(3)]
        assert [ok for ok, _ in results[:2]] == [True, True]
        assert results[2][0] is False
        assert results[2][1] > 0
        assert await real_app_redis.zcard(f"ratelimit:{quota_source}") == 2

    @pytest.mark.asyncio
    async def test_pre_check_does_not_consume_quota(self):
        """未启动应用时，内存桶的五次拒绝也不增加计数。"""
        from app.data.processor.rate_limiter import RateLimiter, _bucket_key
        from app.data.storage.redis.client import get_redis
        from app.data.storage.redis.counters import SlidingWindowCounter, _memory_counters

        assert get_redis() is None
        source, token = f"review_{uuid4().hex}", uuid4().hex
        bucket = _bucket_key(source, token)
        assert bucket not in _memory_counters
        limiter = RateLimiter()
        limiter.configure(source=source, rate_per_minute=2, polite_interval_ms=0)
        try:
            for _ in range(2):
                assert await limiter.acquire(source, domain="daily_quotes", token=token) == (True, 0)
            for _ in range(5):
                allowed, wait = await limiter.acquire(source, domain="daily_quotes", token=token)
                assert allowed is False
                assert wait > 0
            counter = SlidingWindowCounter(window_seconds=60)
            assert await counter.get_count(bucket) == 2
        finally:
            _memory_counters.pop(bucket, None)
