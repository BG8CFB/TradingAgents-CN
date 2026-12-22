"""Tushare CN Adapter — 原始数据 → 标准 Schema。

转换规则：
- ts_code "000001.SZ" → symbol "000001"
- vol: 手 → 股（×100）
- amount: 千元 → 元（×1000）
- total_mv/circ_mv (daily_basic): 万元 → 元（×10000）
"""

import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, List

import pandas as pd

from app.data.core.as_of import cn_quote_time, financial_day
from app.data.sources.base.adapter import BaseAdapter
from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.corporate_actions import ActionComponent, combine_cn_actions
from app.data.schema.base.markets import MARKET_META, MarketType, get_full_symbol
from app.data.schema.base.types import _safe_float, _parse_date
from app.data.schema.domains.basic_info import StockBasicInfoSchema
from app.data.schema.domains.trade_calendar import TradeCalendarSchema
from app.data.schema.domains.daily_quotes import DailyQuotesSchema
from app.data.schema.domains.index_quotes import IndexQuotesSchema
from app.data.schema.domains.daily_indicators import DailyIndicatorsSchema
from app.data.schema.domains.adj_factors import AdjFactorsSchema
from app.data.schema.domains.financial_data import FinancialDataSchema
from app.data.schema.domains.stock_news import StockNewsSchema
from app.data.schema.domains.market_quotes import MarketQuotesSchema
from app.data.schema.domains.money_flow import MoneyFlowSchema
from app.data.schema.domains.margin_trading import MarginTradingSchema
from app.data.schema.domains.dragon_tiger import DragonTigerSchema
from app.data.schema.domains.block_trade import BlockTradeSchema
from app.data.schema.domains.intraday_quotes import IntradayQuotesSchema
from app.data.schema.domains.corporate_actions import CorporateActionsSchema

logger = logging.getLogger(__name__)


_TUSHARE_ACTION_SOURCE = "tushare"
_TUSHARE_ACTION_DOMAIN = "corporate_actions"
_TUSHARE_DISTRIBUTION = "实施分配"
_TUSHARE_IMPLEMENTED = "实施"
_TUSHARE_ACTION_REQUIRED_COLUMNS = (
    "ts_code",
    "div_proc",
    "ex_date",
    "imp_ann_date",
    "end_date",
    "cash_div_tax",
    "stk_bo_rate",
    "stk_co_rate",
    "stk_div",
)


def _action_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(value, str) and not value.strip()


def _action_iso_date(
    value: Any, *, field: str, context: str, required: bool
) -> str | None:
    if _action_missing(value):
        if required:
            raise DataFormatError(
                _TUSHARE_ACTION_SOURCE,
                _TUSHARE_ACTION_DOMAIN,
                f"{context}: 缺少 {field}",
            )
        return None
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        raw = str(value).strip()
        if isinstance(value, float) and value.is_integer():
            raw = str(int(value))
        compact = raw.replace("-", "")
        if len(compact) != 8 or not compact.isdigit():
            raise DataFormatError(
                _TUSHARE_ACTION_SOURCE,
                _TUSHARE_ACTION_DOMAIN,
                f"{context}: {field} 日期格式非法 {value!r}",
            )
        try:
            parsed = datetime.strptime(compact, "%Y%m%d").date()
        except ValueError as exc:
            raise DataFormatError(
                _TUSHARE_ACTION_SOURCE,
                _TUSHARE_ACTION_DOMAIN,
                f"{context}: {field} 不是有效日期 {value!r}",
            ) from exc
    return parsed.strftime("%Y-%m-%d")


def _action_decimal(value: Any, *, field: str, context: str) -> Decimal:
    """解析源数值；缺失/NaN 视为 0，非有限或非数字报字段异常。"""
    if _action_missing(value):
        return Decimal("0")
    if isinstance(value, bool):
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: {field} 必须为数值 {value!r}",
        )
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    else:
        text = str(value).strip()
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: {field} 无法解析为数值 {value!r}",
        ) from exc
    if not amount.is_finite():
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: {field} 必须为有限数值 {value!r}",
        )
    return amount


