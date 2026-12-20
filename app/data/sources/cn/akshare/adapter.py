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
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from app.data.core.index_universe import is_cn_index_exchange_allowed
from app.data.sources.base.adapter import BaseAdapter
from app.data.sources.base.exceptions import DataFormatError
from app.data.sources.cn.corporate_actions import ActionComponent, combine_cn_actions
from app.data.schema.base.markets import get_full_symbol
from app.data.core.as_of import cn_quote_time
from app.data.schema.base.types import _safe_float, _safe_int, _parse_date
from app.data.schema.domains.basic_info import StockBasicInfoSchema
from app.data.schema.domains.trade_calendar import TradeCalendarSchema
from app.data.schema.domains.index_quotes import IndexQuotesSchema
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
from app.data.schema.domains.corporate_actions import CorporateActionsSchema
from app.data.schema.domains.dividend import DividendSchema
from app.data.schema.domains.shareholder import ShareholderSchema
from app.data.schema.domains.research_reports import ResearchReportSchema
from app.data.schema.domains.announcements import AnnouncementSchema
from app.data.schema.domains.macro import MacroSchema
from app.data.schema.domains.concepts import ConceptsSchema
from app.data.schema.domains.trading_suspensions import TradingSuspensionSchema
from app.data.schema.domains.earnings_forecast import EarningsForecastSchema

logger = logging.getLogger(__name__)


from app.data.sources.cn.stock_name_utils import infer_exchange as _infer_exchange  # noqa: E402 (intentional late import)


def _parse_valid_date(value: Any) -> Optional[str]:
    """归一为 YYYY-MM-DD，并拒绝不存在的日历日期（如 2 月 30 日）。"""
    if _is_missing(value):
        return None
    if hasattr(value, "strftime") and not isinstance(value, str):
        try:
            value = value.strftime("%Y-%m-%d")
        except (AttributeError, ValueError):
            return None
    parsed = _parse_date(value)
    if not parsed:
        return None
    try:
        datetime.strptime(parsed, "%Y-%m-%d")
    except ValueError:
        return None
    return parsed


def _parse_calendar_is_open(value: Any) -> Optional[bool]:
    """解析交易日标记：仅接受布尔或 0/1（含字符串），其余返回 None，不推断。"""
    if _is_missing(value):
        return None
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.integer, np.floating)):
        if value == 0:
            return False
        if value == 1:
            return True
        return None
    if isinstance(value, str):
        text = value.strip()
        if text == "0":
            return False
        if text == "1":
            return True
    return None


def _normalize_index_symbol(value: Any) -> str:
    """规范 A 股指数代码为 6 位数字加大写交易所后缀；无法唯一确定交易所返回空串。

    北证指数仅接受指数宇宙中已登记的代码，可使用明确前缀或后缀；未知北证、
    前后缀冲突以及把已登记北证代码标为沪深的输入均返回空串。
    """
    if _is_missing(value):
        return ""
    text = str(value).strip().upper()
    match = re.fullmatch(r"(?:(SH|SZ|BJ)\.?)?(\d{6})(?:\.(SH|SS|SZ|BJ))?", text)
    if not match:
        return ""
    prefix, digits, suffix = match.groups()
    prefix_exchange = prefix or None
    suffix_exchange = "SH" if suffix in ("SH", "SS") else suffix or None
    if prefix_exchange and suffix_exchange and prefix_exchange != suffix_exchange:
        return ""
    exchange = suffix_exchange or prefix_exchange
    if not exchange:
        return ""
    return f"{digits}.{exchange}" if is_cn_index_exchange_allowed(digits, exchange) else ""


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


def _daily_turnover_rate(row: Any) -> Optional[float]:
    """日线换手率统一为百分比。

    东财 / Tushare / BaoStock 已按百分比提供（turnover_rate / 换手率）；
    新浪 stock_zh_a_hist_sina 的 turnover 是小数比例（同行带 outstanding_share），×100 归一。
    """
    direct = _safe_float(_first_not_none(row, "turnover_rate", "换手率"))
    if direct is not None:
        return direct
    raw = _safe_float(_first_not_none(row, "turnover"))
    if raw is None or _first_not_none(row, "outstanding_share") is None:
        return None
    return round(raw * 100, 4)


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


