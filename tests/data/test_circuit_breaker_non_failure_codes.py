"""熔断器：业务性「空结果」不得触发熔断（守卫用例）。

背景：逐标的遍历的域（两融 / 龙虎榜 / 资金流 / 大宗）天然只有部分标的有数据。
若把空结果也计入失败，连续 FAILURE_THRESHOLD 次空结果就会打开熔断 →
同域后续标的被整体短路 —— 现象是「SYNC_SUCCESS 但只入库标的表开头几百只」，
库里表现为整段日期空白 / 不连续。

修法（两处，缺一不可）：
  ① circuit_breaker.record_failure 对 _NON_FAILURE_CODES 提前 return（不计失败），
     同时清掉半开探测标记（探测返回无结论结果时保持半开等下一次探测）；
  ② fallback_router 对逐标的空结果走 record_failure(EMPTY_RESULT) 豁免路径
     （行为见 tests/data/test_fallback_router_empty_results.py）。
"""

import time

from app.data.processor.circuit_breaker import FAILURE_THRESHOLD, CircuitBreaker
from app.data.schema.base.enums import CircuitState
from app.data.sources.base.error_codes import DataErrorCode

SRC, DOM, MK = "tushare", "margin_trading", "CN"
KEY = (SRC, DOM, MK)


def _state(cb: CircuitBreaker, src: str = SRC, dom: str = DOM) -> str:
    s = cb.get_state(src, domain=dom, market=MK)
    return s.value if hasattr(s, "value") else s


def _force_cooldown_elapsed(cb: CircuitBreaker) -> None:
    """把 opened_at 回拨到很久以前，模拟冷却已到期（纯内存状态操作）。"""
    cb._states[KEY]["opened_at"] = time.time() - 10**6


class TestNonFailureCodesDoNotTrip:
    def test_empty_result_never_trips(self):
        cb = CircuitBreaker()
        for _ in range(FAILURE_THRESHOLD * 5):
            cb.record_failure(
                SRC, domain=DOM, market=MK,
                error_code=DataErrorCode.EMPTY_RESULT,
            )
        assert _state(cb) == CircuitState.CLOSED.value

    def test_symbol_not_found_and_not_supported_never_trip(self):
        cb = CircuitBreaker()
        for code in (DataErrorCode.SYMBOL_NOT_FOUND, DataErrorCode.NOT_SUPPORTED):
            for _ in range(FAILURE_THRESHOLD * 3):
                cb.record_failure(
                    SRC, domain="dragon_tiger", market=MK, error_code=code
                )
        assert _state(cb, dom="dragon_tiger") == CircuitState.CLOSED.value

    def test_empty_results_do_not_accumulate(self):
        """空结果不能「垫」出熔断：灌一堆空结果后，再来不足阈值的真错仍不该熔断。"""
        cb = CircuitBreaker()
        for _ in range(10):
            cb.record_failure(
                SRC, domain="money_flow", market=MK,
                error_code=DataErrorCode.EMPTY_RESULT,
            )
        for _ in range(FAILURE_THRESHOLD - 1):
            cb.record_failure(
                SRC, domain="money_flow", market=MK,
                error_code=DataErrorCode.NETWORK_TIMEOUT,
            )
        assert _state(cb, dom="money_flow") == CircuitState.CLOSED.value

    def test_real_errors_still_trip(self):
        """真错必须照旧熔断 —— 豁免不能把熔断器废掉。"""
        cb = CircuitBreaker()
        for _ in range(FAILURE_THRESHOLD):
            cb.record_failure(
                SRC, domain="daily_quotes", market=MK,
                error_code=DataErrorCode.NETWORK_TIMEOUT,
            )
        assert _state(cb, dom="daily_quotes") == CircuitState.OPEN.value


class TestHalfOpenProbeLifecycle:
    """半开探测遇到豁免类（空）结果时的生命周期守卫。

    空结果对半开探测是「无结论」：必须清掉探测标记、保持半开等下一次探测。
    若标记残留，is_open() 恒返回 False —— 熔断器被永久禁用（探针复现：
    reset 后重新 trip 到 open，is_open 仍放行）。
    """

    def _open_then_cooldown(self) -> CircuitBreaker:
        cb = CircuitBreaker()
        for _ in range(FAILURE_THRESHOLD):
            cb.record_failure(
                SRC, domain=DOM, market=MK,
                error_code=DataErrorCode.NETWORK_TIMEOUT,
            )
        assert _state(cb) == CircuitState.OPEN.value
        _force_cooldown_elapsed(cb)
        assert cb.is_open(SRC, domain=DOM, market=MK) is False  # 授予探测
        assert _state(cb) == CircuitState.HALF_OPEN.value
        return cb

    def test_empty_probe_clears_marks_and_stays_half_open(self):
        cb = self._open_then_cooldown()
        cb.record_failure(SRC, domain=DOM, market=MK,
                          error_code=DataErrorCode.EMPTY_RESULT)
        # 保持半开；探测标记必须清掉（无结论 ≠ 探测仍在途）
        assert _state(cb) == CircuitState.HALF_OPEN.value
        assert KEY not in cb._probe_granted
        assert KEY not in cb._half_open_probing

    def test_empty_probe_cycle_then_real_failure_trips_again(self):
        """空结果探测循环后，真错误仍能立即恢复熔断（半开语义未被破坏）。"""
        cb = self._open_then_cooldown()
        for _ in range(3):
            cb.record_failure(SRC, domain=DOM, market=MK,
                              error_code=DataErrorCode.EMPTY_RESULT)
            assert _state(cb) == CircuitState.HALF_OPEN.value
            # 标记已清 → 下一轮 is_open 是「授予新探测」而非残留许可短路
            assert cb.is_open(SRC, domain=DOM, market=MK) is False
        cb.record_failure(SRC, domain=DOM, market=MK,
                          error_code=DataErrorCode.NETWORK_TIMEOUT)
        assert _state(cb) == CircuitState.OPEN.value

    def test_reset_clears_probe_marks(self):
        """reset 必须清探测标记：否则 reset 后重新 trip，is_open 仍恒放行。"""
        cb = self._open_then_cooldown()  # 此刻 _probe_granted = True
        cb.reset(SRC, domain=DOM, market=MK)
        assert _state(cb) == CircuitState.CLOSED.value
        assert KEY not in cb._probe_granted
        assert KEY not in cb._half_open_probing

        for _ in range(FAILURE_THRESHOLD):
            cb.record_failure(SRC, domain=DOM, market=MK,
                              error_code=DataErrorCode.NETWORK_TIMEOUT)
        assert _state(cb) == CircuitState.OPEN.value
        assert cb.is_open(SRC, domain=DOM, market=MK) is True

    def test_trip_from_closed_clears_stale_probe_marks(self):
        """CLOSED 态下跳闸也不得残留探测许可（防止 is_open 恒 False）。"""
        cb = self._open_then_cooldown()
        cb.record_success(SRC, domain=DOM, market=MK)  # 关闭
        assert _state(cb) == CircuitState.CLOSED.value
        for _ in range(FAILURE_THRESHOLD):
            cb.record_failure(SRC, domain=DOM, market=MK,
                              error_code=DataErrorCode.CONNECTION_ERROR)
        assert _state(cb) == CircuitState.OPEN.value
        assert cb.is_open(SRC, domain=DOM, market=MK) is True
