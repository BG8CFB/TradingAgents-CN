"""历史时点（as-of）读取契约的公共时间工具。

语义（DataInterface.read/refresh 的 ``as_of`` 参数）：

- 接受 ``YYYY-MM-DD``、``YYYYMMDD`` 或 ISO 时间（``YYYY-MM-DDTHH:MM:SS`` /
  空格分隔，可带时区偏移）。日期输入视为该日结束前（23:59:59）可见；
  带时区的时间输入先换算到 Asia/Shanghai（A 股/港股新闻与公告的钟面口径）。
- 有业务日期/公告日/发布时间的域：只返回该时点已公开的数据。
    - 行情/资金流/两融/大宗/龙虎榜/交易日历等：``trade_date``（或对应
      业务日期字段）<= as_of 日期。
    - ``financial_data``：``announce_date`` <= as_of；缺失/空公告日的记录
      在 as_of 模式下无法证明当时已披露，一律排除。
    - ``shareholder``：只有有效的标准公告日不晚于截止日才可见，报告期仅作区间筛选。
    - ``news``：``publish_time`` <= as_of 时刻；兼容 ``publish_ts``
      （epoch 秒，缺失 publish_time 时用作兜底）。
    - ``corporate_actions``：已知 market=CN（或记录 market=CN）时，
      ``ex_date`` 与实施公告日 ``announce_date`` 均须为合法 ISO
      ``YYYY-MM-DD`` 且都不晚于 as_of；任一缺失、空、非法或晚于截止均不可见。
      market 已知 CN 时，记录省略或带错 market 不降级为单日期口径。港美股
      （含无 market 的遗留记录）沿用单日期口径：``ex_date``（缺失时按兜底
      字段）须为合法 ISO 日期且 <= as_of。
- ``data_cutoff``：一次查询实际可见数据的最新截止日期/时间（字符串），
  供报告标注数据截止时点。
"""

from __future__ import annotations

import calendar
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_SHANGHAI = ZoneInfo("Asia/Shanghai")

# 历史回看限制为自然日跨度，闭区间的日期个数比跨度多一。
HISTORY_DAYS_MAX_DAYS = 3650

# 各域的"可见性日期字段"（首次对外公开/产生的业务日期或时间）
_VISIBILITY_FIELD: Dict[str, str] = {
    "trade_calendar": "cal_date",
    "daily_quotes": "trade_date",
    "index_quotes": "trade_date",
    "daily_indicators": "trade_date",
    "adj_factors": "trade_date",
    "corporate_actions": "ex_date",
    "factor_scores": "trade_date",
    "money_flow": "trade_date",
    "margin_trading": "trade_date",
    "dragon_tiger": "trade_date",
    "block_trade": "trade_date",
    "southbound_holding": "trade_date",
    "pre_post_market": "trade_date",
    "connect_status": "trade_date",
    "screening_recommendations": "trade_date",
    "market_quotes": "trade_date",
    "intraday_quotes": "datetime",
    "financial_data": "announce_date",
    "news": "publish_time",
    "sector_quotes": "trade_date",
    "dividend": "announce_date",
    "shareholder": "announce_date",
    "research_reports": "publish_date",
    "announcements": "announce_date",
    "macro": "publish_date",
    "concepts": "trade_date",
    "trading_suspensions": "suspend_date",
    "earnings_forecast": "announce_date",
}

# 无时点字段/字段缺失时的兜底字段（仅用于 data_cutoff 与通用可见性判定）
_FALLBACK_FIELDS: Dict[str, List[str]] = {
    "news": ["updated_at"],
    "basic_info": ["updated_at"],
    "market_quotes": ["last_updated"],
    "connect_status": ["updated_at"],
    "intraday_quotes": ["trade_date", "updated_at"],
    "corporate_actions": ["announce_date", "trade_date", "record_date"],
    "dividend": ["ex_date", "record_date"],
    "macro": ["period"],
}

# 时间型（非纯日期）字段：比较到秒
_TIME_DOMAINS = frozenset({"news", "intraday_quotes"})

# 时点无关的静态维度域：as_of 模式不剔除（envelope 仍回显 as_of）
POINT_IN_TIME_EXEMPT_DOMAINS = frozenset({"basic_info"})


