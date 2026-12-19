"""任务 CRUD、查询、统计与搜索（自 analysis_service.py 拆分）。

职责：分析任务创建/提交（单股、批量）/取消、状态与本人任务分页查询、
analysis_tasks → 内存 → analysis_reports 的状态与结果回退、所有权校验与删除、
统计聚合、股票基础信息搜索。
"""
# data-access-exempt: 应用层集合（analysis_tasks/analysis_batches）直查属架构豁免（与原 analysis_service 同口径）

import asyncio
import logging
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from bson import ObjectId

from app.core.database import get_mongo_db
from app.data.core.interface import DataInterface
from app.llm.providers import model_name_or_none
from app.models.analysis import (
    AnalysisBatch,
    AnalysisParameters,
    AnalysisStatus,
    AnalysisTask,
    BatchAnalysisRequest,
    BatchStatus,
    SingleAnalysisRequest,
)
from app.services.analysis import lifecycle
from app.services.memory_state_manager import TaskStatus
from app.services.model_capability_service import resolve_analysis_models
from app.services.progress.tracker import get_progress_by_id
from app.utils.report_scores import report_scores, summary_for_read
from app.utils.timezone import now_utc

logger = logging.getLogger(__name__)

# 历史任务状态 → 面向用户的消息（避免 "任务completed中..." 这类拼接错误）

_TASK_STATUS_MESSAGES: Dict[str, str] = {
    "pending": "任务排队中…",
    "queued": "任务排队中…",
    "running": "任务分析中…",
    "processing": "任务分析中…",
    "completed": "任务已完成",
    "failed": "任务执行失败",
    "cancelled": "任务已取消",
    "canceled": "任务已取消",
}


def _database_time(value: Any) -> Optional[datetime]:
    """MongoDB 旧记录的无时区时间按 UTC 存储，不能直接与有时区时间相减。"""
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _status_from_record(task: Dict[str, Any]) -> Dict[str, Any]:
    """按领取和完成时刻生成公开进度，不把等待时间计入执行时间。"""
    status = task.get("status", "pending")
    progress = task.get("progress", 0)
    start = _database_time(task.get("started_at"))
    end = _database_time(task.get("completed_at"))
    active = status in {"running", "processing"}
    if not start and (active or status == "completed"):
        # 没有领取时间的历史记录只能按创建时间估计。
        start = _database_time(task.get("created_at"))
    elapsed = 0.0
    if start and (end or active):
        elapsed = max(0.0, ((end or now_utc()) - start).total_seconds())
    symbol = task.get("symbol") or task.get("stock_code") or task.get("stock_symbol")
    message = _TASK_STATUS_MESSAGES.get(status, "任务进行中…")
    if active and task.get("run_id"):
        message = task.get("message") or message
    return {
        "task_id": task["task_id"],
        "status": status,
        "progress": progress,
        "progress_percentage": progress,
        "message": message,
        "current_step": task.get("current_step") or status,
        "start_time": start,
        "end_time": end,
        "elapsed_time": elapsed,
        "remaining_time": 0,
        "estimated_total_time": 0,
        "symbol": symbol,
        "stock_code": symbol,
        "stock_symbol": symbol,
        "stock_name": task.get("stock_name"),
        "error_message": (
            lifecycle.NO_ANALYSIS_OUTPUT if task.get("last_error") == lifecycle.NO_ANALYSIS_OUTPUT
            else "本次分析未能完成，请查看任务详情"
        ) if status == "failed" else None,
        "source": "mongodb_tasks",
    }


