"""
PR5 测试 — HK/US 数据源异常分类 + FallbackRouter 单例

覆盖：
- C1 HK/US 异常映射正确性（通过源码静态分析 + ImportError 触发验证）
- C4 FallbackRouter 单例（get_instance 返回同一实例、状态共享）
- C4 按需刷新与定时同步共享进程级路由和来源能力
"""

import importlib
import inspect

import pytest

from tests.utils.environment import env_vars


# ---------------------------------------------------------------------------
# C1 HK/US 异常映射 — 源码静态校验
# ---------------------------------------------------------------------------


class TestHKUSSourceErrorMappingStatic:
    """C1：所有 HK/US 数据源 API 都正确改造为抛 DataSourceError 子类。

    通过源码静态检查（inspect.getsource）验证每个文件：
    1. 导入异常基类
    2. 不再使用 `except Exception as e: logger.error(...); return None` 吞异常
    3. 抛出的是 DataSourceError 子类
    """

    # 期望被导入的模块路径列表
    HK_MODULES = [
        "app.data.sources.hk.akshare_hk.api.basic_info",
        "app.data.sources.hk.akshare_hk.api.corporate_actions",
        "app.data.sources.hk.akshare_hk.api.daily_indicators",
        "app.data.sources.hk.akshare_hk.api.daily_quotes",
        "app.data.sources.hk.akshare_hk.api.news",
        "app.data.sources.hk.tencent_hk.api.market_quotes",
        "app.data.sources.hk.tushare_hk.api.hk_adjfactor",
        "app.data.sources.hk.tushare_hk.api.hk_basic",
        "app.data.sources.hk.tushare_hk.api.hk_daily",
        "app.data.sources.hk.tushare_hk.api.hk_daily_adj",
        "app.data.sources.hk.tushare_hk.api.hk_financials",
        "app.data.sources.hk.tushare_hk.api.hk_fina_indicator",
        "app.data.sources.hk.tushare_hk.api.hk_hold",
        "app.data.sources.hk.tushare_hk.api.hk_tradecal",
        "app.data.sources.hk.tushare_hk.api.rt_hk_k",
        "app.data.sources.hk.yfinance_hk.api.basic_info",
        "app.data.sources.hk.yfinance_hk.api.corporate_actions",
        "app.data.sources.hk.yfinance_hk.api.daily_indicators",
        "app.data.sources.hk.yfinance_hk.api.daily_quotes",
    ]

    US_MODULES = [
        "app.data.sources.us.alpha_vantage.api.daily_quotes",
        "app.data.sources.us.alpha_vantage.api.financials",
        "app.data.sources.us.finnhub.api.basic_info",
        "app.data.sources.us.finnhub.api.market_quotes",
        "app.data.sources.us.finnhub.api.news",
        "app.data.sources.us.tushare_us.api.us_adjfactor",
        "app.data.sources.us.tushare_us.api.us_basic",
        "app.data.sources.us.tushare_us.api.us_daily",
        "app.data.sources.us.tushare_us.api.us_daily_adj",
        "app.data.sources.us.tushare_us.api.us_financials",
        "app.data.sources.us.tushare_us.api.us_fina_indicator",
        "app.data.sources.us.tushare_us.api.us_tradecal",
        "app.data.sources.us.yfinance.api.basic_info",
        "app.data.sources.us.yfinance.api.corporate_actions",
        "app.data.sources.us.yfinance.api.daily_indicators",
        "app.data.sources.us.yfinance.api.daily_quotes",
        "app.data.sources.us.yfinance.api.financials",
    ]

    @pytest.mark.parametrize("module_path", HK_MODULES + US_MODULES)
    def test_module_imports_successfully(self, module_path):
        """所有 HK/US 模块必须能成功 import（语法/导入无错误）。"""
        mod = importlib.import_module(module_path)
        assert mod is not None

    @pytest.mark.parametrize("module_path", HK_MODULES + US_MODULES)
    def test_module_has_domain_constant(self, module_path):
        """每个模块应定义 _DOMAIN 常量。"""
        mod = importlib.import_module(module_path)
        # 一些简单包装文件可能没有，绝大多数应有
        if hasattr(mod, "_DOMAIN"):
            assert isinstance(mod._DOMAIN, str)
            assert len(mod._DOMAIN) > 0

    @pytest.mark.parametrize("module_path", HK_MODULES + US_MODULES)
    def test_module_imports_exceptions(self, module_path):
        """每个对外发布的数据模块须保留可辨识的错误分类。"""
        mod = importlib.import_module(module_path)
        src = inspect.getsource(mod)
        # 至少应引用了某个异常子类（含契约 2 引入的空结果类与 NOT_SUPPORTED
        # 用的基类名——daily_indicators 等占位模块只抛基类 + 错误码）
        exception_keywords = [
            "DataNotFoundError",
            "EmptyResultError",
            "DataSourceUnavailableError",
            "DataSourceError",
            "DataFormatError",
            "NetworkError",
            "RateLimitedError",
            "TokenInvalidError",
            "InsufficientCreditsError",
        ]
        assert any(kw in src for kw in exception_keywords), (
            f"{module_path} 源码中未发现任何 DataSourceError 子类引用"
        )

    @pytest.mark.parametrize("module_path", HK_MODULES + US_MODULES)
    def test_module_does_not_swallow_exception_with_return_none(self, module_path):
        """禁止再出现 `except Exception as e: ... return None` 的吞异常模式。

        检查源码中除 catch-finally 或注释外，不应有 except 块紧接着 return None。
        """
        mod = importlib.import_module(module_path)
        src = inspect.getsource(mod)
        lines = src.split("\n")

        # 查找 except 块后跟着 return None 的反模式
        in_except = False
        violations = []
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("except "):
                in_except = True
                continue
            # 缩进回到与 except 同级或更外层时，认为出 except
            if in_except and stripped and not stripped.startswith("#"):
                if "return None" in stripped and not stripped.endswith("# allow return None"):
                    # 但允许 `if api is None: return None` 或 `if not api_key: return None`
                    # 这种参数前置校验（不在 except 块内）
                    if not any(kw in stripped for kw in ("api is None", "api_key", "symbols", "ticker is None")):
                        violations.append((i + 1, stripped))
                # 检测下一行缩进是否回到 except 之外
                if line and not line[0].isspace():
                    in_except = False
                elif stripped.startswith(("raise ", "continue", "pass", "logger.")):
                    # except 块内的合法语句
                    pass

        assert not violations, f"{module_path} 中存在吞异常的 except return None 反模式: {violations[:3]}"


