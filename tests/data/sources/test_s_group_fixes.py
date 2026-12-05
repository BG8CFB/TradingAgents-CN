"""S 组修复回归测试（2026-12-04 外部 PR 审核问题 S1-S7）。

全部走真实代码路径：纯函数直接调用、adapter 用 DataFrame 字面量喂入、
调度配置读真实 schedule.yaml。不 mock 网络层；取数函数的线上行为差异
（如 tushare pro_bar 是否带复权参数）以签名/源码锚点断言固化契约。
"""

import ast
import inspect

import pandas as pd
import pytest

from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import (
    DataNotFoundError,
    DataSourceUnavailableError,
    EmptyResultError,
    InsufficientCreditsError,
    TokenInvalidError,
)
from app.data.sources.base.mappers import (
    map_http_status_to_error,
    map_tushare_code,
)
from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
from app.data.sources.cn.tushare.adapter import TushareCNAdapter
from app.data.sources.cn.tushare.provider import TushareCNProvider
from app.data.sources.tushare_common.client import classify_tushare_error


# ══════════════════════════════════════════════════════════════
# S1 逐股路径必须取不复权价（与批量路径一致）
# ══════════════════════════════════════════════════════════════

class TestS1UnadjustedDailyQuotes:
    def test_akshare_daily_quotes_default_adjust_is_empty(self):
        """AKShare 逐股日线默认 adjust=""（不复权），防参数回归。"""
        from app.data.sources.cn.akshare.api import daily_quotes as ak_dq

        default = inspect.signature(ak_dq.fetch_daily_quotes).parameters["adjust"].default
        assert default == ""

    def test_tushare_pro_bar_call_has_no_qfq(self):
        """Tushare 逐股日线（pro_bar）不带 adj="qfq"，库存不复权价。"""
        from app.data.sources.cn.tushare.api import daily_quotes as ts_dq

        source = inspect.getsource(ts_dq.fetch_daily_quotes)
        assert 'adj="qfq"' not in source
        assert "'qfq'" not in source

    def test_baostock_daily_quotes_unadjusted(self):
        """BaoStock 逐股日线 adjustflag="3"（不复权），防参数回归。

        "1" / "2" 是后复权 / 前复权：会把改写后的价格当不复权价入库，除权日的
        preclose 也被抹平（等于前一日收盘），一字板判定与涨跌幅全部失真。
        """
        from app.data.sources.cn.baostock.api import daily_quotes as bs_dq

        # 按语法树取实参，不做源码文本匹配（文档字符串里也会提到这些字面量）
        tree = ast.parse(inspect.getsource(bs_dq.fetch_daily_quotes))
        flags = [
            kw.value.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            for kw in node.keywords
            if kw.arg == "adjustflag" and isinstance(kw.value, ast.Constant)
        ]
        assert flags == ["3"]

    def test_tushare_batch_fields_contract(self):
        """批量路径（daily 接口）字段集不含复权列，本身就是不复权契约。"""
        from app.data.sources.cn.tushare.api.daily_quotes import _DAILY_TRADE_DATE_FIELDS

        assert "adj_factor" not in _DAILY_TRADE_DATE_FIELDS


# ══════════════════════════════════════════════════════════════
# S2 adj_factor 统一为累计复权因子（后复权基准）
# ══════════════════════════════════════════════════════════════

class TestS2AdjustFactorBasis:
    def test_adapter_prefers_hfq_for_adj_factor(self):
        """akshare adapter：adj_factor 缺失时回退 hfq（累计复权），不再是 qfq。"""
        df = pd.DataFrame(
            [
                {
                    "symbol": "000001",
                    "trade_date": "2026-04-22",
                    "adj_factor": None,
                    "qfq_factor": 0.99,   # 前复权基准：随除权漂移
                    "hfq_factor": 154.03,  # 累计复权（后复权基准）
                }
            ]
        )
        out = AKShareCNAdapter().adapt_adj_factors(df)
        assert len(out) == 1
        assert out[0].adj_factor == 154.03
        assert out[0].fore_adj_factor == 0.99
        assert out[0].back_adj_factor == 154.03

    def test_adapter_never_falls_back_to_qfq(self):
        """只有 qfq 可用时 adj_factor 必须为 None（不得写入漂移基准）。"""
        df = pd.DataFrame(
            [
                {
                    "symbol": "000001",
                    "trade_date": "2026-04-22",
                    "adj_factor": None,
                    "qfq_factor": 1.06,
                    "hfq_factor": None,
                }
            ]
        )
        out = AKShareCNAdapter().adapt_adj_factors(df)
        assert out[0].adj_factor is None

    def test_adj_factor_source_uses_hfq_column(self):
        """akshare fetch 层 adj_factor 列取 hfq_factor（源码契约锚点）。"""
        from app.data.sources.cn.akshare.api import adj_factors as ak_adj

        source = inspect.getsource(ak_adj)
        assert 'daily["adj_factor"] = daily["hfq_factor"]' in source

    def test_expand_to_daily_shape_and_baseline(self):
        """稀疏除权日因子按交易日展开：逐日一行、首日基准 1.0、
        无除权段保持前值（契约：与 Tushare 逐交易日形状一致）。"""
        import pandas as pd

        from app.data.sources.cn.akshare.api.adj_factors import _expand_to_daily

        daily = pd.DataFrame({"date": pd.to_datetime(
            ["1991-04-03", "1991-04-04", "1991-08-19", "1991-08-20", "1991-08-21"]
        ).astype("datetime64[ns]")})
        sparse = pd.DataFrame({
            "date": pd.to_datetime(
                ["1900-01-01", "1991-08-19"]  # 哨兵基准 + 一次除权
            ).astype("datetime64[ns]"),
            "hfq_factor": ["1.0", "1.3"],
            "qfq_factor": ["154.0", "118.0"],
        })
        out = _expand_to_daily(daily, sparse)
        assert len(out) == 5  # 逐交易日：每个输入交易日都有行
        assert out["hfq_factor"].tolist() == [1.0, 1.0, 1.3, 1.3, 1.3]
        assert out.iloc[0]["hfq_factor"] == 1.0  # 首日基准来自哨兵
        assert not out["hfq_factor"].isna().any()

    def test_expand_to_daily_never_divided_stock(self):
        """从未除权的股票：哨兵 1.0 填满全部交易日。"""
        import pandas as pd

        from app.data.sources.cn.akshare.api.adj_factors import _expand_to_daily

        daily = pd.DataFrame({"date": pd.to_datetime(
            ["2026-01-05", "2026-01-06", "2026-01-07"]
        ).astype("datetime64[ns]")})
        sparse = pd.DataFrame({
            "date": pd.to_datetime(["1900-01-01"]).astype("datetime64[ns]"),
            "hfq_factor": ["1.0"],
            "qfq_factor": ["1.0"],
        })
        out = _expand_to_daily(daily, sparse)
        assert out["hfq_factor"].tolist() == [1.0, 1.0, 1.0]

    def test_range_filter_keeps_backfilled_first_day(self):
        """start/end 过滤在展开之后：区间首日保留前值填充结果
        （2026 年窗口的首行 factor 是 2025 除权值，不是 NaN）。"""
        import pandas as pd

        from app.data.sources.cn.akshare.api.adj_factors import _expand_to_daily

        daily = pd.DataFrame({"date": pd.to_datetime(
            ["2025-06-11", "2025-06-12", "2026-01-05"]
        ).astype("datetime64[ns]")})
        sparse = pd.DataFrame({
            "date": pd.to_datetime(["1900-01-01", "2025-06-12"]).astype("datetime64[ns]"),
            "hfq_factor": ["1.0", "2.0"],
            "qfq_factor": ["1.0", "0.5"],
        })
        out = _expand_to_daily(daily, sparse)
        # 2026-01-05 的行继承 2025-06-12 的因子
        assert out.iloc[-1]["hfq_factor"] == 2.0