def _action_symbol(ts_code: Any, *, context: str) -> str:
    if _action_missing(ts_code):
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: 缺少 ts_code",
        )
    raw = str(ts_code).strip().upper()
    parts = raw.split(".")
    code = parts[0]
    if len(code) != 6 or not code.isdigit():
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: ts_code 代码非法 {ts_code!r}",
        )
    if len(parts) > 2 or (len(parts) == 2 and parts[1] not in {"SH", "SZ", "BJ"}):
        raise DataFormatError(
            _TUSHARE_ACTION_SOURCE,
            _TUSHARE_ACTION_DOMAIN,
            f"{context}: ts_code 交易所后缀非法 {ts_code!r}",
        )
    return code


def _financial_value(row: dict, *names: str) -> Any:
    """逐股与批量表字段按优先级取首个非空标量，零值同样有效。"""
    for key in names:
        value = row.get(key)
        if pd.notna(value) and str(value).strip():
            return value
    return None


def _parse_symbol_from_ts_code(ts_code: str) -> str:
    if isinstance(ts_code, str) and "." in ts_code:
        return ts_code.split(".")[0]
    return str(ts_code).zfill(6)


def _parse_exchange(ts_code: str) -> str:
    if not isinstance(ts_code, str) or "." not in ts_code:
        return ""
    suffix = ts_code.split(".")[1].upper()
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}.get(suffix, suffix)


def _net_inflow(buy_amount: Any, sell_amount: Any) -> Any:
    """计算资金净流入（买入额 - 卖出额），单位万元 → 元。

    Tushare moneyflow 返回的 buy_xxx_amount / sell_xxx_amount 单位为万元，
    净流入 = (buy - sell) * 10000。当任一端缺失时返回 None。
    """
    buy = _safe_float(buy_amount)
    sell = _safe_float(sell_amount)
    if buy is None or sell is None:
        return None
    return (buy - sell) * 10000


