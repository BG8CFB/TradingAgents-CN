"""历史财报查询的 MongoDB 聚合管道片段，临时字段在返回前清除，输出保持原样。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

_TMP = "__financial_history"
_SH = "Asia/Shanghai"
_RX = {
    "quarter": r"^\d{4}Q[1-4]$",
    "dash": r"^\d{4}-\d{2}-\d{2}$",
    "slash": r"^\d{4}/\d{2}/\d{2}$",
    "compact": r"^\d{8}$",
    "iso": (
        r"^\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d"
        r"(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
    ),
    "tz": r"(?:Z|[+-]\d{2}:?\d{2})$",
}


def _parse_date(value: Any, fmt: str | None = None, tz: str | None = None) -> dict:
    spec: dict[str, Any] = {"dateString": value, "onError": None, "onNull": None}
    if fmt:
        spec["format"] = fmt
    if tz:
        spec["timezone"] = tz
    return {"$dateFromString": spec}


def _format_day(value: Any, tz: str = "UTC") -> dict:
    return {"$dateToString": {"date": value, "format": "%Y-%m-%d", "timezone": tz, "onNull": None}}


def _matches_format(key: str) -> dict:
    return {"$regexMatch": {"input": "$$s", "regex": _RX[key]}}


def _from_day(day: Any) -> dict:
    valid = {"$and": [{"$ne": ["$$d", None]}, {"$eq": [_format_day("$$d"), "$$day"]}]}
    return {
        "$let": {
            "vars": {"day": day},
            "in": {
                "$let": {"vars": {"d": _parse_date("$$day", "%Y-%m-%d")}, "in": {"$cond": [valid, "$$d", None]}},
            },
        }
    }


def _quarter_day() -> dict:
    end = {
        "$arrayElemAt": [
            ["03-31", "06-30", "09-30", "12-31"],
            {"$subtract": [{"$toInt": "$$q"}, 1]},
        ]
    }
    return {
        "$let": {
            "vars": {"q": {"$substrCP": ["$$s", 5, 1]}},
            "in": {"$concat": [{"$substrCP": ["$$s", 0, 4]}, "-", end]},
        }
    }


def _iso_day() -> dict:
    prefix_ok = {
        "$let": {
            "vars": {"pd": _parse_date("$$p", "%Y-%m-%d")},
            "in": {"$and": [{"$ne": ["$$pd", None]}, {"$eq": [_format_day("$$pd"), "$$p"]}]},
        }
    }
    parsed = {"$cond": ["$$aware", _parse_date("$$iso"), _parse_date("$$iso", tz=_SH)]}
    return {
        "$let": {
            "vars": {
                "p": {"$substrCP": ["$$s", 0, 10]},
                "aware": _matches_format("tz"),
                "iso": {"$replaceAll": {"input": "$$s", "find": " ", "replacement": "T"}},
            },
            "in": {"$cond": [prefix_ok, _format_day(parsed, _SH), None]},
        }
    }


def _string_day(allow_quarter: bool) -> dict:
    branches = [
        {"case": _matches_format("dash"), "then": "$$s"},
        {"case": _matches_format("slash"), "then": {"$replaceAll": {"input": "$$s", "find": "/", "replacement": "-"}}},
        {
            "case": _matches_format("compact"),
            "then": {
                "$concat": [
                    {"$substrCP": ["$$s", 0, 4]},
                    "-",
                    {"$substrCP": ["$$s", 4, 2]},
                    "-",
                    {"$substrCP": ["$$s", 6, 2]},
                ]
            },
        },
        {"case": _matches_format("iso"), "then": _iso_day()},
    ]
    if allow_quarter:
        branches.insert(0, {"case": _matches_format("quarter"), "then": _quarter_day()})
    return {"$switch": {"branches": branches, "default": None}}


def _date_expr(field: str, *, allow_quarter: bool) -> dict:
    string_case = {"$let": {"vars": {"s": {"$trim": {"input": "$$v"}}}, "in": _from_day(_string_day(allow_quarter))}}
    return {
        "$let": {
            "vars": {"v": f"${field}"},
            "in": {
                "$switch": {
                    "branches": [
                        {"case": {"$eq": [{"$type": "$$v"}, "date"]}, "then": _from_day(_format_day("$$v", _SH))},
                        {"case": {"$eq": [{"$type": "$$v"}, "string"]}, "then": string_case},
                    ],
                    "default": None,
                }
            },
        }
    }


def _day_arg(name: str, value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise ValueError(f"{name} 必须是归一化 YYYY-MM-DD，收到 {value!r}")
    return datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc)


def financial_history_stages(
    cutoff: str,
    *,
    start: str | None = None,
    end: str | None = None,
) -> list[dict]:
    """以 cutoff 为截止日生成历史财报 $set/$match/$sort/$unset 阶段。

    报告期与公告日均须有效且不晚于 cutoff；start/end 限制报告期闭区间。
    排序：symbol 升序、报告期降序、indicator 优先、公告日降序、updated_at
    与 _id 降序。临时字段在返回前清除，记录保持原样。
    """
    cutoff_dt = _day_arg("cutoff", cutoff)
    if cutoff_dt is None:
        raise ValueError("cutoff 不能为空")
    start_dt = _day_arg("start", start)
    end_dt = _day_arg("end", end)
    upper = cutoff_dt if end_dt is None else min(cutoff_dt, end_dt)
    period = {"$ne": None, "$lte": upper}
    if start_dt is not None:
        period["$gte"] = start_dt
    rp, ad = f"{_TMP}.report_period", f"{_TMP}.announce_date"
    indicator = f"{_TMP}.indicator"
    return [
        {
            "$set": {
                rp: _date_expr("report_period", allow_quarter=True),
                ad: _date_expr("announce_date", allow_quarter=False),
                indicator: {"$eq": ["$statement_type", "indicator"]},
            }
        },
        {"$match": {rp: period, ad: {"$ne": None, "$lte": cutoff_dt}}},
        {"$sort": {"symbol": 1, rp: -1, indicator: -1, ad: -1, "updated_at": -1, "_id": -1}},
        {"$unset": [_TMP]},
    ]
