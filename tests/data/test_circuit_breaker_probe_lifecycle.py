"""半开探测令牌生命周期：取消清理、豁免分支不误清别人的探测。

背景：fetch_source 的探测请求被外层 wait_for（refresh_service 30s /
prefetch 60s）取消时，CancelledError 是 BaseException 子类、不进
except Exception，熔断器收不到回调。若探测标记（_probe_granted /
_half_open_probing）残留，熔断器对该 key 永久失效——跨冷却周期不自愈。

令牌语义：探测标记只由发出那次探测的调用链（持有 acquire_permission
发放的令牌）清理；更早发出、晚到的旧请求（令牌 0，Closed 态放行）返回
豁免类结果不得误清在途探测。
"""

import asyncio
import time

import pytest

from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.monitoring.source_health import SourceHealthMonitor
from app.data.processor.circuit_breaker import FAILURE_THRESHOLD, CircuitBreaker
from app.data.processor.fallback_router import FallbackRouter
from app.data.schema.base.enums import CircuitState, SupportLevel
from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import RateLimitedError

MARKET = "CN"
SRC, DOM = "probesrc1", "daily_quotes"
KEY = (SRC, DOM, MARKET)


def _state(cb: CircuitBreaker) -> str:
    s = cb.get_state(SRC, domain=DOM, market=MARKET)
    return s.value if hasattr(s, "value") else s


def _trip(cb: CircuitBreaker) -> None:
    for _ in range(FAILURE_THRESHOLD):
        cb.record_failure(SRC, domain=DOM, market=MARKET)


def _force_cooldown_elapsed(cb: CircuitBreaker) -> None:
    cb._states[KEY]["opened_at"] = time.time() - 10**6


def _raising_fetch(exc):
    async def _fetch(provider):
        raise exc
    return _fetch


class _ProbeRouter(FallbackRouter):
    """覆写外部依赖获取：探测生命周期在真实 Provider 被使用前即可驱动。"""

    async def _get_provider_adapter(self, market, source_name):
        return object(), object()


def _make_router() -> _ProbeRouter:
    registry = CapabilityRegistry()
    registry.register(MARKET, DOM, SRC, SupportLevel.FULL)
    # retry_max_retries=0：跳过重试退避睡眠，探测生命周期测试不等待真实 backoff
    return _ProbeRouter(registry, PriorityConfig(), retry_max_retries=0)


@pytest.fixture(autouse=True)
def _clean_health_monitor():
    """清掉本文件写入健康监控单例的探针 key，避免污染其他测试。"""
    yield
    mon = SourceHealthMonitor()
    mon._stats.pop(f"{MARKET}:{SRC}:{DOM}", None)
    mon._events.pop(f"{MARKET}:{SRC}:{DOM}", None)


class TestCancelledProbeCleanup:
    """C-F2：半开探测被外层超时取消 → finally 清理 → 熔断器可恢复。"""

    @pytest.mark.asyncio
    async def test_timeout_cancels_probe_and_breaker_recovers(self):
        router = _make_router()
        cb = router._circuit
        for _ in range(FAILURE_THRESHOLD):
            status, _, _ = await router.fetch_source(
                MARKET, DOM, SRC,
                _raising_fetch(RateLimitedError(SRC, DOM)),
                symbol="000001",
            )
            assert status == "failed"
        assert _state(cb) == CircuitState.OPEN.value
        _force_cooldown_elapsed(cb)

        # 半开探测被外层 wait_for 超时取消（慢源 + 重试退避的形态）：
        # 取消必须如实向上抛（wait_for 转成 TimeoutError）
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                router.fetch_source(MARKET, DOM, SRC,
                                    _slow_fetch(30.0), symbol="000001"),
                timeout=0.1,
            )

        # 取消后探测标记必须已清理：新探测可被授予（而非永久卡死）
        token = cb.acquire_permission(SRC, domain=DOM, market=MARKET)
        assert token is not None and token > 0
        assert _state(cb) == CircuitState.HALF_OPEN.value

        # 新探测成功 → 熔断器关闭（跨冷却周期自愈路径完整）
        cb.record_success(SRC, domain=DOM, market=MARKET)
        assert _state(cb) == CircuitState.CLOSED.value

    @pytest.mark.asyncio
    async def test_cancelled_error_propagates_not_swallowed(self):
        """raw_fetch 内部抛 CancelledError（真实取消在 await 点的等价形态）：

        fetch_source 清理探测标记后必须把取消原样抛出，不得吞掉。"""
        router = _make_router()
        cb = router._circuit
        _trip(cb)
        _force_cooldown_elapsed(cb)

        async def _cancelled_fetch(provider):
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await router.fetch_source(MARKET, DOM, SRC, _cancelled_fetch,
                                      symbol="000001")

        assert KEY not in cb._probe_granted
        assert KEY not in cb._half_open_probing


