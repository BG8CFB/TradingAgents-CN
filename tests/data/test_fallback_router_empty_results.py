"""空结果的熔断与健康监控口径：逐标的豁免、全市场批量计失败。

背景（契约 2）：空结果分两种——
- 逐标的请求返回空：稀疏域（两融/龙虎榜/大宗…）业务常态，不是源故障，
  豁免熔断、健康监控单独计 no_data；
- 全市场批量（symbol="__all__"）返回空：整批为空更可能是源坏了，照常计失败。

设计原则：不使用 unittest.mock。通过子类覆写 _get_provider_adapter /
_fetch_raw 提供最小内联实现（空结果分支在真实 Provider 被使用前返回），
熔断器、限流器、健康监控全部走真实实例。
"""

import pandas as pd
import pytest

from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.monitoring.source_health import SourceHealthMonitor
from app.data.processor.fallback_router import FallbackRouter
from app.data.schema.base.enums import CircuitState, SupportLevel
from app.data.sources.base.exceptions import (
    DataNotFoundError,
    EmptyResultError,
    RateLimitedError,
    SymbolNotFoundError,
)

MARKET = "CN"
SRC1, SRC2 = "probeemptysrc1", "probeemptysrc2"  # 假源名：无元数据配置，限流直接放行
ALL_SOURCES = (SRC1, SRC2)


class _ProbeRouter(FallbackRouter):
    """覆写外部依赖获取：空结果分支在真实 Provider/Adapter 被使用前返回。"""

    async def _get_provider_adapter(self, market, source_name):
        return object(), object()

    async def _fetch_raw(self, provider, domain, symbol, start, end,
                         exchange="SSE", market=""):
        return pd.DataFrame()  # 恒空：驱动 fetch() 的空结果聚合路径


def _make_router() -> _ProbeRouter:
    registry = CapabilityRegistry()
    for s in ALL_SOURCES:
        registry.register(MARKET, "margin_trading", s, SupportLevel.FULL)
        registry.register(MARKET, "daily_quotes", s, SupportLevel.FULL)
        registry.register(MARKET, "basic_info", s, SupportLevel.FULL)
        registry.register(MARKET, "market_quotes", s, SupportLevel.FULL)
    return _ProbeRouter(registry, PriorityConfig())


async def _empty_fetch(provider):
    return pd.DataFrame()


def _raising_fetch(exc):
    async def _fetch(provider):
        raise exc
    return _fetch


@pytest.fixture(autouse=True)
def _clean_health_monitor():
    """清掉本文件写入健康监控单例的探针 key，避免污染其他测试。"""
    yield
    mon = SourceHealthMonitor()
    for key in list(mon._stats):
        if any(f":{s}:" in key for s in ALL_SOURCES):
            mon._stats.pop(key, None)
            mon._events.pop(key, None)


def _circuit_state(router, domain, source=SRC1) -> str:
    s = router._circuit.get_state(source, domain=domain, market=MARKET)
    return s.value if hasattr(s, "value") else s


def _health(router, domain, source=SRC1):
    return router._health_monitor.get_health(MARKET, source, domain)


class TestPerSymbolEmptyResults:
    """逐标的空结果：no_data 状态 + 熔断豁免 + 健康单独计数。"""

    @pytest.mark.asyncio
    async def test_empty_dataframe_exempts_circuit(self):
        router = _make_router()
        for _ in range(6):
            status, records, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1, _empty_fetch, symbol="000001")
            assert status == "no_data"
            assert records == []
        assert _circuit_state(router, "margin_trading") == CircuitState.CLOSED.value
        h = _health(router, "margin_trading")
        assert h["no_data_count"] == 6
        assert h["failure_count"] == 0
        assert h["success_count"] == 0  # 不计成功也不计失败

    @pytest.mark.asyncio
    async def test_empty_result_error_exempts_circuit(self):
        router = _make_router()
        for _ in range(6):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1,
                _raising_fetch(EmptyResultError(SRC1, "margin_trading")),
                symbol="000001")
            assert status == "no_data"
        assert _circuit_state(router, "margin_trading") == CircuitState.CLOSED.value
        assert _health(router, "margin_trading")["no_data_count"] == 6

    @pytest.mark.asyncio
    async def test_symbol_not_found_exempts_circuit(self):
        router = _make_router()
        for _ in range(6):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1,
                _raising_fetch(SymbolNotFoundError(SRC1, "999999")),
                symbol="999999")
            assert status == "no_data"
        assert _circuit_state(router, "margin_trading") == CircuitState.CLOSED.value
        assert _health(router, "margin_trading")["no_data_count"] == 6


class TestBatchEmptyResults:
    """全市场批量空结果：按源故障计（熔断 + 健康失败计数）。"""

    @pytest.mark.asyncio
    async def test_batch_empty_dataframe_trips_circuit(self):
        router = _make_router()
        for _ in range(3):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1, _empty_fetch, symbol="__all__")
            assert status == "failed"
        assert _circuit_state(router, "margin_trading") == CircuitState.OPEN.value
        h = _health(router, "margin_trading")
        assert h["failure_count"] == 3
        assert h["no_data_count"] == 0

    @pytest.mark.asyncio
    async def test_batch_empty_result_error_trips_circuit(self):
        router = _make_router()
        for _ in range(3):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1,
                _raising_fetch(EmptyResultError(SRC1, "margin_trading")),
                symbol="__all__")
            assert status == "failed"
        assert _circuit_state(router, "margin_trading") == CircuitState.OPEN.value


