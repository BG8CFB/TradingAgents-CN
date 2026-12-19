"""任务 CRUD、查询、统计与搜索（自 analysis_service.py 拆分）。

职责：分析任务创建/提交（单股、批量）/取消、状态与列表分页查询（DB+内存合并）、
analysis_tasks → 内存 → analysis_reports 的状态与结果回退、所有权校验与删除、
统计聚合、股票基础信息搜索。
"""
# data-access-exempt: 应用层集合（analysis_tasks/analysis_batches）直查属架构豁免（与原 analysis_service 同口径）

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId

from app.core.database import get_mongo_db
from app.data.core.interface import DataInterface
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
from app.services.config_provider import provider as config_provider
from app.services.memory_state_manager import TaskStatus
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


def _task_owner_filter(task_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """analysis_tasks 的单任务查询条件：user_id 为 None（管理员）不过滤，否则严格等值。

    归属缺失的存量任务（没有 user_id 字段或为空）对普通用户默认拒绝，与报告
    接口同口径；此类任务只有管理员能读到。
    """
    filter_doc: Dict[str, Any] = {"task_id": task_id}
    if user_id is not None:
        filter_doc["user_id"] = _stored_owner(user_id)
    return filter_doc


class ActiveTaskError(RuntimeError):
    """尚未进入终态的任务须先取消或等待执行结束。"""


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
            parameters = request.parameters.model_dump() if request.parameters else {}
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

    # -------------------------------------------------------------------------
    # Compatibility Methods (for API Router)
    # -------------------------------------------------------------------------
    async def submit_single_analysis(self, user_id: str, request: SingleAnalysisRequest) -> Dict[str, Any]:
        """
        提交单股分析任务 (兼容旧 AnalysisService 接口)
        注意：这个方法现在只是 create_analysis_task 的别名，
        实际执行需要在调用处通过 BackgroundTasks 或其他方式触发 execute_analysis_background
        """
        return await self.create_analysis_task(user_id, request)

    async def submit_batch_analysis(self, user_id: str, request: BatchAnalysisRequest) -> Dict[str, Any]:
        """提交批量分析任务 (保留原功能)"""
        try:
            batch_id = str(uuid.uuid4())
            converted_user_id = await self._convert_user_id_async(user_id)

            # 读取配置
            effective_settings = await config_provider.get_effective_system_settings()
            params = request.parameters or AnalysisParameters()

            # 模型默认值：系统设置优先，未设置时按"第一个启用的模型"推荐，不写死具体模型 ID
            if not getattr(params, "analyst_model", None) or not getattr(params, "debate_model", None):
                from app.services.model_capability_service import (
                    get_model_capability_service,
                )

                rec_analyst, rec_debate = get_model_capability_service().recommend_models()
                if not getattr(params, "analyst_model", None):
                    params.analyst_model = effective_settings.get("analyst_model") or rec_analyst
                if not getattr(params, "debate_model", None):
                    params.debate_model = effective_settings.get("debate_model") or rec_debate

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
            await db.analysis_batches.insert_one(batch.dict(by_alias=True))
            await db.analysis_tasks.insert_many([task.dict(by_alias=True) for task in tasks])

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
        single_requests = request.single_requests()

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

    async def list_user_tasks(
        self,
        user_id: str,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """获取用户任务列表 (数据库 + 内存状态合并)"""
        # 兼容性处理：processing/running 统一查询
        if status in ("processing", "running"):
            status = "running"

        # 构建查询条件
        query = {"user_id": _stored_owner(user_id)}
        if status == "running":
            query["status"] = {"$in": ["running", "pending", "queued", "processing"]}
        elif status:
            query["status"] = status

        try:
            db = get_mongo_db()
            # 按创建时间倒序；列表页不消费 result（约占单文档 99%）与
            # workflow_snapshot，用 exclusion projection 避免 5s 轮询拉全量报告
            cursor = (
                db.analysis_tasks.find(query, {"result": 0, "workflow_snapshot": 0})
                .sort("created_at", -1)
                .skip(offset)
                .limit(limit)
            )
            db_tasks = await cursor.to_list(length=limit)

            enriched = self._enrich_stock_names(_public_task_rows(db_tasks))
            return self._serialize_for_response(enriched)

        except Exception as e:
            logger.error(f"❌ 获取用户任务列表失败 (DB): {e}", exc_info=True)
            # 降级：如果 DB 失败，尝试返回内存中的数据
            status_enum = None
            if status:
                try:
                    status_enum = TaskStatus(status)
                except ValueError:
                    pass

            tasks = await self.memory_manager.list_user_tasks(
                user_id=user_id, status=status_enum, limit=limit, offset=offset
            )
            enriched = self._enrich_stock_names(tasks)
            return self._serialize_for_response(enriched)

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
        """查询用户任务列表（支持复杂筛选与分页）"""
        # 兼容性处理
        if status == "processing":
            status = "running"

        # 构建查询条件
        query = {"user_id": _stored_owner(user_id)}

        if status:
            if status == "running":
                # 前端"进行中"包括 processing, running, pending, queued
                query["status"] = {"$in": ["running", "pending", "queued", "processing"]}
            else:
                query["status"] = status

        if symbol:
            # 同时匹配 symbol 和 stock_code
            query["$or"] = [
                {"symbol": symbol},
                {"stock_code": symbol},
                {"stock_symbol": symbol},
            ]

        if market_type:
            query["parameters.market_type"] = market_type

        # 时间范围查询
        date_query = {}
        if start_date:
            try:
                # 假设传入的是 YYYY-MM-DD
                s_date = datetime.strptime(start_date, "%Y-%m-%d")
                date_query["$gte"] = s_date
            except Exception as e:
                logger.debug(f"日期解析失败: start_date={start_date}: {e}")
                pass
        if end_date:
            try:
                e_date = datetime.strptime(end_date, "%Y-%m-%d")
                # 结束日期加一天，包含当天
                e_date = e_date.replace(hour=23, minute=59, second=59, microsecond=999999)
                date_query["$lte"] = e_date
            except Exception as e:
                logger.debug(f"日期解析失败: end_date={end_date}: {e}")
                pass

        if date_query:
            query["created_at"] = date_query

        try:
            db = get_mongo_db()

            # 获取总数
            total = await db.analysis_tasks.count_documents(query)

            # 分页查询；历史页同样排除 result/workflow_snapshot 大字段（见 list_user_tasks）
            skip = (page - 1) * page_size
            cursor = (
                db.analysis_tasks.find(query, {"result": 0, "workflow_snapshot": 0})
                .sort("created_at", -1)
                .skip(skip)
                .limit(page_size)
            )
            db_tasks = await cursor.to_list(length=page_size)
            enriched_tasks = self._enrich_stock_names(_public_task_rows(db_tasks))

            return self._serialize_for_response(
                {
                    "tasks": enriched_tasks,
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                }
            )

        except Exception as e:
            logger.error(f"❌ 查询用户任务列表失败 (DB): {e}", exc_info=True)
            # 降级处理：使用 list_user_tasks 获取并手动过滤（不太精确但可用）
            all_tasks = await self.list_user_tasks(user_id, status, limit=1000)  # 获取最近1000条

            # 手动过滤
            filtered = []
            for t in all_tasks:
                if symbol:
                    s = t.get("symbol") or t.get("stock_code") or t.get("stock_symbol")
                    if s != symbol:
                        continue
                if market_type and t.get("parameters", {}).get("market_type") != market_type:
                    continue
                filtered.append(t)

            # 手动分页
            start = (page - 1) * page_size
            paginated = filtered[start : start + page_size]

            return self._serialize_for_response(
                {
                    "tasks": paginated,
                    "total": len(filtered),
                    "page": page,
                    "page_size": page_size,
                }
            )

    # -------------------------------------------------------------------------
    # Router-facing Methods (added for analysis.py DB abstraction)
    # -------------------------------------------------------------------------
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
        """
        获取任务的完整分析结果数据。

        查询顺序：analysis_reports（按 task_id / analysis_id）→ analysis_tasks.result。
        不走内存：完成态内存仅存摘要（无 reports 全量），所有权校验由
        DB 查询的 user_id 过滤承担。

        Args:
            task_id: 任务 ID
            user_id: 可选用户 ID，非 None 时仅返回该用户拥有的任务结果（admin 传 None）。

        Returns:
            结果字典（含 "source" 标记），或 None。
        """
        # 1) 从 analysis_reports 获取
        mongo_result = await self._find_report_by_task_id(task_id, user_id)
        if mongo_result:
            confidence_score, risk_level = report_scores(mongo_result)
            result_data = {
                "analysis_id": mongo_result.get("analysis_id"),
                "stock_symbol": mongo_result.get("stock_symbol"),
                "stock_code": mongo_result.get("stock_symbol"),
                "analysis_date": mongo_result.get("analysis_date"),
                "summary": mongo_result.get("summary", ""),
                "recommendation": mongo_result.get("recommendation", ""),
                "confidence_score": confidence_score,
                "risk_level": risk_level,
                "key_points": mongo_result.get("key_points", []),
                "execution_time": mongo_result.get("execution_time", 0),
                "tokens_used": mongo_result.get("tokens_used", 0),
                "analysts": mongo_result.get("analysts", []),
                "reports": mongo_result.get("reports", {}),
                "created_at": mongo_result.get("created_at"),
                "updated_at": mongo_result.get("updated_at"),
                "status": mongo_result.get("status", "completed"),
                "decision": mongo_result.get("decision", {}),
                "structured_summary": summary_for_read(mongo_result.get("structured_summary")),
                "detailed_analysis": mongo_result.get("detailed_analysis", {}),
                "state": mongo_result.get("state", {}),
                "source": "mongodb",
            }
            return result_data

        # 2) 从 analysis_tasks.result 兜底（同样带 user_id 过滤）
        try:
            db = get_mongo_db()
            tasks_doc = await db.analysis_tasks.find_one(
                _task_owner_filter(task_id, user_id),
                {
                    "result": 1,
                    "symbol": 1,
                    "stock_code": 1,
                    "created_at": 1,
                    "completed_at": 1,
                },
            )
            if tasks_doc and tasks_doc.get("result"):
                r = tasks_doc["result"] or {}
                confidence_score, risk_level = report_scores(r)
                symbol = (
                    tasks_doc.get("symbol")
                    or tasks_doc.get("stock_code")
                    or r.get("stock_symbol")
                    or r.get("stock_code")
                )
                return {
                    "analysis_id": r.get("analysis_id"),
                    "stock_symbol": symbol,
                    "stock_code": symbol,
                    "analysis_date": r.get("analysis_date"),
                    "summary": r.get("summary", ""),
                    "recommendation": r.get("recommendation", ""),
                    "confidence_score": confidence_score,
                    "risk_level": risk_level,
                    "key_points": r.get("key_points", []),
                    "execution_time": r.get("execution_time", 0),
                    "tokens_used": r.get("tokens_used", 0),
                    "analysts": r.get("analysts", []),
                    "reports": r.get("reports", {}),
                    "state": r.get("state", {}),
                    "detailed_analysis": r.get("detailed_analysis", {}),
                    "created_at": tasks_doc.get("created_at"),
                    "updated_at": tasks_doc.get("completed_at"),
                    "status": r.get("status", "completed"),
                    "decision": r.get("decision", {}),
                    "structured_summary": summary_for_read(r.get("structured_summary")),
                    "source": "analysis_tasks",
                }
        except Exception as e:
            logger.warning(f"⚠️ get_task_result_data 从 analysis_tasks.result 兜底失败: {e}")

        return None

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
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        market_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        获取分析报告统计信息（总数、按日期、按市场分布）。
        """
        try:
            db = get_mongo_db()
            query: Dict[str, Any] = {}
            if start_date or end_date:
                date_query: Dict[str, Any] = {}
                if start_date:
                    date_query["$gte"] = start_date
                if end_date:
                    date_query["$lte"] = end_date
                query["created_at"] = date_query
            if market_type:
                query["market_type"] = market_type

            total = await db.analysis_reports.count_documents(query)
            completed = await db.analysis_reports.count_documents({**query, "status": "completed"})
            failed = await db.analysis_reports.count_documents({**query, "status": "failed"})

            # 按日期统计
            pipeline_date = [
                {"$match": query},
                {
                    "$group": {
                        "_id": {
                            "$dateToString": {
                                "format": "%Y-%m-%d",
                                "date": "$created_at",
                            }
                        },
                        "count": {"$sum": 1},
                    }
                },
                {"$sort": {"_id": -1}},
                {"$limit": 30},
            ]
            by_date = []
            async for doc in db.analysis_reports.aggregate(pipeline_date):
                by_date.append({"date": doc["_id"], "count": doc["count"]})

            # 按市场统计
            pipeline_market = [
                {"$match": query},
                {"$group": {"_id": "$market_type", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
            ]
            by_market = []
            async for doc in db.analysis_reports.aggregate(pipeline_market):
                by_market.append({"market": doc["_id"] or "未知", "count": doc["count"]})

            return {
                "total_analyses": total,
                "successful_analyses": completed,
                "failed_analyses": failed,
                "avg_duration": 0,
                "total_tokens": 0,
                "total_cost": 0,
                "popular_stocks": [],
                "analysis_by_date": by_date,
                "analysis_by_market": by_market,
            }
        except Exception as e:
            logger.error(f"❌ get_analysis_stats 失败: {e}", exc_info=True)
            raise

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
