"""第二轮审查修复的验证测试（v3）。

覆盖本次会话的 6 项标准化修复，每项用真实代码路径验证：
- 修复1: queue 配置单一来源（settings），user/global 语义分离
- 修复2: __import__ 反模式消除，标准 import 可正常解析 get_redis
- 修复3: is_network_exception 死代码已删除
- 修复4: safe_call/safe_async_call 装饰器已移除，safe_execute 仍可用
- 修复5: logout 同时拉黑 access_token，TTL 与其过期时间对齐
- 修复6: llm_service 删除方法不再枚举全表、日志级别合理

注销状态通过真实应用 Redis 连接验证，其他模块沿用原有测试设施。
"""

import asyncio
import hashlib
from uuid import uuid4
import inspect

import pytest


# ---------------------------------------------------------------------------
# 修复1: queue 配置单一来源
# ---------------------------------------------------------------------------


class TestQueueConfigSingleSource:
    """配置默认值只从 settings 读取，keys.py 不再持有配置常量。"""

    def test_keys_module_has_no_config_constants(self):
        """keys.py 只保留 Redis 键名，不含并发上限/超时配置。"""
        from app.services.queue import keys as qkeys

        forbidden = [
            "DEFAULT_USER_CONCURRENT_LIMIT",
            "GLOBAL_CONCURRENT_LIMIT",
            "VISIBILITY_TIMEOUT_SECONDS",
        ]
        for name in forbidden:
            assert not hasattr(qkeys, name), f"keys.py 仍残留配置常量: {name}"

    def test_queue_subpackage_no_config_exports(self):
        """queue 子包不再导出配置常量。"""
        import app.services.queue as q

        for name in (
            "DEFAULT_USER_CONCURRENT_LIMIT",
            "GLOBAL_CONCURRENT_LIMIT",
            "VISIBILITY_TIMEOUT_SECONDS",
        ):
            assert not hasattr(q, name), f"queue 子包仍导出: {name}"

    @pytest.mark.asyncio
    async def test_queue_service_reads_from_settings(self, real_app_redis):
        """QueueService.__init__ 从 settings 读取三个配置值。"""
        from app.core.config import settings
        from app.services.queue_service import QueueService

        qs = QueueService(redis=real_app_redis)
        assert qs.r is real_app_redis
        assert qs.user_concurrent_limit == settings.DEFAULT_USER_CONCURRENT_LIMIT
        assert qs.global_concurrent_limit == settings.GLOBAL_CONCURRENT_LIMIT
        assert qs.visibility_timeout == settings.QUEUE_VISIBILITY_TIMEOUT

    @pytest.mark.asyncio
    async def test_analysis_worker_uses_distinct_config_keys(self, threaded_mongo_db, real_app_redis):
        """真实队列分别继承三个配置默认值，显式部署变量各自优先，不能串用。"""
        from app.core.config import settings
        from app.models.config import SystemConfig
        from app.services.config import config_service
        from app.services.config_provider import provider
        from app.worker.analysis_worker import AnalysisWorker
        from tests.utils.environment import env_vars

        keys = ("DEFAULT_USER_CONCURRENT_LIMIT", "GLOBAL_CONCURRENT_LIMIT", "QUEUE_VISIBILITY_TIMEOUT")
        aliases = ("MAX_CONCURRENT_TASKS_PER_USER", "MAX_CONCURRENT_TASKS", "DEFAULT_ANALYSIS_TIMEOUT")
        assert await config_service.save_system_config(SystemConfig(
            config_name="worker", config_type="system", system_settings={}
        ))
        try:
            for values in [(None, None, None), ("4", "19", "370")]:
                with env_vars({**dict.fromkeys(aliases), **dict(zip(keys, values, strict=True))}):
                    provider.invalidate()
                    worker = AnalysisWorker()
                    await worker._configure_queue()
                    queue = worker.queue_service
                    assert queue.r is real_app_redis
                    assert queue.user_concurrent_limit == int(values[0] or settings.DEFAULT_USER_CONCURRENT_LIMIT)
                    assert queue.global_concurrent_limit == int(values[1] or settings.GLOBAL_CONCURRENT_LIMIT)
                    assert queue.visibility_timeout == int(values[2] or settings.QUEUE_VISIBILITY_TIMEOUT)
        finally:
            provider.invalidate()

    def test_queue_init_has_all_declaration(self):
        """queue.__init__ 有 __all__ 声明，消除 re-export F401 警告。"""
        import app.services.queue as q

        assert hasattr(q, "__all__")
        assert "READY_LIST" in q.__all__
        assert "check_user_concurrent_limit" in q.__all__


# ---------------------------------------------------------------------------
# 修复2: __import__ 反模式消除
# ---------------------------------------------------------------------------


