"""按交易日读取 Tushare 龙虎榜明细（top_list），按指定时点复核返回范围。"""

import asyncio
import logging
import re
from datetime import date, datetime, timedelta
from typing import Optional

import pandas as pd

from app.core.lru_cache import BoundedLRUCache
from app.data.core.as_of import HISTORY_DAYS_MAX_DAYS
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
    InsufficientCreditsError,
    RateLimitedError,
    TokenInvalidError,
)
from app.data.sources.tushare_common.caller import call_tushare
from app.utils.time_utils import now_config_tz

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_DOMAIN = "dragon_tiger"
_SOURCE = "tushare"

# 旧版无日期单股扫描的逐日限流间隔（秒）。
_SYMBOL_THROTTLE_SECONDS = 0.3
_RANGE_THROTTLE_SECONDS = 0.2

# 仅按代码的旧缓存：只服务无日期参数的兼容入口，带日期查询不得读写。
_symbol_cache: BoundedLRUCache = BoundedLRUCache(
    maxsize=128,
    ttl=3600.0,
    name="dragon_tiger_by_symbol",
)
_NOT_FOUND_SENTINEL = "__not_found__"

# 全市场区间批量路径的逐日展开上限（调度 checkpoint 路径兼容）。
_RANGE_DAY_LIMIT = 31
# 无日期单股兼容扫描天数；显式只给 end 时默认向前覆盖 60 天（含端点 61 天）。
_LEGACY_SYMBOL_DAYS = 30
_DEFAULT_SYMBOL_RANGE_DAYS = 60

_DATE_DASH_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_COMPACT_RE = re.compile(r"^\d{8}$")
_TS_CODE_RE = re.compile(r"^(\d{6})(?:\.(SH|SZ|BJ))?$")


def _has_value(value) -> bool:
    return value is not None and str(value).strip() != ""


def _parse_date(value, field: str = "date") -> date:
    """严格解析 YYYYMMDD / YYYY-MM-DD；非法格式与非法日历日期均为格式错误。"""
    raw = str(value).strip()
    try:
        if _DATE_COMPACT_RE.fullmatch(raw):
            return datetime.strptime(raw, "%Y%m%d").date()
        if _DATE_DASH_RE.fullmatch(raw):
            return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        pass
    raise DataFormatError(
        _SOURCE, _DOMAIN, f"{field} 日期格式非法: {value!r}"
    )


def _normalize_ts_code(value, field: str = "ts_code") -> str:
    """校验并规范化证券代码（6 位数字，可选 .SH/.SZ/.BJ 后缀）。"""
    raw = str(value).strip().upper() if value is not None else ""
    matched = _TS_CODE_RE.fullmatch(raw)
    if not matched:
        raise DataFormatError(
            _SOURCE, _DOMAIN, f"{field} 证券代码非法: {value!r}"
        )
    code, suffix = matched.group(1), matched.group(2)
    return f"{code}.{suffix}" if suffix else code


def _ts_code_matches(requested: str, returned: str) -> bool:
    if "." in requested and "." in returned:
        return requested == returned
    return requested.split(".")[0] == returned.split(".")[0]


def _legacy_symbol_scan_dates(today: date) -> list:
    """无日期参数的兼容扫描窗口：今天起向前 30 个自然日。"""
    return [
        (today - timedelta(days=days_back)).strftime("%Y%m%d")
        for days_back in range(_LEGACY_SYMBOL_DAYS)
    ]