def _parse_as_of(as_of: str) -> Tuple[str, bool, str]:
    """解析 as_of → (日期 YYYY-MM-DD, 是否纯日期, 时间上限 YYYY-MM-DD HH:MM:SS)。"""
    s = as_of.strip()
    if not s:
        raise ValueError("as_of 不能为空字符串")

    if len(s) == 8 and s.isdigit():
        day = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        datetime.strptime(day, "%Y-%m-%d")  # 非法日期抛 ValueError
        return day, True, f"{day} 23:59:59"

    if len(s) == 10:
        try:
            datetime.strptime(s, "%Y-%m-%d")
        except ValueError as e:
            raise ValueError(
                f"非法 as_of 格式: {as_of!r}（需 YYYY-MM-DD 或 ISO 时间）"
            ) from e
        return s, True, f"{s} 23:59:59"

    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as e:
        raise ValueError(
            f"非法 as_of 格式: {as_of!r}（需 YYYY-MM-DD 或 ISO 时间）"
        ) from e
    if dt.tzinfo is not None:
        dt = dt.astimezone(_SHANGHAI).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d"), False, dt.strftime("%Y-%m-%d %H:%M:%S")


def normalize_as_of(as_of: Optional[str]) -> Optional[str]:
    """校验并返回 as_of 回显串（去首尾空白）；None/空串返回 None。"""
    if as_of is None:
        return None
    if not isinstance(as_of, str):
        raise ValueError(f"非法 as_of 类型: {type(as_of).__name__}（需字符串）")
    s = as_of.strip()
    if not s:
        return None
    _parse_as_of(s)
    return s


def as_of_day(as_of: Optional[str]) -> Optional[str]:
    """as_of 的日期部分（YYYY-MM-DD）；None 返回 None。"""
    if not as_of:
        return None
    return _parse_as_of(as_of)[0]


def as_of_timestamp(as_of: Optional[str]) -> Optional[str]:
    """as_of 的时刻上限（北京时间钟面 YYYY-MM-DD HH:MM:SS）；纯日期取当日 23:59:59。"""
    if not as_of:
        return None
    return _parse_as_of(as_of)[2]


def timestamp_to_epoch(ts: Optional[str]) -> Optional[float]:
    """北京钟面字符串 ``YYYY-MM-DD HH:MM:SS`` → epoch 秒（按 Asia/Shanghai 解释）。"""
    if not ts:
        return None
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=_SHANGHAI
    ).timestamp()


def as_of_epoch(as_of: Optional[str]) -> Optional[float]:
    """as_of 时刻上限对应的 epoch 秒（北京时间钟面按 Asia/Shanghai 解释）。"""
    return timestamp_to_epoch(as_of_timestamp(as_of))


