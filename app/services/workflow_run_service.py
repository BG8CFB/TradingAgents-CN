# data-access-exempt: 应用层集合（analysis_tasks）按工作流运行记录聚合直查属架构豁免
"""按工作流聚合分析任务运行记录（设计文档 06-workflow-engine §3.4/§3.5）。

数据来源：`analysis_tasks` 中 `workflow_snapshot.workflow_slug == slug` 的任务文档。
旧任务没有 `workflow_snapshot` 字段时不会命中该查询（Mongo 点路径对缺失字段不匹配），
不需要额外容错分支。状态汇总按该工作流全部任务统计（不受 status 过滤影响），
分页 total 为过滤后的结果数。
"""

import math
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.database import get_mongo_db

_RUNNING_STATUSES = frozenset({"running", "pending", "queued", "processing"})
_CANCELLED_STATUSES = frozenset({"cancelled", "canceled"})

_PROJECTION = {
    "_id": 0,
    "task_id": 1,
    "user_id": 1,
    "symbol": 1,
    "stock_code": 1,
    "stock_symbol": 1,
    "status": 1,
    "created_at": 1,
    "started_at": 1,
    "completed_at": 1,
    "last_error": 1,
    "error_message": 1,
    "error": 1,
    "status_message": 1,
    "message": 1,
}


def _to_datetime(value: Any) -> Optional[datetime]:
    """兼容 datetime 与 ISO 字符串（旧写入路径可能落字符串时间）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _iso(value: Any) -> Optional[str]:
    dt = _to_datetime(value)
    if dt is not None:
        return dt.isoformat()
    return value if isinstance(value, str) else None


def _duration_ms(doc: Dict[str, Any]) -> Optional[int]:
    """耗时：completed_at - (started_at 或 created_at)，缺失端点返回 None。"""
    completed = _to_datetime(doc.get("completed_at"))
    started = _to_datetime(doc.get("started_at")) or _to_datetime(doc.get("created_at"))
    if completed is None or started is None:
        return None
    try:
        delta = completed - started
    except TypeError:
        # naive 与 aware 混用（例如旧数据 ISO 字符串与 datetime 混存）时无法相减
        return None
    if delta.total_seconds() < 0:
        return None
    return int(delta.total_seconds() * 1000)


def _serialize_run(doc: Dict[str, Any]) -> Dict[str, Any]:
    """任务文档 → 运行记录条目（字段命名对齐前端/审计口径）。"""
    symbol = doc.get("symbol") or doc.get("stock_code") or doc.get("stock_symbol")
    stock_code = doc.get("stock_code") or symbol
    error = doc.get("last_error") or doc.get("error_message") or doc.get("error")
    user_id = doc.get("user_id")
    return {
        "task_id": doc.get("task_id"),
        "user_id": str(user_id) if user_id is not None else None,
        "symbol": symbol,
        "stock_code": stock_code,
        "status": doc.get("status"),
        "created_at": _iso(doc.get("created_at")),
        "started_at": _iso(doc.get("started_at")),
        "completed_at": _iso(doc.get("completed_at")),
        "duration_ms": _duration_ms(doc),
        "error": error,
        "status_message": doc.get("status_message") or doc.get("message") or error,
    }


def _status_filter(status: str) -> Any:
    if status in _CANCELLED_STATUSES:
        return {"$in": sorted(_CANCELLED_STATUSES)}
    return status


async def list_workflow_runs(
    slug: str,
    *,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """分页返回某工作流的分析任务运行记录 + 状态汇总。"""
    db = get_mongo_db()
    coll = db.analysis_tasks
    base_match: Dict[str, Any] = {"workflow_snapshot.workflow_slug": slug}

    query: Dict[str, Any] = dict(base_match)
    if status:
        query["status"] = _status_filter(status)

    total_filtered = await coll.count_documents(query)
    cursor = (
        coll.find(query, _PROJECTION)
        .sort([("created_at", -1), ("task_id", 1)])
        .skip((page - 1) * page_size)
        .limit(page_size)
    )
    docs = await cursor.to_list(length=page_size)

    summary = {"total": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
    pipeline: List[Dict[str, Any]] = [
        {"$match": base_match},
        {"$group": {"_id": "$status", "count": {"$sum": 1}}},
    ]
    async for row in coll.aggregate(pipeline):
        raw_status = str(row.get("_id") or "")
        count = int(row.get("count") or 0)
        summary["total"] += count
        if raw_status in _RUNNING_STATUSES:
            summary["running"] += count
        elif raw_status == "completed":
            summary["completed"] += count
        elif raw_status == "failed":
            summary["failed"] += count
        elif raw_status in _CANCELLED_STATUSES:
            summary["cancelled"] += count

    total_pages = math.ceil(total_filtered / page_size) if total_filtered else 0
    return {
        "slug": slug,
        "runs": [_serialize_run(d) for d in docs],
        "summary": summary,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total_filtered,
            "total_pages": total_pages,
        },
    }