def _public_task_rows(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只展示数据库同一次读取的状态和进度，避免过期进度把终态回退。"""
    for row in records:
        timing = _status_from_record(row)
        for key in ("start_time", "end_time", "elapsed_time"):
            row[key] = timing[key]
        row.pop("run_id", None)
        row.pop("queue_lease_id", None)
        if "_id" in row:
            row["_id"] = str(row["_id"])
    return records


def _stored_owner(user_id: str) -> Any:
    """Web 创建记录存字符串，旧队列存同一账号的 Mongo ObjectId。"""
    return {"$in": [user_id, ObjectId(user_id)]} if ObjectId.is_valid(user_id) else user_id


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MARKET = {"$ifNull": ["$parameters.market_type", "$market_type", "未知"]}


class TaskDateError(ValueError):
    """任务创建日期不满足上海自然日查询契约。"""


def _user_task_filter(
    user_id: str,
    start_date: str | None = None,
    end_date: str | None = None,
    market_type: str | None = None,
    status: str | None = None,
    symbol: str | None = None,
) -> dict[str, Any]:
    """统一任务列表、历史页、统计的归属与创建时间。数据库上界取次日零点之前。"""
    query = {"user_id": _stored_owner(str(user_id))}
    if status in ("processing", "running"):
        query["status"] = {"$in": ["running", "pending", "queued", "processing"]}
    elif status:
        query["status"] = status
    if symbol:
        query["$or"] = [{key: symbol} for key in ("symbol", "stock_code", "stock_symbol")]
    if market_type:
        query["$expr"] = {"$eq": [_MARKET, {"$literal": market_type}]}

    bounds = {}
    for value, op in ((start_date, "$gte"), (end_date, "$lt")):
        if value is None:
            continue
        try:
            midnight = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=_SHANGHAI)
            if value != midnight.date().isoformat():
                raise ValueError
            if op == "$lt":
                midnight += timedelta(days=1)
            bounds[op] = midnight.astimezone(timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise TaskDateError("日期须为有效的 YYYY-MM-DD") from exc
    if len(bounds) == 2 and bounds["$gte"] >= bounds["$lt"]:
        raise TaskDateError("开始日期不能晚于结束日期")
    if bounds:
        query["created_at"] = bounds
    return query


def _task_owner_filter(task_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """analysis_tasks 的单任务查询条件：user_id 为 None（管理员）不过滤，否则严格等值。

    归属缺失的存量任务（没有 user_id 字段或为空）对普通用户默认拒绝，与报告
    接口同口径；此类任务只有管理员能读到。
    """
    filter_doc: Dict[str, Any] = {"task_id": task_id}
    if user_id is not None:
        filter_doc["user_id"] = _stored_owner(user_id)
    return filter_doc


def _result_summary(result: dict, reports: dict[str, str], structured: dict) -> str:
    """旧档缺摘要时优先拼接主要分析师正文，再读历史详细分析。"""
    summary = result.get("summary") or structured.get("analysis_summary")
    if summary:
        return str(summary)
    core = ("market_report", "fundamentals_report", "sentiment_report", "news_report")
    texts = [reports[key] for key in core if len(reports.get(key, "")) > 50]
    if len(texts) < 2:
        texts.extend(text for key, text in reports.items() if key.endswith("_report") and key not in core and len(text) > 50)
    if texts:
        return "\n\n".join(texts[:4])[:3000]
    detail = result.get("detailed_analysis")
    if isinstance(detail, str):
        return detail.strip()[:3000]
    if isinstance(detail, dict):
        return max((v.strip() for v in detail.values() if isinstance(v, str)), key=len, default="")[:3000]
    return "分析摘要暂无" if result.get("summary", "") is None else ""


def _result_advice(result: dict, reports: dict[str, str], decision: dict, structured: dict) -> tuple[str, list]:
    """保留显式建议与要点。占位决策不能把研究员的局部观点提升为交易建议。"""
    points = result.get("key_points") if isinstance(result.get("key_points"), list) else []
    explicit = None if structured.get("summary_fallback") else structured.get("investment_recommendation")
    recommendation = result.get("recommendation")
    if decision.get("decision_fallback") is True:
        return str(explicit or recommendation or "本次未生成交易决策"), points

    action = decision.get("action")
    parts = []
    if decision.get("target_price"):
        parts.append(f"目标价: {decision['target_price']}")
    if decision.get("confidence") is not None:
        parts.append(f"置信度: {decision['confidence']}")
    plans = [reports[key] for key in ("final_trade_decision", "investment_plan") if len(reports.get(key, "")) > 10]
    if not points:
        points = ([f"操作建议: {action}"] if action else []) + parts + [text[:120] for text in reversed(plans)]
    if recommendation or explicit:
        return str(recommendation or explicit), points
    if action:
        plans.insert(0, "；".join([f"操作: {action}", *parts]))
    if plans:
        return max(plans, key=len)[:2000], points
    detail = result.get("detailed_analysis")
    if isinstance(detail, str) and (match := re.search(r"(投资建议|建议|结论)[:：]?\s*(.+)", detail)):
        return match[0][:2000], points
    if isinstance(detail, dict):
        for key in ("final_trade_decision", "investment_plan", "结论", "建议"):
            value = detail.get(key)
            if isinstance(value, str) and len(value.strip()) > 10:
                return value.strip()[:2000], points
    return ("投资建议暂无" if result.get("recommendation", "") is None else ""), points


def _usage_number(value: Any) -> int | float:
    """兼容旧记录的数字字符串，避免非有限值导致整个响应序列化失败。"""
    try:
        number = value if isinstance(value, (float, int)) else float(value)
        return number if math.isfinite(number) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


class ActiveTaskError(RuntimeError):
    """尚未进入终态的任务须先取消或等待执行结束。"""


async def _resolve_parameters(parameters: AnalysisParameters | None) -> AnalysisParameters:
    """为单股或整个批次冻结角色模型，不修改请求对象。"""
    params = parameters or AnalysisParameters()
    analyst, debate = await resolve_analysis_models(params.analyst_model, params.debate_model)
    return params.model_copy(update={"analyst_model": analyst, "debate_model": debate})


class TasksMixin:
    """任务 CRUD/查询/统计/搜索与结果回退 mixin。"""

    async def create_analysis_task(
        self,
        user_id: str,
        request: SingleAnalysisRequest,
        batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """创建分析任务（立即返回，不执行分析）。

        batch_id 非空时在任务落库时一并写入批次归属；该写入失败直接抛出，
        由批量提交方清理已创建任务，不吞掉异常留下无批次归属的待执行任务。
        """
        try:
            task_id = str(uuid.uuid4())
            stock_code = request.get_symbol()
            if not stock_code:
                raise ValueError("股票代码不能为空")

            logger.info(f"📝 创建分析任务: {task_id} - {stock_code}")

            # 任务级 workflow_slug 并入 parameters 快照（P5-c：任务创建即可追溯所用工作流）
            # 直提批次在拆分前统一解析，避免子任务之间的配置更改导致同批不同模型。
            params = request.parameters if batch_id else None
            if params is None:
                params = await _resolve_parameters(request.parameters)
            parameters = params.model_dump() if request.parameters else params.model_dump(
                include={"analyst_model", "debate_model"}, exclude_none=True
            )
            if request.workflow_slug:
                parameters["workflow_slug"] = request.workflow_slug

            # 股票名称解析一次、两处复用（内存态 + DB 文档），避免重复查询
            stock_name = await self._resolve_stock_name(stock_code)

            # 在内存中创建任务状态
            await self.memory_manager.create_task(
                task_id=task_id,
                user_id=user_id,
                stock_code=stock_code,
                parameters=parameters,
                stock_name=stock_name,
            )

            # 写入MongoDB
            code = stock_code
            name = stock_name
            try:
                db = get_mongo_db()
                task_doc = {
                    "task_id": task_id,
                    "user_id": user_id,
                    "stock_code": code,
                    "stock_symbol": code,
                    "stock_name": name,
                    "status": "pending",
                    "progress": 0,
                    "created_at": now_utc(),
                    "parameters": parameters,
                }
                if batch_id:
                    task_doc["batch_id"] = batch_id
                await db.analysis_tasks.update_one(
                    {"task_id": task_id},
                    {"$setOnInsert": task_doc},
                    upsert=True,
                )
            except Exception as e:
                logger.error(f"❌ 创建任务时写入MongoDB失败: {e}", exc_info=True)
                await self.memory_manager.remove_task(task_id)
                raise

            return {
                "task_id": task_id,
                "status": "pending",
                "message": "任务已创建，等待执行",
            }

        except Exception as e:
            logger.error(f"❌ 创建分析任务失败: {e}", exc_info=True)
            raise

    async def _execution_parameters(
        self, task_id: str, run_id: str, request: SingleAnalysisRequest,
    ) -> AnalysisParameters | None:
        """执行时优先采用已认领任务的快照，仅补全旧档缺项。丢失执行权时返回 None。"""
        tasks = get_mongo_db().analysis_tasks
        query = self._active_filter(task_id, run_id)
        fields = ("analyst_model", "debate_model")
        row = await tasks.find_one(query, {f"parameters.{name}": 1 for name in fields})
        if row is None:
            return None
        stored = row.get("parameters") or {}
        params = request.parameters or AnalysisParameters()
        frozen = {name: value for name in fields if (value := model_name_or_none(stored.get(name)))}
        resolved = await _resolve_parameters(params.model_copy(update=frozen))
        missing = {name: value for name in fields if name not in frozen and (value := getattr(resolved, name))}
        if missing:
            updated = await tasks.update_one(
                query, [{"$set": {"parameters": {"$mergeObjects": ["$parameters", {"$literal": missing}]}}}],
            )
            if not updated.matched_count:
                return None
        return resolved

    async def submit_batch_analysis(self, user_id: str, request: BatchAnalysisRequest) -> Dict[str, Any]:
        """提交批量分析任务 (保留原功能)"""
        try:
            batch_id = str(uuid.uuid4())
            converted_user_id = await self._convert_user_id_async(user_id)

            params = await _resolve_parameters(request.parameters)

            stock_symbols = request.get_symbols()

            batch = AnalysisBatch(
                batch_id=batch_id,
                user_id=converted_user_id,
                title=request.title,
                description=request.description,
                total_tasks=len(stock_symbols),
                parameters=params,
                status=BatchStatus.PENDING,
            )

            tasks = []
            for symbol in stock_symbols:
                task_id = str(uuid.uuid4())
                task = AnalysisTask(
                    task_id=task_id,
                    batch_id=batch_id,
                    user_id=converted_user_id,
                    symbol=symbol,
                    stock_code=symbol,
                    parameters=batch.parameters,
                    status=AnalysisStatus.PENDING,
                )
                tasks.append(task)

            db = get_mongo_db()
            await db.analysis_batches.insert_one(batch.model_dump(by_alias=True))
            await db.analysis_tasks.insert_many([task.model_dump(by_alias=True) for task in tasks])

            for task in tasks:
                queue_params = task.parameters.model_dump(mode="json", exclude_none=True) if task.parameters else {}
                if request.workflow_slug:
                    queue_params["workflow_slug"] = request.workflow_slug
                await self.queue_service.enqueue_task(
                    user_id=str(converted_user_id),
                    symbol=task.symbol,
                    params=queue_params,
                    task_id=task.task_id,
                    batch_id=task.batch_id,
                )

            return {
                "batch_id": batch_id,
                "total_tasks": len(tasks),
                "status": BatchStatus.PENDING,
                "message": f"已提交{len(tasks)}个分析任务到队列",
            }
        except Exception as e:
            logger.error(f"提交批量分析任务失败: {e}", exc_info=True)
            raise

    async def create_direct_batch(
        self,
        user_id: str,
        request: BatchAnalysisRequest,
        batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """为 /api/analysis/batch 直提路径创建子任务并持久化批次清单。

        与 submit_batch_analysis（旧队列入口）相互独立：只创建 analysis_tasks
        子任务并写入 analysis_batches 清单，不向 Redis 队列投递。参数校验在
        创建任何任务之前完成；任何一步失败都会把本批已创建且未启动的子任务
        标记为失败并保留原因，再向上抛出异常，不删除历史记录。

        batch_id 仅供内部调用方在需要复现/恢复时指定，默认生成新 UUID。
        """
        symbols = request.get_symbols()
        if not symbols:
            raise ValueError("股票代码列表不能为空")
        if len(symbols) > 10:
            raise ValueError(f"批量分析最多支持 10 个股票，当前提交了 {len(symbols)} 个")
        params = await _resolve_parameters(request.parameters)
        single_requests = request.model_copy(update={"parameters": params}).single_requests()

        resolved_batch_id = batch_id or str(uuid.uuid4())
        task_ids: List[str] = []
        mapping: List[Dict[str, str]] = []
        try:
            for single_req in single_requests:
                symbol = single_req.get_symbol()
                create_res = await self.create_analysis_task(
                    user_id, single_req, batch_id=resolved_batch_id
                )
                task_id = create_res.get("task_id")
                if not task_id:
                    raise RuntimeError(f"创建任务失败：未返回task_id (symbol={symbol})")
                task_ids.append(task_id)
                mapping.append({"symbol": symbol, "stock_code": symbol, "task_id": task_id})

            db = get_mongo_db()
            await db.analysis_batches.insert_one(
                {
                    "_id": resolved_batch_id,
                    "batch_id": resolved_batch_id,
                    "user_id": user_id,
                    "title": request.title,
                    "description": request.description,
                    "created_at": now_utc(),
                    "task_ids": list(task_ids),
                }
            )
        except (Exception, asyncio.CancelledError):
            await self.fail_unstarted_batch_tasks(task_ids)
            raise

        return {
            "batch_id": resolved_batch_id,
            "total_tasks": len(task_ids),
            "task_ids": task_ids,
            "mapping": mapping,
            "requests": single_requests,
        }

    async def fail_unstarted_batch_tasks(self, task_ids: List[str]) -> None:
        """批次未成功提交时，终止当前提交创建的待处理任务，保留已有终态。"""
        reason = "批量提交中断: 未能启动本批分析，请重新提交"
        for task_id in task_ids:
            try:
                now = now_utc()
                result = await get_mongo_db().analysis_tasks.update_one(
                    {"task_id": task_id, "status": "pending"},
                    {"$set": {
                        "status": "failed", "last_error": reason,
                        "updated_at": now, "completed_at": now,
                    }},
                )
                if result.modified_count:
                    await self.memory_manager.update_task_status(
                        task_id=task_id, status=TaskStatus.FAILED, message=reason, error_message=reason
                    )
            except Exception:
                logger.error("未能记录批量提交中断，任务 %s", task_id, exc_info=True)

    async def get_batch_manifest(
        self,
        batch_id: str,
        user_id: str,
    ) -> Optional[Dict[str, Any]]:
        """读取属于该用户的直提批次清单，返回兼容旧 Redis 批次的响应形状。

        按 _id + user_id 查询；清单不存在或归属不符返回 None，由调用方
        继续回退旧 Redis 队列记录。tasks 保持提交时的原始顺序。
        """
        db = get_mongo_db()
        if not user_id:
            return None
        doc = await db.analysis_batches.find_one({"_id": batch_id, "user_id": user_id})
        if not doc:
            return None

        raw_task_ids = doc.get("task_ids")
        task_ids = list(raw_task_ids) if isinstance(raw_task_ids, list) else []

        created_at = doc.get("created_at")
        if isinstance(created_at, datetime):
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            created_at_seconds = int(created_at.timestamp())
        elif isinstance(created_at, (int, float)):
            created_at_seconds = int(created_at)
        else:
            created_at_seconds = 0

        return {
            "id": doc.get("batch_id") or batch_id,
            "user": doc.get("user_id"),
            "submitted": len(task_ids),
            "created_at": created_at_seconds,
            "tasks": task_ids,
            "status": "submitted",
            "title": doc.get("title"),
            "description": doc.get("description"),
        }

    async def can_cancel_task(self, task_id: str, user_id: Optional[str], *, queue) -> bool:
        """先核实持久化归属，仅无任务文档时才采用旧队列记录。None 表示管理员。"""
        task = await get_mongo_db().analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
        if task is None:
            task = await queue.get_task(task_id)
        if not task:
            return False
        owner = task.get("user_id") or task.get("user")
        return user_id is None or (owner is not None and str(owner) == user_id)

    async def cancel_task(self, task_id: str, *, queue=None) -> bool:
        """由队列服务将可取消任务置为终态，成功后再更新本进程的展示和推送。"""
        queue = queue if queue is not None else self.queue_service
        if not await queue.cancel_task(task_id):
            return False
        try:
            if await self.memory_manager.get_task(task_id):
                await self.memory_manager.update_task_status(
                    task_id=task_id,
                    status=TaskStatus.CANCELLED,
                    current_step="cancelled",
                    message=_TASK_STATUS_MESSAGES["cancelled"],
                )
        except Exception:
            logger.warning("任务 %s 已取消，本地进度通知失败", task_id, exc_info=True)
        return True

    async def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """内部按任务号查进度，路由应调用带归属条件的 get_task_with_status_fallback。"""
        return await self.get_task_with_status_fallback(task_id)

    async def _read_task_page(self, query: dict, offset: int, limit: int) -> List[Dict[str, Any]]:
        """按创建时间与主键稳定分页，排除列表无需的大字段。"""
        cursor = (
            get_mongo_db().analysis_tasks.find(query, {"result": 0, "workflow_snapshot": 0})
            .sort([("created_at", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
        )
        rows = _public_task_rows(await cursor.to_list(length=limit))
        return self._serialize_for_response(self._enrich_stock_names(rows))

    async def list_user_tasks(
        self,
        user_id: str,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """获取本人最近任务，存储不可用时由路由明确报告。"""
        return await self._read_task_page(_user_task_filter(user_id, status=status), offset, limit)

    async def query_user_tasks(
        self,
        user_id: str,
        status: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        symbol: Optional[str] = None,
        market_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        """获取本人筛选范围内的记录与总数，避免用局部内存数据冒充完整历史。"""
        query = _user_task_filter(user_id, start_date, end_date, market_type, status, symbol)
        total = await get_mongo_db().analysis_tasks.count_documents(query)
        return {
            "tasks": await self._read_task_page(query, (page - 1) * page_size, page_size),
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def get_task_with_status_fallback(
        self,
        task_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        按归属从任务集合、旧内存记录、归档报告依次查找状态。

        Args:
            task_id: 任务 ID
            user_id: 可选用户 ID。非 None 时仅返回该用户拥有的任务（admin 路径传 None 跳过校验）。

        Returns:
            包含 "source" 字段标记数据来源的字典（mongodb_tasks / mongodb_reports），
            或 None 表示所有来源均未找到。
        """
        status_info, _ = await self._get_status_with_record(task_id, user_id)
        return status_info

    async def _get_status_with_record(
        self,
        task_id: str,
        user_id: Optional[str] = None,
        *,
        include_overview: bool = False,
    ) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """读取状态并按需附带档案字段，不在轮询时传输整份报告。"""
        # 先读取一份持久化状态。旧执行者的内存或 Redis 进度可能落后于另一进程的取消。
        projection = {
            "task_id": 1, "user_id": 1, "status": 1, "progress": 1, "run_id": 1,
            "message": 1, "current_step": 1, "started_at": 1, "completed_at": 1, "last_error": 1,
            "created_at": 1, "symbol": 1, "stock_code": 1, "stock_symbol": 1, "stock_name": 1,
        }
        if include_overview:
            projection.update({
                "parameters": 1, "market_type": 1, "workflow_snapshot": 1,
                "result.workflow_snapshot": 1,
            })
        record = await get_mongo_db().analysis_tasks.find_one({"task_id": task_id}, projection)
        if record:
            if user_id is not None and str(record.get("user_id") or "") != user_id:
                return None, {}
            status = _status_from_record(record)
            if status["status"] in {"processing", "running"} and status["current_step"] != "saving":
                # 步骤明细是可选增强，进度和状态以同一份持久化记录为准。
                try:
                    details = await asyncio.to_thread(get_progress_by_id, task_id)
                    if details:
                        status["steps"] = details.get("steps", [])
                except Exception:
                    logger.warning("未能读取任务 %s 的步骤详情", task_id, exc_info=True)
            return status, record

        # 兼容尚无持久化记录的旧内存任务，归属缺失时仅管理员可见。
        result = await self.memory_manager.get_task_dict(task_id)
        if result:
            if user_id is not None and result.get("user_id") != user_id:
                return None, {}
            result.pop("result_data", None)
            return result, {}

        # 尝试通过 analysis_id 兜底查找 analysis_reports（同样带 user_id 过滤）
        report = await self._find_report_by_task_id(task_id, user_id)
        if report:
            start_time = report.get("created_at")
            end_time = report.get("updated_at")
            elapsed_time = 0
            if start_time and end_time:
                elapsed_time = (end_time - start_time).total_seconds()

            report_dict = {
                "task_id": task_id,
                "status": "completed",
                "progress": 100,
                "message": "分析完成（从历史记录恢复）",
                "current_step": "completed",
                "start_time": start_time,
                "end_time": end_time,
                "elapsed_time": elapsed_time,
                "remaining_time": 0,
                "estimated_total_time": elapsed_time,
                "stock_code": report.get("stock_symbol"),
                "stock_symbol": report.get("stock_symbol"),
                "source": "mongodb_reports",
            }
            # 归档任务仅保留概览所需字段，避免把整份报告带入状态响应。
            return report_dict, {"workflow_snapshot": report.get("workflow_snapshot")}

        return None, {}

    async def get_task_overview(
        self,
        task_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """获取任务概览档案（供 /tasks/{id}/overview 聚合端点）。

        权限语义与 get_task_with_status_fallback 一致（user_id=None 管理员直通），
        在其基础上补全 analysis_tasks 档案字段（parameters/market_type/时间戳）。
        parameters 已随 $setOnInsert 落库；旧数据（落库改造前）无该字段，
        故缺失时仍从内存任务兜底。

        Returns:
            任务概览 dict；不存在或无权访问时返回 None。
        """
        status_info, record = await self._get_status_with_record(task_id, user_id, include_overview=True)
        if not status_info:
            return None

        parameters = record.get("parameters")
        if not isinstance(parameters, dict):
            mem_task = await self.memory_manager.get_task_dict(task_id)
            parameters = (mem_task or {}).get("parameters")
        if not isinstance(parameters, dict):
            parameters = {}
        market_type = parameters.get("market_type") or record.get("market_type") or "A股"
        # 报告保存流程把快照放在任务的 result 内，兼容旧版顶层字段。
        snapshot = record.get("workflow_snapshot")
        result = record.get("result")
        if not (isinstance(snapshot, dict) and snapshot) and isinstance(result, dict):
            snapshot = result.get("workflow_snapshot")
        owner = record.get("user_id")
        if record.get("status") == "completed" and owner and not (isinstance(snapshot, dict) and snapshot):
            # 旧任务可能未写计划引用。仅允许同一任务和同一归属，不沿 analysis_id 回退。
            archived = await get_mongo_db().analysis_reports.find_one(
                _task_owner_filter(task_id, str(owner)), {"_id": 0, "workflow_snapshot": 1}
            )
            snapshot = (archived or {}).get("workflow_snapshot")

        overview = {
            "task_id": task_id,
            "status": record.get("status") or status_info.get("status"),
            "symbol": record.get("symbol")
            or record.get("stock_code")
            or status_info.get("symbol")
            or status_info.get("stock_symbol"),
            "market_type": market_type,
            "parameters": parameters,
            "created_at": record.get("created_at"),
            "started_at": record.get("started_at") or status_info.get("start_time"),
            "completed_at": record.get("completed_at") or status_info.get("end_time"),
            "workflow_snapshot": snapshot if isinstance(snapshot, dict) and snapshot else None,
        }
        # 复用同次权限验证得到的公开状态字段；缺失/None 不补默认值，由调用方决定是否补查状态。
        for field in (
            "progress_percentage",
            "current_step",
            "message",
            "elapsed_time",
            "error_message",
        ):
            if status_info.get(field) is not None:
                overview[field] = status_info[field]
        if "progress_percentage" not in overview and status_info.get("progress") is not None:
            overview["progress_percentage"] = status_info["progress"]
        return overview

    async def get_task_result_data(
        self,
        task_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """优先返回归档报告，旧档回退到同归属持久化任务结果。管理员传 None。

        完成态内存只保留摘要，缺少任务标识的本地导出也不能用于还原正文。
        """
        db = get_mongo_db()
        archive = await self._find_report_by_task_id(task_id, user_id)
        task = {}
        if archive:
            result = archive
            reports = await self._archive_reports(db, archive, task_id)
        else:
            task = await db.analysis_tasks.find_one(
                _task_owner_filter(task_id, user_id),
                {
                    "result": 1, "symbol": 1, "stock_code": 1, "stock_symbol": 1,
                    "created_at": 1, "completed_at": 1, "parameters.analysis_date": 1,
                },
            )
            result = (task or {}).get("result")
            if not isinstance(result, dict) or not result:
                return None
            reports = self._result_reports(result)

        symbol = str(
            task.get("symbol") or task.get("stock_code") or task.get("stock_symbol")
            or result.get("stock_symbol") or result.get("stock_code") or result.get("symbol") or "UNKNOWN"
        )
        parameters = task.get("parameters")
        date = result.get("analysis_date")
        if not date and isinstance(parameters, dict):
            date = parameters.get("analysis_date")
        decision = result.get("decision") if isinstance(result.get("decision"), dict) else {}
        structured = summary_for_read(result.get("structured_summary"))
        recommendation, points = _result_advice(result, reports, decision, structured)
        confidence_score, risk_level = report_scores(result)
        return {
            "analysis_id": str(result.get("analysis_id") or "unknown"),
            "stock_symbol": symbol,
            "stock_code": symbol,
            "analysis_date": str(date or ""),
            "summary": _result_summary(result, reports, structured),
            "recommendation": recommendation,
            "confidence_score": confidence_score,
            "risk_level": risk_level,
            "key_points": points,
            "execution_time": _usage_number(result.get("execution_time")),
            "tokens_used": _usage_number(result.get("tokens_used")),
            "analysts": result["analysts"] if isinstance(result.get("analysts"), list) else [],
            "reports": reports,
            "state": result["state"] if isinstance(result.get("state"), dict) else {},
            "detailed_analysis": result["detailed_analysis"] if isinstance(result.get("detailed_analysis"), dict) else {},
            "decision": decision,
            "structured_summary": structured,
            "created_at": (archive or task).get("created_at"),
            "updated_at": archive.get("updated_at") if archive else task.get("completed_at"),
            "status": result.get("status", "completed"),
            "source": "mongodb" if archive else "analysis_tasks",
        }

    async def mark_task_failed(self, task_id: str, error_message: str = "用户手动标记为失败") -> bool:
        """仅允许将尚未进入保存阶段的活跃任务标记为失败，不能覆盖终态。"""

        if not await lifecycle.fail_active(task_id):
            return False
        try:
            await self.queue_service.sync_manual_failure(task_id)
        except Exception:
            logger.warning("任务 %s 已标为失败，队列同步暂不可用", task_id, exc_info=True)
        try:
            if await self.memory_manager.get_task(task_id):
                await self.memory_manager.update_task_status(
                    task_id=task_id,
                    status=TaskStatus.FAILED,
                    current_step="failed",
                    message="手动标记为失败",
                    error_message=error_message,
                )
        except Exception:
            logger.warning("任务 %s 已标为失败，本地状态暂未同步", task_id, exc_info=True)
        return True

    async def validate_task_ownership(self, task_id: str, user_id: str) -> bool:
        """手动修改任务仅以 MongoDB 持久归属为准，兼容旧 ObjectId 记录。"""
        record = await get_mongo_db().analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
        return bool(record and user_id and str(record.get("user_id") or "") == user_id)

    async def delete_task_by_id(self, task_id: str, user_id: Optional[str] = None) -> bool:
        """移除已结束的任务记录，活跃任务抛 ActiveTaskError，归属不符或不存在返回 False。"""
        tasks = get_mongo_db().analysis_tasks
        record = await tasks.find_one({"task_id": task_id}, {"user_id": 1, "status": 1})
        if not record or (user_id is not None and str(record.get("user_id") or "") != user_id):
            return False
        active = ("pending", "queued", "processing", "running")
        if record.get("status") in active:
            raise ActiveTaskError("任务尚未结束，请先取消或等待执行完成")
        result = await tasks.delete_one({
            "_id": record["_id"], "user_id": record.get("user_id"), "status": {"$nin": list(active)}
        })
        if result.deleted_count:
            await self.memory_manager.remove_task(task_id)
            return True
        return False

    async def get_analysis_stats(
        self,
        user_id: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        market_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """按本人任务一次聚合统计。平均耗时仅含有完整有效起止时间的已完成任务，单位秒。"""
        query = _user_task_filter(user_id, start_date, end_date, market_type)
        completed = {"$eq": ["$status", "completed"]}
        timed = {"$and": [
            completed, {"$eq": [{"$type": "$started_at"}, "date"]},
            {"$eq": [{"$type": "$completed_at"}, "date"]}, {"$gte": ["$completed_at", "$started_at"]},
        ]}
        seconds = {"$divide": [{"$subtract": ["$completed_at", "$started_at"]}, 1000]}
        date = {"$dateToString": {"date": "$created_at", "format": "%Y-%m-%d", "timezone": _SHANGHAI.key}}
        count = {"$sum": 1}
        groups = {
            "summary": [{"$group": {
                "_id": None,
                "total": count,
                "completed": {"$sum": {"$cond": [completed, 1, 0]}},
                "failed": {"$sum": {"$cond": [{"$eq": ["$status", "failed"]}, 1, 0]}},
                "seconds": {"$avg": {"$cond": [timed, seconds, None]}},
            }}],
            "dates": [
                {"$match": {"created_at": {"$type": "date"}}},
                {"$group": {"_id": date, "count": count}},
                {"$sort": {"_id": -1}}, {"$limit": 30},
            ],
            "markets": [
                {"$group": {"_id": _MARKET, "count": count}},
                {"$sort": {"count": -1, "_id": 1}},
            ],
            "stocks": [
                {"$group": {
                    "_id": {"$ifNull": ["$symbol", "$stock_code", "$stock_symbol"]},
                    "name": {"$max": "$stock_name"}, "count": count,
                }},
                {"$match": {"_id": {"$nin": [None, ""]}}},
                {"$sort": {"count": -1, "_id": 1}}, {"$limit": 5},
            ],
        }
        cursor = get_mongo_db().analysis_tasks.aggregate([{"$match": query}, {"$facet": groups}])
        result, = await cursor.to_list(length=1)
        totals = next(iter(result["summary"]), {})
        return {
            "total_analyses": totals.get("total", 0),
            "successful_analyses": totals.get("completed", 0),
            "failed_analyses": totals.get("failed", 0),
            "avg_duration": totals.get("seconds"),
            # 用量需按实际记录与币种归并，任务本身不提供该口径。
            "total_tokens": None,
            "total_cost": None,
            "popular_stocks": [
                {"symbol": r["_id"], "name": r["name"] or r["_id"], "count": r["count"]}
                for r in result["stocks"]
            ],
            "analysis_by_date": [{"date": r["_id"], "count": r["count"]} for r in result["dates"]],
            "analysis_by_market": [{"market": r["_id"], "count": r["count"]} for r in result["markets"]],
        }

    async def search_stock_basic_info(
        self,
        query: str,
        market: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        在 stock_basic_info 集合中搜索股票（支持名称/代码/符号模糊匹配）。
        """
        try:

            di = DataInterface.get_instance()
            docs = await di.search_basic_info("CN", query, fields=["symbol", "name"], limit=limit)

            results = []
            for doc in docs:
                if market and doc.get("market") != market:
                    continue
                results.append(
                    {
                        "symbol": doc.get("symbol", ""),
                        "name": doc.get("name", ""),
                        "market": doc.get("market", "A股"),
                        "type": "stock",
                    }
                )
            return results
        except Exception as e:
            logger.error(f"❌ search_stock_basic_info 失败: {e}", exc_info=True)
            raise
