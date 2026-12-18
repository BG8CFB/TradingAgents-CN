"""AKShare 1.20.78 接口兼容解析测试（全真 I/O，不 mock 底层）。

覆盖：
- INTERFACE_CANDIDATES 中所有逻辑接口在已安装 akshare 下至少有一个候选可调用；
- 被改名的接口在旧名不存在时解析到新名，旧名存在时优先旧名；
- 候选都不存在时抛带版本与候选名现场信息的 AkshareInterfaceError；
- 所有调用点（AST 扫描 api/*.py）使用的逻辑名均已登记且可解析；
- 新浪日线 / 新浪财务摘要真实网络冒烟（网络不可用或被限流时 skip 并说明原因）。
"""
import ast
import json
import multiprocessing
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import app.data.sources.cn.akshare.api as akshare_api_pkg
from app.data.sources.cn.akshare.api import financial as financial_api
from app.data.sources.cn.akshare.api.compat import (
    INTERFACE_CANDIDATES,
    AkshareInterfaceError,
    call_akshare,
    resolve_callable,
    resolve_interface,
)


def _akshare():
    import akshare as ak

    return ak


def _fetch_with_timeout(fetch, *args, **kwargs):
    """隔离同步网络请求，Windows 也能在超时后终止阻塞的调用。"""
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        try:
            return pool.apply_async(fetch, args, kwargs).get(timeout=20)
        except multiprocessing.TimeoutError as exc:
            raise TimeoutError("网络调用超过 20s 未返回") from exc


def _is_network_error(exc: BaseException) -> bool:
    """判断异常是否属于网络不可用/限流族（用于冒烟测试 skip 而非误报通过）。"""
    if isinstance(exc, (TimeoutError, ConnectionError, OSError, json.JSONDecodeError)):
        return True
    try:
        import requests

        if isinstance(exc, requests.exceptions.RequestException):
            return True
    except ImportError:
        pass
    name = type(exc).__name__
    text = str(exc)
    return any(
        marker in name or marker in text
        for marker in (
            "RateLimit",
            "ConnectionError",
            "RemoteDisconnected",
            "ReadTimeout",
            "ConnectTimeout",
            "限流",
        )
    )


# ============================================================
# 解析器与已安装 akshare 版本
# ============================================================