# ══════════════════════════════════════════════════════════════
# S3 _to_ts_code 哨兵/非数字防御 + 按日全市场契约
# ══════════════════════════════════════════════════════════════

class TestS3ToTsCode:
    @pytest.mark.parametrize(
        "symbol,expected",
        [
            ("000001", "000001.SZ"),
            ("600519", "600519.SH"),
            ("688981", "688981.SH"),
            ("300750", "300750.SZ"),
            ("920001", "920001.BJ"),
            ("430047", "430047.BJ"),
            ("510300", "510300.SH"),   # 沪市 ETF：数据层支持 5 开头映沪市
            ("1", "000001.SZ"),        # 短码补零
            ("000001.SZ", "000001.SZ"),  # 已带后缀容忍
        ],
    )
    def test_normal_mappings(self, symbol, expected):
        assert TushareCNProvider._to_ts_code(symbol) == expected

    def test_rejects_all_market_sentinel(self):
        """调度哨兵 "__all__" 必须显式失败，不得拼出 "__all__.SZ"。"""
        with pytest.raises(ValueError, match="批量方法"):
            TushareCNProvider._to_ts_code("__all__")

    @pytest.mark.parametrize("bad", ["index", "sh000001", "", "abc.123"])
    def test_rejects_non_numeric(self, bad):
        with pytest.raises(ValueError):
            TushareCNProvider._to_ts_code(bad)

    def test_dragon_tiger_and_block_trade_accept_trade_date(self):
        """按日全市场入口：两域 provider 方法均接受 trade_date（top_list /
        block_trade 官方均支持按交易日拉全市场，doc_id=106/161）。"""
        sig_dt = inspect.signature(TushareCNProvider.get_dragon_tiger)
        sig_bt = inspect.signature(TushareCNProvider.get_block_trade)
        assert "trade_date" in sig_dt.parameters
        assert "trade_date" in sig_bt.parameters

    def test_block_trade_api_supports_trade_date(self):
        from app.data.sources.cn.tushare.api.block_trade import fetch_block_trade

        assert "trade_date" in inspect.signature(fetch_block_trade).parameters


# ══════════════════════════════════════════════════════════════
# S4 新闻字段契约（symbol=""、publish_time 为北京时间字符串）
# ══════════════════════════════════════════════════════════════

class TestS4NewsContract:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("2026-12-04 09:30:00", "2026-12-04 09:30:00"),
            ("20261204", "2026-12-04 00:00:00"),       # cctv_news 纯日期
            ("2026-12-04", "2026-12-04 00:00:00"),
            ("", None),                                  # 回退当前时间（只验格式）
        ],
    )
    def test_parse_time_returns_string(self, raw, expected):
        from app.data.sources.cn.tushare.api.news import _parse_time

        out = _parse_time(raw)
        assert isinstance(out, str)
        assert len(out) == 19 and out[4] == "-" and out[10] == " "  # YYYY-MM-DD HH:MM:SS
        if expected is not None:
            assert out == expected

    def test_as_datetime_range_expands_compact_date(self):
        from app.data.sources.cn.tushare.api.news import _as_datetime_range

        start, end = _as_datetime_range("20260920", "2026-09-21")
        assert start == "2026-09-20 00:00:00"
        assert end == "2026-09-21 23:59:59"

    def test_as_datetime_range_keeps_datetime_suffix(self):
        from app.data.sources.cn.tushare.api.news import _as_datetime_range

        start, _ = _as_datetime_range("2026-09-20 10:00:00", None)
        assert start == "2026-09-20 10:00:00"

    def test_process_news_symbol_empty_without_symbol(self):
        from app.data.sources.cn.tushare.api.news import _process_news

        df = pd.DataFrame(
            [
                {
                    "title": "市场快讯",
                    "content": "内容A",
                    "datetime": "2026-12-04 10:00:00",
                    "channels": "",
                }
            ]
        )
        items = _process_news(df, source="eastmoney")
        assert items and items[0]["symbol"] == ""

    def test_process_news_symbol_clean_with_symbol(self):
        from app.data.sources.cn.tushare.api.news import _process_news

        df = pd.DataFrame(
            [
                {
                    "title": "平安银行公告",
                    "content": "000001 相关内容",
                    "datetime": "2026-12-04 10:00:00",
                    "channels": "公告",
                }
            ]
        )
        items = _process_news(df, source="eastmoney", symbol="000001.SZ")
        assert items and items[0]["symbol"] == "000001"

    def test_adapt_news_cleans_nan_symbol(self):
        """混合列表转 DataFrame 后 symbol 为 NaN 时，入库前清洗为 ""。"""
        raw = [
            {"title": "个股公告", "publish_time": "2026-12-04 09:00:00", "symbol": "000001"},
            {"title": "全市场快讯", "publish_time": "2026-12-04 10:00:00"},  # 无 symbol 键 → NaN
        ]
        out = TushareCNAdapter().adapt_news(pd.DataFrame(raw))
        assert [r.symbol for r in out] == ["000001", ""]

    def test_adapt_news_converts_datetime_publish_time(self):
        """datetime 型 publish_time 规范化为字符串（避免 Mongo Date 按 UTC 差 8 小时）。"""
        from datetime import datetime

        raw = [
            {
                "title": "快讯",
                "publish_time": datetime(2026, 12, 4, 10, 30, 0),
                "symbol": "",
            }
        ]
        out = TushareCNAdapter().adapt_news(pd.DataFrame(raw))
        assert out[0].publish_time == "2026-12-04 10:30:00"

    def test_akshare_adapt_news_cleans_nan_symbol(self):
        raw = [{"title": "全球财经", "publish_time": "2026-12-04 08:00:00"}]
        out = AKShareCNAdapter().adapt_news(pd.DataFrame(raw))
        assert out[0].symbol == ""


# ══════════════════════════════════════════════════════════════
# S5 报告期财务：去重规则 / 归母口径 / 权限分类
# ══════════════════════════════════════════════════════════════