def financial_day(value: Any) -> Optional[str]:
    """严格解析报告期与公告日，返回北京时间日历日，非法值不可作为可见依据。

    部分行情日期允许截取前缀，财报时点必须能验证完整输入，尤其是实际公告日。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        # MongoDB 的无时区 BSON 时间由驱动按 UTC 解码，与历史聚合保持一致。
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        try:
            return dt.astimezone(_SHANGHAI).date().isoformat()
        except (ValueError, OverflowError):
            return None
    text = str(value).strip()
    if len(text) == 10 and text[4] == text[7] == "/":
        text = text.replace("/", "-")
    try:
        return as_of_day(text)
    except (ValueError, OverflowError):
        return None


def financial_period_day(value: Any) -> Optional[str]:
    """归一报告期，季度编码只可用于报告期，不能当成公告日。"""
    if isinstance(value, str) and re.fullmatch(r"\d{4}Q[1-4]", value.strip()):
        return macro_period_day(value)
    return financial_day(value)


def _normalize_market(market: Any) -> Optional[str]:
    """市场标签归一为大写；非字符串或空串返回 None。"""
    if not isinstance(market, str):
        return None
    normalized = market.strip().upper()
    return normalized or None


def _strict_iso_day(value: Any) -> Optional[str]:
    """严格解析公司行动和股东披露的标准日期，返回 YYYY-MM-DD；非法值返回 None。

    历史可见性只认有效 ISO ``YYYY-MM-DD`` 实际日历日期；空串、不可解析文本、
    非法日历日、紧凑日、斜杠写法与非字符串均不可作为可见依据。
    """
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _mongo_iso_day_lte(value_expr: Any, cutoff: datetime) -> Dict[str, Any]:
    """限定可解析且原样往返的 ISO 日期，避免紧凑日或错误日历日误判。"""
    parsed = {
        "$dateFromString": {
            "dateString": {"$cond": [
                {"$eq": [{"$type": "$$raw"}, "string"]}, "$$raw", None,
            ]},
            "format": "%Y-%m-%d",
            "onError": None,
            "onNull": None,
        }
    }
    return {"$let": {
        "vars": {"raw": value_expr},
        "in": {"$let": {
            "vars": {"day": parsed},
            "in": {"$and": [
                {"$ne": ["$$day", None]},
                {"$gte": ["$$raw", "0001-01-01"]},
                {"$lte": ["$$day", cutoff]},
                {"$eq": ["$$raw", {"$dateToString": {"date": "$$day", "format": "%Y-%m-%d"}}]},
            ]},
        }},
    }}


def _mongo_first_nonempty(fields: List[str]) -> Any:
    """Mongo 表达式：按顺序取首个非 null/空串字段值，全空返回 null。"""
    expr: Any = None
    for field in reversed(fields):
        expr = {
            "$cond": [
                {"$ne": [{"$ifNull": [f"${field}", ""]}, ""]},
                f"${field}",
                expr,
            ]
        }
    return expr


def normalize_day(value: Any) -> Optional[str]:
    """把日期值归一为 YYYY-MM-DD；无法解析返回 None。

    兼容 YYYYMMDD、YYYY-MM-DD[ HH:MM:SS]、YYYY/MM/DD 与 datetime/date 对象。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if not s:
        return None
    head = s[:10]
    if len(head) == 10 and head[4] in "-/" and head[7] in "-/":
        day = head.replace("/", "-")
        try:
            datetime.strptime(day, "%Y-%m-%d")
            return day
        except ValueError:
            return None
    digits = s[:8]
    if len(digits) == 8 and digits.isdigit():
        day = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        try:
            datetime.strptime(day, "%Y-%m-%d")
            return day
        except ValueError:
            return None
    return None


def normalize_timestamp(value: Any) -> Optional[str]:
    """把时间值归一为北京时间钟面 ``YYYY-MM-DD HH:MM:SS``；无法解析返回 None。

    存储口径：news.publish_time / intraday datetime 是北京时间钟面字符串；
    带时区的时间先换算到 Asia/Shanghai，无时区按钟面原样。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is not None:
            dt = dt.astimezone(_SHANGHAI).replace(tzinfo=None)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return f"{value.strftime('%Y-%m-%d')} 00:00:00"
    s = str(value).strip()
    if not s:
        return None
    day = normalize_day(s)
    if day and len(s) <= 10:
        return f"{day} 00:00:00"
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(_SHANGHAI).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def cn_quote_time(trade_date: Any, trade_time: Any) -> tuple[Optional[str], Optional[str]]:
    """按上海日期和报价时间返回交易日、UTC 时刻。缺日期或钟点冲突时只保留可证实的精度。"""
    day = normalize_day(trade_date)
    stamp = str(trade_time).strip().replace("/", "-") if trade_time is not None else ""
    if stamp[2:3] == ":" or (len(stamp) == 6 and stamp.isdigit()):
        if not day:
            return None, None
        stamp = f"{day}T{stamp}"
    elif len(stamp) == 14 and stamp.isdigit():
        stamp = f"{stamp[:8]}T{stamp[8:]}"
    elif len(stamp) <= 10:
        return day or normalize_day(stamp), None
    local = normalize_timestamp(stamp)
    if not local or (day and day != local[:10]):
        return day, None
    observed = datetime.fromisoformat(local).replace(tzinfo=_SHANGHAI)
    return local[:10], observed.astimezone(timezone.utc).isoformat()


def _epoch_to_timestamp(value: Any) -> Optional[str]:
    """数值型 publish_ts（epoch 秒）→ 北京时间钟面字符串（UTC 语义换算）。"""
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def macro_period_day(value: Any) -> Optional[str]:
    """把宏观统计期（YYYYQn / YYYY-MM / YYYY-MM-DD）转为该期最后一天 YYYY-MM-DD。

    用于 macro 域在缺少 publish_date 时的 as_of 可见性兜底：数据在统计期结束
    后视为可见。无法解析返回 None。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    s = str(value).strip()
    if not s:
        return None
    day = normalize_day(s)
    if day:
        return day
    m = re.match(r"^(\d{4})\s*[Qq]\s*([1-4])$", s)
    if m:
        year, quarter = int(m.group(1)), int(m.group(2))
        month = quarter * 3
        return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    m = re.match(r"^(\d{4})[-/](\d{1,2})$", s)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    m = re.match(r"^(\d{4})$", s)
    if m:
        return f"{m.group(1)}-12-31"
    return None