class TestResolver:
    def test_all_registered_interfaces_resolve_in_installed_akshare(self):
        ak = _akshare()
        for logical, candidates in INTERFACE_CANDIDATES.items():
            assert candidates, f"{logical} 没有候选名"
            assert any(callable(getattr(ak, c, None)) for c in candidates), (
                f"逻辑接口 {logical} 的候选 {candidates} 在 akshare {ak.__version__} 中均不存在"
            )
            name, fn = resolve_interface(logical, ak_module=ak)
            assert name in candidates and callable(fn)

    def test_renamed_interfaces_pick_new_name_when_old_missing(self):
        ak = _akshare()
        renamed = {
            "stock_zh_a_hist": "stock_zh_a_hist_em",
            "stock_zh_a_daily": "stock_zh_a_hist_sina",
            "stock_zh_a_spot": "stock_zh_a_spot_sina",
            "stock_zh_a_minute": "stock_zh_a_hist_min_sina",
            "stock_individual_fund_flow": "stock_fund_flow_individual_hist_em",
            "stock_individual_fund_flow_rank": "stock_fund_flow_individual_rank_em",
            "stock_financial_abstract_ths": "stock_financial_abstract",
            "stock_info_global_em": "stock_news_global_em",
        }
        for logical, new_name in renamed.items():
            candidates = INTERFACE_CANDIDATES[logical]
            assert candidates[0] == logical and candidates[1] == new_name
            name, fn = resolve_interface(logical, ak_module=ak)
            if callable(getattr(ak, logical, None)):
                # 旧版 akshare：原名存在时优先原名
                assert name == logical
            else:
                # 1.20.78：原名已移除，必须选中新名
                assert name == new_name
                assert fn is getattr(ak, new_name)

    def test_prefers_first_existing_candidate(self):
        def old_impl(value):
            return ("old", value)

        def new_impl(value):
            return ("new", value)

        both = types.SimpleNamespace(
            __version__="9.9.9", stock_old=old_impl, stock_new=new_impl
        )
        assert resolve_interface(("stock_old", "stock_new"), ak_module=both)[0] == "stock_old"
        assert call_akshare(("stock_old", "stock_new"), 1, ak_module=both) == ("old", 1)

        only_new = types.SimpleNamespace(__version__="9.9.9", stock_new=new_impl)
        assert resolve_interface(("stock_old", "stock_new"), ak_module=only_new)[0] == "stock_new"
        assert resolve_callable(("stock_old", "stock_new"), ak_module=only_new) is new_impl

    def test_missing_interface_raises_with_version_and_names(self):
        ak = _akshare()
        candidates = ["__akshare_missing_a__", "__akshare_missing_b__"]
        with pytest.raises(AkshareInterfaceError) as exc_info:
            resolve_callable(candidates)
        message = str(exc_info.value)
        assert "akshare" in message
        assert str(ak.__version__) in message
        for candidate in candidates:
            assert candidate in message

        with pytest.raises(AkshareInterfaceError) as exc_info:
            call_akshare("__akshare_missing_single__", symbol="000001")
        assert "__akshare_missing_single__" in str(exc_info.value)
        assert str(ak.__version__) in str(exc_info.value)

    def test_every_call_site_logical_name_is_registered(self):
        api_dir = Path(akshare_api_pkg.__file__).parent
        call_sites = []
        for path in sorted(api_dir.glob("*.py")):
            if path.name in ("compat.py", "__init__.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                if node.func.id not in ("call_akshare", "resolve_interface", "resolve_callable"):
                    continue
                first = node.args[0] if node.args else None
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    call_sites.append((path.name, node.func.id, first.value))

        assert call_sites, "api/*.py 中未找到任何 compat 调用点"
        used = {logical for _, _, logical in call_sites}
        renamed_logicals = {
            "stock_zh_a_hist",
            "stock_zh_a_daily",
            "stock_zh_a_spot",
            "stock_zh_a_minute",
            "stock_individual_fund_flow",
            "stock_individual_fund_flow_rank",
            "stock_financial_abstract_ths",
            "stock_info_global_em",
        }
        assert renamed_logicals <= used, f"缺少改造后的调用点: {renamed_logicals - used}"

        ak = _akshare()
        for filename, func_name, logical in call_sites:
            assert logical in INTERFACE_CANDIDATES, (
                f"{filename} 的 {func_name}('{logical}') 未登记到 INTERFACE_CANDIDATES"
            )
            candidates = INTERFACE_CANDIDATES[logical]
            assert any(callable(getattr(ak, c, None)) for c in candidates), (
                f"{filename} 的 {func_name}('{logical}') 候选 {candidates} "
                f"在 akshare {ak.__version__} 中均不存在"
            )


# ============================================================
# 财务摘要新接口形状适配
# ============================================================


class TestFinancialAbstractNormalization:
    def test_aligns_only_latest_period_and_uses_last_disclosure(self):
        tables = {
            "abstract": pd.DataFrame([{"报告期": 1998, "净利润": 1}, {"报告期": 2025, "净利润": 2}]),
            "income": pd.DataFrame([
                {"REPORT_DATE": "2025-12-31", "NETPROFIT": 2},
                {"REPORT_DATE": "2026-03-31", "NETPROFIT": 3, "NOTICE_DATE": "2026-04-10"},
            ]),
            "balance": pd.DataFrame([
                {"REPORT_DATE": "2026-03-31 00:00:00", "TOTAL_ASSETS": 20, "NOTICE_DATE": "2026-04-15"}
            ]),
            "cashflow": pd.DataFrame([{"REPORT_DATE": "2025-12-31", "NETCASH_OPERATE": 8}]),
        }
        row = financial_api._build_financial_row("600519", tables)
        assert row["report_period"] == "2026-03-31"
        assert row["announce_date"] == "2026-04-15"
        assert row["net_profit"] == 3
        assert row["total_assets"] == 20
        assert row["operating_cashflow"] is None

    def test_filter_includes_end_day_and_rejects_invalid_periods(self):
        df = pd.DataFrame({"REPORT_DATE": [2025, "2025-12-31 00:00:00", "20250230", None]})
        out = financial_api._filter_df_by_report_period(df, "20251231", "2025-12-31")
        assert out.index.tolist() == [0, 1]
        with pytest.raises(financial_api.DataFormatError):
            financial_api._build_financial_row("600519", {"income": pd.DataFrame([{"ANN_DATE": "20250101"}])})

    def test_normalizes_sina_wide_table_to_row_series(self):
        df = pd.DataFrame(
            {
                "选项": ["常用指标", "常用指标", "常用指标", "常用指标", "盈利能力", "盈利能力"],
                "指标": [
                    "营业总收入",
                    "净利润",
                    "净资产收益率(ROE)",
                    "毛利率",
                    "毛利率",
                    "营业总收入",
                ],
                "20261231": [1000.0, 100.0, 18.0, 35.0, 99.9, 888.0],
                "20260930": [700.0, 70.0, 12.0, np.nan, 88.8, 555.0],
            }
        )
        out = financial_api._normalize_sina_financial_abstract(df)
        assert list(out["报告期"]) == ["2026-12-31", "2026-09-30"]
        first = out.iloc[0]
        assert first["营业收入"] == 1000.0
        assert first["净利润"] == 100.0
        assert first["净资产收益率"] == 18.0
        # 同名指标取「常用指标」分节，不被「盈利能力」分节覆盖
        assert first["毛利率"] == 35.0
        second = out.iloc[1]
        assert second["营业收入"] == 700.0
        # 该期缺失值在 DataFrame 合并列时表现为 NaN，交给上层回落
        assert pd.isna(second["毛利率"])

    def test_normalized_abstract_builds_row_with_em_english_sheets(self):
        abstract = financial_api._normalize_sina_financial_abstract(
            pd.DataFrame(
                {
                    "选项": ["常用指标"] * 6,
                    "指标": [
                        "营业总收入",
                        "净利润",
                        "基本每股收益",
                        "每股净资产",
                        "净资产收益率(ROE)",
                        "毛利率",
                    ],
                    "20251231": [1000.0, 100.0, 3.5, 20.0, 18.0, 35.0],
                }
            )
        )
        tables = {
            "abstract": abstract,
            "balance": pd.DataFrame(
                [
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "NOTICE_DATE": "2026-03-15 00:00:00",
                        "TOTAL_ASSETS": 500.0,
                        "TOTAL_LIABILITIES": 200.0,
                        "TOTAL_EQUITY": 300.0,
                    }
                ]
            ),
            "income": pd.DataFrame(
                [
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "TOTAL_OPERATE_INCOME": 1000.0,
                        "NETPROFIT": 100.0,
                    }
                ]
            ),
            "cashflow": pd.DataFrame(
                [{"REPORT_DATE": "2025-12-31 00:00:00", "NETCASH_OPERATE": 80.0}]
            ),
        }
        row = financial_api._build_financial_row("600519", tables)
        assert row["report_period"] == "2025-12-31"
        assert row["announce_date"] == "2026-03-15"
        assert row["revenue"] == 1000.0
        assert row["net_profit"] == 100.0
        assert row["total_assets"] == 500.0
        assert row["total_liab"] == 200.0
        assert row["total_equity"] == 300.0
        assert row["debt_ratio"] == 40.0
        assert row["operating_cashflow"] == 80.0
        assert row["eps"] == 3.5
        assert row["bps"] == 20.0
        assert row["roe"] == 18.0
        assert row["gross_margin"] == 35.0

    def test_to_em_symbol_prefixes(self):
        assert financial_api._to_em_symbol("600519") == "SH600519"
        assert financial_api._to_em_symbol("000001") == "SZ000001"
        assert financial_api._to_em_symbol("300750") == "SZ300750"
        assert financial_api._to_em_symbol("430047") == "BJ430047"
        assert financial_api._to_em_symbol("920001") == "BJ920001"
        assert financial_api._to_em_symbol("SH600519") == "SH600519"