def _slow_fetch(delay: float):
    async def _fetch(provider):
        await asyncio.sleep(delay)
        return None
    return _fetch


class TestProbeTokenOwnership:
    """C-F9：探测标记只由持有令牌的调用链清理。"""

    def _granted_probe(self) -> tuple:
        cb = CircuitBreaker()
        _trip(cb)
        _force_cooldown_elapsed(cb)
        token = cb.acquire_permission(SRC, domain=DOM, market=MARKET)
        assert token is not None and token > 0
        return cb, token

    def test_non_probe_exempt_result_keeps_probe(self):
        """更早发出的请求（令牌 0）返回豁免结果：不得清掉在途探测。"""
        cb, token = self._granted_probe()
        cb.record_failure(
            SRC, domain=DOM, market=MARKET,
            error_code=DataErrorCode.EMPTY_RESULT, probe_token=0,
        )
        # 探测仍在途：其他请求被拒绝，不因误清而放出第二个探测
        assert cb.acquire_permission(SRC, domain=DOM, market=MARKET) is None

        # 探测自身返回豁免结果（令牌匹配）：标记清理、保持半开
        cb.record_failure(
            SRC, domain=DOM, market=MARKET,
            error_code=DataErrorCode.EMPTY_RESULT, probe_token=token,
        )
        assert KEY not in cb._probe_granted
        assert _state(cb) == CircuitState.HALF_OPEN.value
        nxt = cb.acquire_permission(SRC, domain=DOM, market=MARKET)
        assert nxt is not None and nxt > 0  # 新探测

    def test_clear_probe_clears_both_marks(self):
        """clear_probe 同时清 _half_open_probing（否则「在途」判定多挂 60s）。"""
        cb, _ = self._granted_probe()
        cb.clear_probe(SRC, domain=DOM, market=MARKET)
        assert KEY not in cb._probe_granted
        assert KEY not in cb._half_open_probing
        nxt = cb.acquire_permission(SRC, domain=DOM, market=MARKET)
        assert nxt is not None and nxt > 0

    def test_stale_token_noops_after_probe_rotation(self):
        """探测超时轮换后，旧令牌的 clear / 豁免回调不得影响新探测。"""
        cb, old_token = self._granted_probe()
        # 探测挂起超过 60s → 允许新探测（令牌轮换）
        cb._half_open_probing[KEY] = time.time() - 61.0
        new_token = cb.acquire_permission(SRC, domain=DOM, market=MARKET)
        assert new_token is not None and new_token != old_token

        cb.clear_probe(SRC, domain=DOM, market=MARKET, probe_token=old_token)
        assert cb._probe_granted.get(KEY) == new_token  # 新探测未受影响

        cb.record_failure(
            SRC, domain=DOM, market=MARKET,
            error_code=DataErrorCode.EMPTY_RESULT, probe_token=old_token,
        )
        assert cb._probe_granted.get(KEY) == new_token

    def test_closed_state_returns_zero_token(self):
        """Closed 态常规放行返回 0（无探测义务）。"""
        cb = CircuitBreaker()
        assert cb.acquire_permission(SRC, domain=DOM, market=MARKET) == 0