def _symbol_scan_dates(
    trade_date: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    today: date,
) -> Optional[list]:
    """计算单股显式日期查询要扫描的 YYYYMMDD 闭区间日期列表。

    - trade_date 优先：只查该日；未来日期返回空列表（不发起上游调用）。
    - 仅给 end：以显式 end 为锚向前 60 天（闭区间 61 天），不回落系统日期。
    - 仅给 start：end 默认今天；两者的 end 超过今天时夹取到今天。
    - 无任何日期参数：返回 None，表示走旧 30 天兼容入口。
    - 超过 HISTORY_DAYS_MAX_DAYS 天数上限时抛 DataFormatError，不静默截断。
    """
    if _has_value(trade_date):
        target = _parse_date(trade_date, "trade_date")
        if target > today:
            return []
        return [target.strftime("%Y%m%d")]

    has_start = _has_value(start_date)
    has_end = _has_value(end_date)
    if not has_start and not has_end:
        return None

    end = _parse_date(end_date, "end_date") if has_end else today
    if end > today:
        end = today
    start = (
        _parse_date(start_date, "start_date")
        if has_start
        else end - timedelta(days=_DEFAULT_SYMBOL_RANGE_DAYS)
    )
    if end < start:
        return []

    days = (end - start).days + 1
    if days - 1 > HISTORY_DAYS_MAX_DAYS:
        raise DataFormatError(
            _SOURCE,
            _DOMAIN,
            f"单股龙虎榜查询跨度 {days - 1} 天超过上限 {HISTORY_DAYS_MAX_DAYS} 天",
        )
    return [
        (start + timedelta(days=offset)).strftime("%Y%m%d")
        for offset in range(days)
    ]


def _validate_day_frame(
    df: Optional[pd.DataFrame],
    requested_date: str,
    ts_code: Optional[str] = None,
) -> pd.DataFrame:
    """复核单日返回帧的身份与日期；损坏或与请求矛盾一律抛格式错误。"""
    if df is None:
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, "top_list 接口不可用"
        )
    if not isinstance(df, pd.DataFrame):
        raise DataFormatError(_SOURCE, _DOMAIN, "top_list 返回非 DataFrame")
    missing = {"ts_code", "trade_date"} - set(df.columns)
    if missing:
        raise DataFormatError(
            _SOURCE, _DOMAIN, f"top_list 缺少必要列: {sorted(missing)}"
        )

    for value in df["trade_date"].tolist():
        actual = _parse_date(value, "trade_date").strftime("%Y%m%d")
        if actual != requested_date:
            raise DataFormatError(
                _SOURCE,
                _DOMAIN,
                f"返回 trade_date={actual} 与请求 {requested_date} 矛盾",
            )

    returned_codes = [
        _normalize_ts_code(value, "ts_code") for value in df["ts_code"].tolist()
    ]
    if ts_code is not None:
        target = _normalize_ts_code(ts_code, "ts_code")
        for code in returned_codes:
            if not _ts_code_matches(target, code):
                raise DataFormatError(
                    _SOURCE,
                    _DOMAIN,
                    f"返回 ts_code={code} 与请求 {target} 矛盾",
                )
    return df


async def fetch_dragon_tiger(
    conn: TushareConnection,
    trade_date: str = None,
    start_date: str = None,
    end_date: str = None,
    ts_code: str = None,
) -> Optional[pd.DataFrame]:
    """获取龙虎榜数据。

    单股带日期参数时按请求日逐日调用 ``top_list(trade_date, ts_code)``，
    不读写仅按代码缓存；单股无日期参数时保留原 30 天扫描与代码缓存。
    全市场维持按日（或区间逐日展开）查询。
    """
    if not conn.is_available():
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, "Tushare 未配置或连接不可用"
        )

    if not ts_code:
        return await _fetch_by_date(conn, trade_date, start_date, end_date)

    code = _normalize_ts_code(ts_code)
    dates = _symbol_scan_dates(trade_date, start_date, end_date, now_config_tz().date())
    if dates is not None:
        return await _fetch_by_date(conn, dates=dates, ts_code=code)

    cached = _symbol_cache.get(code)
    if cached is _NOT_FOUND_SENTINEL:
        raise EmptyResultError(_SOURCE, _DOMAIN, f"{code} 近 30 天无记录（缓存命中）")
    if cached is not None:
        return cached
    df = await _fetch_by_symbol(conn, code)
    _symbol_cache.set(code, df)
    return df