# ============================================================
# 真实网络冒烟（新浪接口；失败即 skip 并说明原因）
# ============================================================


class TestRealNetworkSmoke:
    def test_sina_daily_via_compat(self):
        try:
            df = _fetch_with_timeout(
                call_akshare,
                "stock_zh_a_daily",
                symbol="sh600519",
                start_date="20261101",
                end_date="20261217",
            )
        except AkshareInterfaceError:
            raise
        except Exception as exc:  # noqa: BLE001
            if _is_network_error(exc):
                pytest.skip(f"新浪日线网络不可用/被限流，跳过真实冒烟: {type(exc).__name__}: {exc}")
            raise
        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        for col in ("date", "open", "high", "low", "close", "volume", "amount"):
            assert col in df.columns, f"新浪日线缺少列 {col}: {list(df.columns)}"
        assert pd.to_datetime(df["date"], errors="coerce").notna().all()

    def test_sina_financial_abstract_fetch(self):
        try:
            df = _fetch_with_timeout(financial_api._fetch_financial_abstract, "600519")
        except AkshareInterfaceError:
            raise
        except Exception as exc:  # noqa: BLE001
            if _is_network_error(exc):
                pytest.skip(f"新浪财务摘要网络不可用/被限流，跳过真实冒烟: {type(exc).__name__}: {exc}")
            raise
        assert isinstance(df, pd.DataFrame)
        assert not df.empty
        assert "报告期" in df.columns
        assert df["报告期"].is_monotonic_decreasing
        first = df.iloc[0]
        assert str(first["报告期"]) >= "2020-01-01"
        assert first.get("营业收入") is not None
        assert first.get("净利润") is not None