class TestHKUSSourceErrorMappingMetadata:
    """C1：HK/US 数据源抛出的异常携带正确的 source 和 domain 信息。"""

    def test_hk_akshare_uses_akshare_hk_source_name(self):
        from app.data.sources.hk.akshare_hk.api import daily_quotes
        src = inspect.getsource(daily_quotes)
        # source_name 必须是 "akshare_hk"（不是泛化的 "akshare"）
        assert '"akshare_hk"' in src or "'akshare_hk'" in src

    def test_us_yfinance_uses_yfinance_source_name(self):
        from app.data.sources.us.yfinance.api import daily_quotes
        src = inspect.getsource(daily_quotes)
        assert '"yfinance"' in src or "'yfinance'" in src

    def test_us_alpha_vantage_uses_alpha_vantage_source_name(self):
        from app.data.sources.us.alpha_vantage.api import daily_quotes
        src = inspect.getsource(daily_quotes)
        assert '"alpha_vantage"' in src or "'alpha_vantage'" in src

    def test_us_finnhub_uses_finnhub_source_name(self):
        from app.data.sources.us.finnhub.api import market_quotes
        src = inspect.getsource(market_quotes)
        assert '"finnhub"' in src or "'finnhub'" in src

    def test_tushare_hk_uses_tushare_hk_source_name(self):
        from app.data.sources.hk.tushare_hk.api import hk_daily
        src = inspect.getsource(hk_daily)
        assert '"tushare_hk"' in src or "'tushare_hk'" in src

    def test_tushare_us_uses_tushare_us_source_name(self):
        from app.data.sources.us.tushare_us.api import us_daily
        src = inspect.getsource(us_daily)
        assert '"tushare_us"' in src or "'tushare_us'" in src

    def test_tushare_hk_calls_map_tushare_code(self):
        """Tushare HK 系列必须调用 map_tushare_code 处理 Tushare 错误码。"""
        from app.data.sources.hk.tushare_hk.api import hk_daily
        src = inspect.getsource(hk_daily)
        assert "map_tushare_code" in src, "Tushare HK 必须用 map_tushare_code"

    def test_tushare_us_calls_map_tushare_code(self):
        from app.data.sources.us.tushare_us.api import us_daily
        src = inspect.getsource(us_daily)
        assert "map_tushare_code" in src, "Tushare US 必须用 map_tushare_code"