# AKShare 巨潮实施明细分项映射辅助（比例/金额为每 10 股口径，换算为每股）
_AKSHARE_ACTION_SOURCE = "akshare"
_AKSHARE_ACTION_DOMAIN = "corporate_actions"
_AKSHARE_ACTION_REQUIRED_COLUMNS = (
    "symbol",
    "除权日",
    "实施方案公告日期",
    "分红类型",
    "报告时间",
    "派息比例",
    "送股比例",
    "转增比例",
)
# 巨潮对这两类分配不提供报告期，允许 report_period 为 None；其余类型仍必须有报告期。
_AKSHARE_ACTION_REPORTLESS_DISTRIBUTIONS = frozenset({"特别分红", "股改分红"})


def _action_decimal(value: Any, *, field: str, context: str) -> Decimal:
    """解析每 10 股口径的非负数值；缺失按 0。"""
    if _is_missing(value):
        return Decimal("0")
    if isinstance(value, bool):
        raise DataFormatError(
            _AKSHARE_ACTION_SOURCE,
            _AKSHARE_ACTION_DOMAIN,
            f"{context}: {field} 必须为数值，实际 {value!r}",
        )
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise DataFormatError(
            _AKSHARE_ACTION_SOURCE,
            _AKSHARE_ACTION_DOMAIN,
            f"{context}: {field} 无法解析 {value!r}",
        ) from exc
    if not amount.is_finite():
        raise DataFormatError(
            _AKSHARE_ACTION_SOURCE,
            _AKSHARE_ACTION_DOMAIN,
            f"{context}: {field} 必须为有限数值，实际 {value!r}",
        )
    if amount < 0:
        raise DataFormatError(
            _AKSHARE_ACTION_SOURCE,
            _AKSHARE_ACTION_DOMAIN,
            f"{context}: {field} 不得为负，实际 {value!r}",
        )
    return amount


def _action_per_ten_to_share(value: Any, *, field: str, context: str) -> Decimal:
    """每 10 股派息/送股/转增口径 → 每股。"""
    return _action_decimal(value, field=field, context=context) / Decimal("10")


