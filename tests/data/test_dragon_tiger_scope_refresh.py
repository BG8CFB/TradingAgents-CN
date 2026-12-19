"""龙虎榜与大宗交易单股刷新契约测试：写入前复核与空窗口缓存命中。

纯函数用例直接调用 ``_validate_single_event_rows``；集成用例使用真实
MongoDB / Redis，直接预置已确认空的窗口条目验证刷新返回 ``no_data``
且不写检查点。不发起外部网络请求。
"""

import copy

import pytest

from app.data.core.interface import DataInterface
from app.data.core.refresh_service import (
    DataRefreshService,
    _cooldown_cache,
    _event_empty_windows,
    _validate_single_event_rows,
)
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.storage.mongo.collections import get_collection_name

SYMBOL = "000001"
START = "2024-02-01"
END = "2024-03-01"


def _row(symbol: str = SYMBOL, trade_date: str = "2024-02-15", **extra) -> dict:
    row = {"symbol": symbol, "trade_date": trade_date, "reason": "涨幅偏离值达7%"}
    row.update(extra)
    return row


def test_accepts_valid_rows_and_keeps_input_untouched():
    rows = [
        _row(trade_date=START),
        _row(trade_date="2024-02-29", market="CN"),
        _row(trade_date=END),
        _row(trade_date="2024-02-29", reason="连续三个交易日涨幅偏离值累计达20%"),
        _row(trade_date="2024-02-15", meta={"tags": ["a", "b"]}),
    ]
    before = copy.deepcopy(rows)

    assert _validate_single_event_rows(rows, SYMBOL, START, END) is None
    assert rows == before


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param([], id="empty-list"),
        pytest.param([None], id="none-row"),
        pytest.param(["000001"], id="non-dict-row"),
        pytest.param([{"symbol": SYMBOL}], id="missing-trade-date"),
        pytest.param([_row(symbol="600000")], id="other-symbol"),
        pytest.param([_row(symbol="000001.SZ")], id="symbol-with-suffix"),
        pytest.param([_row(symbol=1)], id="symbol-not-str"),
        pytest.param([_row(market="HK")], id="market-hk"),
        pytest.param([_row(market="US")], id="market-us"),
        pytest.param([_row(market="cn")], id="market-lowercase"),
        pytest.param([_row(trade_date="2024-02-30")], id="invalid-calendar-date"),
        pytest.param([_row(trade_date="2024-2-29")], id="non-iso-format"),
        pytest.param([_row(trade_date="20240229")], id="compact-format"),
        pytest.param(
            [_row(trade_date="2024-02-29T00:00:00")], id="datetime-not-day"
        ),
        pytest.param([_row(trade_date=20240229)], id="date-not-str"),
        pytest.param([_row(trade_date=None)], id="date-none"),
        pytest.param([_row(trade_date="2024-01-31")], id="before-start"),
        pytest.param([_row(trade_date="2024-03-02")], id="after-end"),
        pytest.param(
            [_row(), _row(symbol="600000")], id="mixed-valid-and-other-symbol"
        ),
        pytest.param(
            [_row(), _row(trade_date="2024-02-29", market="HK")],
            id="mixed-valid-and-market",
        ),
        pytest.param([_row(), _row(trade_date="bad")], id="mixed-valid-and-date"),
    ],
)
def test_rejects_invalid_batch(rows):
    with pytest.raises(ValueError):
        _validate_single_event_rows(rows, SYMBOL, START, END)


def test_leap_day_requires_real_calendar_date():
    leap_rows = [_row(trade_date="2024-02-29")]
    assert (
        _validate_single_event_rows(leap_rows, SYMBOL, "2024-02-01", "2024-03-01")
        is None
    )
    with pytest.raises(ValueError):
        _validate_single_event_rows(
            [_row(trade_date="2025-02-29")], SYMBOL, "2025-02-01", "2025-03-01"
        )


AS_OF = "2026-12-17"
REFRESH_SYMBOL = "999999"


class TestEventEmptyWindowCache:
    @pytest.mark.asyncio
    @pytest.mark.requires_db
    @pytest.mark.parametrize("domain", ["dragon_tiger", "block_trade"])
    async def test_preset_same_window_returns_no_data_without_checkpoint(
        self, patrol_db, real_app_redis, domain
    ):
        di = DataInterface()
        key = f"cooldown:CN:{REFRESH_SYMBOL}:{domain}:as_of={AS_OF}:history_days="
        _cooldown_cache.invalidate(key)
        try:
            coll = patrol_db[get_collection_name(domain, "CN")]
            assert await coll.count_documents({"symbol": REFRESH_SYMBOL}) == 0

            svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
            start, end, latest = await svc._get_incremental_date_range(
                "CN", REFRESH_SYMBOL, domain, as_of=AS_OF
            )
            assert latest is None
            _event_empty_windows.set(key, (start, end))

            result = await di.refresh(
                "CN",
                REFRESH_SYMBOL,
                domains=[domain],
                force=False,
                timeout=10,
                as_of=AS_OF,
            )

            dr = result.domains[domain]
            assert dr.status == "no_data"
            assert result.status == "no_data"
            checkpoints = await di.get_sync_status("CN", domain)
            assert [
                cp for cp in checkpoints if cp.get("symbol") == REFRESH_SYMBOL
            ] == []
            assert await coll.count_documents({"symbol": REFRESH_SYMBOL}) == 0
        finally:
            _event_empty_windows.invalidate(key)
            _cooldown_cache.invalidate(key)