class TestNonMigratedEmptyCodeStillFails:
    """未迁移到 EmptyResultError 的 DataNotFoundError（吞故障的兜底）照常计失败。"""

    @pytest.mark.asyncio
    async def test_bare_data_not_found_trips_circuit(self):
        router = _make_router()
        for _ in range(3):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1,
                _raising_fetch(DataNotFoundError(SRC1, "margin_trading", "所有策略链失败")),
                symbol="000001")
            assert status == "failed"
        assert _circuit_state(router, "margin_trading") == CircuitState.OPEN.value

    @pytest.mark.asyncio
    async def test_real_errors_still_trip(self):
        router = _make_router()
        for _ in range(3):
            status, _, _ = await router.fetch_source(
                MARKET, "margin_trading", SRC1,
                _raising_fetch(RateLimitedError(SRC1, "margin_trading")),
                symbol="000001")
            assert status == "failed"
        assert _circuit_state(router, "margin_trading") == CircuitState.OPEN.value
        assert _health(router, "margin_trading")["failure_count"] == 3


class TestFetchAggregation:
    """fetch() 对空结果的聚合：全部源空 → no_data；批量空 → 普通失败。"""

    @pytest.mark.asyncio
    async def test_all_sources_empty_marks_no_data(self):
        router = _make_router()
        result = await router.fetch(MARKET, "daily_quotes", "000001")
        assert result.success is False
        assert result.no_data is True
        assert "无数据" in result.error
        # 逐标的空不熔断：两源仍 Closed
        assert _circuit_state(router, "daily_quotes", SRC1) == CircuitState.CLOSED.value
        assert _circuit_state(router, "daily_quotes", SRC2) == CircuitState.CLOSED.value

    @pytest.mark.asyncio
    async def test_batch_all_sources_empty_is_failure_not_no_data(self):
        router = _make_router()
        result = await router.fetch(MARKET, "daily_quotes", "__all__")
        assert result.success is False
        assert result.no_data is False
        assert "失败" in result.error
        # 批量空照常熔断（每源 1 次失败，未达阈值 3，状态仍 Closed）
        assert _circuit_state(router, "daily_quotes", SRC1) == CircuitState.CLOSED.value


class TestSymbolIndependentDomains:
    """快照/列表域（basic_info / market_quotes）不参与逐标的豁免。

    这些域不区分标的：单股刷新路径传进来的 symbol 只是触发者，空结果是
    「整个快照为空」（源故障 / 上游异常），不是「该标的无数据」——按失败
    计熔断与健康，前端不再看到「该标的暂无数据」的假象。
    """

    @pytest.mark.asyncio
    async def test_basic_info_empty_counts_as_failure(self):
        router = _make_router()
        status, _, _ = await router.fetch_source(
            MARKET, "basic_info", SRC1, _empty_fetch, symbol="000001")
        assert status == "failed"
        h = _health(router, "basic_info")
        assert h["failure_count"] == 1
        assert h["no_data_count"] == 0

    @pytest.mark.asyncio
    async def test_market_quotes_empty_counts_as_failure(self):
        router = _make_router()
        status, _, _ = await router.fetch_source(
            MARKET, "market_quotes", SRC1, _empty_fetch, symbol="000001")
        assert status == "failed"
        h = _health(router, "market_quotes")
        assert h["failure_count"] == 1
        assert h["no_data_count"] == 0

    @pytest.mark.asyncio
    async def test_snapshot_domain_empty_eventually_trips(self):
        """连续空快照照常熔断（不被逐标的豁免挡住）。"""
        router = _make_router()
        for _ in range(3):
            status, _, _ = await router.fetch_source(
                MARKET, "basic_info", SRC1, _empty_fetch, symbol="000001")
            assert status == "failed"
        assert _circuit_state(router, "basic_info") == CircuitState.OPEN.value


class TestNoneSymbolNormalization:
    """symbol=None 归一为 "__all__"：批量口径 + provider 不收到 [None]。"""

    @pytest.mark.asyncio
    async def test_none_symbol_empty_counts_as_batch_failure(self):
        router = _make_router()
        status, _, _ = await router.fetch_source(
            MARKET, "dragon_tiger", SRC1, _empty_fetch, symbol=None)
        assert status == "failed"
        h = _health(router, "dragon_tiger")
        assert h["failure_count"] == 1
        assert h["no_data_count"] == 0

    @pytest.mark.asyncio
    async def test_pseudo_symbol_empty_counts_as_batch_failure(self):
        """伪代码（基础信息同步用 "__calendar__" 取交易日历）与 None 同口径：
        整份为空按批量失败计，不按逐标的豁免。"""
        router = _make_router()
        status, _, _ = await router.fetch_source(
            MARKET, "trade_calendar", SRC1, _empty_fetch, symbol="__calendar__")
        assert status == "failed"
        h = _health(router, "trade_calendar")
        assert h["failure_count"] == 1
        assert h["no_data_count"] == 0

    @pytest.mark.asyncio
    async def test_market_quotes_none_symbol_passes_none_to_provider(self):
        """fetch(symbol=None)：market_quotes 收到 None（全市场），不是 [None]。"""
        import pandas as pd

        captured = {}

        class _QuoteProvider:
            market = MARKET
            name = "probequoteprovider"

            async def get_market_quotes(self, symbols):
                captured["symbols"] = symbols
                return pd.DataFrame()

        class _ProviderRouter(FallbackRouter):
            # 直接继承 FallbackRouter：_ProbeRouter 覆写了 _fetch_raw（恒空），
            # 会绕过 provider 调用
            async def _get_provider_adapter(self, market, source_name):
                return _QuoteProvider(), object()

        registry = CapabilityRegistry()
        registry.register(MARKET, "market_quotes", SRC1, SupportLevel.FULL)
        router = _ProviderRouter(registry, PriorityConfig())

        result = await router.fetch(MARKET, "market_quotes", None)
        assert captured["symbols"] is None
        assert result.success is False
        assert result.no_data is False  # 批量空是失败，不是业务性无数据
