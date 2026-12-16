"""AKShare CN Adapter — 原始数据 → 标准 Schema。

单位口径（2026-12-17 实测 akshare 1.20.78 的东财/新浪/腾讯接口）：
- 东财日线/快照/分钟线（stock_zh_a_hist_em、stock_zh_a_spot_em、
  stock_zh_a_hist_min_em）：成交量单位为「手」（×100 → 股），成交额单位为「元」。
- 新浪日线/快照/分钟线回退（stock_zh_a_hist_sina、stock_zh_a_spot_sina、
  stock_zh_a_hist_min_sina）：volume 单位为「股」，amount 单位为「元」，不换算。
- 腾讯批量快照（qt.gtimg.cn）：volume 单位为「手」（×100），amount 单位为「万元」（×10000）。
- 大宗交易（stock_dzjy_mrmx）：成交量单位为「股」，成交额单位为「元」。
"""

import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from app.data.sources.base.adapter import BaseAdapter
from app.data.schema.base.types import _safe_float, _safe_int, _parse_date
from app.data.schema.domains.basic_info import StockBasicInfoSchema
from app.data.schema.domains.daily_quotes import DailyQuotesSchema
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
from app.data.schema.domains.sector_quotes import SectorQuotesSchema
from app.data.schema.domains.dividend import DividendSchema
from app.data.schema.domains.shareholder import ShareholderSchema
from app.data.schema.domains.research_reports import ResearchReportSchema
from app.data.schema.domains.announcements import AnnouncementSchema

logger = logging.getLogger(__name__)


from app.data.sources.cn.stock_name_utils import infer_exchange as _infer_exchange  # noqa: E402 (intentional late import)


_VOLUME_UNIT_FACTORS: Dict[str, float] = {"股": 1.0, "手": 100.0}
_AMOUNT_UNIT_FACTORS: Dict[str, float] = {"元": 1.0, "千元": 1e3, "万元": 1e4}


# AKShare 市值字段单位映射表（按接口名声明，是 AKShare 接口的稳定契约）。
# schema 统一以"元"为单位存储市值，adapter 出口按映射表归一化。
#   - stock_zh_valuation_baidu（百度股市通）→ 亿元（数值 × 1e8 转元）
#   - stock_zh_a_spot_em（东方财富实时）→ 元（数值本身已是元）
#   - stock_zh_a_st_em / 其它 spot 类 → 元
# 未声明接口默认按"元"处理（不换算）；调用方若发现新接口单位异常，应在此显式登记。
_AKSHARE_MV_UNIT_BY_INTERFACE: Dict[str, str] = {
    "stock_zh_valuation_baidu": "亿元",
    "stock_zh_a_spot_em": "元",
    "stock_zh_a_st_em": "元",
}


def _convert_mv(value: Optional[float], unit: str) -> Optional[float]:
    """按声明单位把市值归一化为元。"""
    if value is None:
        return None
    if unit == "亿元":
        return value * 1e8
    if unit == "万元":
        return value * 1e4
    return value  # "元" 或未知单位 → 原值


def _is_missing(value: Any) -> bool:
    """判断字段值是否缺失：None / NaN / NaT / 空白字符串（0 与 0.0 不算缺失）。"""
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip()
        return text == "" or text.lower() in ("nan", "none", "nat", "null")
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        return False
    return False


def _first_not_none(row: Any, *keys: str) -> Any:
    """按候选键顺序返回第一个非缺失值；合法 0 值保留，不受 `or` 假值影响。"""
    for key in keys:
        value = row.get(key)
        if not _is_missing(value):
            return value
    return None


def _first_field(row: Any, *keys: str) -> Tuple[Optional[str], Any]:
    """与 `_first_not_none` 相同，同时返回命中的键名（用于按键判断单位口径）。"""
    for key in keys:
        value = row.get(key)
        if not _is_missing(value):
            return key, value
    return None, None


def _row_has(row: Any, key: str) -> bool:
    """行是否包含指定列（iterrows 的 Series 才有 index）。"""
    try:
        return key in row.index
    except AttributeError:
        return False


def _to_dataframe(raw: Any) -> pd.DataFrame:
    """把 Provider 原始数据统一成 DataFrame。

    quotes_batch 返回 `{symbol: {字段: 值}}`，直接 `pd.DataFrame(raw)` 会得到
    转置后的帧；这里按行展开并以键补齐 symbol。
    """
    if isinstance(raw, pd.DataFrame):
        return raw
    if raw is None:
        return pd.DataFrame()
    if isinstance(raw, dict) and raw and all(isinstance(v, dict) for v in raw.values()):
        df = pd.DataFrame.from_dict(raw, orient="index")
        if "symbol" not in df.columns:
            df.insert(0, "symbol", [str(i) for i in df.index])
        return df
    return pd.DataFrame(raw)


