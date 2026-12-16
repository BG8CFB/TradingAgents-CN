"""分析前数据刷新状态快照：逐域状态/降级域/错误，真实数据类（无 mock）。"""

from app.data.core.result import DomainRefreshResult, RefreshResult
from app.services.analysis.prefetch import summarize_prefetch_result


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