class TestS5FinancialPeriod:
    def _indicator_df(self):
        return pd.DataFrame(
            [
                # 原始披露（update_flag=0，较早公告）
                {"ts_code": "000001.SZ", "ann_date": "20260428", "end_date": "20260331",
                 "update_flag": "0", "roe": 10.1},
                # 修正后（update_flag=1，较晚公告）——应被选中
                {"ts_code": "000001.SZ", "ann_date": "20260620", "end_date": "20260331",
                 "update_flag": "1", "roe": 10.9},
                # 另一家：只有一行
                {"ts_code": "600519.SH", "ann_date": "20260429", "end_date": "20260331",
                 "update_flag": "0", "roe": 30.0},
            ]
        )

    def test_pick_latest_prefers_updated_row(self):
        from app.data.sources.cn.tushare.api.financial import _pick_latest_statement

        out = _pick_latest_statement(self._indicator_df())
        by_code = {r["ts_code"]: r for _, r in out.iterrows()}
        assert by_code["000001.SZ"]["roe"] == 10.9
        assert by_code["600519.SH"]["roe"] == 30.0

    def test_pick_latest_prefers_consolidated_report_type(self):
        from app.data.sources.cn.tushare.api.financial import _pick_latest_statement

        df = pd.DataFrame(
            [
                # 调整前合并报表（5）：数据变更后保留的原数据
                {"ts_code": "000002.SZ", "ann_date": "20260830", "end_date": "20260630",
                 "report_type": "5", "update_flag": "1", "roe": 8.0},
                # 合并报表（1）：最新口径——应被选中
                {"ts_code": "000002.SZ", "ann_date": "20260830", "end_date": "20260630",
                 "report_type": "1", "update_flag": "1", "roe": 8.5},
                # 母公司报表（6）不参与
                {"ts_code": "000002.SZ", "ann_date": "20260830", "end_date": "20260630",
                 "report_type": "6", "update_flag": "1", "roe": 7.0},
            ]
        )
        out = _pick_latest_statement(df)
        assert len(out) == 1
        assert out.iloc[0]["roe"] == 8.5

    def test_pick_latest_keeps_multiple_periods_per_symbol(self):
        """逐股口径（subset 含 end_date）：多报告期各自保留一行。"""
        from app.data.sources.cn.tushare.api.financial import _pick_latest_statement

        df = self._indicator_df()
        df = pd.concat(
            [
                df,
                pd.DataFrame(
                    [
                        {"ts_code": "000001.SZ", "ann_date": "20260128", "end_date": "20251231",
                         "update_flag": "0", "roe": 11.0},
                    ]
                ),
            ],
            ignore_index=True,
        )
        out = _pick_latest_statement(df, subset=("ts_code", "end_date"))
        periods = {(r["ts_code"], r["end_date"]) for _, r in out.iterrows()}
        assert ("000001.SZ", "20260331") in periods
        assert ("000001.SZ", "20251231") in periods

    def test_income_period_fields_use_attr_profit(self):
        """批量利润表字段：归母净利润（n_income_attr_p）+ 去重键。"""
        from app.data.sources.cn.tushare.api.financial import _INCOME_PERIOD_FIELDS

        assert "n_income_attr_p" in _INCOME_PERIOD_FIELDS
        assert "report_type" in _INCOME_PERIOD_FIELDS
        assert "update_flag" in _INCOME_PERIOD_FIELDS
        assert "n_income" not in [f.strip() for f in _INCOME_PERIOD_FIELDS.split(",")]

    def test_indicator_period_fields_request_update_flag(self):
        """fina_indicator 的 update_flag 是非默认输出，必须显式请求。"""
        from app.data.sources.cn.tushare.api.financial import _FINA_INDICATOR_PERIOD_FIELDS

        assert "update_flag" in _FINA_INDICATOR_PERIOD_FIELDS

    def test_adapter_net_profit_prefers_attr_p(self):
        """批量合并记录的 net_profit 走归母口径。"""
        raw = pd.DataFrame(
            [
                {
                    "ts_code": "000001.SZ",
                    "end_date": "20260331",
                    "statement_type": "indicator",
                    "total_revenue": 100.0,
                    "n_income_attr_p": 25.0,
                    "n_income": 30.0,  # 含少数股东损益
                }
            ]
        )
        out = TushareCNAdapter().adapt_financial_data(raw)
        assert out[0].net_profit == 25.0

    def test_classify_error_permission_is_credits_not_token(self):
        """无错误码的「权限」消息归积分/权限不足（不可重试），不再误判 Token 失效。"""
        exc = Exception("抱歉，您没有访问该接口的权限")
        classified = classify_tushare_error(exc, "tushare", "financial", 5000)
        assert isinstance(classified, InsufficientCreditsError)
        assert not isinstance(classified, TokenInvalidError)

    def test_classify_error_token_message_still_token(self):
        classified = classify_tushare_error(Exception("token无效或没有登录"), "tushare", "x")
        assert isinstance(classified, TokenInvalidError)

    def test_classify_error_credits_message(self):
        classified = classify_tushare_error(Exception("积分不足"), "tushare", "x", 5000)
        assert isinstance(classified, InsufficientCreditsError)

    def test_call_period_all_remembers_vip_unavailable(self):
        """VIP 不可用被记住后，同进程后续调用不再发请求、直接抛权限异常。

        conn=None 走 _resolve_api 的不可用分支（模板返回 None，不发网络
        请求），可离线验证置位短路路径；「权限异常 → 置位」分支依赖真实
        上游响应，无法离线复现，由 classify_* 用例覆盖其分类逻辑。
        """
        import asyncio

        from app.data.sources.cn.tushare.api import financial as fin

        fin._vip_unavailable.pop("income_vip", None)
        try:
            # 未置位 + 源不可用：按模板语义返回 None（不抛）
            result = asyncio.run(
                fin._call_period_all(
                    None, "income_vip", "income", "20260331",
                    fin._INCOME_PERIOD_FIELDS,
                )
            )
            assert result is None
            # 置位后：短路抛权限异常，不再触达源
            fin._vip_unavailable["income_vip"] = "test: 权限不足"
            with pytest.raises(InsufficientCreditsError, match="本进程内已知不可用"):
                asyncio.run(
                    fin._call_period_all(
                        None, "income_vip", "income", "20260331",
                        fin._INCOME_PERIOD_FIELDS,
                    )
                )
        finally:
            fin._vip_unavailable.pop("income_vip", None)


# ══════════════════════════════════════════════════════════════
# S6 空结果 vs 故障的异常归类
# ══════════════════════════════════════════════════════════════

