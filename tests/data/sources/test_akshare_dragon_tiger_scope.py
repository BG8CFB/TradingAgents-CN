"""AKShare 单股龙虎榜日期预筛与严格范围契约测试。

全部用例直接驱动真实解析/筛选/异常分类函数与真实公开字段（单股日期表
股票代码/交易日、全市场明细 代码/上榜日），不使用 mock 或替身。
"""
import asyncio
from datetime import date, datetime
from urllib.error import HTTPError

import pandas as pd
import pytest

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
    RateLimitedError,
    TokenInvalidError,
)
from app.data.sources.cn.akshare.api.dragon_tiger import (
    classify_fetch_error,
    filter_detail_rows,
    normalize_dragon_tiger_request,
    select_index_dates,
)


def _http_error(status: int, message: str = "http error") -> HTTPError:
    return HTTPError("https://example.invalid/api", status, message, {}, None)


def _index_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["股票代码", "交易日"])


def _detail_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["代码", "上榜日", "解读", "买入额"],
    )


# ── 请求规范化与代码/日期校验 ─────────────────────────────────


def test_single_stock_code_supports_plain_and_cn_suffix():
    cases = {
        "000001": "000001",
        "000001.SZ": "000001",
        "600000.SH": "600000",
        "430001.BJ": "430001",
        "sh600000": "600000",
        " 000001.sz ": "000001",
    }
    for raw, expected in cases.items():
        code, start, end = normalize_dragon_tiger_request(
            raw, "2026-11-01", "20261109"
        )
        assert (code, start, end) == (expected, "2026-11-01", "2026-11-09")
    code, _, _ = normalize_dragon_tiger_request(
        "000001.SZ", datetime(2026, 11, 1), date(2026, 11, 9)
    )
    assert code == "000001"


def test_batch_sentinel_and_no_interval_compatibility_entry():
    assert normalize_dragon_tiger_request(None, "", "") == (None, None, None)
    assert normalize_dragon_tiger_request("", "", "") == (None, None, None)
    assert normalize_dragon_tiger_request("__all__", "", "") == (None, None, None)
    assert normalize_dragon_tiger_request(
        "__all__", "2026-11-01", "2026-11-09"
    ) == (None, "2026-11-01", "2026-11-09")
    assert normalize_dragon_tiger_request("000520", "", "") == (
        "000520",
        None,
        None,
    )


@pytest.mark.parametrize(
    "symbol",
    ["000001.HK", "SH", "ABC123", "12345", "1234567", "", "  "],
)
def test_invalid_symbol_rejected(symbol):
    if symbol.strip() == "":
        assert normalize_dragon_tiger_request(symbol, "", "") == (None, None, None)
        return
    with pytest.raises(DataFormatError):
        normalize_dragon_tiger_request(symbol, "2026-11-01", "2026-11-09")


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-02-30", "2026-11-09"),
        ("2026-13-01", "2026-11-01"),
        ("not-a-date", "2026-11-09"),
        ("2026-11-10", "2026-11-09"),
        ("20261110", "2026-11-09"),
    ],
)
def test_invalid_date_or_reversed_range_rejected(start, end):
    with pytest.raises(DataFormatError):
        normalize_dragon_tiger_request("000001", start, end)


# ── 单股上榜日期索引校验与覆盖判定 ───────────────────────────


def test_index_dates_filtered_to_closed_request_range():
    df = _index_frame(
        [
            {"股票代码": "000001", "交易日": date(2026, 11, 9)},
            {"股票代码": "000001", "交易日": date(2026, 11, 6)},
            {"股票代码": "000001", "交易日": date(2026, 11, 5)},
            {"股票代码": "000001", "交易日": date(2026, 11, 2)},
            {"股票代码": "000001", "交易日": date(2026, 11, 9)},
        ]
    )
    covered, dates = select_index_dates(df, "000001.SZ", "2026-11-06", "2026-11-09")
    assert covered is True
    assert dates == ["2026-11-06", "2026-11-09"]


def test_index_covered_with_no_dates_in_range_is_authoritative_empty():
    df = _index_frame(
        [{"股票代码": "300750", "交易日": date(2026, 11, 6)}]
    )
    covered, dates = select_index_dates(df, "300750", "2026-11-09", "2026-11-09")
    assert covered is True
    assert dates == []


def test_index_full_page_requires_earliest_date_not_after_request_start():
    dates = pd.date_range(end="2026-11-09", periods=1000, freq="D")[::-1]
    rows = [{"股票代码": "000001", "交易日": day.date()} for day in dates]
    full_page = _index_frame(rows)

    covered, dates_in_range = select_index_dates(
        full_page, "000001", "2020-01-01", "2026-11-09"
    )
    assert covered is False
    assert dates_in_range == []

    covered, dates_in_range = select_index_dates(
        full_page, "000001", dates[-1].date().isoformat(), "2026-11-09"
    )
    assert covered is True
    assert "2026-11-09" in dates_in_range
    assert min(dates_in_range) >= "2024-01-01"


@pytest.mark.parametrize(
    "frame",
    [
        _index_frame([]),
        pd.DataFrame({"股票代码": ["000001"]}),
        pd.DataFrame({"交易日": [date(2026, 11, 9)]}),
        _index_frame([{"股票代码": "000002", "交易日": date(2026, 11, 9)}]),
        _index_frame([{"股票代码": "000001", "交易日": "not-a-date"}]),
        _index_frame([{"股票代码": "000001", "交易日": float("nan")}]),
        _index_frame(
            [
                {"股票代码": "000001", "交易日": date(2026, 11, 9)},
                {"股票代码": None, "交易日": date(2026, 11, 6)},
            ]
        ),
        [{"股票代码": "000001", "交易日": "2026-11-09"}],
        None,
    ],
)
def test_index_malformed_empty_or_mixed_identity_falls_back(frame):
    covered, dates = select_index_dates(frame, "000001", "2026-11-01", "2026-11-09")
    assert covered is False
    assert dates == []