def _expand_range_days(start_date: str, end_date: str, today: datetime) -> list:
    """把全市场 [start, end] 区间展开为 YYYYMMDD 日期列表。

    end 收敛到今天；超过 _RANGE_DAY_LIMIT 时以 start 为锚截取，保留既有
    批量 31 天行为。end 早于 start 视为空区间。
    """
    start = datetime.combine(_parse_date(start_date, "start_date"), datetime.min.time())
    end = datetime.combine(
        _parse_date(end_date or start_date, "end_date"), datetime.min.time()
    )
    if end > today:
        end = today
    if end < start:
        return []
    days = (end - start).days + 1
    if days > _RANGE_DAY_LIMIT:
        logger.warning(
            f"龙虎榜区间跨度过大({days}天)，截取自 start 起 {_RANGE_DAY_LIMIT} 天"
        )
        days = _RANGE_DAY_LIMIT
    return [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]


async def _fetch_by_date(
    conn: TushareConnection,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    *,
    dates: list[str] | None = None,
    ts_code: str | None = None,
) -> Optional[pd.DataFrame]:
    """逐日拉取全榜或单股。只有 EmptyResultError 能跳过，丢失接口与部分故障不能报成功。"""
    if dates is None:
        if _has_value(trade_date):
            dates = [_parse_date(trade_date, "trade_date").strftime("%Y%m%d")]
        elif _has_value(start_date):
            today = now_config_tz().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
            dates = _expand_range_days(start_date, end_date or start_date, today)
        else:
            return None
    if not dates:
        raise EmptyResultError(_SOURCE, _DOMAIN, "请求区间内无可查询日期")

    frames = []
    params = {"ts_code": ts_code} if ts_code else {}
    for index, day in enumerate(dates):
        if index:
            await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS if ts_code else _RANGE_THROTTLE_SECONDS)
        try:
            df = await call_tushare(
                conn, "top_list", _SOURCE, _DOMAIN, f"trade_date={day}", trade_date=day, **params,
            )
        except EmptyResultError:
            continue
        if df is None:
            raise DataSourceUnavailableError(_SOURCE, _DOMAIN, "top_list 接口不可用")
        # 批量调用维持原始表契约，由适配器逐行清洗。单股结果须在合并前逐日核对。
        if ts_code:
            df = _validate_day_frame(df, day, ts_code)
        if not df.empty:
            frames.append(df)

    if not frames:
        raise EmptyResultError(_SOURCE, _DOMAIN, f"{dates[0]} 至 {dates[-1]} 无龙虎榜记录")
    return pd.concat(frames, ignore_index=True)


async def _fetch_by_symbol(
    conn: TushareConnection,
    ts_code: str,
) -> pd.DataFrame:
    """无日期参数的兼容入口：扫描最近 30 个自然日并按代码过滤。"""
    canonical = _normalize_ts_code(ts_code, "ts_code")
    last_business_error: Optional[Exception] = None

    for check_date in _legacy_symbol_scan_dates(now_config_tz().date()):
        try:
            df = await call_tushare(
                conn,
                "top_list",
                _SOURCE,
                _DOMAIN,
                f"trade_date={check_date}",
                trade_date=check_date,
            )
        except EmptyResultError:
            await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)
            continue
        except (
            RateLimitedError,
            TokenInvalidError,
            InsufficientCreditsError,
            DataFormatError,
        ):
            raise
        except DataSourceError as exc:
            last_business_error = exc
            await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)
            continue

        _validate_day_frame(df, check_date)
        codes = [
            _normalize_ts_code(value, "ts_code")
            for value in df["ts_code"].tolist()
        ]
        mask = [_ts_code_matches(canonical, code) for code in codes]
        filtered = df[mask]
        if not filtered.empty:
            logger.info(
                f"Tushare 龙虎榜({canonical}): {len(filtered)} 条 ({check_date})"
            )
            return filtered
        await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)

    logger.debug(f"Tushare 龙虎榜: {canonical} 近 30 天无记录")
    if last_business_error is not None:
        raise DataSourceUnavailableError(
            _SOURCE,
            _DOMAIN,
            f"ts_code={canonical} 近 30 天扫描未获记录且存在被吞掉的故障 "
            f"(last_err={type(last_business_error).__name__})",
        )
    _symbol_cache.set(canonical, _NOT_FOUND_SENTINEL)
    raise EmptyResultError(
        _SOURCE, _DOMAIN, f"ts_code={canonical} 近 30 天无记录"
    )