class TestS6EmptyVsFailure:
    @pytest.mark.parametrize("status", [400, 409, 422])
    def test_http_client_errors_are_non_retryable_failures(self, status):
        """HTTP 400/409/422 是确定性的请求侧错误：DataFormatError（DATA_INVALID，
        不可重试）——不能映射成 SERVICE_UNAVAILABLE（retry_policy 会白重试两次）。"""
        from app.data.sources.base.exceptions import DataFormatError
        from app.data.processor.retry_policy import is_retryable

        err = map_http_status_to_error(status, "x", "d", "boom")
        assert isinstance(err, DataFormatError), f"status={status}"
        assert not is_retryable(err), f"status={status} 不应被重试"

    def test_http_404_is_business_empty(self):
        """404 = 资源不存在（finnhub 等接口语义：未知标的）→ 业务性空结果。"""
        err = map_http_status_to_error(404, "x", "d")
        assert isinstance(err, EmptyResultError)

    def test_http_5xx_still_retryable(self):
        err = map_http_status_to_error(503, "x", "d")
        assert isinstance(err, DataSourceUnavailableError)
        from app.data.processor.retry_policy import is_retryable

        assert is_retryable(err)

    class _AlwaysAvailableConn:
        """满足 fetch_news 连接协议的最小真实对象（is_available 恒真）。"""

        def is_available(self) -> bool:
            return True

    @pytest.mark.asyncio
    async def test_news_all_strategies_failed_is_unavailable(self):
        """全部子策略失败 → DataSourceUnavailableError（源故障，熔断感知）。"""
        from app.data.sources.base.exceptions import DataSourceUnavailableError as DUE
        from app.data.sources.cn.tushare.api.news import fetch_news

        async def _fail(conn, symbol, limit, fs, fe, src=None):
            raise RuntimeError("源不可达")

        with pytest.raises(DUE, match="全部失败"):
            await fetch_news(
                self._AlwaysAvailableConn(), symbol="000001", limit=5,
                strategies=[("a", _fail), ("b", _fail)],
            )

    @pytest.mark.asyncio
    async def test_news_success_but_empty_is_empty_result(self):
        """至少一个子策略成功但无新闻（业务常态）→ EmptyResultError，不熔断。"""
        from app.data.sources.cn.tushare.api.news import fetch_news

        async def _ok_empty(conn, symbol, limit, fs, fe, src=None):
            return []

        with pytest.raises(EmptyResultError):
            await fetch_news(
                self._AlwaysAvailableConn(), symbol="000001", limit=5,
                strategies=[("a", _ok_empty)],
            )

    @pytest.mark.asyncio
    async def test_news_mixed_success_returns_items(self):
        """成功策略返回条目时正常聚合（注入策略走真实编排链）。"""
        from app.data.sources.cn.tushare.api.news import fetch_news

        async def _ok_items(conn, symbol, limit, fs, fe, src=None):
            return [{
                "title": "公告A", "content": "c", "publish_time": "2026-12-04 09:00:00",
                "symbol": symbol or "", "source": "t", "category": "x",
                "sentiment": "n", "importance": "l", "keywords": [],
                "data_source": "tushare", "original_source": "t",
            }]

        async def _fail(conn, symbol, limit, fs, fe, src=None):
            raise RuntimeError("网络断")

        out = await fetch_news(
            self._AlwaysAvailableConn(), symbol="000001", limit=5,
            strategies=[("a", _fail), ("b", _ok_items)],
        )
        assert [n["title"] for n in out] == ["公告A"]

    @pytest.mark.parametrize("code", [40001, 40002])
    def test_tushare_notfound_codes_are_empty_result(self, code):
        err = map_tushare_code(code, "tushare", "d", "无")
        assert isinstance(err, EmptyResultError)
        # 契约：EmptyResultError 是 DataNotFoundError 子类，code 仍为 EMPTY_RESULT
        assert isinstance(err, DataNotFoundError)
        assert err.code == DataErrorCode.EMPTY_RESULT

    def test_caller_empty_result_is_empty_result_error(self):
        """call_tushare 模板对「请求成功但空」抛 EmptyResultError（源码锚点）。"""
        from app.data.sources.tushare_common import caller

        source = inspect.getsource(caller.call_tushare)
        assert "raise EmptyResultError(" in source

    def test_dragon_tiger_scan_distinguishes_fault_from_empty(self):
        """30 天扫描吞错后按故障上抛、干净空扫描才是空结果（源码锚点）。"""
        from app.data.sources.cn.tushare.api import dragon_tiger

        source = inspect.getsource(dragon_tiger._fetch_by_symbol)
        assert "raise DataSourceUnavailableError(" in source
        assert "raise EmptyResultError(" in source

    def test_baostock_bse_rejects_as_symbol_not_found(self):
        """北交所股票对 BaoStock 是「标的不存在」（SYMBOL_NOT_FOUND，豁免熔断）。"""
        from app.data.sources.base.exceptions import SymbolNotFoundError
        from app.data.sources.cn.baostock.api.daily_quotes import _to_baostock_code

        with pytest.raises(SymbolNotFoundError):
            _to_baostock_code("920001")

    def test_quotes_batch_all_failed_is_failure(self):
        """akshare 批量行情策略链全失败 → 故障异常（源码锚点）。"""
        from app.data.sources.cn.akshare.api import quotes_batch

        source = inspect.getsource(quotes_batch.fetch_batch_quotes)
        assert "DataSourceUnavailableError" in source
        assert "raise DataNotFoundError" not in source


# ══════════════════════════════════════════════════════════════
# S7 排程表：依赖正确 / 单一时间源
# ══════════════════════════════════════════════════════════════

class TestS7Schedule:
    def _load_schedule(self):
        import os

        import yaml

        path = os.path.join(
            os.path.dirname(app_scheduler_cn_path()), "schedule.yaml"
        )
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def test_event_domains_do_not_depend_on_basic_info(self):
        conf = self._load_schedule()
        for domain in ("dragon_tiger", "block_trade", "margin_trading"):
            assert domain in conf, f"schedule.yaml 缺 {domain}"
            deps = conf[domain].get("depends_on") or []
            assert "basic_info" not in deps, f"{domain} 不消费股票列表，不应依赖 basic_info"

    def test_factor_scores_dependencies_include_quotes_and_adj(self):
        conf = self._load_schedule()
        deps = conf["factor_scores"].get("depends_on") or []
        for required in ("daily_quotes", "adj_factors", "financial_data"):
            assert required in deps

    def test_margin_schedule_cron_matches_yaml(self):
        from app.data.scheduler.jobs.cn import CNMarginTradingJob

        assert CNMarginTradingJob().get_cron() == "10 9 * * 1-5"

    def test_dragon_tiger_and_block_trade_crons_from_yaml(self):
        from app.data.scheduler.jobs.cn import CNBlockTradeJob, CNDragonTigerJob

        assert CNDragonTigerJob().get_cron() == "50 20 * * 1-5"
        assert CNBlockTradeJob().get_cron() == "10 21 * * 1-5"

    def test_intraday_job_not_scheduled(self):
        from app.data.scheduler.jobs.cn import CNIntradayQuotesJob

        with pytest.raises(NotImplementedError):
            CNIntradayQuotesJob().get_cron()


def app_scheduler_cn_path():
    """定位 cn 调度包目录（schedule.yaml 与其同目录）。"""
    from app.data.scheduler.jobs import cn as cn_pkg

    return cn_pkg.__file__


