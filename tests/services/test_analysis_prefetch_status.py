"""分析前数据刷新状态快照与历史时点预拉取：逐域状态/降级域/错误，真实数据类（无 mock）。"""

import asyncio
from datetime import datetime
from uuid import uuid4

import pytest

from app.core.async_utils import get_main_loop, set_main_loop
from app.data.core.domain import DataDomain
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


def test_empty_exception_or_no_domains_does_not_report_success():
    """线程桥超时的错误文本可能为空，此时不能生成完成快照。"""
    for result in (None, RefreshResult(symbol="300750", market="CN")):
        snap = summarize_prefetch_result(result, error=str(TimeoutError()))
        assert snap["status"] == "failed"
        assert snap["error"]
    result = RefreshResult(symbol="300750", market="CN", domains={
        "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="timeout"),
        "news": DomainRefreshResult(domain="news", status="failed"),
    })
    snap = summarize_prefetch_result(result)
    assert snap["status"] == "failed"
    assert set(snap["degraded_domains"]) == {"news", "daily_quotes"}


@pytest.mark.requires_db
@pytest.mark.parametrize("as_of", ["2025-01-15", None], ids=["historical", "current"])
async def test_prefetch_passes_as_of_to_refresh(as_of, real_mongo_db, real_app_redis):
    """工作线程调用真实预取。持锁避免出网，历史基础资料应在尝试加锁之前跳过。"""
    from app.data.storage.redis.client import reset_client
    from app.data.storage.redis.locks import DistributedLock

    symbol = f"TESTPREFETCH{uuid4().hex}"
    locks = []
    previous = get_main_loop()
    reset_client()
    set_main_loop(asyncio.get_running_loop())
    try:
        for domain in DataDomain:
            lock = DistributedLock(f"lock:CN:{domain.value}:{symbol}", ttl=90)
            assert await lock.acquire()
            locks.append(lock)
        assert await real_app_redis.get(f"lock:CN:basic_info:{symbol}") is not None
        statuses, result = await asyncio.to_thread(
            PrefetchMixin()._prefetch_stock_data,
            "CN", symbol, include_details=True, as_of=as_of,
        )
        assert isinstance(result, RefreshResult)
        assert result.market == "CN" and result.symbol == symbol
        assert statuses["daily_quotes"] == statuses["basic_info"] == "skipped"
        assert "index_quotes" not in statuses
        reason = result.domains["basic_info"].error
        if as_of:
            assert "as_of" in reason
        else:
            assert "另一刷新正在进行" in reason
        assert await real_app_redis.get(f"lock:CN:daily_quotes:{symbol}") is not None
    finally:
        set_main_loop(previous)
        for lock in locks:
            await lock.release()
        reset_client()


def test_resolve_prefetch_as_of_from_analysis_date():
    from app.models.analysis import AnalysisParameters, SingleAnalysisRequest
    from app.services.analysis.executor import _resolve_prefetch_as_of

    params = AnalysisParameters(analysis_date=datetime(2025, 1, 15, 10, 30))
    req = SingleAnalysisRequest(symbol="300750", parameters=params)
    assert _resolve_prefetch_as_of(req) == "2025-01-15"
    # 兼容旧数据中的纯日期串，非法日期不能回落到今天。
    legacy = params.model_copy(update={"analysis_date": "2025-01-15"})
    assert _resolve_prefetch_as_of(req.model_copy(update={"parameters": legacy})) == "2025-01-15"
    invalid = params.model_copy(update={"analysis_date": "2025-02-31"})
    with pytest.raises(ValueError):
        _resolve_prefetch_as_of(req.model_copy(update={"parameters": invalid}))
    assert _resolve_prefetch_as_of(SingleAnalysisRequest(symbol="300750")) is None
    assert _resolve_prefetch_as_of(req.model_copy(update={"parameters": AnalysisParameters()})) is None
