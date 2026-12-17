"""分析前数据刷新状态快照与历史时点预拉取：逐域状态/降级域/错误，真实数据类（无 mock）。"""

from datetime import datetime
from types import SimpleNamespace

from app.data.core.interface import DataInterface
from app.data.core.result import DomainRefreshResult, RefreshResult
from app.services.analysis.prefetch import PrefetchMixin, summarize_prefetch_result


def _result():
    return RefreshResult(
        status="partial",
        symbol="000001",
        market="CN",
        domains={
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="refreshed", record_count=10),
            "financial_data": DomainRefreshResult(domain="financial_data", status="fresh", record_count=5),
            "news": DomainRefreshResult(domain="news", status="failed", error="upstream down"),
            "money_flow": DomainRefreshResult(domain="money_flow", status="timeout"),
            "margin_trading": DomainRefreshResult(domain="margin_trading", status="no_data"),
        },
    )


def test_summarize_completed_with_degraded_domains():
    snap = summarize_prefetch_result(_result(), enabled=True)
    assert snap["status"] == "completed" and snap["enabled"] is True
    assert snap["domains"]["daily_quotes"] == {"status": "refreshed", "record_count": 10, "error": None}
    assert snap["domains"]["news"]["error"] == "upstream down"
    assert set(snap["degraded_domains"]) == {"news", "money_flow", "margin_trading"}
    assert snap["checked_at"]


def test_summarize_disabled_and_error():
    snap = summarize_prefetch_result(None, enabled=False)
    assert snap["status"] == "skipped" and snap["domains"] == {} and snap["degraded_domains"] == []

    failed = summarize_prefetch_result(None, enabled=True, error="boom")
    assert failed["status"] == "failed" and failed["error"] == "boom"


class _RecordingDataInterface(DataInterface):
    """可观察的 DataInterface 实现：记录 refresh 调用参数并返回真实 RefreshResult。"""

    def __init__(self):
        self.calls = []

    async def refresh(self, market, symbol, **kwargs):
        self.calls.append({"market": market, "symbol": symbol, **kwargs})
        return RefreshResult(status="success", symbol=symbol, market=market)


def test_prefetch_passes_as_of_to_refresh():
    from app.data.core import interface as interface_mod

    original = interface_mod._instance
    recording = _RecordingDataInterface()
    interface_mod._instance = recording
    try:
        statuses, result = PrefetchMixin()._prefetch_stock_data(
            "CN", "000001", include_details=True, as_of="2026-01-15"
        )
    finally:
        interface_mod._instance = original

    assert isinstance(result, RefreshResult)
    assert statuses == {}
    assert len(recording.calls) == 1
    call = recording.calls[0]
    assert call["market"] == "CN" and call["symbol"] == "000001"
    assert call["as_of"] == "2026-01-15"
    assert call["domains"] is None and call["force"] is False and call["timeout"] == 60


def test_prefetch_without_as_of_keeps_default_none():
    from app.data.core import interface as interface_mod

    original = interface_mod._instance
    recording = _RecordingDataInterface()
    interface_mod._instance = recording
    try:
        statuses = PrefetchMixin()._prefetch_stock_data("CN", "000001")
    finally:
        interface_mod._instance = original

    assert statuses == {}
    assert len(recording.calls) == 1
    assert recording.calls[0]["as_of"] is None


def test_resolve_prefetch_as_of_from_analysis_date():
    from app.services.analysis.executor import _resolve_prefetch_as_of

    req_dt = SimpleNamespace(
        parameters=SimpleNamespace(analysis_date=datetime(2026, 1, 15, 10, 30))
    )
    assert _resolve_prefetch_as_of(req_dt) == "2026-01-15"

    req_str = SimpleNamespace(parameters=SimpleNamespace(analysis_date="2026-01-15"))
    assert _resolve_prefetch_as_of(req_str) == "2026-01-15"

    assert _resolve_prefetch_as_of(SimpleNamespace(parameters=None)) is None
    assert _resolve_prefetch_as_of(
        SimpleNamespace(parameters=SimpleNamespace(analysis_date=None))
    ) is None