# ══════════════════════════════════════════════════════════════
# 追加任务 2：因子任务消费补算结果（K2-d 调度侧配合）
# ══════════════════════════════════════════════════════════════

class TestFactorBackfillAlert:
    def _alert(self, backfill):
        from app.data.scheduler.jobs.cn import _backfill_alert

        return _backfill_alert(backfill)

    def test_ok_with_no_failures_returns_none(self):
        assert self._alert({"status": "ok", "failed": [], "missing": []}) is None

    def test_partial_status_alerts(self):
        alert = self._alert({"status": "partial", "failed": [], "missing": ["2026-12-01"]})
        assert alert["backfill_status"] == "partial"
        assert alert["backfill_missing"] == ["2026-12-01"]

    def test_failed_dates_alert(self):
        alert = self._alert({"status": "ok", "failed": ["2026-11-28"], "missing": ["2026-11-28"]})
        assert alert["backfill_failed"] == ["2026-11-28"]

    def test_missing_status_with_failures(self):
        alert = self._alert({"failed": ["2026-12-02"]})
        assert alert["backfill_status"] == "failed"

    def test_non_dict_returns_none(self):
        assert self._alert(None) is None
        assert self._alert("ok") is None

    @pytest.mark.asyncio
    async def test_compute_end_to_end_clean_path(self, real_mongo_db):
        """空库全链路：compute 返回 skipped、补算 ok → 不产生告警字段。"""
        from app.data.scheduler.jobs.cn import CNFactorScoreJob

        result = await CNFactorScoreJob().compute()
        assert isinstance(result, dict)
        assert result.get("backfill", {}).get("status") == "ok"
        assert "backfill_status" not in result  # 无告警不污染摘要


# ══════════════════════════════════════════════════════════════
# 追加任务 3：BaoStock 复权因子字段映射
# ══════════════════════════════════════════════════════════════

class TestBaostockAdjFactors:
    def _df(self):
        # 实测字段（2026-12-04 游客账号，sh.600000 真实返回形态）
        return pd.DataFrame(
            [
                {
                    "code": "sh.600000",
                    "dividOperateDate": "2025-07-16",
                    "foreAdjustFactor": "0.954887",
                    "backAdjustFactor": "12.763991",
                    "adjustFactor": "0.954887",  # 服务端该行等于 fore，不可信
                },
                {
                    "code": "sh.600000",
                    "dividOperateDate": "2026-07-16",
                    "foreAdjustFactor": "1.000000",
                    "backAdjustFactor": "13.367013",
                    "adjustFactor": "1.000000",
                },
            ]
        )

    def test_maps_divid_operate_date_and_back_factor(self):
        """日期列取 dividOperateDate；adj_factor 取 backAdjustFactor（契约 1：
        实测后复权价/不复权价精确等于生效日最近的 backAdjustFactor）。"""
        from app.data.sources.cn.baostock.adapter import BaoStockCNAdapter

        out = BaoStockCNAdapter().adapt_adj_factors(self._df())
        assert len(out) == 2
        first, second = out
        assert first.trade_date == "2025-07-16"
        assert first.adj_factor == pytest.approx(12.763991)
        assert first.back_adj_factor == pytest.approx(12.763991)
        assert first.fore_adj_factor == pytest.approx(0.954887)
        assert second.adj_factor == pytest.approx(13.367013)
        assert all(r.symbol == "600000" for r in out)

    def test_rows_without_date_are_skipped(self):
        from app.data.sources.cn.baostock.adapter import BaoStockCNAdapter

        df = self._df()
        df.loc[0, "dividOperateDate"] = None
        out = BaoStockCNAdapter().adapt_adj_factors(df)
        assert len(out) == 1


# ══════════════════════════════════════════════════════════════
# 追加任务 4：港股逐股行情统一不复权
# ══════════════════════════════════════════════════════════════

class TestHKDailyQuotesUnadjusted:
    def test_akshare_hk_daily_uses_unadjusted(self):
        from app.data.sources.hk.akshare_hk.api import daily_quotes as hk_dq

        source = inspect.getsource(hk_dq.fetch_daily_quotes)
        assert 'adjust="qfq"' not in source
        assert 'adjust=""' in source


# ══════════════════════════════════════════════════════════════
# 追加任务（接口对齐）：top_list 区间按日展开
# ══════════════════════════════════════════════════════════════

class TestDragonTigerRangeByDay:
    def test_fetch_by_date_expands_range(self):
        """区间查询（调度全市场增量路径）按日展开逐日调 top_list
        （trade_date 必选，doc_id=106）——源码契约锚点。"""
        from app.data.sources.cn.tushare.api import dragon_tiger

        source = inspect.getsource(dragon_tiger._fetch_by_date)
        assert "_expand_range_days" in source
        assert "pd.concat" in source

    def test_range_day_limit_bounded(self):
        from app.data.sources.cn.tushare.api.dragon_tiger import _RANGE_DAY_LIMIT

        assert 1 <= _RANGE_DAY_LIMIT <= 62

    def test_block_trade_range_uses_paging(self):
        """block_trade 全市场（按日或区间）一律分页（单次上限 1000 行）。"""
        from app.data.sources.cn.tushare.api import block_trade

        source = inspect.getsource(block_trade.fetch_block_trade)
        assert "if not ts_code:" in source

    def test_expand_range_normal_window(self):
        from datetime import datetime

        from app.data.sources.cn.tushare.api.dragon_tiger import _expand_range_days

        days = _expand_range_days("2026-12-01", "2026-12-03",
                                  datetime(2026, 12, 4))
        assert days == ["20261201", "20261202", "20261203"]

    def test_expand_range_caps_future_default_end(self):
        """end 为远未来默认值（router.fetch 默认 2099）时收敛到今天，
        且截取以 start 为锚——不会推到全空调用的未来窗口。"""
        from datetime import datetime

        from app.data.sources.cn.tushare.api.dragon_tiger import _expand_range_days

        days = _expand_range_days("2026-12-03", "2099-12-31",
                                  datetime(2026, 12, 4))
        assert days == ["20261203", "20261204"]

    def test_expand_range_caps_long_stale_checkpoint(self):
        """checkpoint 长期未更新：自 start 截上限天数。"""
        from datetime import datetime

        from app.data.sources.cn.tushare.api.dragon_tiger import (
            _RANGE_DAY_LIMIT,
            _expand_range_days,
        )

        days = _expand_range_days("2026-01-01", "2026-12-04",
                                  datetime(2026, 12, 4))
        assert len(days) == _RANGE_DAY_LIMIT
        assert days[0] == "20260101"

    def test_expand_range_end_before_start_is_empty(self):
        from datetime import datetime

        from app.data.sources.cn.tushare.api.dragon_tiger import _expand_range_days

        assert _expand_range_days("2026-12-04", "2026-12-01",
                                  datetime(2026, 12, 4)) == []


