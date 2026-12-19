# data-access-exempt: 应用层集合（analysis_tasks / workflow_service_runs）按工作流运行记录聚合直查属架构豁免
"""按工作流聚合运行记录（设计文档 06-workflow-engine §3.4/§3.5、v1.2）。

数据来源（全部在 MongoDB 内用 `$unionWith` + `$facet` 合并，不整表拉回 Python）：
- `analysis_tasks` 按顶层快照、结果快照、提交参数的优先级定位工作流。
  没有任何流程标识的旧任务不计入。
- `workflow_service_runs`：管理页业务运行（`workflow_slug == slug`），由
  `create_service_run` / `mark_service_run_finished` 维护，主键 `task_id` 为 UUID。

汇总按可见范围内全部记录统计（不受 status 过滤影响），分页 total 为过滤后
结果数；普通用户仅可见本人记录，管理员可见全部。排序 `created_at` 降序、
`task_id` 升序保证分页稳定。
"""

import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId

from app.core.database import get_mongo_db

ANALYSIS_TASKS_COLLECTION = "analysis_tasks"
SERVICE_RUNS_COLLECTION = "workflow_service_runs"

_RUNNING_STATUSES = frozenset({"running", "pending", "queued", "processing"})
_CANCELLED_STATUSES = frozenset({"cancelled", "canceled"})

# 服务运行终态固定文案：不落库原始参数、报告正文或异常详情。
_FINISH_MESSAGES: Dict[str, Optional[str]] = {
    "completed": None,
    "failed": "工作流执行失败",
    "cancelled": "工作流已取消",
}

_ANALYSIS_PROJECTION = {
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
    "spec_hash": {
        "$cond": [
            {"$ne": [{"$ifNull": ["$workflow_snapshot.workflow_slug", ""]}, ""]},
            "$workflow_snapshot.spec_hash",
            {
                "$cond": [
                    {"$ne": [{"$ifNull": ["$result.workflow_snapshot.workflow_slug", ""]}, ""]},
                    "$result.workflow_snapshot.spec_hash",
                    None,
                ]
            },
        ]
    },
    "kind": {"$literal": "analysis"},
}

_SERVICE_PROJECTION = {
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
    "error": 1,
    "status_message": 1,
    "spec_hash": 1,
    "kind": {"$literal": "service"},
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


def workflow_timestamp(value: Any) -> Optional[str]:
    """输出带时区的 ISO 时间。同步 MongoDB 客户端无时区的读数是 UTC。"""
    dt = _to_datetime(value)
    if dt is not None:
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()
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
    """运行文档 → 运行记录条目（字段命名对齐前端/审计口径）。"""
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
        "kind": doc.get("kind") or "analysis",
        "spec_hash": doc.get("spec_hash"),
        "created_at": workflow_timestamp(doc.get("created_at")),
        "started_at": workflow_timestamp(doc.get("started_at")),
        "completed_at": workflow_timestamp(doc.get("completed_at")),
        "duration_ms": _duration_ms(doc),
        "error": error,
        "status_message": doc.get("status_message") or doc.get("message") or error,
    }


def _status_filter(status: str) -> Any:
    if status in ("running", "processing"):
        return {"$in": ["running", "processing"]}
    if status in ("pending", "queued"):
        return {"$in": ["pending", "queued"]}
    if status in _CANCELLED_STATUSES:
        return {"$in": sorted(_CANCELLED_STATUSES)}
    return status


def _user_id_values(user_id: str) -> List[Any]:
    """用户 id 过滤值：同时匹配字符串与 ObjectId 形态的历史记录。"""
    values: List[Any] = [user_id]
    if ObjectId.is_valid(user_id):
        oid = ObjectId(user_id)
        if str(oid) == user_id:
            values.append(oid)
    return values