def _action_iso_date(
    value: Any, *, field: str, context: str, required: bool
) -> Optional[str]:
    """巨潮日期字段 → ISO YYYY-MM-DD；缺失时仅可选字段返回 None。"""
    if _is_missing(value):
        if required:
            raise DataFormatError(
                _AKSHARE_ACTION_SOURCE,
                _AKSHARE_ACTION_DOMAIN,
                f"{context}: 缺少 {field}",
            )
        return None
    parsed = _parse_valid_date(value)
    if not parsed:
        raise DataFormatError(
            _AKSHARE_ACTION_SOURCE,
            _AKSHARE_ACTION_DOMAIN,
            f"{context}: {field} 日期非法 {value!r}",
        )
    return parsed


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
                full_symbol=get_full_symbol(symbol, "CN", exchange) if exchange else symbol,
                exchange=exchange,
                industry=_first_not_none(row, "industry", "行业"),
                list_date=_parse_date(_first_not_none(row, "list_date", "上市时间")),
                currency="CNY",
            ))
        _log_dropped("basic_info", len(df), missing)
        return results

    def adapt_trade_calendar(self, raw: Any) -> List[TradeCalendarSchema]:
        """AKShare A 股交易日历 → TradeCalendarSchema；日历标记或日期非法的行跳过。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[TradeCalendarSchema] = []
        missing: Dict[str, int] = {"exchange": 0, "cal_date": 0, "is_open": 0}
        for _, row in df.iterrows():
            exchange = _clean_text(_first_not_none(row, "exchange"))
            if not exchange:
                missing["exchange"] += 1
                continue
            cal_date = _parse_valid_date(_first_not_none(row, "cal_date"))
            if not cal_date:
                missing["cal_date"] += 1
                continue
            is_open = _parse_calendar_is_open(_first_not_none(row, "is_open"))
            if is_open is None:
                missing["is_open"] += 1
                continue
            results.append(TradeCalendarSchema(
                symbol="__calendar__",
                market="CN",
                data_source="akshare",
                exchange=exchange.upper(),
                cal_date=cal_date,
                is_open=is_open,
                pretrade_date=_parse_valid_date(
                    _first_not_none(row, "pretrade_date")
                ),
            ))
        _log_dropped("trade_calendar", len(df), missing)
        return results

    def adapt_index_quotes(self, raw: Any) -> List[IndexQuotesSchema]:
        """AKShare A 股指数日线 → IndexQuotesSchema；量额单位不可验证，恒为 None。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[IndexQuotesSchema] = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_index_symbol(
                _first_not_none(row, "symbol", "ts_code", "指数代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            trade_date = _parse_valid_date(
                _first_not_none(row, "trade_date", "日期", "date")
            )
            if not trade_date:
                missing["trade_date"] += 1
                continue
            close = _safe_float(_first_not_none(row, "close", "收盘"))
            pre_close = _safe_float(
                _first_not_none(row, "pre_close", "preclose", "昨收")
            )
            change = _safe_float(_first_not_none(row, "change", "涨跌额"))
            pct_chg = _safe_float(
                _first_not_none(row, "pct_chg", "change_percent", "涨跌幅")
            )
            if change is None and close is not None and pre_close is not None:
                change = round(close - pre_close, 4)
            if (
                pct_chg is None
                and close is not None
                and pre_close is not None
                and pre_close != 0
            ):
                pct_chg = round((close - pre_close) / pre_close * 100, 4)
            results.append(IndexQuotesSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=trade_date,
                open=_safe_float(_first_not_none(row, "open", "开盘")),
                high=_safe_float(_first_not_none(row, "high", "最高")),
                low=_safe_float(_first_not_none(row, "low", "最低")),
                close=close,
                pre_close=pre_close,
                change=change,
                pct_chg=pct_chg,
                volume=None,
                amount=None,
            ))
        _log_dropped("index_quotes", len(df), missing)
        return results

    def adapt_daily_quotes(self, raw: Any) -> List[DailyQuotesSchema]:
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results = []
        missing: Dict[str, int] = {"symbol": 0, "trade_date": 0}
        # 新浪日线接口不提供昨收；按同标的上一交易日收盘补齐（区间首行仍为空）
        prev_close_by_symbol: Dict[str, Any] = {}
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
            prev = prev_close_by_symbol.get(symbol)
            if pre_close is None and prev is not None and prev[0] < trade_date:
                pre_close = prev[1]
            if close is not None:
                prev_close_by_symbol[symbol] = (trade_date, close)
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
                turnover_rate=_daily_turnover_rate(row),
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
                # 最新季度市净率只取来源明确给出的独立字段，不以普通市净率代替
                pb_mrq=_safe_float(_first_not_none(row, "pb_mrq")),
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
            # 仅使用显式日期。含空值的 YYYYMMDD 整数列可能被 pandas 转为浮点数。
            trade_date = _first_not_none(row, "trade_date", "交易日期", "日期", "date")
            if isinstance(trade_date, (float, np.floating)) and trade_date.is_integer():
                trade_date = int(trade_date)
            trade_date, last_updated = cn_quote_time(
                _parse_valid_date(trade_date), _first_not_none(row, "trade_time", "时间戳", "更新时间")
            )
            results.append(MarketQuotesSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                trade_date=trade_date,
                last_updated=last_updated,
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

    def adapt_corporate_actions(self, raw: Any) -> List[CorporateActionsSchema]:
        """AKShare 巨潮实施明细 → ActionComponent → CorporateActionsSchema。

        三个比例按每 10 股口径换算为每股；派息比例映射 cash_dividend（税前），
        送股比例映射 bonus_issue，转增比例映射 capital_transfer。同日多项按
        (报告时间, 分红类型) 由 combine_cn_actions 精确求和；零值不造事件。
        特别分红、股改分红在巨潮无报告期时保留 report_period=None 与分配类型。
        """
        df = _to_dataframe(raw)
        if df.empty:
            return []
        missing = [
            column
            for column in _AKSHARE_ACTION_REQUIRED_COLUMNS
            if column not in df.columns
        ]
        if missing:
            raise DataFormatError(
                _AKSHARE_ACTION_SOURCE,
                _AKSHARE_ACTION_DOMAIN,
                f"stock_dividend_cninfo 缺少必要列 {missing}",
            )
        components: list[ActionComponent] = []
        for position, (_, row) in enumerate(df.iterrows()):
            base_context = f"stock_dividend_cninfo row={position}"
            symbol = _normalize_symbol(row.get("symbol"))
            if not symbol or len(symbol) != 6 or not symbol.isdigit():
                raise DataFormatError(
                    _AKSHARE_ACTION_SOURCE,
                    _AKSHARE_ACTION_DOMAIN,
                    f"{base_context}: symbol 非法 {row.get('symbol')!r}",
                )
            ex_date = _action_iso_date(
                row.get("除权日"),
                field="除权日",
                context=base_context,
                required=True,
            )
            context = f"{base_context} symbol={symbol} ex_date={ex_date}"
            announce_date = _action_iso_date(
                row.get("实施方案公告日期"),
                field="实施方案公告日期",
                context=context,
                required=True,
            )
            distribution = _clean_text(row.get("分红类型"))
            if not distribution:
                raise DataFormatError(
                    _AKSHARE_ACTION_SOURCE,
                    _AKSHARE_ACTION_DOMAIN,
                    f"{context}: 分红类型 必须为非空文本",
                )
            report_period = _clean_text(row.get("报告时间"))
            if (
                not report_period
                and distribution not in _AKSHARE_ACTION_REPORTLESS_DISTRIBUTIONS
            ):
                raise DataFormatError(
                    _AKSHARE_ACTION_SOURCE,
                    _AKSHARE_ACTION_DOMAIN,
                    f"{context}: 报告时间 必须为非空文本",
                )
            record_date = _action_iso_date(
                row.get("股权登记日"),
                field="股权登记日",
                context=context,
                required=False,
            )
            cash_pay_date = _action_iso_date(
                row.get("派息日"), field="派息日", context=context, required=False
            )
            stock_pay_date = _action_iso_date(
                row.get("股份到账日"),
                field="股份到账日",
                context=context,
                required=False,
            )
            cash = _action_per_ten_to_share(
                row.get("派息比例"), field="派息比例", context=context
            )
            bonus = _action_per_ten_to_share(
                row.get("送股比例"), field="送股比例", context=context
            )
            transfer = _action_per_ten_to_share(
                row.get("转增比例"), field="转增比例", context=context
            )

            def _add(
                action_type: str, per_share: Decimal, pay_date: Optional[str]
            ) -> None:
                if per_share == 0:
                    return
                components.append(
                    ActionComponent(
                        symbol=symbol,
                        ex_date=ex_date,
                        action_type=action_type,
                        announce_date=announce_date,
                        per_share=per_share,
                        report_period=report_period,
                        distribution=distribution,
                        record_date=record_date,
                        pay_date=pay_date,
                    )
                )

            _add("cash_dividend", cash, cash_pay_date)
            _add("bonus_issue", bonus, stock_pay_date)
            _add("capital_transfer", transfer, stock_pay_date)
        if not components:
            return []
        return combine_cn_actions(components, data_source=_AKSHARE_ACTION_SOURCE)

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

    def adapt_macro(self, raw: Any) -> List[MacroSchema]:
        """宏观指标原始 DataFrame → MacroSchema（中文列名归一 + 指标展开）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[MacroSchema] = []

        # 标准列模式（indicator_code/period/value 已就绪，供泛化帧与测试使用）
        if "indicator_code" in df.columns:
            missing = {"indicator_code": 0, "period": 0, "value": 0}
            for _, row in df.iterrows():
                code = _clean_text(
                    _first_not_none(row, "indicator_code", "indicator", "指标代码")
                )
                if not code:
                    missing["indicator_code"] += 1
                    continue
                period = _parse_macro_period(
                    _first_not_none(row, "period", "统计期", "报告期", "时间"), code
                )
                if not period:
                    missing["period"] += 1
                    continue
                value = _safe_float(_first_not_none(row, "value", "数值"))
                if value is None:
                    missing["value"] += 1
                    continue
                name = _clean_text(
                    _first_not_none(row, "indicator_name", "指标名称", "name")
                ) or _MACRO_CODE_META.get(code, (code, None))[0]
                unit = _clean_text(_first_not_none(row, "unit", "单位")) or (
                    _MACRO_CODE_META.get(code, (code, None))[1]
                )
                pub = _parse_date(
                    _first_not_none(row, "publish_date", "发布日期", "发布时间")
                )
                results.append(MacroSchema(
                    symbol=code,
                    market="CN",
                    data_source="akshare",
                    indicator_code=code,
                    indicator_name=name,
                    period=period,
                    value=value,
                    unit=unit,
                    publish_date=pub,
                ))
            _log_dropped("macro", len(df), missing)
            return results

        # 东财中文列模式（AKShare 宏观接口输出）
        missing = {"period": 0, "value": 0}
        for _, row in df.iterrows():
            family = (
                _clean_text(row.get("_macro_indicator"))
                if _row_has(row, "_macro_indicator") else None
            )
            if not family:
                family = _infer_macro_family(df.columns)
            period_raw = _first_not_none(
                row, "period", "季度" if family == "gdp" else "月份", "统计期"
            )
            period = _parse_macro_period(period_raw, family)
            if not period:
                missing["period"] += 1
                continue
            pub = _parse_date(
                _first_not_none(row, "publish_date", "发布日期", "发布时间")
            )
            emitted = 0
            for code, name, aliases, unit in _MACRO_FAMILY_FIELDS.get(family, []):
                value = _safe_float(_first_not_none(row, *aliases))
                if value is None:
                    continue
                results.append(MacroSchema(
                    symbol=code,
                    market="CN",
                    data_source="akshare",
                    indicator_code=code,
                    indicator_name=name,
                    period=period,
                    value=value,
                    unit=unit,
                    publish_date=pub,
                ))
                emitted += 1
            if emitted == 0:
                missing["value"] += 1
        _log_dropped("macro", len(df), missing)
        return results

    def adapt_concepts(self, raw: Any) -> List[ConceptsSchema]:
        """概念题材原始 DataFrame → ConceptsSchema（概念代码 + 成分股映射）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[ConceptsSchema] = []
        missing: Dict[str, int] = {"concept_code": 0, "symbol": 0}
        for _, row in df.iterrows():
            concept_code = _clean_text(
                _first_not_none(
                    row, "concept_code", "板块代码", "概念代码", "code", "f12"
                )
            )
            if not concept_code:
                missing["concept_code"] += 1
                continue
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "股票代码", "代码", "成分股代码", "stock_code")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            results.append(ConceptsSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                concept_code=concept_code,
                concept_name=_clean_text(
                    _first_not_none(
                        row, "concept_name", "板块名称", "概念名称", "name", "f14"
                    )
                ),
                trade_date=_parse_date(
                    _first_not_none(row, "trade_date", "快照日期", "日期", "date")
                ),
            ))
        _log_dropped("concepts", len(df), missing)
        return results

    def adapt_trading_suspensions(self, raw: Any) -> List[TradingSuspensionSchema]:
        """停复牌原始 DataFrame → TradingSuspensionSchema（停牌/复牌/其他归类）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[TradingSuspensionSchema] = []
        missing: Dict[str, int] = {"symbol": 0, "suspend_date": 0}
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "股票代码", "代码", "证券代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            suspend_date = _parse_date(
                _first_not_none(
                    row, "suspend_date", "停牌时间", "停牌日期", "停牌开始日期",
                    "停牌开始时间",
                )
            )
            if not suspend_date:
                missing["suspend_date"] += 1
                continue
            results.append(TradingSuspensionSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                suspend_date=suspend_date,
                resume_date=_parse_date(
                    _first_not_none(
                        row, "resume_date", "预计复牌时间", "复牌时间",
                        "停牌截止时间", "复牌日期",
                    )
                ),
                suspend_type=_normalize_suspend_type(
                    _first_not_none(
                        row, "suspend_type", "停复牌类型", "类型", "停牌类型"
                    )
                ),
                reason=_clean_text(
                    _first_not_none(row, "reason", "停牌原因", "原因")
                ),
            ))
        _log_dropped("trading_suspensions", len(df), missing)
        return results

    def adapt_earnings_forecast(self, raw: Any) -> List[EarningsForecastSchema]:
        """业绩预告原始 DataFrame → EarningsForecastSchema（净利润统一为元）。"""
        df = _to_dataframe(raw)
        if df.empty:
            return []
        results: List[EarningsForecastSchema] = []
        missing: Dict[str, int] = {
            "symbol": 0, "report_period": 0, "forecast_type": 0,
        }
        for _, row in df.iterrows():
            symbol = _normalize_symbol(
                _first_not_none(row, "symbol", "股票代码", "代码", "证券代码")
            )
            if not symbol:
                missing["symbol"] += 1
                continue
            report_period = _parse_date(
                _first_not_none(
                    row, "report_period", "报告期", "报告日期", "报告期日期"
                )
            )
            if not report_period:
                missing["report_period"] += 1
                continue
            forecast_type = _clean_text(
                _first_not_none(row, "forecast_type", "预告类型", "类型")
            )
            if not forecast_type:
                missing["forecast_type"] += 1
                continue

            unit = _clean_text(
                _first_not_none(row, "净利润单位", "金额单位", "单位")
            ) or "元"
            net_min, net_max = _extract_profit_range(row, unit)
            pct_min, pct_max = _extract_pct_range(row)
            results.append(EarningsForecastSchema(
                symbol=symbol,
                market="CN",
                data_source="akshare",
                report_period=report_period,
                forecast_type=forecast_type,
                net_profit_min=net_min,
                net_profit_max=net_max,
                change_pct_min=pct_min,
                change_pct_max=pct_max,
                announce_date=_parse_date(
                    _first_not_none(
                        row, "announce_date", "公告日期", "公告日", "披露日期"
                    )
                ),
                summary=_clean_text(
                    _first_not_none(
                        row, "summary", "业绩变动", "业绩变动原因", "预告内容"
                    )
                ),
            ))
        _log_dropped("earnings_forecast", len(df), missing)
        return results


_MACRO_FAMILY_FIELDS: Dict[str, List[Tuple[str, str, Tuple[str, ...], str]]] = {
    "gdp": [
        ("gdp", "国内生产总值(GDP)", ("国内生产总值-绝对值", "gdp"), "亿元"),
        ("gdp_yoy", "GDP同比增长", ("国内生产总值-同比增长", "gdp_yoy"), "%"),
    ],
    "cpi": [
        ("cpi", "CPI同比增长", ("全国-同比增长", "cpi"), "%"),
        ("cpi_mom", "CPI环比增长", ("全国-环比增长", "cpi_mom"), "%"),
        ("cpi_acc", "CPI累计", ("全国-累计", "cpi_acc"), "%"),
    ],
    "ppi": [
        ("ppi", "PPI同比增长", ("当月同比增长", "ppi"), "%"),
        ("ppi_acc", "PPI累计", ("累计", "ppi_acc"), "%"),
    ],
    "pmi": [
        ("pmi", "制造业PMI", ("制造业-指数", "pmi"), "指数"),
        ("pmi_yoy", "制造业PMI同比增长", ("制造业-同比增长", "pmi_yoy"), "%"),
        (
            "pmi_non_manufacturing", "非制造业PMI",
            ("非制造业-指数", "pmi_non_manufacturing"), "指数",
        ),
    ],
    "m2": [
        (
            "m2", "货币和准货币(M2)",
            ("货币和准货币(M2)-数量(亿元)", "m2"), "亿元",
        ),
        (
            "m2_yoy", "M2同比增长",
            ("货币和准货币(M2)-同比增长", "m2_yoy"), "%",
        ),
        ("m1", "货币(M1)", ("货币(M1)-数量(亿元)", "m1"), "亿元"),
        ("m1_yoy", "M1同比增长", ("货币(M1)-同比增长", "m1_yoy"), "%"),
        (
            "m0", "流通中的现金(M0)",
            ("流通中的现金(M0)-数量(亿元)", "m0"), "亿元",
        ),
        (
            "m0_yoy", "M0同比增长",
            ("流通中的现金(M0)-同比增长", "m0_yoy"), "%",
        ),
    ],
}

_MACRO_CODE_META: Dict[str, Tuple[str, Optional[str]]] = {
    code: (name, unit)
    for _fields in _MACRO_FAMILY_FIELDS.values()
    for code, name, _aliases, unit in _fields
}


_MACRO_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4}


def _parse_macro_period(value: Any, code: Optional[str] = None) -> Optional[str]:
    """宏观统计期归一：季度 → YYYYQn；月度 → YYYY-MM；日度 → YYYY-MM-DD。"""
    if _is_missing(value):
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if hasattr(value, "strftime") and not isinstance(value, str):
        try:
            return value.strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            pass
    s = str(value).strip()
    if not s:
        return None
    m = re.match(
        r"^(\d{4})\s*年\s*第?\s*(?:[1-4一二三四]\s*[-~至]\s*)?([1-4一二三四])\s*季度$",
        s,
    )
    if m:
        q = _MACRO_CN_DIGITS.get(m.group(2), m.group(2))
        return f"{int(m.group(1)):04d}Q{q}"
    m = re.match(r"^(\d{4})\s*[Qq]\s*([1-4])$", s)
    if m:
        return f"{int(m.group(1)):04d}Q{m.group(2)}"
    m = re.match(r"^(\d{4})\s*年\s*(\d{1,2})\s*月份?$", s)
    if m:
        month = int(m.group(2))
        if 1 <= month <= 12:
            return f"{int(m.group(1)):04d}-{month:02d}"
    m = re.match(r"^(\d{4})[-/](\d{1,2})$", s)
    if m:
        month = int(m.group(2))
        if 1 <= month <= 12:
            return f"{int(m.group(1)):04d}-{month:02d}"
    day = _parse_date(s)
    if day and len(day) == 10:
        return day
    return None


def _infer_macro_family(columns: Any) -> str:
    """按东财数据帧列名推断指标族（GDP/CPI/PPI/PMI/M2）。"""
    cols = set(columns)
    if "季度" in cols or "国内生产总值-绝对值" in cols:
        return "gdp"
    if "全国-同比增长" in cols:
        return "cpi"
    if "当月同比增长" in cols:
        return "ppi"
    if "制造业-指数" in cols:
        return "pmi"
    if "货币和准货币(M2)-数量(亿元)" in cols:
        return "m2"
    return ""


def _normalize_suspend_type(value: Any) -> str:
    """停复牌类型归一为 停牌 / 复牌 / 其他；缺失按停牌处理。"""
    if _is_missing(value):
        return "停牌"
    text = str(value).strip()
    if not text:
        return "停牌"
    lower = text.lower()
    if "复牌" in text or "resume" in lower:
        return "复牌"
    if "停牌" in text or "suspend" in lower:
        return "停牌"
    if text in ("停牌", "复牌", "其他"):
        return text
    return "其他"


def _amount_unit_factor(unit: Optional[str]) -> float:
    text = (unit or "").strip()
    if "亿" in text:
        return 1e8
    if "万" in text:
        return 1e4
    return 1.0


def _parse_amount(value: Any, unit: Optional[str] = "元") -> Optional[float]:
    """金额解析为元：支持数值/带万/亿后缀字符串，按行单位缺省换算；0 值保真。"""
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) * _amount_unit_factor(unit)
    text = str(value).strip().replace(",", "").replace("人民币", "").strip()
    if text.endswith("元"):
        text = text[:-1].strip()
    if not text or text.lower() in ("nan", "none", "-", "--"):
        return None
    factor = _amount_unit_factor(unit)
    if text.endswith("亿"):
        factor = 1e8
        text = text[:-1].strip()
    elif text.endswith("万"):
        factor = 1e4
        text = text[:-1].strip()
    try:
        return float(text) * factor
    except ValueError:
        return None


def _split_range_text(value: Any) -> Optional[Tuple[str, str]]:
    """拆分区间文本（如 '1亿~2亿' / '-30%~50%' / '50-80'），单值返回 None。"""
    if _is_missing(value) or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    for sep in ("~", "至", "到", "—", "–"):
        if sep in text:
            left, right = text.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right:
                return left, right
    m = re.match(
        r"^\s*(-?\d+(?:\.\d+)?%?)\s*-\s*(-?\d+(?:\.\d+)?%?)\s*$", text
    )
    if m:
        return m.group(1), m.group(2)
    return None


def _parse_pct_value(value: Any) -> Optional[float]:
    if _is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "").strip()
    if not text or text.lower() in ("nan", "none", "-", "--"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _extract_profit_range(row: Any, unit: str) -> Tuple[Optional[float], Optional[float]]:
    """从行中提取 (净利润下限, 上限)，统一为元；单值同时填充上下限。"""
    min_raw = _first_not_none(
        row, "net_profit_min", "净利润-下限", "净利润下限", "预告净利润下限",
        "预测数值-下限",
    )
    max_raw = _first_not_none(
        row, "net_profit_max", "净利润-上限", "净利润上限", "预告净利润上限",
        "预测数值-上限",
    )
    net_min = _parse_amount(min_raw, unit)
    net_max = _parse_amount(max_raw, unit)
    if net_min is None and net_max is None:
        single = _first_not_none(row, "预测数值", "净利润", "net_profit")
        split = _split_range_text(single)
        if split:
            net_min = _parse_amount(split[0], unit)
            net_max = _parse_amount(split[1], unit)
        elif single is not None:
            val = _parse_amount(single, unit)
            net_min = net_max = val
    else:
        if net_min is not None and net_max is None:
            net_max = net_min
        if net_max is not None and net_min is None:
            net_min = net_max
    return net_min, net_max


def _extract_pct_range(row: Any) -> Tuple[Optional[float], Optional[float]]:
    """从行中提取 (变动幅度下限, 上限)；单值同时填充上下限，0 值保真。"""
    min_raw = _first_not_none(
        row, "change_pct_min", "业绩变动幅度-下限", "变动幅度下限", "业绩变动下限",
    )
    max_raw = _first_not_none(
        row, "change_pct_max", "业绩变动幅度-上限", "变动上限", "业绩变动上限",
    )
    pct_min = _parse_pct_value(min_raw)
    pct_max = _parse_pct_value(max_raw)
    if pct_min is None and pct_max is None:
        single = _first_not_none(
            row, "change_pct", "业绩变动幅度", "变动幅度", "业绩变动"
        )
        split = _split_range_text(single)
        if split:
            pct_min = _parse_pct_value(split[0])
            pct_max = _parse_pct_value(split[1])
        elif single is not None:
            val = _parse_pct_value(single)
            pct_min = pct_max = val
    else:
        if pct_min is not None and pct_max is None:
            pct_max = pct_min
        if pct_max is not None and pct_min is None:
            pct_min = pct_max
    return pct_min, pct_max