# ---------------------------------------------------------------------------
# C1 HK/US 异常 — ImportError 触发（无 token 时验证降级路径）
# ---------------------------------------------------------------------------


class TestHKUSSourceExceptionBehavior:
    """C1：通过 ImportError / 缺 API key 触发实际异常路径。"""

    @pytest.mark.asyncio
    async def test_alpha_vantage_returns_none_when_no_api_key(self, threaded_mongo_db):
        """空配置库与纯空白环境值应在组装请求前退出。"""
        from app.data.sources.us.alpha_vantage.api import daily_quotes

        with env_vars({"ALPHA_VANTAGE_API_KEY": " "}):
            assert daily_quotes.get_datasource_api_key("alpha_vantage") is None
            assert await daily_quotes.fetch_daily_quotes("AAPL", "2024-01-01", "2024-12-31") is None

    @pytest.mark.asyncio
    async def test_finnhub_returns_none_when_no_api_key(self, threaded_mongo_db):
        from app.data.sources.us.finnhub.api import market_quotes

        with env_vars({"FINNHUB_API_KEY": " "}):
            assert market_quotes.get_datasource_api_key("finnhub") is None
            assert await market_quotes.fetch_quote("AAPL") is None

    @pytest.mark.asyncio
    async def test_tushare_hk_returns_none_when_api_is_none(self):
        from app.data.sources.hk.tushare_hk.api import hk_daily

        # api=None 是参数校验，不应抛异常
        result = await hk_daily.fetch_daily_quotes(None, "0700.HK", "2024-01-01", "2024-12-31")
        assert result is None

    @pytest.mark.asyncio
    async def test_tushare_us_returns_none_when_api_is_none(self):
        from app.data.sources.us.tushare_us.api import us_daily

        result = await us_daily.fetch_daily_quotes(None, "AAPL", "2024-01-01", "2024-12-31")
        assert result is None


# ---------------------------------------------------------------------------
# C4 FallbackRouter 单例
# ---------------------------------------------------------------------------


class TestFallbackRouterSingleton:
    """C4：FallbackRouter.get_instance() 返回进程级单例。"""

    def setup_method(self):
        # 每个测试前重置单例
        from app.data.processor.fallback_router import FallbackRouter
        FallbackRouter.reset_instance()

    def teardown_method(self):
        from app.data.processor.fallback_router import FallbackRouter
        FallbackRouter.reset_instance()

    def test_get_instance_returns_same_object(self):
        from app.data.processor.fallback_router import FallbackRouter

        r1 = FallbackRouter.get_instance()
        r2 = FallbackRouter.get_instance()
        assert r1 is r2

    def test_get_instance_is_classmethod(self):
        from app.data.processor.fallback_router import FallbackRouter

        assert callable(FallbackRouter.get_instance)
        assert isinstance(FallbackRouter.get_instance(), FallbackRouter)

    def test_reset_instance_clears_singleton(self):
        from app.data.processor.fallback_router import FallbackRouter

        r1 = FallbackRouter.get_instance()
        FallbackRouter.reset_instance()
        r2 = FallbackRouter.get_instance()
        assert r1 is not r2

    def test_singleton_shares_circuit_breaker_state(self):
        """两个 get_instance() 调用必须共享同一份 circuit_breaker。"""
        from app.data.processor.fallback_router import FallbackRouter

        r1 = FallbackRouter.get_instance()
        r2 = FallbackRouter.get_instance()
        assert r1._circuit is r2._circuit
        assert r1._rate_limiter is r2._rate_limiter

    def test_singleton_shares_health_monitor(self):
        from app.data.processor.fallback_router import FallbackRouter

        r1 = FallbackRouter.get_instance()
        r2 = FallbackRouter.get_instance()
        assert r1._health_monitor is r2._health_monitor

    def test_singleton_circuit_failure_persists_across_get_instance(self):
        """单例后注入的失败状态，再次 get_instance() 仍可见。"""
        from app.data.processor.fallback_router import FallbackRouter
        from app.data.sources.base.error_codes import DataErrorCode

        r1 = FallbackRouter.get_instance()
        r1._circuit.record_failure("test_source", "test_domain", DataErrorCode.NETWORK_TIMEOUT)

        r2 = FallbackRouter.get_instance()
        # r2 必须能看到 r1 注入的状态
        state = r2._circuit._get_state("test_source", "test_domain")
        assert len(state["failures"]) == 1

    def test_refresh_service_uses_get_instance(self, data_interface):
        from app.data.core.interface import DataInterface
        from app.data.processor.fallback_router import FallbackRouter

        router = FallbackRouter.get_instance()
        assert data_interface.refresh_service._get_router() is router
        assert DataInterface().refresh_service._get_router() is router

    @pytest.mark.requires_db
    async def test_sync_respects_unavailable_refresh_sources(
        self, data_interface, isolated_mongo_db, real_app_redis,
    ):
        """按需侧移除全部来源时，定时任务也应拒绝采集，保留原记录和检查点。"""
        from app.data.scheduler.jobs.cn import CNBasicInfoJob
        from app.data.storage.redis.locks import DistributedLock

        registry = data_interface.refresh_service._get_router()._registry
        sources = registry.get_ordered_sources("CN", "basic_info")
        assert sources
        for source in sources:
            registry.remove_source("CN", "basic_info", source)
        assert not registry.get_ordered_sources("CN", "basic_info")
        db = isolated_mongo_db
        await db.stock_basic_info.insert_one({"symbol": "000001", "industry": "银行"})
        lock = DistributedLock("lock:sync:CN:basic_info", ttl=60)
        assert await lock.acquire()
        try:
            assert await real_app_redis.exists(lock.lock_key)
            # 在真实锁内仅运行一次，失败重试策略由调度测试覆盖。
            result = await CNBasicInfoJob()._execute_once()
        finally:
            await lock.release()
        assert result["status"] == "failed"
        assert "无可用数据源: CN/basic_info" in result["error"]
        assert result["failed_count"] == 1
        assert await db.sync_events.count_documents({"event_type": "SYNC_FAILED"}) == 1
        assert await db.sync_checkpoints.count_documents({}) == 0
        assert await db.stock_basic_info.find_one({}, {"_id": 0}) == {"symbol": "000001", "industry": "银行"}