def mongo_as_of_filter(
    domain: str, as_of: Optional[str], *, market: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """构造 as_of 可见性查询条件（供仓储把可见性过滤下推到 MongoDB）。

    与 ``is_record_visible`` 同口径：主可见性字段 <= as_of 日期；主字段缺失时
    按 ``_FALLBACK_FIELDS`` 依次兜底。返回的条件是超集，调用方查询后仍应以
    ``is_record_visible`` 做最终判定（处理空串/混杂格式）。

    ``market`` 给定时表示读取方已知市场：CN 一律要求 ex_date 与 announce_date
    双有效 ISO 日历日期，记录自身省略或带错 market 也不降级；港美按单日期
    兜底口径。未给出时由记录 market 决定，供直接调用方兼容。

    macro 域缺 publish_date 时按 period 推导期末日，字符串序不可与日期直接比较，
    因此不做下推（返回 None），由调用方取回后以 ``is_record_visible`` 判定。
    """
    if not as_of:
        return None
    if domain == "macro":
        return None
    day = as_of_day(as_of)
    field = _VISIBILITY_FIELD.get(domain)
    if not day or not field:
        return None
    if domain == "financial_data":
        # 日期混有紧凑日和 BSON 日期。精确范围比较由历史聚合或可见性判定完成。
        return {"announce_date": {"$exists": True, "$nin": [None, ""]}}
    if domain == "shareholder":
        return {"$expr": _mongo_iso_day_lte("$announce_date", datetime.strptime(day, "%Y-%m-%d"))}
    if domain == "corporate_actions":
        cutoff = datetime.strptime(day, "%Y-%m-%d")
        cn_expr = {
            "$and": [
                _mongo_iso_day_lte("$ex_date", cutoff),
                _mongo_iso_day_lte("$announce_date", cutoff),
            ]
        }
        legacy_expr = _mongo_iso_day_lte(
            _mongo_first_nonempty(
                ["ex_date", "announce_date", "trade_date", "record_date"]
            ),
            cutoff,
        )
        explicit_market = _normalize_market(market)
        if explicit_market == "CN":
            return {"$expr": cn_expr}
        if explicit_market is not None:
            return {"$expr": legacy_expr}
        return {
            "$or": [
                {"$and": [{"market": "CN"}, {"$expr": cn_expr}]},
                {
                    "$and": [
                        {"market": {"$nin": ["CN"]}},
                        {"$expr": legacy_expr},
                    ]
                },
            ]
        }
    primary = {field: {"$exists": True, "$nin": [None, ""], "$lte": day}}
    fallbacks = _FALLBACK_FIELDS.get(domain, [])
    if not fallbacks:
        return primary
    missing_primary = {
        "$or": [
            {field: {"$exists": False}},
            {field: None},
            {field: ""},
        ]
    }
    terms = [primary]
    for fb in fallbacks:
        terms.append({
            "$and": [
                missing_primary,
                {fb: {"$exists": True, "$nin": [None, ""], "$lte": day}},
            ]
        })
    return {"$or": terms}


def is_record_visible(
    domain: str, record: Dict, as_of: Optional[str], *,
    market: Optional[str] = None,
) -> bool:
    """记录在 as_of 时点是否已可见（net：refresh 写入过滤与读侧兜底共用）。

    ``market`` 给定时表示读取方已知市场：CN 强制双日期，不因记录 market
    省略或错误而降级；未给出时沿用记录自身 market。
    """
    if not as_of:
        return True
    if domain in POINT_IN_TIME_EXEMPT_DOMAINS:
        return True
    day = as_of_day(as_of)
    cutoff_ts = as_of_timestamp(as_of)

    if domain == "market_quotes":
        # 只有交易日的报价在当日盘中不可证明已经产生，采集时间也不能充当报价时刻。
        observed = _cutoff_value(domain, record)
        if not observed:
            return False
        if len(observed) == 10:
            return observed < day or (observed == day and cutoff_ts.endswith("23:59:59"))
        return observed <= cutoff_ts

    if domain == "shareholder":
        announced = _strict_iso_day(record.get("announce_date"))
        return announced is not None and announced <= day

    if domain == "financial_data":
        announced = financial_day(record.get("announce_date"))
        if not announced or announced > day:
            return False
        # 兼容只投影了公告日的旧调用。完整读取要求两种日期都存在。
        if "report_period" not in record:
            return True
        period = financial_period_day(record.get("report_period"))
        return period is not None and period <= day

    if domain == "macro":
        pub_raw = record.get("publish_date")
        if pub_raw not in (None, ""):
            pub_day = normalize_day(pub_raw)
            return pub_day is not None and pub_day <= day
        period_day = macro_period_day(record.get("period"))
        return period_day is not None and period_day <= day

    if domain == "corporate_actions":
        effective_market = _normalize_market(market)
        if effective_market is None:
            effective_market = _normalize_market(record.get("market"))
        if effective_market == "CN":
            ex_day = _strict_iso_day(record.get("ex_date"))
            announce_day = _strict_iso_day(record.get("announce_date"))
            if ex_day is None or announce_day is None:
                return False
            return ex_day <= day and announce_day <= day
        raw = record.get("ex_date")
        if raw in (None, ""):
            for fallback in _FALLBACK_FIELDS["corporate_actions"]:
                raw = record.get(fallback)
                if raw not in (None, ""):
                    break
        if raw in (None, ""):
            return False
        rec_day = _strict_iso_day(raw)
        return rec_day is not None and rec_day <= day

    if domain == "news":
        pt = record.get("publish_time")
        if pt not in (None, ""):
            ts = normalize_timestamp(pt)
            return ts is not None and ts <= cutoff_ts
        pts = record.get("publish_ts")
        if pts not in (None, ""):
            if isinstance(pts, (int, float)) and not isinstance(pts, bool):
                return float(pts) <= as_of_epoch(as_of)
            ts = normalize_timestamp(pts)
            return ts is not None and ts <= cutoff_ts
        return False

    field = _VISIBILITY_FIELD.get(domain)
    raw = record.get(field) if field else None
    if raw in (None, ""):
        for fallback in _FALLBACK_FIELDS.get(domain, []):
            raw = record.get(fallback)
            if raw not in (None, ""):
                break
    if raw in (None, ""):
        return False

    if domain in _TIME_DOMAINS:
        ts = normalize_timestamp(raw)
        return ts is not None and ts <= cutoff_ts

    rec_day = normalize_day(raw)
    return rec_day is not None and rec_day <= day


def _cutoff_value(domain: str, doc: Dict) -> Optional[str]:
    """单条记录的数据截止值（用于 data_cutoff）。"""
    if domain == "news":
        pt = doc.get("publish_time")
        if pt not in (None, ""):
            return normalize_timestamp(pt)
        pts = doc.get("publish_ts")
        if pts not in (None, ""):
            if isinstance(pts, (int, float)) and not isinstance(pts, bool):
                return _epoch_to_timestamp(pts)
            return normalize_timestamp(pts)
        for fallback in _FALLBACK_FIELDS["news"]:
            if doc.get(fallback) not in (None, ""):
                return normalize_timestamp(doc.get(fallback))
        return None

    if domain == "financial_data":
        return financial_day(doc.get("announce_date"))

    if domain == "shareholder":
        return _strict_iso_day(doc.get("announce_date"))

    if domain == "macro":
        pub = normalize_day(doc.get("publish_date"))
        if pub:
            return pub
        return macro_period_day(doc.get("period"))

    field = _VISIBILITY_FIELD.get(domain)
    raw = doc.get(field) if field else None
    if raw in (None, ""):
        for fallback in _FALLBACK_FIELDS.get(domain, ["updated_at"]):
            raw = doc.get(fallback)
            if raw not in (None, ""):
                break
    if raw in (None, ""):
        return None
    if domain in _TIME_DOMAINS or (field is None and domain not in (
        "trade_calendar", "daily_quotes", "index_quotes", "daily_indicators",
        "adj_factors", "corporate_actions", "factor_scores", "money_flow",
        "margin_trading", "dragon_tiger", "block_trade", "southbound_holding",
        "pre_post_market", "connect_status", "screening_recommendations",
        "market_quotes",
    )):
        return normalize_timestamp(raw)
    if domain == "market_quotes":
        day, observed = cn_quote_time(doc.get("trade_date"), doc.get("last_updated"))
        return normalize_timestamp(observed) if observed else day
    return normalize_day(raw)


def compute_data_cutoff(domain: str, data: Any, as_of: Optional[str] = None) -> Optional[str]:
    """从读结果计算 data_cutoff（实际可见数据的最新业务日期/发布时间）。

    空结果返回 None；as_of 给定时不超过 as_of 的可见上限。
    """
    if isinstance(data, dict):
        docs: List[Dict] = [data]
    elif isinstance(data, list):
        docs = [d for d in data if isinstance(d, dict)]
    else:
        return None
    values: List[str] = []
    for doc in docs:
        val = _cutoff_value(domain, doc)
        if val:
            values.append(val)
    if not values:
        return None
    cutoff = max(values)
    if as_of:
        day = as_of_day(as_of)
        if len(cutoff) <= 10:
            if day and cutoff > day:
                cutoff = day
        else:
            ts_cut = as_of_timestamp(as_of)
            if ts_cut and cutoff > ts_cut:
                cutoff = ts_cut
    return cutoff


# basic_info 在 as_of 历史读取中的安全身份字段（不含任何动态属性）
_BASIC_INFO_SAFE_FIELDS = ("symbol", "market", "exchange")


def _basic_info_updated_at_shanghai(value: Any) -> Optional[str]:
    """把 basic_info.updated_at 归一为上海时间钟面字符串；无法解析返回 None。

    支持 schema 写入的 ISO 字符串与早期路径留下的 datetime。Mongo 读回的
    naive datetime 按 UTC 理解（存储口径为 UTC），再换算到 Asia/Shanghai。
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        s = value.strip()
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        from datetime import timezone

        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _project_basic_info_record(
    record: Dict[str, Any], cutoff_day: str, cutoff_ts: str,
) -> Optional[Dict[str, Any]]:
    """单条 basic_info 的时点投影；返回 None 表示该记录在截止时点尚不存在。"""
    list_raw = record.get("list_date")
    list_day = normalize_day(list_raw)
    if list_day is not None and list_day > cutoff_day:
        return None

    updated_ts = _basic_info_updated_at_shanghai(record.get("updated_at"))
    proven_current = updated_ts is not None and updated_ts <= cutoff_ts
    if not proven_current:
        safe: Dict[str, Any] = {}
        for field in _BASIC_INFO_SAFE_FIELDS:
            if field in record:
                safe[field] = record[field]
        if (
            list_raw not in (None, "")
            and list_day is not None
            and list_day <= cutoff_day
        ):
            safe["list_date"] = list_raw
        symbol = record.get("symbol")
        if symbol not in (None, ""):
            safe["name"] = symbol
        return safe

    projected = dict(record)
    if "delist_date" in projected:
        delist_day = normalize_day(projected.get("delist_date"))
        if delist_day is None or delist_day > cutoff_day:
            projected.pop("delist_date", None)
    return projected


def project_basic_info_for_as_of(data: Any, as_of: Optional[str]) -> Any:
    """按 as_of 冻结 basic_info 快照，避免历史读取看到未来更新的可变字段。

    仅显式 as_of 生效；单条 dict 返回投影后的 dict 或 None，列表返回保序的
    投影列表。list_date 晚于截止日的记录直接剔除；仅 updated_at 可证明不晚于
    截止时刻的记录保留可变字段（并移除晚于截止日的 delist_date），否则只保留
    symbol/market/exchange、已证实的 list_date，name 回退为 symbol。
    """
    if not as_of:
        return data
    cutoff_day = as_of_day(as_of)
    cutoff_ts = as_of_timestamp(as_of)
    if not cutoff_day or not cutoff_ts:
        return data

    if isinstance(data, list):
        out: List[Dict[str, Any]] = []
        for record in data:
            if not isinstance(record, dict):
                continue
            projected = _project_basic_info_record(record, cutoff_day, cutoff_ts)
            if projected is not None:
                out.append(projected)
        return out
    if isinstance(data, dict):
        return _project_basic_info_record(data, cutoff_day, cutoff_ts)
    return data