# ============================================================
# 东财历史日线默认请求超时
# ============================================================


@pytest.mark.parametrize("logical", ["stock_zh_a_hist", "stock_zh_a_hist_em"])
def test_hist_timeout_respects_installed_signature(logical):
    """在实际安装的 SDK 签名上验证超时参数绑定，不代替真实请求冒烟测试。"""
    import inspect

    from app.data.sources.cn.akshare.api.compat import _request_kwargs

    name, fn = resolve_interface(logical)
    sig = inspect.signature(fn)
    original = {"symbol": "000001"}
    defaults = _request_kwargs(name, fn, (), original)
    assert original == {"symbol": "000001"}
    timeout = sig.parameters.get("timeout")
    if timeout is None or timeout.kind == inspect.Parameter.POSITIONAL_ONLY:
        assert defaults == original
        return
    assert sig.bind_partial(**defaults).arguments["timeout"] == 8
    for value in (None, 3):
        explicit = dict(original, timeout=value)
        assert _request_kwargs(name, fn, (), explicit) == explicit
    if timeout.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD:
        bound = sig.bind_partial(timeout=3)
        bound.apply_defaults()
        assert "timeout" not in _request_kwargs(name, fn, bound.args, {})


def test_sina_quote_request_keeps_original_options():
    """新浪日线与东财日线参数不一致，必须保持原样。"""
    from app.data.sources.cn.akshare.api.compat import _request_kwargs

    name, fn = resolve_interface("stock_zh_a_daily")
    opts = {"symbol": "sh600519", "adjust": ""}
    assert _request_kwargs(name, fn, (), opts) == opts