class TushareCNAdapter(BaseAdapter):
    """Tushare A 股数据标准化适配器。"""

    def __init__(self, provider=None):
        super().__init__(provider=provider, market="CN", source_name="tushare")

    # ── basic_info ──

    def adapt_basic_info(self, raw: Any) -> List[StockBasicInfoSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            ts_code = str(get("ts_code", ""))
            symbol = str(
                get("symbol", "") or _parse_symbol_from_ts_code(ts_code)
            ).zfill(6)
            exchange = _parse_exchange(ts_code)
            # 交易所代码与证券后缀不同。未知后缀保留原值，不能仅凭历史号段推为北交所。
            full_symbol = ts_code if exchange else symbol
            if exchange in MARKET_META[MarketType.CN].exchanges:
                full_symbol = get_full_symbol(symbol, "CN", exchange)
            results.append(
                StockBasicInfoSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    name=get("name", ""),
                    full_symbol=full_symbol,
                    exchange=exchange,
                    industry=get("industry"),
                    list_status=get("list_status"),
                    list_date=_parse_date(get("list_date")),
                    delist_date=_parse_date(get("delist_date")),
                    currency="CNY",
                )
            )
        return results

    # ── trade_calendar ──

    def adapt_trade_calendar(self, raw: Any) -> List[TradeCalendarSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            cal_date = _parse_date(get("cal_date"))
            if not cal_date:
                continue
            results.append(
                TradeCalendarSchema(
                    symbol="__calendar__",
                    market="CN",
                    data_source="tushare",
                    exchange=get("exchange", "SSE"),
                    cal_date=cal_date,
                    is_open=bool(get("is_open", 1)),
                    pretrade_date=_parse_date(get("pretrade_date")),
                )
            )
        return results

    # ── daily_quotes ──

    def adapt_daily_quotes(self, raw: Any) -> List[DailyQuotesSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            trade_date = _parse_date(get("trade_date"))
            if not trade_date:
                continue

            # 单位转换: 手→股, 千元→元
            volume = _safe_float(get("vol") or get("volume"))
            if volume is not None:
                volume = volume * 100

            amount = _safe_float(get("amount") or get("turnover"))
            if amount is not None:
                amount = amount * 1000

            close = _safe_float(get("close"))
            pre_close = _safe_float(get("pre_close") or get("preclose"))
            change = _safe_float(get("change"))
            pct_chg = _safe_float(get("pct_chg"))

            if change is None and close is not None and pre_close is not None:
                change = round(close - pre_close, 4)
            if (
                pct_chg is None
                and close is not None
                and pre_close is not None
                and pre_close != 0
            ):
                pct_chg = round((close - pre_close) / pre_close * 100, 4)

            results.append(
                DailyQuotesSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=trade_date,
                    period="daily",
                    open=_safe_float(get("open")),
                    high=_safe_float(get("high")),
                    low=_safe_float(get("low")),
                    close=close,
                    pre_close=pre_close,
                    change=change,
                    pct_chg=pct_chg,
                    volume=volume,
                    amount=amount,
                    turnover_rate=_safe_float(get("turn") or get("turnover_rate")),
                )
            )
        return results

    # ── index_quotes ──

    def adapt_index_quotes(self, raw: Any) -> List[IndexQuotesSchema]:
        """指数日线：symbol 为 ts_code 形态（000300.SH）原样保留（规范码即 ts_code）。"""
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = str(get("ts_code", "")).strip()
            trade_date = _parse_date(get("trade_date"))
            if not symbol or not trade_date:
                continue

            # index_daily 的 volume/amount 单位与 daily 一致（手/千元）
            volume = _safe_float(get("volume") or get("vol"))
            if volume is not None:
                volume = volume * 100
            amount = _safe_float(get("amount"))
            if amount is not None:
                amount = amount * 1000

            close = _safe_float(get("close"))
            pre_close = _safe_float(get("pre_close"))
            change = _safe_float(get("change"))
            pct_chg = _safe_float(get("pct_chg"))
            if change is None and close is not None and pre_close is not None:
                change = round(close - pre_close, 4)
            if (
                pct_chg is None
                and close is not None
                and pre_close is not None
                and pre_close != 0
            ):
                pct_chg = round((close - pre_close) / pre_close * 100, 4)

            results.append(
                IndexQuotesSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=trade_date,
                    open=_safe_float(get("open")),
                    high=_safe_float(get("high")),
                    low=_safe_float(get("low")),
                    close=close,
                    pre_close=pre_close,
                    change=change,
                    pct_chg=pct_chg,
                    volume=volume,
                    amount=amount,
                )
            )
        return results

    # ── daily_indicators ──

    def adapt_daily_indicators(self, raw: Any) -> List[DailyIndicatorsSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            trade_date = _parse_date(get("trade_date"))
            if not trade_date:
                continue

            # 万元 → 元
            total_mv = _safe_float(get("total_mv"))
            if total_mv is not None:
                total_mv = total_mv * 10000
            circ_mv = _safe_float(get("circ_mv"))
            if circ_mv is not None:
                circ_mv = circ_mv * 10000

            results.append(
                DailyIndicatorsSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=trade_date,
                    pe_ttm=_safe_float(get("pe_ttm")),
                    pb=_safe_float(get("pb")),
                    # 最新季度市净率只取输入明确给出的独立字段，不以 pb 代替
                    pb_mrq=_safe_float(get("pb_mrq")),
                    # daily_basic.ps 用最新年报营收，不能替代滚动十二个月口径。
                    ps_ttm=_safe_float(get("ps_ttm")),
                    turnover_rate=_safe_float(get("turnover_rate")),
                    turnover_rate_f=_safe_float(get("turnover_rate_f")),
                    total_mv=total_mv,
                    circ_mv=circ_mv,
                    volume_ratio=_safe_float(get("volume_ratio")),
                    dividend_yield=_safe_float(get("dv_ttm")),
                )
            )
        return results

    # ── adj_factors ──

    def adapt_adj_factors(self, raw: Any) -> List[AdjFactorsSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            trade_date = _parse_date(get("trade_date"))
            if not trade_date:
                continue
            results.append(
                AdjFactorsSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=trade_date,
                    adj_factor=_safe_float(get("adj_factor")),
                    fore_adj_factor=_safe_float(get("fore_adj_factor")),
                    back_adj_factor=_safe_float(get("back_adj_factor")),
                )
            )
        return results

    # ── financial_data ──

    def adapt_financial_data(self, raw: Any) -> List[FinancialDataSchema]:
        """保留报告期与实际可用日的区别，合并字段缺失时不补造日期。"""
        from .api.financial import effective_announcement

        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        results = []
        for row in df.to_dict("records"):
            code = _financial_value(row, "ts_code", "symbol")
            period = _financial_value(row, "report_period", "end_date")
            stmt_type = _financial_value(row, "statement_type") or self._detect_stmt_type(row)
            results.append(
                FinancialDataSchema(
                    symbol=_parse_symbol_from_ts_code(str(code)) if code is not None else "",
                    market="CN",
                    data_source="tushare",
                    report_period=financial_day(period),
                    statement_type=stmt_type,
                    announce_date=financial_day(effective_announcement(row)),
                    revenue=_safe_float(_financial_value(row, "revenue", "total_revenue")),
                    # 归母口径优先，n_income（含少数股东损益）仅作最后回退。
                    net_profit=_safe_float(_financial_value(row, "net_profit", "n_income_attr_p", "n_income")),
                    total_assets=_safe_float(row.get("total_assets")),
                    total_equity=_safe_float(_financial_value(row, "total_hldr_eqy_exc_min_int", "total_equity")),
                    roe=_safe_float(row.get("roe")),
                    roa=_safe_float(row.get("roa")),
                    gross_margin=_safe_float(_financial_value(row, "grossprofit_margin", "gross_margin")),
                    net_margin=_safe_float(row.get("netprofit_margin")),
                    debt_ratio=_safe_float(row.get("debt_to_assets")),
                    current_ratio=_safe_float(row.get("current_ratio")),
                    eps=_safe_float(row.get("eps")),
                    bps=_safe_float(row.get("bps")),
                    operating_cashflow=_safe_float(row.get("n_cashflow_act")),
                )
            )
        return results

    @staticmethod
    def _detect_stmt_type(row) -> str:
        keys = set(row.index) if isinstance(row, pd.Series) else set(row.keys())
        if keys & {"total_revenue", "oper_cost", "n_income"}:
            return "income"
        if keys & {"total_assets", "total_cur_assets", "total_hldr_eqy_exc_min_int"}:
            return "balance"
        if keys & {"n_cashflow_act", "n_cashflow_inv_act", "n_cashflow_fnc_act"}:
            return "cashflow"
        return "indicator"

    # ── news ──

    @staticmethod
    def _clean_news_symbol(value: Any) -> str:
        """新闻 symbol 清洗：NaN/None/"nan" → ""。

        混合列表转 DataFrame 时缺失键会变成 float NaN，直接 str() 会得到
        "nan" 字符串污染入库主键（news 域契约：symbol 缺失为 ""）。
        """
        if value is None:
            return ""
        if isinstance(value, float) and value != value:
            return ""
        text = str(value).strip()
        return "" if text.lower() == "nan" else text

    @staticmethod
    def _clean_news_time(value: Any) -> Any:
        """publish_time 规范化：datetime → ``YYYY-MM-DD HH:MM:SS`` 字符串。

        naive datetime 直接入库会被 Mongo 存成 Date 类型并按 UTC 解释
        （差 8 小时）；news 域契约是北京时间字符串。
        """
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        return value

    def adapt_news(self, raw: Any) -> List[StockNewsSchema]:
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            title = get("title", "")
            publish_time = self._clean_news_time(
                get("datetime", "") or get("publish_time", "")
            )
            symbol = self._clean_news_symbol(get("symbol", ""))
            content_hash = (
                StockNewsSchema.compute_hash(title, str(publish_time), symbol)
                if title
                else None
            )
            results.append(
                StockNewsSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    title=title,
                    content=get("content"),
                    content_hash=content_hash,
                    source=get("source") or get("channels", ""),
                    publish_time=publish_time,
                    url=get("url"),
                    type=get("type") or get("category"),
                    summary=get("summary"),
                )
            )
        return results

    # ── market_quotes ──

    def adapt_market_quotes(self, raw: Any) -> List[MarketQuotesSchema]:
        """rt_k 成交量、金额已是股和元。旧字段仅在正式字段缺失时补入。"""
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for row in df.to_dict("records"):
            code = _financial_value(row, "ts_code", "symbol")
            if code is None:
                continue
            close = _safe_float(_financial_value(row, "close", "price"))
            pre_close = _safe_float(_financial_value(row, "pre_close"))
            pct_chg = _safe_float(_financial_value(row, "pct_chg", "change_percent"))
            # 停牌等情况下的零价照实保留，但不能据此推导出跌幅 100%。
            if (
                pct_chg is None
                and close is not None and close > 0
                and pre_close is not None and pre_close > 0
            ):
                pct_chg = round((close - pre_close) / pre_close * 100, 4)
            volume = _safe_float(_financial_value(row, "vol", "volume"))
            amount = _safe_float(_financial_value(row, "amount", "turnover"))
            trade_date, last_updated = cn_quote_time(
                _financial_value(row, "trade_date"), _financial_value(row, "trade_time", "update_time")
            )

            results.append(
                MarketQuotesSchema(
                    symbol=_parse_symbol_from_ts_code(str(code)),
                    market="CN",
                    data_source="tushare",
                    open=_safe_float(_financial_value(row, "open")),
                    high=_safe_float(_financial_value(row, "high")),
                    low=_safe_float(_financial_value(row, "low")),
                    close=close,
                    pre_close=pre_close,
                    pct_chg=pct_chg,
                    volume=volume,
                    amount=amount,
                    turnover_rate=_safe_float(_financial_value(row, "turnover_rate", "turn")),
                    last_price=close,
                    last_volume=volume,
                    last_updated=last_updated,
                    trade_date=trade_date,
                )
            )
        return results

    # ── money_flow ──

    def adapt_money_flow(self, raw: Any) -> List[MoneyFlowSchema]:
        """Tushare moneyflow → MoneyFlowSchema

        单位转换: 万元 → 元（×10000）
        """
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            td = _parse_date(get("trade_date"))
            if not td:
                continue

            # 万元 → 元；净流入 = 买入额 - 卖出额。直接用 buy 字段会导致净流入全部偏大。
            huge_net_inflow = _net_inflow(get("buy_elg_amount"), get("sell_elg_amount"))
            large_net_inflow = _net_inflow(get("buy_lg_amount"), get("sell_lg_amount"))
            medium_net_inflow = _net_inflow(get("buy_md_amount"), get("sell_md_amount"))
            small_net_inflow = _net_inflow(get("buy_sm_amount"), get("sell_sm_amount"))
            # MoneyFlowSchema.main_net_inflow 的契约是“主力净流入（元）”。
            # Tushare moneyflow 没有直接给出主力口径的 main_net_inflow；net_mf_amount
            # 是另一套净额字段（可与超大单+大单净额方向/金额不一致）。按 A 股通行
            # 主力口径，以超大单+大单逐档净额求和；分档缺失时留空，不能把
            # net_mf_amount 直接当作 main_net_inflow。
            if huge_net_inflow is not None and large_net_inflow is not None:
                main_net_inflow = huge_net_inflow + large_net_inflow
            else:
                main_net_inflow = None

            results.append(
                MoneyFlowSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=td,
                    main_net_inflow=main_net_inflow,
                    main_net_inflow_pct=None,  # Tushare moneyflow 无主力净流入占比字段
                    huge_net_inflow=huge_net_inflow,
                    large_net_inflow=large_net_inflow,
                    medium_net_inflow=medium_net_inflow,
                    small_net_inflow=small_net_inflow,
                )
            )
        return results

    # ── margin_trading ──

    def adapt_margin_trading(self, raw: Any) -> List[MarginTradingSchema]:
        """Tushare margin_detail → MarginTradingSchema"""
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            td = _parse_date(get("trade_date"))
            if not td:
                continue
            results.append(
                MarginTradingSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=td,
                    margin_balance=_safe_float(get("rzye")),
                    short_balance=_safe_float(get("rqye")),
                    margin_buy_amount=_safe_float(get("rzmre")),
                    short_sell_volume=_safe_float(get("rqmcl")),
                    total_balance=_safe_float(get("rzrqye")),
                    short_volume=_safe_float(get("rqyl")),
                )
            )
        return results

    # ── dragon_tiger ──

    def adapt_dragon_tiger(self, raw: Any) -> List[DragonTigerSchema]:
        """Tushare top_list → DragonTigerSchema"""
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            td = _parse_date(get("trade_date"))
            if not td:
                continue
            results.append(
                DragonTigerSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=td,
                    name=str(get("name", "")),
                    close=_safe_float(get("close")),
                    pct_chg=_safe_float(get("pct_change")),
                    reason=str(get("reason", "")),
                    buy_amount=_safe_float(get("l_buy")),
                    sell_amount=_safe_float(get("l_sell")),
                    net_amount=_safe_float(get("net_amount")),
                )
            )
        return results

    # ── block_trade ──

    def adapt_block_trade(self, raw: Any) -> List[BlockTradeSchema]:
        """Tushare block_trade → BlockTradeSchema

        官方单位 vol 为万股、amount 为万元（doc_id=161），统一乘以 10,000
        转为标准股、元。用 Decimal 放大避免二进制浮点误差，缺失值保持 None。
        """
        from decimal import Decimal, InvalidOperation

        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []

        ten_thousand = Decimal("10000")

        def _wan_to_standard(value: Any) -> Any:
            number = _safe_float(value)
            if number is None:
                return None
            try:
                return float(Decimal(str(number)) * ten_thousand)
            except InvalidOperation:
                return None

        results = []
        for _, row in df.iterrows():
            get = row.get
            symbol = _parse_symbol_from_ts_code(str(get("ts_code", "")))
            td = _parse_date(get("trade_date"))
            if not td:
                continue
            results.append(
                BlockTradeSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    trade_date=td,
                    name=str(get("name", "")),
                    price=_safe_float(get("price")),
                    volume=_wan_to_standard(get("vol")),
                    amount=_wan_to_standard(get("amount")),
                    buyer=str(get("buyer", "")),
                    seller=str(get("seller", "")),
                )
            )
        return results

    # ── corporate_actions ──

    def adapt_corporate_actions(self, raw: Any) -> List[CorporateActionsSchema]:
        """Tushare dividend → ActionComponent → CorporateActionsSchema。

        仅映射 div_proc='实施' 的记录；实施公告日取 imp_ann_date，报告期取
        end_date，现金只取税前 cash_div_tax，送红/转增分别取 stk_bo_rate /
        stk_co_rate（stk_div 仅用于拒绝无法拆分的合计），现金到账日取
        pay_date，送转到账日取 div_listdate。
        """
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        missing = [
            column
            for column in _TUSHARE_ACTION_REQUIRED_COLUMNS
            if column not in df.columns
        ]
        if missing:
            raise DataFormatError(
                _TUSHARE_ACTION_SOURCE,
                _TUSHARE_ACTION_DOMAIN,
                f"dividend 缺少必要列 {missing}",
            )
        components: list[ActionComponent] = []
        for position, (_, row) in enumerate(df.iterrows()):
            get = row.get
            div_proc = get("div_proc")
            if _action_missing(div_proc) or str(div_proc).strip() != _TUSHARE_IMPLEMENTED:
                continue
            base_context = f"dividend row={position}"
            symbol = _action_symbol(get("ts_code"), context=base_context)
            ex_date = _action_iso_date(
                get("ex_date"),
                field="ex_date",
                context=f"{base_context} symbol={symbol}",
                required=True,
            )
            context = f"{base_context} symbol={symbol} ex_date={ex_date}"
            announce_date = _action_iso_date(
                get("imp_ann_date"),
                field="imp_ann_date",
                context=context,
                required=True,
            )
            report_period = _action_iso_date(
                get("end_date"),
                field="end_date",
                context=context,
                required=True,
            )
            record_date = _action_iso_date(
                get("record_date"), field="record_date", context=context, required=False
            )
            cash_pay_date = _action_iso_date(
                get("pay_date"), field="pay_date", context=context, required=False
            )
            stock_pay_date = _action_iso_date(
                get("div_listdate"),
                field="div_listdate",
                context=context,
                required=False,
            )

            cash_tax = _action_decimal(
                get("cash_div_tax"), field="cash_div_tax", context=context
            )
            bonus_rate = _action_decimal(
                get("stk_bo_rate"), field="stk_bo_rate", context=context
            )
            transfer_rate = _action_decimal(
                get("stk_co_rate"), field="stk_co_rate", context=context
            )
            stock_total = _action_decimal(
                get("stk_div"), field="stk_div", context=context
            )

            def _add(action_type: str, per_share: Decimal, pay_date: str | None) -> None:
                components.append(
                    ActionComponent(
                        symbol=symbol,
                        ex_date=ex_date,
                        action_type=action_type,
                        announce_date=announce_date,
                        per_share=per_share,
                        report_period=report_period,
                        distribution=_TUSHARE_DISTRIBUTION,
                        record_date=record_date,
                        pay_date=pay_date,
                    )
                )

            if cash_tax != 0:
                _add("cash_dividend", cash_tax, cash_pay_date)
            if stock_total < 0:
                raise DataFormatError(
                    _TUSHARE_ACTION_SOURCE,
                    _TUSHARE_ACTION_DOMAIN,
                    f"{context}: stk_div 不得为负 {stock_total}",
                )
            if stock_total > 0 and bonus_rate == 0 and transfer_rate == 0:
                raise DataFormatError(
                    _TUSHARE_ACTION_SOURCE,
                    _TUSHARE_ACTION_DOMAIN,
                    f"{context}: 仅有 stk_div={stock_total} 合计，无法区分送股与转增",
                )
            if bonus_rate != 0:
                _add("bonus_issue", bonus_rate, stock_pay_date)
            if transfer_rate != 0:
                _add("capital_transfer", transfer_rate, stock_pay_date)
        if not components:
            return []
        return combine_cn_actions(components, data_source=_TUSHARE_ACTION_SOURCE)

    # ── intraday_quotes ──

    def adapt_intraday_quotes(self, raw: Any) -> List[IntradayQuotesSchema]:
        """Tushare stk_mins → IntradayQuotesSchema"""
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            get = row.get
            ts_code = str(get("ts_code", ""))
            symbol = _parse_symbol_from_ts_code(ts_code)
            dt = str(get("trade_time", ""))
            if not dt:
                continue
            # 单位转换与日线一致：手→股（×100），千元→元（×1000）
            vol = _safe_float(get("vol"))
            amt = _safe_float(get("amount"))
            results.append(
                IntradayQuotesSchema(
                    symbol=symbol,
                    market="CN",
                    data_source="tushare",
                    datetime=dt,
                    freq="30min",
                    open=_safe_float(get("open")),
                    close=_safe_float(get("close")),
                    high=_safe_float(get("high")),
                    low=_safe_float(get("low")),
                    volume=vol * 100 if vol is not None else None,
                    amount=amt * 1000 if amt is not None else None,
                )
            )
        return results