async def create_service_run(
    slug: str,
    spec_hash: str,
    *,
    user_id: Optional[str] = None,
    actor: Optional[str] = None,
    owner_id: Optional[str] = None,
    reviewer: Optional[str] = None,
    ticker: str = "",
) -> str:
    """新建 running 状态的服务运行记录并返回 run_id（即记录主键 task_id，UUID）。

    只保存运行元数据与身份归属，不保存 service_params、报告正文或异常详情。
    """
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    doc = {
        "_id": run_id,
        "task_id": run_id,
        "workflow_slug": slug,
        "spec_hash": spec_hash,
        "kind": "service",
        "user_id": user_id,
        "owner_id": owner_id,
        "actor": actor,
        "reviewer": reviewer,
        "symbol": ticker or None,
        "stock_code": ticker or None,
        "status": "running",
        "created_at": now,
        "started_at": now,
        "completed_at": None,
        "error": None,
        "status_message": None,
    }
    await get_mongo_db()[SERVICE_RUNS_COLLECTION].insert_one(doc)
    return run_id


async def mark_service_run_finished(task_id: str, status: str) -> None:
    """落库服务运行终态（completed / failed / cancelled）。

    失败与取消只写固定文案，绝不写入异常字符串或调用参数。
    """
    if status not in _FINISH_MESSAGES:
        raise ValueError(f"非法运行状态: {status}")
    message = _FINISH_MESSAGES[status]
    fields = {
        "status": status,
        "completed_at": datetime.now(timezone.utc),
        "error": message if status == "failed" else None,
        "status_message": message,
    }
    # 取消与执行完成可能同时到达，首个终态决定最终状态和耗时。
    await get_mongo_db()[SERVICE_RUNS_COLLECTION].update_one(
        {"_id": task_id, "status": "running"}, {"$set": fields}
    )


async def list_workflow_runs(
    slug: str,
    *,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    user_id: Optional[str] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """分页返回某工作流的分析任务 + 服务运行记录 + 状态汇总。"""
    db = get_mongo_db()
    coll = db[ANALYSIS_TASKS_COLLECTION]
    # 对旧版顶层快照、报告回填结果和未编译任务分别使用索引。
    # 真实执行的快照优先于提交参数，避免版本替换后被计入两个工作流。
    missing = {"$in": [None, ""]}
    analysis_match: Dict[str, Any] = {
        "$or": [
            {"workflow_snapshot.workflow_slug": slug},
            {
                "result.workflow_snapshot.workflow_slug": slug,
                "workflow_snapshot.workflow_slug": missing,
            },
            {
                "parameters.workflow_slug": slug,
                "workflow_snapshot.workflow_slug": missing,
                "result.workflow_snapshot.workflow_slug": missing,
            },
        ]
    }
    service_match: Dict[str, Any] = {"workflow_slug": slug}
    if not is_admin:
        if not user_id:
            raise ValueError("普通用户查询运行记录必须提供 user_id")
        owner = {"$in": _user_id_values(user_id)}
        analysis_match["user_id"] = owner
        service_match["user_id"] = owner

    filtered_stages: List[Dict[str, Any]] = []
    if status:
        filtered_stages.append({"$match": {"status": _status_filter(status)}})

    pipeline: List[Dict[str, Any]] = [
        {"$match": analysis_match},
        {"$project": _ANALYSIS_PROJECTION},
        {
            "$unionWith": {
                "coll": SERVICE_RUNS_COLLECTION,
                "pipeline": [
                    {"$match": service_match},
                    {"$project": _SERVICE_PROJECTION},
                ],
            }
        },
        {
            "$facet": {
                "summary": [{"$group": {"_id": "$status", "count": {"$sum": 1}}}],
                "total": [*filtered_stages, {"$count": "count"}],
                "runs": [
                    *filtered_stages,
                    {"$sort": {"created_at": -1, "task_id": 1}},
                    {"$skip": (page - 1) * page_size},
                    {"$limit": page_size},
                ],
            }
        },
    ]
    rows = await coll.aggregate(pipeline).to_list(length=1)
    facet = rows[0] if rows else {}

    total_rows = facet.get("total") or []
    total_filtered = int(total_rows[0].get("count") or 0) if total_rows else 0

    summary = {"total": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
    for row in facet.get("summary") or []:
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
        "runs": [_serialize_run(d) for d in (facet.get("runs") or [])],
        "summary": summary,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total_filtered,
            "total_pages": total_pages,
        },
    }