# ══════════════════════════════════════════════════════════════
# 返工轮（2026-12-04 第四轮）：F2/F3/F5/F9/F10/F13/F14 + 日志级别 + 哨兵
# ══════════════════════════════════════════════════════════════

class _FakeTushareNewsAPI:
    """真实类：满足 tushare news 各策略对 conn.api 的调用协议，全部失败。"""

    def news(self, src=None, start_date=None, end_date=None):
        raise RuntimeError("快讯接口不可达")

    def major_news(self, start_date=None, end_date=None):
        raise RuntimeError("长篇通讯接口不可达")

    def cctv_news(self, date=None):
        raise RuntimeError("新闻联播接口不可达")


class _FakeTushareNewsConn:
    """真实类：is_available 恒真 + 上述失败 api。"""

    def __init__(self, api=None):
        self.api = api if api is not None else _FakeTushareNewsAPI()

    def is_available(self) -> bool:
        return True


class _UnavailableConn:
    """真实类：is_available 恒假（未配置数据源形态）。"""

    def is_available(self) -> bool:
        return False


class TestF2TushareNewsEmptyVsFault:
    @pytest.mark.asyncio
    async def test_default_chain_all_failed_is_unavailable(self):
        """默认链真实执行：无 symbol 时定向策略不适用，其余三通道全失败
        → DataSourceUnavailableError（修复前被恒成功的定向策略掩盖成
        EmptyResultError，逐标的豁免熔断）。"""
        from app.data.sources.cn.tushare.api.news import fetch_news

        with pytest.raises(DataSourceUnavailableError, match="全部失败"):
            await fetch_news(_FakeTushareNewsConn(), symbol=None, limit=5)

    @pytest.mark.asyncio
    async def test_targeted_strategy_not_applicable_without_symbol(self):
        """无 symbol 的定向策略抛「不适用」哨兵异常（既非成功也非失败）。"""
        from app.data.sources.cn.tushare.api.news import (
            _StrategyNotApplicable,
            _strategy_targeted,
        )

        with pytest.raises(_StrategyNotApplicable):
            await _strategy_targeted(_FakeTushareNewsConn(), None, 5, None, None)

    def test_fast_strategy_source_loop_logs_debug(self):
        """快讯源循环内的逐源失败是过程细节：DEBUG（全源失败的整体结论
        才打 WARNING）。"""
        from app.data.sources.cn.tushare.api import news as tushare_news

        source = inspect.getsource(tushare_news._strategy_fast)
        assert "logger.debug" in source
        assert "logger.warning" not in source

    def test_channel_failures_raise_instead_of_swallow(self):
        """直连通道吞异常返回 [] 会让「通道失败」伪装成「无新闻」：
        源码契约锚点（cn/shared/news_channels）。"""
        from app.data.sources.cn.shared import news_channels

        for fn_name in ("fetch_em_notices", "fetch_em_search", "fetch_sina_news"):
            source = inspect.getsource(getattr(news_channels, fn_name))
            assert "raise DataSourceUnavailableError" in source, fn_name


class TestF3AkshareNewsEmptyVsFault:
    @pytest.fixture(autouse=True)
    def _stock_name_cached(self):
        """预填名称缓存，避免测试触网解析股票名称（真实缓存，非 mock）。"""
        from app.data.sources.cn import stock_name_utils

        stock_name_utils._name_cache["000001"] = "测试股份"
        yield
        stock_name_utils._name_cache.pop("000001", None)

    @pytest.mark.asyncio
    async def test_all_channels_failed_is_unavailable(self):
        """全部通道失败 → DataSourceUnavailableError（源故障，熔断感知）。"""
        from app.data.sources.cn.akshare.api.news import fetch_news

        async def _fail():
            raise RuntimeError("通道断连")

        with pytest.raises(DataSourceUnavailableError, match="全部失败"):
            await fetch_news(
                symbol="000001", limit=5,
                channel_fns={"em_notices": _fail, "em_search": _fail, "sina": _fail},
            )

    @pytest.mark.asyncio
    async def test_success_but_empty_is_empty_result(self):
        """至少一个通道成功但无新闻（业务常态）→ EmptyResultError，
        不再给 AKShare 记失败（修复前每只无新闻股票都抛不可用，连续数只
        即熔断 AKShare 新闻域）。"""
        from app.data.sources.cn.akshare.api.news import fetch_news

        async def _ok_empty():
            return []

        with pytest.raises(EmptyResultError):
            await fetch_news(
                symbol="000001", limit=5,
                channel_fns={"em_notices": _ok_empty, "em_search": _ok_empty,
                             "sina": _ok_empty},
            )

    @pytest.mark.asyncio
    async def test_mixed_channels_aggregate_items(self):
        """成功通道的条目正常聚合（失败通道被记录但不阻断）。"""
        from app.data.sources.cn.akshare.api.news import fetch_news

        async def _fail():
            raise RuntimeError("通道断连")

        async def _items():
            return [{"title": "公告A", "content": "c", "symbol": "000001"}]

        out = await fetch_news(
            symbol="000001", limit=5,
            channel_fns={"em_notices": _items, "em_search": _fail, "sina": _fail},
        )
        assert [n["title"] for n in out] == ["公告A"]

    def test_market_news_distinguishes_empty_from_fault(self):
        """市场级快讯：调用失败抛不可用、成功但空抛 EmptyResultError
        （源码契约锚点）。"""
        from app.data.sources.cn.akshare.api.news import fetch_market_news

        source = inspect.getsource(fetch_market_news)
        assert "raise DataSourceUnavailableError" in source
        assert "raise EmptyResultError" in source


class TestF5DragonTigerByDateExecution:
    """真实执行 _fetch_by_date（修复前 now_config_tz() 带 tzinfo 与 naive
    end 比较必抛 TypeError，该分支从未被执行过）。"""

    class _API:
        def __init__(self):
            self.called_dates = []

        def top_list(self, trade_date=None):
            self.called_dates.append(trade_date)
            if trade_date == "20261201":
                import pandas as pd

                return pd.DataFrame(
                    {"ts_code": ["000001.SZ", "600000.SH"], "amount": [1.0, 2.0]}
                )
            import pandas as pd

            return pd.DataFrame()  # 空日期（非交易日/未上榜）

    class _Conn:
        def __init__(self, api):
            self.api = api

        def is_available(self):
            return True

    @pytest.mark.asyncio
    async def test_range_executes_and_merges(self):
        from app.data.sources.cn.tushare.api.dragon_tiger import _fetch_by_date

        api = self._API()
        df = await _fetch_by_date(
            self._Conn(api), start_date="2026-12-01", end_date="2026-12-02"
        )
        assert api.called_dates == ["20261201", "20261202"]
        assert len(df) == 2  # 空日期跳过，有榜日期合并

    @pytest.mark.asyncio
    async def test_all_empty_range_is_empty_result(self):
        from app.data.sources.cn.tushare.api.dragon_tiger import _fetch_by_date

        api = self._API()
        with pytest.raises(EmptyResultError):
            await _fetch_by_date(
                self._Conn(api), start_date="2026-12-02", end_date="2026-12-02"
            )