class TestNoDunderImport:
    """所有修改过的模块不再使用 __import__ 反模式。"""

    @pytest.mark.parametrize(
        "module_path",
        [
            "app.data.storage.redis.counters",
            "app.data.storage.redis.market_state",
            "app.data.storage.redis.pubsub",
            "app.data.monitoring.alerts",
            "app.worker.analysis_worker",
            "app.routers.auth_db",
        ],
    )
    def test_no_dunder_import(self, module_path):
        """模块源码不含 __import__ 调用。"""
        module = __import__(module_path, fromlist=["x"])
        src = inspect.getsource(module)
        assert "__import__" not in src, f"{module_path} 仍含 __import__"

    @pytest.mark.asyncio
    async def test_counters_get_redis_via_standard_import(self, real_app_redis):
        """标准导入的计数器写入当前应用连接对应的有序集合。"""
        from app.data.storage.redis.client import get_redis
        from app.data.storage.redis.counters import SlidingWindowCounter

        assert get_redis() is real_app_redis
        counter = SlidingWindowCounter(window_seconds=60)
        key = f"test:counter:{uuid4().hex}"
        assert not await real_app_redis.exists(key)
        try:
            await counter.increment(key)
            await counter.increment(key)
            assert await counter.get_count(key) == 2
            assert await real_app_redis.zcard(key) == 2
        finally:
            await real_app_redis.delete(key)


# ---------------------------------------------------------------------------
# 修复3: is_network_exception 死代码已删除
# ---------------------------------------------------------------------------


class TestIsNetworkExceptionRemoved:
    """is_network_exception 函数已从 mappers 删除，全代码库零引用。"""

    def test_mappers_does_not_export_is_network_exception(self):
        from app.data.sources.base import mappers

        assert not hasattr(mappers, "is_network_exception")
        assert "is_network_exception" not in mappers.__all__

    def test_mappers_keeps_used_functions(self):
        """删除死代码后，仍在用的函数完好。"""
        from app.data.sources.base import mappers

        for name in (
            "map_http_status_to_error",
            "map_tushare_code",
            "map_tushare_response",
            "map_network_exception",
            "is_empty_result",
        ):
            assert hasattr(mappers, name), f"mappers 丢失必要函数: {name}"

    def test_mappers_still_functional(self):
        """mappers 核心功能不受死代码删除影响。"""
        from app.data.sources.base import mappers
        from app.data.sources.base.exceptions import RateLimitedError

        err = mappers.map_http_status_to_error(429, "tushare", "daily_quotes")
        assert isinstance(err, RateLimitedError)

        assert mappers.is_empty_result(None) is True
        assert mappers.is_empty_result([1, 2]) is False


# ---------------------------------------------------------------------------
# 修复4: safe_call/safe_async_call 移除，safe_execute 保留
# ---------------------------------------------------------------------------


class TestSafeExecuteKeptDecoratorsRemoved:
    """safe_call/safe_async_call 装饰器移除，safe_execute/safe_execute_async 保留。"""

    def test_core_does_not_export_decorators(self):
        import app.core as core

        assert not hasattr(core, "safe_call")
        assert not hasattr(core, "safe_async_call")

    def test_core_exports_execute_forms(self):
        import app.core as core

        assert hasattr(core, "safe_execute")
        assert hasattr(core, "safe_execute_async")

    def test_error_handling_no_decorator_definitions(self):
        """error_handling.py 不再定义 safe_call/safe_async_call。"""
        from app.core import error_handling

        src = inspect.getsource(error_handling)
        # 源码中只能在 docstring 历史说明里出现
        assert "def safe_call(" not in src
        assert "def safe_async_call(" not in src

    def test_safe_execute_sync_returns_default_on_error(self):
        """safe_execute 捕获异常并返回 default。"""
        from app.core.error_handling import safe_execute

        def boom():
            raise ValueError("kaboom")

        result = safe_execute(boom, default="fallback", context="boom_test")
        assert result == "fallback"

    def test_safe_execute_returns_result_on_success(self):
        from app.core.error_handling import safe_execute

        result = safe_execute(lambda x, y: x + y, 1, 2, default=0, context="add")
        assert result == 3

    @pytest.mark.asyncio
    async def test_safe_execute_async_returns_default_on_error(self):
        from app.core.error_handling import safe_execute_async

        async def boom():
            raise RuntimeError("async kaboom")

        result = await safe_execute_async(boom(), default="async_fallback")
        assert result == "async_fallback"

    def test_safe_execute_rejects_empty_catch(self):
        from app.core.error_handling import safe_execute

        with pytest.raises(ValueError, match="catch 不能为空"):
            safe_execute(lambda: 1, catch=())

    def test_safe_execute_rejects_baseexception_only(self):
        from app.core.error_handling import safe_execute

        with pytest.raises(ValueError, match="禁止捕获 BaseException"):
            safe_execute(lambda: 1, catch=(BaseException,))


# ---------------------------------------------------------------------------
# 修复5: logout access_token 黑名单
# ---------------------------------------------------------------------------