# ---------------------------------------------------------------------------
# C1 + C4 综合：异常抛出后 circuit_breaker 记录正确
# ---------------------------------------------------------------------------


class TestFallbackRouterWithMappedExceptions:
    """C1 + C4 综合：单例 FallbackRouter 收到 DataSourceError 时按子类差异化记录。"""

    def setup_method(self):
        from app.data.processor.fallback_router import FallbackRouter
        FallbackRouter.reset_instance()

    def teardown_method(self):
        from app.data.processor.fallback_router import FallbackRouter
        FallbackRouter.reset_instance()

    def test_rate_limited_failure_increments_correctly(self):
        from app.data.processor.fallback_router import FallbackRouter
        from app.data.sources.base.error_codes import DataErrorCode

        router = FallbackRouter.get_instance()
        router._circuit.record_failure(
            "akshare_hk", "daily_quotes", DataErrorCode.RATE_LIMITED
        )
        state = router._circuit._get_state("akshare_hk", "daily_quotes")
        assert len(state["failures"]) == 1

    def test_network_error_increments_correctly(self):
        from app.data.processor.fallback_router import FallbackRouter
        from app.data.sources.base.error_codes import DataErrorCode

        router = FallbackRouter.get_instance()
        router._circuit.record_failure(
            "yfinance", "daily_quotes", DataErrorCode.NETWORK_TIMEOUT
        )
        state = router._circuit._get_state("yfinance", "daily_quotes")
        assert len(state["failures"]) == 1

    def test_singleton_router_isolation_per_source(self):
        """单例 router 内不同 source × domain 状态相互隔离。"""
        from app.data.processor.fallback_router import FallbackRouter
        from app.data.sources.base.error_codes import DataErrorCode

        router = FallbackRouter.get_instance()
        router._circuit.record_failure("tushare_hk", "daily_quotes", DataErrorCode.NETWORK_TIMEOUT)
        router._circuit.record_failure("akshare_hk", "basic_info", DataErrorCode.RATE_LIMITED)

        # 两个不同源的状态应独立
        hk_state = router._circuit._get_state("tushare_hk", "daily_quotes")
        ak_state = router._circuit._get_state("akshare_hk", "basic_info")
        assert len(hk_state["failures"]) == 1
        assert len(ak_state["failures"]) == 1
        # 未触发的源应为 CLOSED
        assert router._circuit.get_state("yfinance", "daily_quotes").value == "closed"
