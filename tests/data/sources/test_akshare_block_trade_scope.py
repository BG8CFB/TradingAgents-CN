"""AKShare 单股大宗交易严格范围、满页拆分与真实接口契约测试。

纯函数用例直接驱动真实解析/筛选/拆分/异常分类函数，用 DataFrame 字面量
模拟上游表结构；真实接口用例仅放 integration 层，不使用 mock 或替身。
"""
import asyncio
from datetime import date, datetime
from urllib.error import HTTPError

import pandas as pd
import pytest

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
    RateLimitedError,
    TokenInvalidError,
)
from app.data.sources.cn.akshare.api.block_trade import (
    classify_fetch_error,
    filter_block_trade_rows,
    full_page_children,
    normalize_block_trade_request,
    validate_block_trade_frame,
)

_COLUMNS = [
    "证券代码",
    "证券简称",
    "交易日期",
    "成交价",
    "成交量",
    "成交额",
    "买方营业部",
    "卖方营业部",
]


def _row(
    code: str = "000001",
    day: object = date(2026, 11, 5),
    price: float = 10.0,
    volume: float = 100000.0,
    amount: float = 1000000.0,
    buyer: str = "机构专用",
    seller: str = "营业部A",
) -> dict:
    return {
        "证券代码": code,
        "证券简称": "平安银行",
        "交易日期": day,
        "成交价": price,
        "成交量": volume,
        "成交额": amount,
        "买方营业部": buyer,
        "卖方营业部": seller,
    }


def _frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=_COLUMNS)


def _http_error(status: int, message: str = "http error") -> HTTPError:
    return HTTPError("https://example.invalid/api", status, message, {}, None)


# ── 请求规范化与严格校验 ─────────────────────────────────────


def test_single_stock_codes_normalize_and_dates_accept_common_forms():
    cases = {
        "300750": "300750",
        "300750.SZ": "300750",
        "600000.SH": "600000",
        "430001.BJ": "430001",
        "sz300750": "300750",
        " SH600000 ": "600000",
    }
    for raw, expected in cases.items():
        code, start, end = normalize_block_trade_request(
            raw, "2026-11-05", "20261105"
        )
        assert (code, start, end) == (expected, "2026-11-05", "2026-11-05")
    assert normalize_block_trade_request(
        "300750.SZ", datetime(2026, 11, 5), date(2026, 11, 5)
    ) == ("300750", "2026-11-05", "2026-11-05")


def test_whole_market_request_preserved():
    for symbol in (None, "", "  ", "__all__"):
        assert normalize_block_trade_request(
            symbol, "2026-11-01", "2026-11-05"
        ) == (None, "2026-11-01", "2026-11-05")


@pytest.mark.parametrize(
    "symbol",
    [
        "300750.HK",
        "300750.SS",
        "ABC123",
        "12345",
        "1234567",
        "SH",
        "000001.SZ.X",
        1,
    ],
)
def test_invalid_symbol_rejected(symbol):
    with pytest.raises(DataFormatError):
        normalize_block_trade_request(symbol, "2026-11-01", "2026-11-05")


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-02-30", "2026-11-05"),
        ("2026-13-01", "2026-11-05"),
        ("not-a-date", "2026-11-05"),
        ("2026-11-06", "2026-11-05"),
        ("20261106", "2026-11-05"),
        ("", "2026-11-05"),
        ("2026-11-05", ""),
        (None, "2026-11-05"),
        ("2026-11-05", None),
    ],
)
def test_invalid_date_or_reversed_range_rejected(start, end):
    with pytest.raises(DataFormatError):
        normalize_block_trade_request("300750", start, end)


# ── 单股闭区间筛选与结构校验 ─────────────────────────────────


def test_filter_keeps_all_rows_for_target_including_exact_duplicates():
    duplicate = _row(code="300750", day=date(2026, 11, 5), amount=50593900.0)
    df = _frame(
        [
            _row(code="300750", day="2026-11-05", amount=50593900.0),
            duplicate,
            _row(code="300750.SZ", day="20261105", amount=78399400.0),
            _row(code="000001", day=date(2026, 11, 5), amount=999.0),
            _row(code="300750", day=date(2026, 11, 4), amount=111.0),
            _row(code="300750", day=date(2026, 11, 6), amount=222.0),
        ]
    )
    filtered = filter_block_trade_rows(df, "300750.SZ", "2026-11-05", "2026-11-05")
    assert len(filtered) == 3
    assert list(filtered["成交额"]) == [50593900.0, 50593900.0, 78399400.0]
    assert list(filtered["证券代码"]) == ["300750", "300750", "300750.SZ"]


def test_filter_closed_interval_includes_both_boundaries():
    df = _frame(
        [
            _row(day=date(2026, 11, 4), amount=1.0),
            _row(day=date(2026, 11, 5), amount=2.0),
            _row(day=date(2026, 11, 6), amount=3.0),
            _row(day=date(2026, 11, 7), amount=4.0),
        ]
    )
    filtered = filter_block_trade_rows(df, None, "2026-11-05", "2026-11-06")
    assert list(filtered["成交额"]) == [2.0, 3.0]


def test_filter_whole_market_keeps_all_codes_in_range():
    df = _frame(
        [
            _row(code="000001", day=date(2026, 11, 5)),
            _row(code="300750", day="2026-11-05"),
            _row(code="600000", day="20261105"),
            _row(code="600000", day="2026-11-06"),
        ]
    )
    filtered = filter_block_trade_rows(df, "__all__", "2026-11-05", "2026-11-05")
    assert list(filtered["证券代码"]) == ["000001", "300750", "600000"]