class TestF9BaostockAdjDailyExpansion:
    def test_expand_daily_shape_and_pre_event_baseline(self):
        """稀疏除权日因子 → 逐交易日：区间首日取 ≤ 该日最近事件的值
        （全历史稀疏表下不会因区间裁剪丢前值），事件后保持阶跃值。"""
        from app.data.sources.cn.baostock.api.daily_quotes import (
            _expand_adj_factors_daily,
        )

        daily = pd.DataFrame({"date": ["2025-01-02", "2025-06-10", "2025-06-11",
                                       "2025-06-12"]})
        sparse = pd.DataFrame({
            "dividOperateDate": ["2024-06-13", "2025-06-11"],
            "foreAdjustFactor": ["0.90", "0.80"],
            "backAdjustFactor": ["2.0", "3.0"],
        })
        out = _expand_adj_factors_daily(daily, sparse, "sh.600000")
        assert len(out) == 4
        assert out["backAdjustFactor"].tolist() == [2.0, 2.0, 3.0, 3.0]

    def test_expand_before_first_event_is_one(self):
        from app.data.sources.cn.baostock.api.daily_quotes import (
            _expand_adj_factors_daily,
        )

        daily = pd.DataFrame({"date": ["1999-11-09", "1999-11-10", "1999-11-11"]})
        sparse = pd.DataFrame({
            "dividOperateDate": ["1999-11-10"],
            "foreAdjustFactor": ["0.99"],
            "backAdjustFactor": ["1.0"],
        })
        out = _expand_adj_factors_daily(daily, sparse, "sh.600000")
        # 首个事件之前（1999-11-09）为基准 1.0（实测：600000 首个事件行
        # backAdjustFactor 即为 1.000000）
        assert out["backAdjustFactor"].tolist() == [1.0, 1.0, 1.0]

    def test_expand_never_divided_stock_all_one(self):
        """从未除权（稀疏表为空）→ 全 1.0，不再抛空结果。"""
        from app.data.sources.cn.baostock.api.daily_quotes import (
            _expand_adj_factors_daily,
        )

        daily = pd.DataFrame({"date": ["2026-01-05", "2026-01-06"]})
        out = _expand_adj_factors_daily(daily, None, "sz.301601")
        assert out["backAdjustFactor"].tolist() == [1.0, 1.0]
        out2 = _expand_adj_factors_daily(
            daily, pd.DataFrame(), "sz.301601"
        )
        assert out2["backAdjustFactor"].tolist() == [1.0, 1.0]

    def test_expand_feeds_adapter(self):
        """展开输出直接可被 BaoStockCNAdapter 规范化（列名对齐）。"""
        from app.data.sources.cn.baostock.adapter import BaoStockCNAdapter
        from app.data.sources.cn.baostock.api.daily_quotes import (
            _expand_adj_factors_daily,
        )

        daily = pd.DataFrame({"date": ["2025-06-10", "2025-06-11"]})
        sparse = pd.DataFrame({
            "dividOperateDate": ["2025-06-11"],
            "foreAdjustFactor": ["0.80"],
            "backAdjustFactor": ["3.0"],
        })
        out = _expand_adj_factors_daily(daily, sparse, "sh.600000")
        rows = BaoStockCNAdapter().adapt_adj_factors(out)
        assert len(rows) == 2
        assert [r.symbol for r in rows] == ["600000", "600000"]
        assert [r.trade_date for r in rows] == ["2025-06-10", "2025-06-11"]
        assert [r.adj_factor for r in rows] == [1.0, 3.0]
        assert rows[1].fore_adj_factor == 0.8

    def test_fetch_queries_full_history(self):
        """区间起点之前的除权事件不能丢：因子查询固定拉全历史
        （query_adjust_factor 按 dividOperateDate 裁剪区间，源码锚点）。"""
        from app.data.sources.cn.baostock.api import daily_quotes as bs_dq

        source = inspect.getsource(bs_dq.fetch_adj_factors)
        assert "start_date=_ADJ_FACTOR_HISTORY_START" in source
        assert bs_dq._ADJ_FACTOR_HISTORY_START == "1990-01-01"


class TestF10ProviderPropagation:
    @pytest.mark.asyncio
    async def test_delegate_propagates_classified_errors(self):
        """_delegate（HK/US tushare 族共用模板）：DataSourceError 子类
        原样上抛，不再降级为 None。"""
        from app.data.sources.hk.tushare_hk.provider import TushareHKProvider

        async def _empty():
            raise EmptyResultError("tushare_hk", "daily_quotes", "x")

        with pytest.raises(EmptyResultError):
            await TushareHKProvider()._delegate(_empty(), "行情")

    @pytest.mark.asyncio
    async def test_delegate_wraps_unexpected_exception(self):
        from app.data.sources.hk.tushare_hk.provider import TushareHKProvider

        async def _boom():
            raise RuntimeError("未预期")

        with pytest.raises(DataSourceUnavailableError):
            await TushareHKProvider()._delegate(_boom(), "行情")

    @pytest.mark.asyncio
    async def test_call_raises_when_api_unresolved(self):
        """Token 未配置 / 连接失败 → 故障异常，不再以 None 伪装空结果。"""
        from app.data.sources.tushare_common.base_provider import TushareBaseProvider

        provider = TushareBaseProvider.__new__(TushareBaseProvider)
        provider.name = "probe"
        provider._get_api = lambda: None
        provider.DOMAIN_ENDPOINTS = {"daily_quotes": "probe_daily"}
        with pytest.raises(DataSourceUnavailableError, match="未配置"):
            await provider._call("daily_quotes")

    @pytest.mark.asyncio
    async def test_cn_tushare_unavailable_conn_raises(self):
        """CN api 入口的 is_available 守卫：未配置抛故障，不返回 None。"""
        from app.data.sources.cn.tushare.api.news import fetch_news

        with pytest.raises(DataSourceUnavailableError, match="未配置"):
            await fetch_news(_UnavailableConn(), symbol="000001", limit=5)

    @pytest.mark.parametrize("module_path,provider_cls,domain_fn", [
        ("app.data.sources.hk.akshare_hk.provider", "AKShareHKProvider", "get_daily_quotes"),
        ("app.data.sources.hk.yfinance_hk.provider", "YFinanceHKProvider", "get_daily_quotes"),
        ("app.data.sources.hk.tencent_hk.provider", "TencentHKProvider", "get_market_quotes"),
        ("app.data.sources.us.yfinance.provider", "YFinanceUSProvider", "get_daily_quotes"),
        ("app.data.sources.us.finnhub.provider", "FinnhubUSProvider", "get_daily_quotes"),
        ("app.data.sources.us.alpha_vantage.provider", "AlphaVantageUSProvider", "get_daily_quotes"),
    ])
    def test_providers_do_not_swallow_to_none(self, module_path, provider_cls, domain_fn):
        """HK/US provider 的 except 块不再把异常吞成 None（None 被路由当
        业务空结果豁免熔断）——源码契约锚点。"""
        import importlib

        mod = importlib.import_module(module_path)
        source = inspect.getsource(getattr(getattr(mod, provider_cls), domain_fn))
        assert "except DataSourceError:" in source
        lines = source.split("\n")
        for i, line in enumerate(lines):
            stripped = line.lstrip()
            if not stripped.startswith("except "):
                continue
            base_indent = len(line) - len(stripped)
            for follow in lines[i + 1:]:
                follow_stripped = follow.lstrip()
                if not follow_stripped:
                    continue
                if len(follow) - len(follow_stripped) <= base_indent:
                    break  # 缩进回到 except 同级：已出块
                if "return None" in follow_stripped:
                    pytest.fail(
                        f"{provider_cls}.{domain_fn} 第 {i + 1} 行 except 块吞成 None"
                    )

    @pytest.mark.asyncio
    async def test_capability_gaps_raise_not_supported(self):
        """能力缺口（yfinance 不提供的域）→ NOT_SUPPORTED（豁免熔断），
        不再返回 None。"""
        from app.data.sources.base.error_codes import DataErrorCode
        from app.data.sources.us.yfinance.provider import YFinanceUSProvider

        with pytest.raises(Exception) as ei:
            await YFinanceUSProvider().get_daily_indicators(
                "AAPL", "2026-01-01", "2026-01-31"
            )
        assert getattr(ei.value, "code", None) == DataErrorCode.NOT_SUPPORTED