# ── 全市场明细严格按标的与日期筛选 ───────────────────────────


def test_detail_filter_keeps_target_and_all_duplicate_reasons():
    df = _detail_frame(
        [
            {
                "代码": "000001",
                "上榜日": date(2026, 11, 9),
                "解读": "日涨幅偏离值达7%",
                "买入额": 100.0,
            },
            {
                "代码": "000001",
                "上榜日": "2026-11-09",
                "解读": "日涨幅偏离值达7%",
                "买入额": 120.0,
            },
            {
                "代码": "000001.SZ",
                "上榜日": "20261109",
                "解读": "换手率达20%",
                "买入额": 80.0,
            },
            {
                "代码": "600000",
                "上榜日": date(2026, 11, 9),
                "解读": "日涨幅偏离值达7%",
                "买入额": 999.0,
            },
            {
                "代码": "000001",
                "上榜日": date(2026, 11, 6),
                "解读": "区间外较早日期",
                "买入额": 50.0,
            },
            {
                "代码": "000001",
                "上榜日": date(2026, 11, 10),
                "解读": "区间外较晚日期",
                "买入额": 60.0,
            },
        ]
    )
    filtered = filter_detail_rows(df, "000001", "2026-11-09", "2026-11-09")
    assert len(filtered) == 3
    assert list(filtered["解读"]) == [
        "日涨幅偏离值达7%",
        "日涨幅偏离值达7%",
        "换手率达20%",
    ]
    assert list(filtered["买入额"]) == [100.0, 120.0, 80.0]


def test_detail_filter_full_valid_table_without_match_is_empty():
    df = _detail_frame(
        [
            {
                "代码": "600000",
                "上榜日": date(2026, 11, 9),
                "解读": "日涨幅偏离值达7%",
                "买入额": 10.0,
            },
            {
                "代码": "000001",
                "上榜日": date(2026, 11, 10),
                "解读": "区间外",
                "买入额": 20.0,
            },
        ]
    )
    filtered = filter_detail_rows(df, "000001", "2026-11-09", "2026-11-09")
    assert filtered.empty


@pytest.mark.parametrize(
    "frame",
    [
        pd.DataFrame({"代码": ["000001"]}),
        pd.DataFrame({"上榜日": [date(2026, 11, 9)]}),
        pd.DataFrame({"说明": ["x"]}),
        _detail_frame(
            [
                {
                    "代码": "000001",
                    "上榜日": date(2026, 11, 9),
                    "解读": "有效",
                    "买入额": 1.0,
                },
                {
                    "代码": None,
                    "上榜日": date(2026, 11, 9),
                    "解读": "缺代码",
                    "买入额": 2.0,
                },
            ]
        ),
        _detail_frame(
            [
                {
                    "代码": "000001",
                    "上榜日": "2026-02-30",
                    "解读": "坏日期",
                    "买入额": 3.0,
                }
            ]
        ),
        [{"代码": "000001", "上榜日": "2026-11-09"}],
    ],
)
def test_detail_filter_rejects_missing_identity_or_corrupt_table(frame):
    with pytest.raises(DataFormatError):
        filter_detail_rows(frame, "000001", "2026-11-09", "2026-11-09")


def test_detail_filter_empty_dataframe_is_not_format_error():
    filtered = filter_detail_rows(pd.DataFrame(), "000001", "2026-11-09", "2026-11-09")
    assert filtered.empty


# ── 网络 / 限流 / 鉴权 / 格式故障分类 ────────────────────────


@pytest.mark.parametrize(
    "exc,expected",
    [
        (TimeoutError("read timed out"), NetworkError),
        (ConnectionError("connection reset"), NetworkError),
        (_http_error(429, "Too Many Requests"), RateLimitedError),
        (_http_error(401, "Unauthorized"), TokenInvalidError),
        (_http_error(403, "Forbidden"), TokenInvalidError),
        (_http_error(503, "Service Unavailable"), DataSourceUnavailableError),
        (HTTPError("https://example.invalid", 400, "bad request", {}, None), DataFormatError),
        (ValueError("bad json payload"), DataFormatError),
        (RuntimeError("HTTP 429 too many requests"), RateLimitedError),
        (RuntimeError("认证失败"), TokenInvalidError),
        (RuntimeError("unexpected failure"), DataSourceUnavailableError),
    ],
)
def test_error_classification_distinguishes_failure_kinds(exc, expected):
    err = classify_fetch_error(exc, "symbol=000001")
    assert isinstance(err, expected)
    assert "symbol=000001" in str(err)


def test_existing_datasource_error_is_preserved():
    original = NetworkError("akshare", "dragon_tiger", "wrapped earlier")
    assert classify_fetch_error(original, "ctx") is original


# ── 真实网络对照（仅 integration 层运行） ────────────────────


@pytest.mark.integration
def test_live_akshare_single_stock_scope_contract():
    from app.data.sources.cn.akshare.provider import AKShareCNProvider

    provider = AKShareCNProvider()
    df = asyncio.run(
        provider.get_dragon_tiger("000520", "2026-11-09", "2026-11-09")
    )
    assert not df.empty
    codes = {str(value).split(".")[0].zfill(6) for value in df["代码"]}
    days = {pd.Timestamp(value).strftime("%Y-%m-%d") for value in df["上榜日"]}
    assert codes == {"000520"}
    assert days == {"2026-11-09"}

    with pytest.raises(EmptyResultError):
        asyncio.run(
            provider.get_dragon_tiger("300750", "2026-11-09", "2026-11-09")
        )
