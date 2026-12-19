# data-access-exempt: ScreeningRuns 应用集合仓储直连（应用层集合，无业务数据域归属）；仓储归位后移除
"""筛选运行记录服务 — 落库、分页列表、详情与 CSV/JSON 导出。

策略运行与自定义条件运行成功后都会写入 screening_runs；导出对两类运行通用。
CSV 首列为运行元信息（run_id/created_at/conditions_summary/strategy_id/total），
其后为结果明细列（并集列名，缺失值留空；嵌套值序列化为 JSON 字符串）。
"""

import csv
import io
import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from app.data.storage.mongo.repositories.screening_runs_repo import ScreeningRunsRepo
from app.models import screening_dsl as dsl
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

_MAX_STORED_ITEMS = 500
_META_COLUMNS = ["run_id", "created_at", "conditions_summary", "strategy_id", "total", "date", "as_of"]
_PREFERRED_ITEM_COLUMNS = [
    "symbol", "code", "name", "industry", "score", "close", "pct_chg",
    "amount", "total_mv", "pe", "pb", "pe_ttm", "roe", "hits", "missing_fields",
]


def new_run_id() -> str:
    return uuid.uuid4().hex


def build_conditions_summary(kind: str, conditions: Optional[Dict[str, Any]],
                             strategy_id: Optional[str] = None,
                             strategy_name: Optional[str] = None) -> str:
    base = f"策略 {strategy_id}" if strategy_id else "自定义筛选"
    if strategy_name:
        base += f"（{strategy_name}）"
    extra = dsl.format_summary(conditions) if conditions else ""
    if extra and extra != "无筛选条件（全部股票）":
        base += f" + {extra}"
    return base


async def persist_run(
    *,
    user_id: str,
    kind: str,
    market: str = "CN",
    date: Optional[str] = None,
    adj: str = "qfq",
    conditions: Optional[Dict[str, Any]] = None,
    order_by: Optional[List[Dict[str, str]]] = None,
    universe: Optional[Dict[str, Any]] = None,
    rule_flags: Optional[Dict[str, Any]] = None,
    strategy_id: Optional[str] = None,
    strategy_name: Optional[str] = None,
    score_style: Optional[str] = None,
    total: int = 0,
    items: Optional[List[Dict[str, Any]]] = None,
    exclusions: Optional[Dict[str, int]] = None,
    data_status: Optional[List[Dict[str, Any]]] = None,
    took_ms: Optional[int] = None,
    optimization_used: Optional[str] = None,
    source: Optional[str] = None,
    as_of: Optional[str] = None,
) -> str:
    """保存一次筛选运行，返回 run_id。"""
    run_id = new_run_id()
    stored_items = list(items or [])[:_MAX_STORED_ITEMS]
    doc = {
        "run_id": run_id,
        "user_id": user_id,
        "kind": kind,
        "strategy_id": strategy_id,
        "strategy_name": strategy_name,
        "score_style": score_style,
        "market": market,
        "date": date,
        "adj": adj,
        "conditions": conditions,
        "conditions_summary": build_conditions_summary(
            kind, conditions, strategy_id, strategy_name
        ),
        "order_by": order_by or [],
        "universe": universe,
        "rule_flags": rule_flags or {},
        "total": total,
        "item_count": len(stored_items),
        "items": stored_items,
        "exclusions": exclusions or {"st": 0, "suspended": 0, "new": 0, "missing": 0},
        "data_status": data_status or [],
        "took_ms": took_ms,
        "optimization_used": optimization_used,
        "source": source,
        "as_of": as_of,
        "created_at": now_tz().isoformat(),
    }
    await ScreeningRunsRepo().insert_run(doc)
    return run_id


async def list_runs(user_id: str, offset: int = 0, limit: int = 20) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    return await ScreeningRunsRepo().list_runs(user_id, skip=offset, limit=limit)


async def get_run(run_id: str, user_id: str) -> Optional[Dict[str, Any]]:
    return await ScreeningRunsRepo().get_run(run_id, user_id=user_id)


def _export_payload(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "run_id": doc.get("run_id"),
        "kind": doc.get("kind"),
        "strategy_id": doc.get("strategy_id"),
        "strategy_name": doc.get("strategy_name"),
        "created_at": doc.get("created_at"),
        "conditions": doc.get("conditions"),
        "conditions_summary": doc.get("conditions_summary"),
        "order_by": doc.get("order_by"),
        "universe": doc.get("universe"),
        "rule_flags": doc.get("rule_flags"),
        "exclusions": doc.get("exclusions"),
        "data_status": doc.get("data_status"),
        "total": doc.get("total"),
        "as_of": doc.get("as_of"),
        "date": doc.get("date"),
        "market": doc.get("market"),
        "adj": doc.get("adj"),
        "score_style": doc.get("score_style"),
        "items": doc.get("items", []),
    }


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def render_csv(doc: Dict[str, Any]) -> str:
    """把运行记录渲染为 CSV 文本（含表头、元信息列与结果明细列）。"""
    items = doc.get("items") or []
    item_keys: List[str] = []
    for it in items:
        if isinstance(it, dict):
            for k in it.keys():
                if k not in item_keys and k not in _META_COLUMNS:
                    item_keys.append(k)
    ordered_item_keys = [k for k in _PREFERRED_ITEM_COLUMNS if k in item_keys]
    ordered_item_keys += [k for k in item_keys if k not in ordered_item_keys]
    columns = _META_COLUMNS + ordered_item_keys

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)

    meta_defaults = {key: doc.get(key) for key in _META_COLUMNS}
    if not items:
        writer.writerow([_csv_cell(meta_defaults.get(c)) for c in _META_COLUMNS])
    else:
        for it in items:
            row = [_csv_cell(meta_defaults.get(c)) for c in _META_COLUMNS]
            row += [_csv_cell(it.get(c)) for c in ordered_item_keys]
            writer.writerow(row)
    return buf.getvalue()


async def export_run(run_id: str, user_id: str,
                     fmt: str = "json") -> Optional[Dict[str, Any]]:
    """导出运行结果；返回 None 表示不存在。fmt 为 csv 时返回 {"csv": text, ...}。"""
    doc = await get_run(run_id, user_id)
    if doc is None:
        return None
    if fmt == "json":
        return _export_payload(doc)
    if fmt == "csv":
        return {
            "csv": render_csv(doc),
            "filename": f"screening_{run_id}.csv",
        }
    raise ValueError(f"不支持的导出格式: {fmt}")