class TestLogoutAccessTokenBlacklist:
    """logout 把 access_token 加入黑名单，_add_token_to_blacklist 支持 ttl_seconds。"""

    def test_access_token_blacklist_ttl_constant_exists(self):
        from app.routers import auth_db

        assert hasattr(auth_db, "_ACCESS_TOKEN_BLACKLIST_TTL_SECONDS")
        ttl = auth_db._ACCESS_TOKEN_BLACKLIST_TTL_SECONDS
        # TTL 应 = (ACCESS_TOKEN_EXPIRE_MINUTES + 1) * 60
        from app.core.config import settings

        expected = (settings.ACCESS_TOKEN_EXPIRE_MINUTES + 1) * 60
        assert ttl == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("lifetime", "seconds"),
        [pytest.param({"ttl_seconds": 120}, 120, id="seconds"),
         pytest.param({"ttl_days": 7}, 7 * 86400, id="days")],
    )
    async def test_add_token_to_blacklist_with_ttl(self, real_app_redis, lifetime, seconds):
        """真实 Redis 既要存入标记，也应按入参单位设置过期时间。"""
        from app.routers import auth_db

        token = uuid4().hex
        key = "token_blacklist:" + hashlib.sha256(token.encode()).hexdigest()
        try:
            assert await auth_db._add_token_to_blacklist(token, **lifetime) is True
            assert await real_app_redis.get(key) == "1"
            assert seconds - 5 <= await real_app_redis.ttl(key) <= seconds
        finally:
            await real_app_redis.delete(key)

    def test_add_token_to_blacklist_empty_token_returns_false(self):
        from app.routers import auth_db

        ok = asyncio.run(auth_db._add_token_to_blacklist("", ttl_seconds=60))
        assert ok is False

    @pytest.mark.asyncio
    async def test_is_token_blacklisted_detects_blacklisted(self, real_app_redis):
        """同一应用连接上的标记应只匹配写入的测试记录。"""
        from app.routers import auth_db

        token = uuid4().hex
        key = "token_blacklist:" + hashlib.sha256(token.encode()).hexdigest()
        try:
            await auth_db._add_token_to_blacklist(token, ttl_seconds=300)
            assert await auth_db._is_token_blacklisted(token) is True
            assert await auth_db._is_token_blacklisted(uuid4().hex) is False
        finally:
            await real_app_redis.delete(key)

    def test_logout_endpoint_signature_exists(self):
        """logout 端点存在且签名正确。"""
        from app.routers import auth_db

        assert hasattr(auth_db, "logout")
        sig = inspect.signature(auth_db.logout)
        params = list(sig.parameters.keys())
        assert "request" in params


# ---------------------------------------------------------------------------
# 修复6: llm_service 删除方法日志清理
# ---------------------------------------------------------------------------


class TestLLMServiceDeleteLogCleanup:
    """delete_llm_config / delete_llm_provider 不再枚举全表、日志级别合理。"""

    def test_delete_llm_config_no_enumeration_pattern(self):
        """delete_llm_config 不再用 to_list 枚举所有配置。"""
        from app.services.config import llm_service

        # 取 delete_llm_config 方法源码
        src = inspect.getsource(llm_service.LLMService.delete_llm_config)
        assert "to_list" not in src, "delete_llm_config 仍用 to_list 枚举"
        assert "当前大模型配置数量" not in src

    def test_delete_llm_provider_no_enumeration_pattern(self):
        """delete_llm_provider 不再用 to_list 枚举所有厂家。"""
        from app.services.config import llm_service

        src = inspect.getsource(llm_service.LLMService.delete_llm_provider)
        assert "to_list" not in src, "delete_llm_provider 仍用 to_list 枚举"

    def test_delete_llm_config_uses_warning_for_not_found(self):
        """未找到匹配配置时用 warning，不是 error（业务可预期情况）。"""
        from app.services.config import llm_service

        src = inspect.getsource(llm_service.LLMService.delete_llm_config)
        assert "logger.warning" in src

    def test_delete_llm_config_preserves_core_logic(self):
        """核心逻辑保留：provider 大小写不敏感匹配 + model_name 精确匹配。"""
        from app.services.config import llm_service

        src = inspect.getsource(llm_service.LLMService.delete_llm_config)
        assert ".lower()" in src, "provider 大小写不敏感匹配丢失"
        assert "model_name" in src

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("provider", "model", "removed"),
        [("openai", "gpt-4", True), ("OPENAI", "gpt-4", True), ("nonexistent", "no-such-model", False)],
    )
    async def test_delete_llm_config(self, isolated_mongo_db, provider, model, removed):
        """厂商不区分大小写，保留同厂商其他模型和其他厂商，未命中时不能创建新版本。"""
        from app.services.config.llm_service import LLMService

        original = [("DeepSeek", "deepseek-chat"), ("openai", "gpt-4"), ("OpenAI", "gpt-3.5")]
        collection = isolated_mongo_db.system_configs
        await collection.insert_one({
            "is_active": True,
            "version": 1,
            "llm_configs": [{"provider": p, "model_name": m} for p, m in original],
        })
        assert await LLMService().delete_llm_config(provider, model) is removed
        active = await collection.find({"is_active": True}).to_list(length=2)
        assert len(active) == 1
        assert active[0]["version"] == (2 if removed else 1)
        remaining = [(item["provider"], item["model_name"]) for item in active[0]["llm_configs"]]
        assert remaining == ([original[0], original[2]] if removed else original)