def _normalize_symbol(value: Any) -> str:
    """标准化 A 股代码为 6 位数字：兼容 int/float、sh/sz/bj 前后缀与 000001.SZ。"""
    if _is_missing(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    lower = text.lower()
    for prefix in ("sh.", "sz.", "bj."):
        if lower.startswith(prefix):
            text = text[len(prefix):]
            lower = text.lower()
            break
    for suffix in (".sh", ".sz", ".bj", ".ss"):
        if lower.endswith(suffix):
            text = text[: -len(suffix)]
            lower = text.lower()
            break
    if lower.startswith(("sh", "sz", "bj")) and text[2:].isdigit():
        text = text[2:]
    if text.isdigit():
        return text.zfill(6) if len(text) <= 6 else text
    return text


def _parse_datetime_text(value: Any) -> Optional[str]:
    """把时间字段转为字符串；datetime/Timestamp 格式化为 YYYY-MM-DD HH:MM:SS。"""
    if _is_missing(value):
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            pass
    text = str(value).strip()
    return text or None


def _scale_value(
    value: Optional[float],
    unit: Optional[str],
    factors: Dict[str, float],
    default_unit: str,
) -> Optional[float]:
    """按单位把数值换算到标准单位；None 保持 None。"""
    if value is None:
        return None
    factor = factors.get(unit or default_unit, factors[default_unit])
    if factor == 1.0:
        return value
    return value * factor


def _clean_text(value: Any) -> Optional[str]:
    """缺失值（None/NaN/空白）→ None，其余转字符串去首尾空白。"""
    if _is_missing(value):
        return None
    text = str(value).strip()
    return text or None


def _per_share_value(
    row: Any, per_share_keys: Tuple[str, ...], per_ten_keys: Tuple[str, ...]
) -> Optional[float]:
    """读取每股指标：标准列按每股，中文东财列（每 10 股口径）除以 10。"""
    _, per_share = _first_field(row, *per_share_keys)
    if per_share is not None:
        return _safe_float(per_share)
    _, per_ten = _first_field(row, *per_ten_keys)
    if per_ten is not None:
        val = _safe_float(per_ten)
        return val / 10.0 if val is not None else None
    return None


def _compose_plan_text(
    cash: Optional[float], bonus: Optional[float], transfer: Optional[float]
) -> Optional[str]:
    """按每 10 股口径由派息/送股/转增拼出方案说明；全空返回 None。"""
    if cash is None and bonus is None and transfer is None:
        return None
    parts = []
    if bonus is not None:
        parts.append(f"送{round(bonus * 10, 4):g}股")
    if transfer is not None:
        parts.append(f"转{round(transfer * 10, 4):g}股")
    if cash is not None:
        parts.append(f"派{round(cash * 10, 4):g}元(含税)")
    return "每10股" + "".join(parts)


def _derive_plan_id(
    symbol: str,
    report_period: str,
    ex_date: Optional[str],
    record_date: Optional[str],
    announce_date: Optional[str],
    plan_text: Optional[str],
) -> str:
    """上游无稳定方案 ID 时，由自然键与方案内容确定性派生 plan_id。"""
    raw = "|".join(
        str(v or "")
        for v in (symbol, report_period, ex_date, record_date, announce_date, plan_text)
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _parse_share_change(value: Any) -> Optional[float]:
    """解析股东持股变动（股）：支持数值、中文单位（万/亿）与「不变」；0 值保真。"""
    if _is_missing(value):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text or text.lower() in ("nan", "none", "-", "--"):
        return None
    if text in ("不变", "持平"):
        return 0.0
    cleaned = text.replace("+", "").replace("股", "").strip()
    multiplier = 1.0
    if cleaned.endswith("亿"):
        multiplier = 1e8
        cleaned = cleaned[:-1]
    elif cleaned.endswith("万"):
        multiplier = 1e4
        cleaned = cleaned[:-1]
    try:
        return float(cleaned) * multiplier
    except ValueError:
        return None


def _derive_report_id(
    symbol: str, publish_date: str, institution: Optional[str], title: str
) -> str:
    """上游无稳定研报 ID 时，由 symbol/发布日/机构/标题确定性派生 report_id。"""
    raw = "|".join(str(v or "") for v in (symbol, publish_date, institution, title))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _extract_announcement_code(url: Optional[str]) -> Optional[str]:
    """从东财公告 URL 提取 art_code（/notices/detail/<symbol>/<art_code>.html）。"""
    if not url:
        return None
    m = re.search(r"/detail/[^/]+/([A-Za-z0-9_-]+)", str(url))
    if m:
        return m.group(1)
    path = str(url).split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    if path.endswith(".html"):
        path = path[:-5]
    return path or None


def _derive_announcement_id(
    symbol: str, announce_date: str, title: str, url: Optional[str]
) -> str:
    """上游无公告编码时，由 symbol/公告日期/标题/URL 确定性派生 announcement_id。"""
    raw = "|".join(str(v or "") for v in (symbol, announce_date, title, url))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _log_dropped(method: str, total: int, missing: Dict[str, int]) -> None:
    """汇总并记录因唯一键缺失被丢弃的行数。"""
    dropped = sum(missing.values())
    if dropped <= 0:
        return
    detail = ", ".join(f"{key}={count}" for key, count in missing.items() if count)
    logger.warning(
        "AKShare %s 丢弃 %d/%d 行：唯一键缺失（%s）",
        method, dropped, total, detail,
    )


def _daily_volume_unit(row: Any, field_key: Optional[str]) -> str:
    """日线成交量单位：东财中文列「成交量」为手，新浪英文列 volume 为股。"""
    marker = _first_not_none(row, "_volume_unit")
    if marker in _VOLUME_UNIT_FACTORS:
        return marker
    return "手" if field_key == "成交量" else "股"


def _intraday_volume_unit(row: Any, field_key: Optional[str]) -> str:
    """分钟线成交量单位：东财中文列「成交量」为手，新浪英文列 volume 为股。"""
    marker = _first_not_none(row, "_volume_unit")
    if marker in _VOLUME_UNIT_FACTORS:
        return marker
    return "手" if field_key == "成交量" else "股"


def _is_tencent_spot_row(row: Any) -> bool:
    """腾讯批量快照的特征列（amount 为万元、volume 为手）。"""
    return _row_has(row, "change_pct") or _row_has(row, "pe")


def _market_volume_unit(row: Any, field_key: Optional[str]) -> str:
    """快照成交量单位：优先读 API 层标注，其次按接口列特征推断。"""
    marker = _first_not_none(row, "_volume_unit")
    if marker in _VOLUME_UNIT_FACTORS:
        return marker
    if field_key == "成交量":
        # 新浪全市场快照带「买入/卖出/时间戳」列（成交量为股）；东财快照为手
        if _row_has(row, "时间戳") or _row_has(row, "买入"):
            return "股"
        return "手"
    return "手" if _is_tencent_spot_row(row) else "股"


def _market_amount_unit(row: Any, field_key: Optional[str]) -> str:
    """快照成交额单位：优先读 API 层标注，其次按接口列特征推断。"""
    marker = _first_not_none(row, "_amount_unit")
    if marker in _AMOUNT_UNIT_FACTORS:
        return marker
    if field_key == "成交额":
        return "元"
    return "万元" if _is_tencent_spot_row(row) else "元"


class AKShareCNAdapter(BaseAdapter):
    """AKShare A 股数据标准化适配器。"""

    def __init__(self, provider=None):
        super().__init__(provider=provider, market="CN", source_name="akshare")

    def adapt_basic_info(self, raw: Any) -> List[StockBasicInfoSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(_first_not_none(row, "symbol", "code", "代码"))
            if not symbol:
                missing["symbol"] += 1
                continue
            exchange = _infer_exchange(symbol)
            name = _first_not_none(row, "name", "名称")
            results.append(StockBasicInfoSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                name="" if name is None else str(name),
                full_symbol=f"{symbol}.{exchange}" if exchange else symbol,
                exchange=exchange,
                industry=_first_not_none(row, "industry", "行业"),
                list_date=_parse_date(_first_not_none(row, "list_date", "上市时间")),
                currency="CNY",
            ))
        _log_dropped("basic_info", len(df), missing)
        return results

    def adapt_daily_quotes(self, raw: Any) -> List[DailyQuotesSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "code", "股票代码", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            trade_date = _parse_date(
                _first_not_none(row, "trade_date", "日期", "date")
            )
            if not trade_date:
                missing["trade_date"] += 1
                continue

            close = _safe_float(_first_not_none(row, "close", "收盘"))
            pre_close = _safe_float(_first_not_none(row, "pre_close", "昨收"))
            change = _safe_float(_first_not_none(row, "change", "涨跌额"))
            pct_chg = _safe_float(
                _first_not_none(row, "pct_chg", "change_percent", "涨跌幅")
            )
            if change is None and close is not None and pre_close is not None:
                change = round(close - pre_close, 4)
            if pct_chg is None and close is not None and pre_close is not None and pre_close != 0:
                pct_chg = round((close - pre_close) / pre_close * 100, 4)

            vol_key, vol_raw = _first_field(row, "volume", "vol", "成交量")
            volume = _scale_value(
                _safe_float(vol_raw),
                _daily_volume_unit(row, vol_key),
                _VOLUME_UNIT_FACTORS,
                "股",
            )
            _, amt_raw = _first_field(row, "amount", "成交额", "turnover")
            amount_unit = _first_not_none(row, "_amount_unit") or "元"
            amount = _scale_value(
                _safe_float(amt_raw), amount_unit, _AMOUNT_UNIT_FACTORS, "元"
            )

            results.append(DailyQuotesSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=trade_date,
                period="daily",
                open=_safe_float(_first_not_none(row, "open", "开盘")),
                high=_safe_float(_first_not_none(row, "high", "最高")),
                low=_safe_float(_first_not_none(row, "low", "最低")),
                close=close,
                pre_close=pre_close,
                change=change,
                pct_chg=pct_chg,
                volume=volume,
                amount=amount,
                turnover_rate=_safe_float(
                    _first_not_none(row, "turnover_rate", "换手率")
                ),
            ))
        _log_dropped("daily_quotes", len(df), missing)
        return results

    def adapt_daily_indicators(self, raw: Any) -> List[DailyIndicatorsSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        # AKShare daily_indicators 的数据来自百度股市通（stock_zh_valuation_baidu），
        # 该接口返回的市值数值单位为"亿元"；按接口契约显式声明，不再用数值阈值猜测。
        # 详见 _AKSHARE_MV_UNIT_BY_INTERFACE。
        mv_unit = _AKSHARE_MV_UNIT_BY_INTERFACE.get(
            "stock_zh_valuation_baidu", "元"
        )
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "code", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            trade_date = _parse_date(
                _first_not_none(row, "trade_date", "日期", "date")
            )
            if not trade_date:
                missing["trade_date"] += 1
                continue

            total_mv = _convert_mv(
                _safe_float(_first_not_none(row, "total_mv", "总市值")),
                mv_unit,
            )
            circ_mv = _convert_mv(
                _safe_float(_first_not_none(row, "circ_mv", "流通市值")),
                mv_unit,
            )

            results.append(DailyIndicatorsSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=trade_date,
                pe_ttm=_safe_float(
                    _first_not_none(row, "pe_ttm", "市盈率-动态", "pe")
                ),
                pb=_safe_float(_first_not_none(row, "pb", "市净率")),
                ps_ttm=_safe_float(_first_not_none(row, "ps_ttm")),
                turnover_rate=_safe_float(
                    _first_not_none(row, "turnover_rate", "换手率")
                ),
                total_mv=total_mv,
                circ_mv=circ_mv,
                volume_ratio=_safe_float(
                    _first_not_none(row, "volume_ratio", "量比")
                ),
            ))
        _log_dropped("daily_indicators", len(df), missing)
        return results

    def adapt_adj_factors(self, raw: Any) -> List[AdjFactorsSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "code", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            trade_date = _parse_date(
                _first_not_none(row, "trade_date", "date", "日期")
            )
            if not trade_date:
                missing["trade_date"] += 1
                continue

            qfq_factor = _safe_float(
                _first_not_none(row, "qfq_factor", "fore_adj_factor")
            )
            hfq_factor = _safe_float(
                _first_not_none(row, "hfq_factor", "back_adj_factor")
            )
            adj_factor = _safe_float(_first_not_none(row, "adj_factor"))
            # adj_factor 语义 = 累计复权因子（后复权基准），缺失时只能从
            # hfq_factor 补，不得用 qfq_factor（前复权基准，历史值随除权漂移）
            if adj_factor is None and hfq_factor is not None:
                adj_factor = hfq_factor

            results.append(AdjFactorsSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=trade_date,
                adj_factor=adj_factor,
                fore_adj_factor=qfq_factor,
                back_adj_factor=hfq_factor,
            ))
        _log_dropped("adj_factors", len(df), missing)
        return results

    def adapt_financial_data(self, raw: Any) -> List[FinancialDataSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "code", "股票代码", "代码")
            )
            report_period = _parse_date(
                _first_not_none(
                    row, "report_period", "report_date", "end_date", "报告期"
                )
            )
            stmt_type = _first_not_none(row, "statement_type")
            results.append(FinancialDataSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                report_period=report_period,
                statement_type="indicator" if stmt_type is None else str(stmt_type),
                announce_date=_parse_date(
                    _first_not_none(
                        row,
                        "announce_date",
                        "ann_date",
                        "最新公告日期",
                        "公告日期",
                        "notice_date",
                        "announcement_date",
                    )
                ),
                revenue=_safe_float(
                    _first_not_none(
                        row, "revenue", "营业总收入-营业总收入", "营业收入", "营业总收入"
                    )
                ),
                net_profit=_safe_float(
                    _first_not_none(row, "net_profit", "净利润-净利润", "净利润")
                ),
                total_assets=_safe_float(
                    _first_not_none(row, "total_assets", "资产-总资产", "总资产")
                ),
                total_equity=_safe_float(
                    _first_not_none(
                        row, "total_equity", "所有者权益合计", "股东权益合计"
                    )
                ),
                roe=_safe_float(_first_not_none(row, "roe", "净资产收益率")),
                gross_margin=_safe_float(
                    _first_not_none(
                        row, "gross_margin", "grossprofit_margin", "销售毛利率", "毛利率"
                    )
                ),
                net_margin=_safe_float(
                    _first_not_none(row, "net_margin", "netprofit_margin", "净利率")
                ),
                debt_ratio=_safe_float(
                    _first_not_none(row, "debt_ratio", "资产负债率")
                ),
                eps=_safe_float(
                    _first_not_none(row, "eps", "basic_eps", "每股收益")
                ),
                bps=_safe_float(_first_not_none(row, "bps", "每股净资产")),
                operating_cashflow=_safe_float(
                    _first_not_none(
                        row, "operating_cashflow", "经营活动产生的现金流量净额"
                    )
                ),
            ))
        return results

    def adapt_news(self, raw: Any) -> List[StockNewsSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []

        def _clean_symbol(value) -> str:
            """新闻 symbol 清洗：NaN/None/"nan" → ""（news 域契约）。"""
            if _is_missing(value):
                return ""
            return str(value).strip()

        def _clean_time(value):
            """datetime → YYYY-MM-DD HH:MM:SS 字符串（避免 Mongo 存成 Date 差 8 小时）。"""
            if isinstance(value, datetime):
                return value.strftime("%Y-%m-%d %H:%M:%S")
            return value

        results = []
        for _, row in df.iterrows():
            title = _first_not_none(row, "title", "标题")
            title = "" if title is None else str(title)
            raw_time = _first_not_none(row, "datetime", "publish_time", "发布时间")
            publish_time = _clean_time("" if raw_time is None else raw_time)
            symbol = _clean_symbol(_first_not_none(row, "symbol", "代码"))
            content_hash = StockNewsSchema.compute_hash(title, str(publish_time), symbol) if title else None
            source = _first_not_none(row, "source", "来源")
            results.append(StockNewsSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                title=title,
                content=_first_not_none(row, "content", "内容"),
                content_hash=content_hash,
                source="" if source is None else str(source),
                publish_time=publish_time,
                url=_first_not_none(row, "url", "链接"),
                type=_first_not_none(row, "type", "category"),
                summary=_first_not_none(row, "summary"),
            ))
        return results

    def adapt_market_quotes(self, raw: Any) -> List[MarketQuotesSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "code", "股票代码", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            close = _safe_float(
                _first_not_none(row, "price", "最新价", "close")
            )
            pre_close = _safe_float(_first_not_none(row, "pre_close", "昨收"))
            pct_chg = _safe_float(
                _first_not_none(
                    row, "pct_chg", "change_percent", "涨跌幅", "change_pct"
                )
            )
            vol_key, vol_raw = _first_field(row, "volume", "vol", "成交量")
            volume = _scale_value(
                _safe_float(vol_raw),
                _market_volume_unit(row, vol_key),
                _VOLUME_UNIT_FACTORS,
                "股",
            )
            amt_key, amt_raw = _first_field(row, "amount", "成交额", "turnover")
            amount = _scale_value(
                _safe_float(amt_raw),
                _market_amount_unit(row, amt_key),
                _AMOUNT_UNIT_FACTORS,
                "元",
            )
            results.append(MarketQuotesSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                open=_safe_float(_first_not_none(row, "open", "开盘", "今开")),
                high=_safe_float(_first_not_none(row, "high", "最高")),
                low=_safe_float(_first_not_none(row, "low", "最低")),
                close=close,
                pre_close=pre_close,
                pct_chg=pct_chg,
                volume=volume,
                amount=amount,
                turnover_rate=_safe_float(
                    _first_not_none(row, "turnover_rate", "换手率")
                ),
                last_price=close,
                last_volume=volume,
            ))
        _log_dropped("market_quotes", len(df), missing)
        return results

    def adapt_intraday_quotes(self, raw: Any) -> List[IntradayQuotesSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "datetime": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "股票代码", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            dt = _parse_datetime_text(
                _first_not_none(row, "时间", "datetime", "day")
            )
            if not dt:
                missing["datetime"] += 1
                continue
            freq = _first_not_none(row, "freq")
            vol_key, vol_raw = _first_field(row, "成交量", "volume")
            volume = _scale_value(
                _safe_float(vol_raw),
                _intraday_volume_unit(row, vol_key),
                _VOLUME_UNIT_FACTORS,
                "股",
            )
            _, amt_raw = _first_field(row, "成交额", "amount")
            amount_unit = _first_not_none(row, "_amount_unit") or "元"
            amount = _scale_value(
                _safe_float(amt_raw), amount_unit, _AMOUNT_UNIT_FACTORS, "元"
            )
            results.append(IntradayQuotesSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                datetime=dt,
                freq="30min" if freq is None else str(freq),
                open=_safe_float(_first_not_none(row, "开盘", "open")),
                close=_safe_float(_first_not_none(row, "收盘", "close")),
                high=_safe_float(_first_not_none(row, "最高", "high")),
                low=_safe_float(_first_not_none(row, "最低", "low")),
                volume=volume,
                amount=amount,
                pct_chg=_safe_float(
                    _first_not_none(row, "涨跌幅", "change", "pct_chg")
                ),
            ))
        _log_dropped("intraday_quotes", len(df), missing)
        return results

    def adapt_money_flow(self, raw: Any) -> List[MoneyFlowSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "股票代码", "代码", "symbol")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            td = _parse_date(
                _first_not_none(row, "日期", "trade_date", "date")
            )
            if not td:
                missing["trade_date"] += 1
                continue
            results.append(MoneyFlowSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=td,
                main_net_inflow=_safe_float(
                    _first_not_none(
                        row, "主力净流入-净额", "今日主力净流入-净额", "main_net_inflow"
                    )
                ),
                main_net_inflow_pct=_safe_float(
                    _first_not_none(
                        row, "主力净流入-净占比", "今日主力净流入-净占比", "main_net_pct"
                    )
                ),
                huge_net_inflow=_safe_float(
                    _first_not_none(
                        row, "超大单净流入-净额", "今日超大单净流入-净额", "huge_net_inflow"
                    )
                ),
                large_net_inflow=_safe_float(
                    _first_not_none(
                        row, "大单净流入-净额", "今日大单净流入-净额", "large_net_inflow"
                    )
                ),
                medium_net_inflow=_safe_float(
                    _first_not_none(
                        row, "中单净流入-净额", "今日中单净流入-净额", "medium_net_inflow"
                    )
                ),
                small_net_inflow=_safe_float(
                    _first_not_none(
                        row, "小单净流入-净额", "今日小单净流入-净额", "small_net_inflow"
                    )
                ),
            ))
        _log_dropped("money_flow", len(df), missing)
        return results

    def adapt_margin_trading(self, raw: Any) -> List[MarginTradingSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "证券代码", "标的证券代码", "股票代码", "symbol")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            td = _parse_date(
                _first_not_none(row, "日期", "信用交易日期", "trade_date", "date")
            )
            if not td:
                missing["trade_date"] += 1
                continue
            results.append(MarginTradingSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=td,
                margin_balance=_safe_float(
                    _first_not_none(row, "融资余额", "margin_balance", "rzye")
                ),
                short_balance=_safe_float(
                    _first_not_none(row, "融券余额", "short_balance", "rqye")
                ),
                margin_buy_amount=_safe_float(
                    _first_not_none(row, "融资买入额", "margin_buy_amount", "rz_buy")
                ),
                short_sell_volume=_safe_float(
                    _first_not_none(row, "融券卖出量", "short_sell_volume", "rq_sell")
                ),
                total_balance=_safe_float(
                    _first_not_none(row, "融资融券余额", "total_balance", "rzrqye")
                ),
                short_volume=_safe_float(
                    _first_not_none(row, "融券余量", "short_volume", "rqyl")
                ),
            ))
        _log_dropped("margin_trading", len(df), missing)
        return results

    def adapt_dragon_tiger(self, raw: Any) -> List[DragonTigerSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "代码", "股票代码", "symbol")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            td = _parse_date(
                _first_not_none(row, "日期", "上榜日", "trade_date", "date")
            )
            if not td:
                missing["trade_date"] += 1
                continue
            name = _first_not_none(row, "名称", "name")
            reason = _first_not_none(row, "解读", "reason", "上榜原因")
            results.append(DragonTigerSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=td,
                name="" if name is None else str(name),
                close=_safe_float(_first_not_none(row, "收盘价", "close")),
                pct_chg=_safe_float(
                    _first_not_none(row, "涨跌幅", "change_pct", "pct_chg")
                ),
                reason="" if reason is None else str(reason),
                buy_amount=_safe_float(
                    _first_not_none(row, "买入额", "龙虎榜买入额", "buy")
                ),
                sell_amount=_safe_float(
                    _first_not_none(row, "卖出额", "龙虎榜卖出额", "sell")
                ),
                net_amount=_safe_float(
                    _first_not_none(row, "净额", "龙虎榜净买额", "net")
                ),
            ))
        _log_dropped("dragon_tiger", len(df), missing)
        return results

    def adapt_block_trade(self, raw: Any) -> List[BlockTradeSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "证券代码", "代码", "symbol")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            td = _parse_date(
                _first_not_none(row, "成交日期", "交易日期", "trade_date", "date")
            )
            if not td:
                missing["trade_date"] += 1
                continue
            name = _first_not_none(row, "证券名称", "证券简称", "名称", "name")
            # AKShare stock_dzjy_mrmx（东方财富大宗交易每日明细）实测成交量
            # 单位为"股"、成交额单位为"元"（2026-12-17：208100 股 × 12.1 元
            # ≈ 2,518,000 元），与标准 schema 一致，不做换算。
            _, vol_raw = _first_field(row, "成交量", "volume")
            volume = _scale_value(
                _safe_float(vol_raw),
                _first_not_none(row, "_volume_unit") or "股",
                _VOLUME_UNIT_FACTORS,
                "股",
            )
            _, amt_raw = _first_field(row, "成交额", "amount")
            amount = _scale_value(
                _safe_float(amt_raw),
                _first_not_none(row, "_amount_unit") or "元",
                _AMOUNT_UNIT_FACTORS,
                "元",
            )
            buyer = _first_not_none(row, "买方营业部", "buyer")
            seller = _first_not_none(row, "卖方营业部", "seller")
            results.append(BlockTradeSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=td,
                name="" if name is None else str(name),
                price=_safe_float(_first_not_none(row, "成交价", "price")),
                volume=volume,
                amount=amount,
                buyer="" if buyer is None else str(buyer),
                seller="" if seller is None else str(seller),
            ))
        _log_dropped("block_trade", len(df), missing)
        return results

    def adapt_sector_quotes(self, raw: Any) -> List[SectorQuotesSchema]:
        """板块行情快照 → SectorQuotesSchema（行业/概念；成交额统一为元）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"sector_code": 0, "trade_date": 0}
        for _, row in df.iterrows():
            raw_code = _first_not_none(row, "sector_code", "板块代码", "code", "f12")
            if isinstance(raw_code, float) and raw_code.is_integer():
                raw_code = int(raw_code)
            sector_code = "" if _is_missing(raw_code) else str(raw_code).strip()
            if not sector_code:
                missing["sector_code"] += 1
                continue
            td = _parse_date(
                _first_not_none(row, "trade_date", "日期", "date")
            )
            if not td:
                missing["trade_date"] += 1
                continue

            name = _first_not_none(row, "sector_name", "板块名称", "name", "f14")
            sector_type = _first_not_none(row, "sector_type", "_sector_type")
            leading = _first_not_none(
                row, "leading_stock", "领涨股票", "f128"
            )
            _, amt_raw = _first_field(row, "amount", "成交额", "f6")
            amount_unit = _first_not_none(row, "_amount_unit") or "元"
            amount = _scale_value(
                _safe_float(amt_raw),
                amount_unit,
                _AMOUNT_UNIT_FACTORS,
                "元",
            )
            results.append(SectorQuotesSchema(
                symbol=sector_code,
                market="CN",
                data_source="akshare",
                sector_code=sector_code,
                sector_name=None if _is_missing(name) else str(name),
                sector_type=(
                    None if _is_missing(sector_type) else str(sector_type).strip().lower()
                ),
                trade_date=td,
                pct_chg=_safe_float(
                    _first_not_none(row, "pct_chg", "涨跌幅", "f3")
                ),
                latest_price=_safe_float(
                    _first_not_none(row, "latest_price", "最新价", "f2")
                ),
                amount=amount,
                turnover_rate=_safe_float(
                    _first_not_none(row, "turnover_rate", "换手率", "f8")
                ),
                up_count=_safe_int(
                    _first_not_none(row, "up_count", "上涨家数", "f104")
                ),
                down_count=_safe_int(
                    _first_not_none(row, "down_count", "下跌家数", "f105")
                ),
                leading_stock=(
                    None if _is_missing(leading) else str(leading)
                ),
                leading_pct_chg=_safe_float(
                    _first_not_none(
                        row, "leading_pct_chg", "领涨股票-涨跌幅", "f136"
                    )
                ),
            ))
        _log_dropped("sector_quotes", len(df), missing)
        return results

    def adapt_dividend(self, raw: Any) -> List[DividendSchema]:
        """分红送配原始 DataFrame → DividendSchema（每 10 股口径归一为每股）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "report_period": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "代码", "股票代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            report_period = _parse_date(
                _first_not_none(row, "report_period", "报告期")
            )
            if not report_period:
                missing["report_period"] += 1
                continue

            cash_dividend = _per_share_value(
                row,
                ("cash_dividend", "每股派息"),
                ("现金分红-现金分红比例", "现金分红比例", "派息比例"),
            )
            bonus_ratio = _per_share_value(
                row,
                ("bonus_ratio", "每股送红股"),
                ("送转股份-送转比例", "送股比例"),
            )
            transfer_ratio = _per_share_value(
                row,
                ("transfer_ratio", "每股转增"),
                ("送转股份-转股比例", "转增比例"),
            )
            plan_text = _clean_text(
                _first_not_none(row, "plan_text", "方案", "分红方案说明", "方案说明")
            ) or _compose_plan_text(cash_dividend, bonus_ratio, transfer_ratio)
            record_date = _parse_date(
                _first_not_none(row, "record_date", "股权登记日")
            )
            ex_date = _parse_date(
                _first_not_none(row, "ex_date", "ex_dividend_date", "除权除息日")
            )
            pay_date = _parse_date(
                _first_not_none(row, "pay_date", "派息日", "现金红利发放日")
            )
            announce_date = _parse_date(
                _first_not_none(
                    row, "announce_date", "预案公告日", "预案公告日期",
                    "公告日期", "最新公告日期",
                )
            )
            explicit_id = _clean_text(
                _first_not_none(row, "plan_id", "方案ID", "planId")
            )
            plan_id = explicit_id or _derive_plan_id(
                symbol, report_period, ex_date, record_date, announce_date, plan_text
            )
            results.append(DividendSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                report_period=report_period,
                plan_id=plan_id,
                plan_text=plan_text,
                cash_dividend=cash_dividend,
                bonus_ratio=bonus_ratio,
                transfer_ratio=transfer_ratio,
                record_date=record_date,
                ex_date=ex_date,
                pay_date=pay_date,
                announce_date=announce_date,
                progress=_clean_text(_first_not_none(row, "progress", "方案进度")),
            ))
        _log_dropped("dividend", len(df), missing)
        return results

    def adapt_shareholder(self, raw: Any) -> List[ShareholderSchema]:
        """股东股本原始 DataFrame → ShareholderSchema（单位：股 / %）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {
            "symbol": 0, "report_period": 0, "holder_type": 0, "holder_name": 0,
        }
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "代码", "股票代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            holder_type = _clean_text(_first_not_none(row, "holder_type"))
            if holder_type:
                holder_type = holder_type.lower()
            elif _row_has(row, "股东户数-本次") or _row_has(row, "holder_count"):
                holder_type = "holder_count"
            elif _row_has(row, "占总流通股本持股比例"):
                holder_type = "top10_float_holder"
            elif _row_has(row, "占总股本持股比例"):
                holder_type = "top10_holder"
            if holder_type not in (
                "top10_holder", "top10_float_holder", "holder_count"
            ):
                missing["holder_type"] += 1
                continue
            report_period = _parse_date(
                _first_not_none(row, "report_period", "报告期", "股东户数统计截止日")
            )
            if not report_period:
                missing["report_period"] += 1
                continue

            if holder_type == "holder_count":
                holder_name = "__count__"
                hold_ratio = _safe_float(
                    _first_not_none(row, "hold_ratio", "持股比例")
                )
                holder_count = _safe_int(
                    _first_not_none(row, "holder_count", "股东户数-本次", "股东户数")
                )
                announce_date = _parse_date(
                    _first_not_none(
                        row, "announce_date", "股东户数公告日期", "公告日期", "公告日"
                    )
                )
            else:
                holder_name = _clean_text(
                    _first_not_none(row, "holder_name", "股东名称")
                )
                if not holder_name:
                    missing["holder_name"] += 1
                    continue
                if holder_type == "top10_float_holder":
                    hold_ratio = _safe_float(_first_not_none(
                        row, "hold_ratio", "占总流通股本持股比例", "占总股本持股比例"
                    ))
                else:
                    hold_ratio = _safe_float(_first_not_none(
                        row, "hold_ratio", "占总股本持股比例", "占总流通股本持股比例"
                    ))
                holder_count = None
                announce_date = _parse_date(
                    _first_not_none(
                        row, "announce_date", "公告日", "公告日期", "股东户数公告日期"
                    )
                )
            results.append(ShareholderSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                holder_type=holder_type,
                report_period=report_period,
                holder_name=holder_name,
                hold_amount=_safe_float(
                    _first_not_none(row, "hold_amount", "持股数", "期末持股-数量")
                ),
                hold_ratio=hold_ratio,
                change_amount=_parse_share_change(
                    _first_not_none(row, "change_amount", "增减", "期末持股-数量变化")
                ),
                change_ratio=_safe_float(
                    _first_not_none(
                        row, "change_ratio", "变动比率", "期末持股-数量变化比例"
                    )
                ),
                holder_count=holder_count,
                announce_date=announce_date,
            ))
        _log_dropped("shareholder", len(df), missing)
        return results

    def adapt_research_reports(self, raw: Any) -> List[ResearchReportSchema]:
        """研报评级原始 DataFrame → ResearchReportSchema。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "title": 0, "publish_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "股票代码", "代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            title = _clean_text(
                _first_not_none(row, "title", "报告名称", "标题", "报告标题")
            )
            if not title:
                missing["title"] += 1
                continue
            publish_date = _parse_date(
                _first_not_none(row, "publish_date", "日期", "发布日期", "publishDate")
            )
            if not publish_date:
                missing["publish_date"] += 1
                continue
            institution = _clean_text(
                _first_not_none(row, "institution", "机构", "机构名称", "orgSName")
            )
            explicit_id = _clean_text(
                _first_not_none(row, "report_id", "报告ID", "infoCode", "编码")
            )
            report_id = explicit_id or _derive_report_id(
                symbol, publish_date, institution, title
            )
            results.append(ResearchReportSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                report_id=report_id,
                title=title,
                institution=institution,
                rating=_clean_text(
                    _first_not_none(row, "rating", "东财评级", "评级")
                ),
                target_price=_safe_float(
                    _first_not_none(row, "target_price", "目标价", "目标价格", "indvAimPriceT")
                ),
                publish_date=publish_date,
                author=_clean_text(
                    _first_not_none(row, "author", "作者", "researcher", "研究员")
                ),
                url=_clean_text(
                    _first_not_none(row, "url", "报告PDF链接", "链接")
                ),
                summary=_clean_text(
                    _first_not_none(row, "summary", "摘要", "报告摘要")
                ),
            ))
        _log_dropped("research_reports", len(df), missing)
        return results

    def adapt_announcements(self, raw: Any) -> List[AnnouncementSchema]:
        """公告元数据原始 DataFrame → AnnouncementSchema。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "title": 0, "announce_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "代码", "股票代码", "证券代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            title = _clean_text(
                _first_not_none(row, "title", "公告标题", "标题")
            )
            if not title:
                missing["title"] += 1
                continue
            announce_date = _parse_date(
                _first_not_none(
                    row, "announce_date", "公告日期", "publish_time", "notice_date"
                )
            )
            if not announce_date:
                missing["announce_date"] += 1
                continue
            url = _clean_text(_first_not_none(row, "url", "网址", "链接"))
            explicit_id = _clean_text(
                _first_not_none(
                    row, "announcement_id", "公告ID", "编码", "art_code", "infoCode"
                )
            )
            announcement_id = (
                explicit_id or _extract_announcement_code(url)
                or _derive_announcement_id(symbol, announce_date, title, url)
            )
            results.append(AnnouncementSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                announcement_id=announcement_id,
                title=title,
                announce_date=announce_date,
                url=url,
                announce_type=_clean_text(
                    _first_not_none(row, "announce_type", "公告类型", "type", "category")
                ),
                summary=_clean_text(
                    _first_not_none(row, "summary", "摘要")
                ),
            ))
        _log_dropped("announcements", len(df), missing)
        return results