def test_complete_format_without_match_returns_empty_not_format_error():
    df = _frame([_row(code="000002", day=date(2026, 11, 5))])
    filtered = filter_block_trade_rows(df, "300750", "2026-11-05", "2026-11-05")
    assert filtered.empty
    assert list(filtered.columns) == _COLUMNS


def test_empty_dataframe_is_valid_empty_input():
    filtered = filter_block_trade_rows(
        pd.DataFrame(), "300750", "2026-11-05", "2026-11-05"
    )
    assert filtered.empty


@pytest.mark.parametrize(
    "frame",
    [
        [{"证券代码": "300750", "交易日期": "2026-11-05"}],
        pd.DataFrame(
            [[1, 2]], columns=["证券代码", "证券代码"]
        ),
        pd.DataFrame({col: ["x"] for col in _COLUMNS if col != "交易日期"}),
        pd.DataFrame({col: ["x"] for col in _COLUMNS if col != "卖方营业部"}),
        _frame(
            [
                _row(),
                _row(code=None),
            ]
        ),
        _frame([_row(code="300750.HK")]),
        _frame([_row(day="2026-02-30")]),
        _frame([_row(day="not-a-date")]),
        _frame([_row(day=pd.NaT)]),
    ],
)
def test_malformed_structure_or_row_values_rejected(frame):
    with pytest.raises(DataFormatError):
        validate_block_trade_frame(frame)
    with pytest.raises(DataFormatError):
        filter_block_trade_rows(frame, "300750", "2026-11-05", "2026-11-05")


# ── 满页 5000 条按自然日对半拆分 ─────────────────────────────


def test_full_page_split_is_contiguous_non_overlapping_natural_days():
    left, right = full_page_children("2026-11-01", "2026-11-10")
    assert left == ("2026-11-01", "2026-11-05")
    assert right == ("2026-11-06", "2026-11-10")
    assert left[1] < right[0]
    covered = list(pd.date_range(left[0], right[1], freq="D").strftime("%Y-%m-%d"))
    split_days = list(
        pd.date_range(left[0], left[1], freq="D").strftime("%Y-%m-%d")
    ) + list(pd.date_range(right[0], right[1], freq="D").strftime("%Y-%m-%d"))
    assert split_days == covered
    assert len(split_days) == len(set(split_days))


def test_two_day_range_splits_into_two_single_days_without_overlap():
    left, right = full_page_children("2026-11-05", "2026-11-06")
    assert left == ("2026-11-05", "2026-11-05")
    assert right == ("2026-11-06", "2026-11-06")


def test_single_day_full_page_rejected_as_incomplete():
    with pytest.raises(DataFormatError, match="单日"):
        full_page_children("2026-11-05", "2026-11-05")


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-11-06", "2026-11-05"),
        ("2026-02-30", "2026-11-05"),
        ("", "2026-11-05"),
    ],
)
def test_full_page_split_rejects_invalid_range(start, end):
    with pytest.raises(DataFormatError):
        full_page_children(start, end)


# ── 源故障分类保持可区分 ─────────────────────────────────────


@pytest.mark.parametrize(
    "exc,expected",
    [
        (TimeoutError("read timed out"), NetworkError),
        (ConnectionError("connection reset"), NetworkError),
        (_http_error(429, "Too Many Requests"), RateLimitedError),
        (_http_error(401, "Unauthorized"), TokenInvalidError),
        (_http_error(403, "Forbidden"), TokenInvalidError),
        (_http_error(503, "Service Unavailable"), DataSourceUnavailableError),
        (_http_error(404, "Not Found"), DataSourceUnavailableError),
        (_http_error(400, "Bad Request"), DataFormatError),
        (ValueError("bad json payload"), DataFormatError),
        (KeyError("result"), DataFormatError),
        (RuntimeError("HTTP 429 too many requests"), RateLimitedError),
        (RuntimeError("认证失败"), TokenInvalidError),
        (RuntimeError("unexpected failure"), DataSourceUnavailableError),
    ],
)
def test_error_classification_distinguishes_failure_kinds(exc, expected):
    err = classify_fetch_error(exc, "symbol=300750")
    assert isinstance(err, expected)
    assert "symbol=300750" in str(err)


def test_existing_datasource_error_is_preserved():
    original = EmptyResultError("akshare", "block_trade", "wrapped earlier")
    classified = classify_fetch_error(original, "ctx")
    assert classified is original
    assert isinstance(classified, DataSourceError)


# ── 真实接口验收（integration 层） ───────────────────────────


@pytest.mark.integration
def test_live_akshare_block_trade_single_stock_20261105_three_trades_and_totals():
    from app.data.sources.cn.akshare.provider import AKShareCNProvider

    provider = AKShareCNProvider()
    df = asyncio.run(
        provider.get_block_trade("300750", "2026-11-05", "2026-11-05")
    )
    assert len(df) == 3
    codes = {str(value).strip().split(".")[0].zfill(6) for value in df["证券代码"]}
    days = {pd.Timestamp(value).strftime("%Y-%m-%d") for value in df["交易日期"]}
    assert codes == {"300750"}
    assert days == {"2026-11-05"}
    amounts = sorted(int(round(float(value))) for value in df["成交额"])
    assert amounts == [50593900, 64985200, 78399400]
    assert sum(amounts) == 193978500
    total_volume = int(round(sum(float(value) for value in df["成交量"])))
    assert total_volume == 734600