class TestF13BlockTradePageSize:
    @pytest.mark.asyncio
    async def test_paged_call_uses_interface_page_limit(self):
        """block_trade 分页显式传 page_size=1000（单页上限）：默认 4000 时
        首页最多回 1000 行即被当成末页，静默丢行。真实执行分页调用。"""
        from app.data.sources.cn.tushare.api.block_trade import fetch_block_trade

        captured = []

        class _API:
            def block_trade(self, trade_date=None, offset=0, limit=0):
                captured.append({"trade_date": trade_date, "offset": offset, "limit": limit})
                import pandas as pd

                if offset == 0:
                    return pd.DataFrame(
                        {"ts_code": [f"{i:06d}.SZ" for i in range(limit)]}
                    )
                return pd.DataFrame({"ts_code": [f"{i:06d}.SZ" for i in range(10)]})

        class _Conn:
            def __init__(self):
                self.api = _API()

            def is_available(self):
                return True

        df = await fetch_block_trade(_Conn(), trade_date="20261201")
        assert captured, "必须发起真实分页调用"
        assert all(c["limit"] == 1000 for c in captured), captured
        assert len(captured) >= 2, "首页满页（1000 行）必须继续翻页"
        assert len(df) == 1010


class TestF14BaostockStockBasicEmptyPassthrough:
    def test_except_tuple_passes_data_not_found(self):
        """EmptyResultError 必须透传：except 元组含 DataNotFoundError
        （修复前落进 except Exception 被包成「不可用」）。"""
        from app.data.sources.cn.baostock.api import stock_basic

        source = inspect.getsource(stock_basic.fetch_stock_list)
        assert "DataNotFoundError" in source
        assert "except Exception" in source


class TestReworkLoopLogLevels:
    """循环内逐条目输出一律 DEBUG（全市场逐标的同步时 WARNING 是万条量级）；
    「全部失败」的整体结论保留一条 WARNING。"""

    def test_quotes_batch_loop_body_failure_logs_debug(self):
        """策略循环内的逐策略失败用 DEBUG（整体全失败结论的 WARNING 保留）。"""
        from app.data.sources.cn.akshare.api import quotes_batch

        source = inspect.getsource(quotes_batch.fetch_batch_quotes)
        assert 'logger.debug(f"AKShare 批量行情 {strategy_name} 失败' in source

    @pytest.mark.parametrize("fn_name", [
        "_fetch_valuation_safe",
        "_fetch_turnover_from_quotes",
    ])
    def test_daily_indicators_helpers_log_debug(self, fn_name):
        """逐 code / 逐指标的子源失败用 DEBUG（子源全败由上层汇总告警）。"""
        from app.data.sources.cn.akshare.api import daily_indicators

        source = inspect.getsource(getattr(daily_indicators, fn_name))
        assert "logger.debug" in source, fn_name
        assert "logger.warning" not in source, fn_name


class TestS2SentinelExpansionRework:
    def test_missing_sentinel_fills_leading_one(self):
        """新浪 hfq 序列缺 1900 哨兵行时：首个因子行之前的交易日填基准
        1.0（尚无除权事件），不再静默入库 NaN。"""
        from app.data.sources.cn.akshare.api.adj_factors import _expand_to_daily

        daily = pd.DataFrame({"date": pd.to_datetime(
            ["2025-01-02", "2025-07-02", "2025-07-03"]
        ).astype("datetime64[ns]")})
        # 无 1900 哨兵：首行即首个除权事件（实测次新股票形态，事件行=1.0）
        sparse = pd.DataFrame({
            "date": pd.to_datetime(["2025-01-15", "2025-07-03"]).astype("datetime64[ns]"),
            "hfq_factor": ["1.0", "1.0053"],
            "qfq_factor": ["0.99", "0.995"],
        })
        out = _expand_to_daily(daily, sparse)
        assert out["hfq_factor"].tolist() == [1.0, 1.0, 1.0053]
        assert not out["hfq_factor"].isna().any()

    def test_asof_midgap_not_reset_to_one(self):
        """qfq/hfq 除权日集合不一致（outer 合并单侧缺失）时：中部 NaN
        在稀疏表内前向填充继承上一事件值，不会被头部规则重置成 1.0。"""
        from app.data.sources.cn.akshare.api.adj_factors import _expand_to_daily

        daily = pd.DataFrame({"date": pd.to_datetime(
            ["2025-06-11", "2025-06-12", "2025-08-01"]
        ).astype("datetime64[ns]")})
        sparse = pd.DataFrame({
            "date": pd.to_datetime(["2025-06-11", "2025-07-01"]).astype("datetime64[ns]"),
            "hfq_factor": ["2.0", None],   # 2025-07-01 行只有 qfq 值
            "qfq_factor": [None, "0.5"],
        })
        out = _expand_to_daily(daily, sparse)
        # 2025-08-01 取 ≤ 该日最近一行（2025-07-01），hfq 经 ffill 继承 2.0
        assert out["hfq_factor"].tolist() == [2.0, 2.0, 2.0]
        assert out["qfq_factor"].tolist() == [1.0, 1.0, 0.5]

    def test_all_nan_factor_series_still_raises(self):
        """hfq 整列无效（上游返回行但因子值全空）仍按空结果上抛
        （源码锚点：判定在展开之前的稀疏序列上）。"""
        from app.data.sources.cn.akshare.api import adj_factors as ak_adj

        source = inspect.getsource(ak_adj.fetch_adj_factors)
        assert "因子序列无有效值" in source
