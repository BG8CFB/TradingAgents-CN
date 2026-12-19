"""后台执行编排（自 analysis_service.py 拆分）。

职责：共享线程池调度（_execute_analysis_sync）、后台执行主流程
（execute_analysis_background：校验/进度跟踪/事件汇聚/结果保存/通知结算）、
同步执行实现（_run_analysis_sync：配置组装、MCP 注入、AnalysisRuntime 创建、
propagate_sync 调用）。
"""

import asyncio
import logging
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.data.core.interface import database_reads_only
from app.engine.report_integrity import has_analysis_output
from app.engine.runtime import AnalysisRuntime
from app.llm.mcp import service as mcp_service
from app.models.analysis import SingleAnalysisRequest
from app.models.notification import NotificationCreate
from app.services.analysis import lifecycle
from app.services.analysis.providers import (
    _DEPRECATED_MODELS,
    _get_default_provider_by_model,
    create_analysis_config,
    get_provider_and_url_by_model_sync,
)
from app.services.memory_state_manager import TaskStatus
from app.services.progress.log_handler import (
    register_analysis_tracker,
    unregister_analysis_tracker,
)
from app.services.progress.tracker import RedisProgressTracker
from app.services.websocket_manager import get_websocket_manager
from app.utils.dataflow_utils import get_trading_date_range
from app.utils.report_scores import report_scores
from app.utils.stock_utils import StockUtils
from app.utils.timezone import format_date_short, now_config_tz, now_utc

logger = logging.getLogger(__name__)

_OWNERSHIP_POLL_SECONDS = 2.0
_SAFE_FAILURE_MESSAGE = "分析任务执行失败，请稍后重试"


class _OwnershipLostError(Exception):
    """执行者已失去任务的运行或保存资格，不得继续计算或发布结果。"""


def _resolve_prefetch_as_of(request: Any) -> Optional[str]:
    """本次分析的历史基准日（YYYY-MM-DD）；未指定 analysis_date 时返回 None。

    analysis_date 为 None（按今天分析）时保持原预拉取行为；给定历史日期时作为
    as_of 传给预拉取，避免首次预取向标准库写入晚于基准日的数据。
    """
    params = getattr(request, "parameters", None)
    ad = getattr(params, "analysis_date", None) if params is not None else None
    if isinstance(ad, datetime):
        return ad.strftime("%Y-%m-%d")
    if isinstance(ad, str) and ad.strip():
        return datetime.strptime(ad.strip(), "%Y-%m-%d").date().isoformat()
    return None


def _derive_confidence_and_risk(decision: Any, structured_summary: Any) -> tuple[float | None, str | None]:
    """为新任务写入同源百分制评分，兼容尚无最终信号的旧式决策。"""
    dec = decision if isinstance(decision, dict) else {}
    ss = structured_summary if isinstance(structured_summary, dict) else {}
    if not ss.get("final_signal") and not ss.get("summary_fallback") and dec.get("confidence_score") is not None:
        return report_scores({"decision": dec})
    return report_scores({"decision": dec, "structured_summary": ss})


class ExecutorMixin:
    """后台执行编排 mixin：线程池执行与同步分析主流程。"""

    def _get_trading_graph(self, config: Dict[str, Any]) -> AnalysisRuntime:
        """获取或创建TradingAgents实例 (每次创建新实例以保证线程安全)"""
        selected = config.get("selected_analysts") or []
        if not selected:
            raise ValueError("selected_analysts 不能为空，请先在阶段1配置分析师后再发起任务。")
        return AnalysisRuntime(selected_analysts=selected, debug=config.get("debug", False), config=config)

    def _auto_enable_mcp(self, config: Dict[str, Any], selected_tool_ids: Optional[List[str]] = None) -> None:
        """
        自动为分析任务注入 MCP 工具加载器：
        - 若用户未显式开启 MCP，但外部 MCP 工具可用，则启用并绑定 loader
        - 仅加载外部 MCP 工具（include_local=False），避免与本地 MCP 工具重复

        注意：MCP 连接在应用启动时已建立，此处直接使用已初始化的工厂
        """
        if config.get("enable_mcp"):
            return

        try:
            # 新层 MCPManager：有启用的 server 则启用，连接与工具发现由 orchestrator pipeline 执行
            enabled = mcp_service.enabled_server_configs()
            if enabled:
                config["enable_mcp"] = True
                config.setdefault("mcp_tool_ids", selected_tool_ids or [])
                logger.info(f"自动启用MCP工具: {len(enabled)} 个 server")
            else:
                logger.info("MCP支持已检测，无可用外部工具")
        except Exception as exc:
            logger.warning(f"自动注入MCP工具失败: {exc}")

    def _active_filter(self, task_id: str, run_id: str) -> Dict[str, Any]:
        """实时进度和执行权检查必须使用同一个领取条件。"""
        if not run_id:
            raise ValueError("分析执行缺少运行编号")
        return {"task_id": task_id, "run_id": run_id, "status": "processing", "current_step": {"$ne": "saving"}}

    def _run_is_active_sync(self, task_id: str, run_id: str) -> bool:
        """同步查询任务是否仍由当前 run_id 持有且未进入保存阶段。"""
        query = self._active_filter(task_id, run_id)
        return self._get_sync_mongo_db().analysis_tasks.find_one(query, {"_id": 1}) is not None

    def _update_progress_owned_sync(
        self,
        task_id: str,
        run_id: str,
        progress: int,
        message: str,
        step: str,
        progress_tracker: Optional[RedisProgressTracker],
        halt_event: threading.Event,
    ) -> bool:
        """仅在仍持有任务时写入进度并发布到 tracker/内存状态。"""
        if halt_event.is_set():
            return False
        collection = self._get_sync_mongo_db().analysis_tasks
        result = collection.update_one(
            self._active_filter(task_id, run_id),
            {
                "$max": {"progress": progress},
                "$set": {"current_step": step, "message": message, "updated_at": now_utc()},
            },
        )
        if result.matched_count == 0:
            halt_event.set()
            return False
        if progress_tracker:
            progress_tracker.update_progress({"progress_percentage": progress, "last_message": message})
        self.memory_manager.update_task_status_sync(
            task_id=task_id,
            status=TaskStatus.RUNNING,
            progress=progress,
            message=message,
            current_step=step,
        )
        return True

    async def _while_owned(self, task_id: str, run_id: str, halt_event: threading.Event, start):
        """运行当前阶段并定时校验执行资格。退出前等待子协程收尾，不继续派发后续请求。"""
        async def still_active() -> bool:
            return not halt_event.is_set() and await asyncio.to_thread(self._run_is_active_sync, task_id, run_id)

        if not await still_active():
            raise _OwnershipLostError(task_id)
        work = asyncio.create_task(start())
        try:
            while True:
                done, _ = await asyncio.wait({work}, timeout=_OWNERSHIP_POLL_SECONDS)
                if done:
                    return await work
                if not await still_active():
                    raise _OwnershipLostError(task_id)
        finally:
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)

    async def _close_failed_run(
        self, task_id: str, run_id: str, reason: str, tracker, *, workflow_snapshot: dict | None = None
    ) -> None:
        """仅当前执行者可发布失败，已有终态和已取消任务不再广播进度。"""
        if not await lifecycle.finish(task_id, run_id, success=False, error=reason, workflow_snapshot=workflow_snapshot):
            return
        if tracker:
            await asyncio.to_thread(tracker.mark_failed, reason)
        await self.memory_manager.update_task_status(
            task_id=task_id,
            status=TaskStatus.FAILED,
            progress=0,
            current_step="failed",
            message="分析失败",
            error_message=reason,
        )

    async def execute_analysis_background(
        self, task_id: str, user_id: str, request: SingleAnalysisRequest, *, run_id: Optional[str] = None
    ) -> bool:
        """等待共享线程池名额后才开始计时。仅已持久化且完成的任务返回 True。"""
        run_id = run_id or str(uuid.uuid4())
        async with self.execution_slot():
            if not await lifecycle.claim(task_id, run_id):
                logger.info("任务未取得执行权，跳过后台执行: %s", task_id)
                return False
            return await self._execute_claimed_analysis(task_id, user_id, request, run_id)

    async def _execute_claimed_analysis(
        self,
        task_id: str,
        user_id: str,
        request: SingleAnalysisRequest,
        run_id: str,
    ) -> bool:
        """执行已由当前 run_id 认领的任务，负责状态流转、取消传播与 Tracker 清理。"""
        stock_code = request.get_symbol()
        progress_tracker = None
        tracker_registered = False
        halt_event = threading.Event()
        try:
            logger.info(f"🚀 开始后台执行分析任务: {task_id}")

            # 验证股票代码
            from app.utils.stock_validator import prepare_stock_data_async

            market_type = request.parameters.market_type if request.parameters else "A股"
            analysis_date = _resolve_prefetch_as_of(request)

            validation_result = await self._while_owned(
                task_id,
                run_id,
                halt_event,
                lambda: prepare_stock_data_async(
                    stock_code=stock_code,
                    market_type=market_type,
                    period_days=30,
                    analysis_date=analysis_date,
                    auto_refresh=getattr(request.parameters, "prefetch_data", True),
                ),
            )
            if not validation_result.is_valid:
                await self._close_failed_run(task_id, run_id, "股票数据准备失败", None)
                return False

            if not await asyncio.to_thread(self._run_is_active_sync, task_id, run_id):
                return False

            # 创建Redis进度跟踪器
            # 获取当前的 event loop (用于在子线程中调度 WebSocket 发送)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                logger.warning("无法获取当前事件循环，WebSocket 推送可能失效")
                loop = None

            # 阶段配置（与前端保持一致，交易员始终执行）
            phase_config = {
                "phase2_enabled": getattr(request.parameters, "phase2_enabled", False) if request.parameters else False,
                "phase2_debate_rounds": getattr(request.parameters, "phase2_debate_rounds", 2)
                if request.parameters
                else 1,
                "phase3_enabled": getattr(request.parameters, "phase3_enabled", False) if request.parameters else False,
                "phase3_debate_rounds": getattr(request.parameters, "phase3_debate_rounds", 2)
                if request.parameters
                else 1,
                "phase4_enabled": True,
                "phase4_debate_rounds": 1,
            }

            selected_analysts = (
                (request.parameters.selected_nodes or request.parameters.selected_analysts)
                if request.parameters
                else []
            ) or []
            if not selected_analysts:
                raise ValueError("selected_analysts 不能为空，请先在阶段1配置并选择分析师。")

            def progress_callback(data):
                """进度更新回调：通过 WebSocket 广播消息"""
                if not loop:
                    return
                try:
                    ws_manager = get_websocket_manager()
                    # 构造消息
                    message = {
                        "type": "progress_update",
                        "task_id": task_id,
                        "status": data.get("status"),
                        "progress": data.get("progress_percentage"),
                        "message": data.get("last_message"),
                        "current_step": data.get("current_step"),
                        "steps": data.get("steps"),
                    }
                    # 在主循环中调度发送任务
                    asyncio.run_coroutine_threadsafe(ws_manager.send_progress_update(task_id, message), loop)
                except Exception as e:
                    logger.error(f"WebSocket 广播失败: {e}", exc_info=True)

            def create_progress_tracker():
                return RedisProgressTracker(
                    task_id=task_id,
                    analysts=selected_analysts,
                    phase_config=phase_config,
                    llm_provider=_get_default_provider_by_model(
                        getattr(request.parameters, "analyst_model", "qwen-turbo")
                    ),
                    on_update=progress_callback,
                )

            progress_tracker = await asyncio.to_thread(create_progress_tracker)
            self._progress_trackers[task_id] = progress_tracker
            tracker_registered = True
            register_analysis_tracker(task_id, progress_tracker)

            # 更新初始状态：仅当前执行者仍持有 processing 任务时写入并发布
            updated = await asyncio.to_thread(
                self._update_progress_owned_sync,
                task_id,
                run_id,
                5,
                "🚀 开始股票分析",
                "initialization",
                progress_tracker,
                halt_event,
            )
            if not updated:
                logger.info(f"ℹ️ 任务已失去执行权，停止后续计算: {task_id}")
                return False

            # 记录 MCP 工具选择（实际加载在同步执行阶段完成）
            selected_mcp_tools = []
            if request.parameters:
                selected_mcp_tools = (
                    getattr(request.parameters, "mcp_tool_ids", None)
                    or getattr(request.parameters, "mcp_tools", [])
                    or []
                )
                if selected_mcp_tools:
                    logger.info(f"MCP工具选择: {selected_mcp_tools}")

            # 执行实际分析
            result = await self._execute_analysis_sync(
                task_id,
                user_id,
                request,
                progress_tracker,
                mcp_tool_ids=selected_mcp_tools,
                run_id=run_id,
                halt_event=halt_event,
            )

            if not await lifecycle.begin_save(task_id, run_id):
                return False

            # 一旦已取得保存权，超时或服务关闭也必须等待数据库写入和状态确认完成。
            saving = asyncio.create_task(
                self._persist_and_publish(task_id, user_id, run_id, stock_code, result, progress_tracker)
            )
            try:
                return await asyncio.shield(saving)
            except asyncio.CancelledError:
                await saving
                raise
        except asyncio.CancelledError:
            halt_event.set()
            await asyncio.shield(self._close_failed_run(task_id, run_id, "分析任务超时或中断", progress_tracker))
            raise
        except _OwnershipLostError:
            halt_event.set()
            # 主动取消/换代时条件更新不会命中。若停止信号来自进度写入异常，
            # 当前执行者仍可能持有 processing，必须尝试收尾，避免任务永久占用。
            await self._close_failed_run(task_id, run_id, _SAFE_FAILURE_MESSAGE, progress_tracker)
            logger.info("分析任务 %s 已停止执行，不再发布结果", task_id)
            return False
        except Exception:
            halt_event.set()
            logger.error("后台分析任务 %s 失败", task_id, exc_info=True)
            await self._close_failed_run(task_id, run_id, _SAFE_FAILURE_MESSAGE, progress_tracker)
            return False
        finally:
            if tracker_registered:
                if self._progress_trackers.get(task_id) is progress_tracker:
                    del self._progress_trackers[task_id]
                unregister_analysis_tracker(task_id)

    async def _persist_and_publish(
        self,
        task_id: str,
        user_id: str,
        run_id: str,
        stock_code: str,
        result: Dict[str, Any],
        progress_tracker: RedisProgressTracker,
    ) -> bool:
        """保存结果并提交终态。内存、结算和通知属于后续动作，异常不撤销持久化成功。"""
        if not has_analysis_output(result):
            await self._close_failed_run(
                task_id, run_id, lifecycle.NO_ANALYSIS_OUTPUT, progress_tracker,
                workflow_snapshot=lifecycle.take_workflow_snapshot(result),
            )
            return False
        try:
            await self._save_analysis_results_complete(task_id, user_id, result, run_id=run_id)
        except Exception:
            logger.error("任务 %s 保存分析结果失败", task_id, exc_info=True)
            await self._close_failed_run(task_id, run_id, "分析报告保存失败", progress_tracker)
            return False
        if not await lifecycle.finish(task_id, run_id, success=True):
            return False
        try:
            if progress_tracker is not None:
                await asyncio.to_thread(progress_tracker.mark_completed)
        except Exception:
            logger.warning("任务 %s 已完成，进度记录更新失败", task_id, exc_info=True)
        try:
            # 更新完成状态：内存只留摘要——全量 result（含 state/messages 大对象）
            # 已由 _save_analysis_results_complete 落入 analysis_reports 与
            # analysis_tasks.result，内存 LRU 驻留全量会放大数百 KB/任务的占用；
            # /result 端点读取全量时走 DB 路径
            result_summary = {
                "analysis_id": result.get("analysis_id"),
                "status": "completed",
                "progress": 100,
                "decision": result.get("decision"),
            }
            await self.memory_manager.update_task_status(
                task_id=task_id,
                status=TaskStatus.COMPLETED,
                progress=100,
                message="分析完成",
                current_step="completed",
                result_data=result_summary,
            )

        except Exception:
            logger.warning("任务 %s 已完成，内存状态更新失败", task_id, exc_info=True)

        # 结算登记：把本次合格决策写入 decision_settlements（兜底包自动过滤，失败不影响分析）
        try:
            from app.services.settlement_service import get_settlement_service

            await get_settlement_service().register_from_result(task_id, user_id, result)
        except Exception as e:
            logger.warning(f"结算登记失败(忽略) task={task_id}: {e}", exc_info=True)

        # 发送通知
        try:
            from app.services.notifications_service import get_notifications_service

            svc = get_notifications_service()
            summary = str(result.get("summary", ""))[:120]
            await svc.create_and_publish(
                payload=NotificationCreate(
                    user_id=str(user_id),
                    type="analysis",
                    title=f"{stock_code} 分析完成",
                    content=summary,
                    link=f"/stocks/{stock_code}",
                    source="analysis",
                )
            )
        except Exception as e:
            logger.debug(f"发送分析完成通知失败: {e}")
        return True

    # -------------------------------------------------------------------------
    # Internal Execution Logic (from simple_analysis_service.py)
    # -------------------------------------------------------------------------
    async def _execute_analysis_sync(
        self,
        task_id: str,
        user_id: str,
        request: SingleAnalysisRequest,
        progress_tracker: Optional[RedisProgressTracker] = None,
        mcp_tool_ids: Optional[List[str]] = None,
        run_id: str = "",
        halt_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """同步执行分析（在共享线程池中运行）"""
        loop = asyncio.get_running_loop()
        halt_event = halt_event or threading.Event()
        try:
            return await loop.run_in_executor(
                self._thread_pool,
                self._run_analysis_sync,
                task_id,
                user_id,
                request,
                progress_tracker,
                mcp_tool_ids or [],
                loop,
                run_id,
                halt_event,
            )
        except asyncio.CancelledError:
            # run_in_executor 已经运行的线程不会因 Future 取消而自动停止。
            halt_event.set()
            raise

    def _run_analysis_sync(
        self,
        task_id: str,
        user_id: str,
        request: SingleAnalysisRequest,
        progress_tracker: Optional[RedisProgressTracker] = None,
        mcp_tool_ids: Optional[List[str]] = None,
        server_loop: Optional[asyncio.AbstractEventLoop] = None,
        run_id: str = "",
        halt_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """同步执行分析的具体实现"""
        # 任务级 MCP 管理器（用于隔离和管理 MCP 工具状态）
        task_mcp_manager = None
        halt_event = halt_event or threading.Event()

        try:
            from app.engine.agents.analysts.dynamic_analyst import DynamicAnalystFactory
            from app.llm.mcp.task_manager import (
                get_task_mcp_manager,
                remove_task_mcp_manager,
            )

            from app.engine.tools.common.date_window import is_historical_analysis

            historical = bool(getattr(request.parameters, "historical_mode", False)) or is_historical_analysis(
                _resolve_prefetch_as_of(request)
            )
            if not historical:
                task_mcp_manager = get_task_mcp_manager(task_id)
                logger.info("创建任务级 MCP 管理器 %s", task_id)

            # 进度更新回调
            def update_progress_sync(progress: int, message: str, step: str):
                try:
                    updated = self._update_progress_owned_sync(
                        task_id,
                        run_id,
                        progress,
                        message,
                        step,
                        progress_tracker,
                        halt_event,
                    )
                except Exception as e:
                    logger.warning("无法更新任务 %s 进度，停止本次执行", task_id, exc_info=True)
                    halt_event.set()
                    raise RuntimeError("无法确认当前执行状态") from e
                if not updated:
                    raise _OwnershipLostError(task_id)
                return True

            update_progress_sync(6, "⚙️ 配置分析参数", "configuration")

            # 选中分析师列表（完全依赖配置文件加载，禁止写死；P5-c：selected_nodes 优先）
            selected_analysts = []
            if request.parameters:
                _picked = (
                    getattr(request.parameters, "selected_nodes", None)
                    or getattr(request.parameters, "selected_analysts", [])
                    or []
                )
                selected_analysts = [str(a).strip() for a in _picked if a]
            if not selected_analysts:
                raise ValueError("selected_analysts 不能为空，请先在阶段1配置并选择分析师。")

            # 通过配置文件映射规范化（兼容 slug / 简短ID / 中文名），保持顺序去重
            try:
                lookup = DynamicAnalystFactory.build_lookup_map()
                normalized: List[str] = []
                seen = set()
                for key in selected_analysts:
                    mapped = key
                    if key in lookup:
                        mapped = lookup[key].get("slug") or lookup[key].get("internal_key") or key
                    if mapped and mapped not in seen:
                        normalized.append(mapped)
                        seen.add(mapped)
                selected_analysts = normalized
            except Exception as e:
                logger.warning(f"⚠️ 规范化分析师列表失败，使用原始输入: {e}")

            if not selected_analysts:
                raise ValueError("selected_analysts 不能为空，请先在阶段1配置并选择分析师。")

            # 🔍 调试日志：打印最终的分析师列表
            logger.info(f"📋 [分析师选择] 最终分析师列表: {selected_analysts}")

            # 模型选择逻辑
            from app.services.model_capability_service import (
                get_model_capability_service,
            )

            capability_service = get_model_capability_service()

            if (
                request.parameters
                and getattr(request.parameters, "analyst_model", None)
                and getattr(request.parameters, "debate_model", None)
            ):
                analyst_model = request.parameters.analyst_model
                debate_model = request.parameters.debate_model
            else:
                analyst_model, debate_model = capability_service.recommend_models()

            # 未添加任何启用模型时给出明确错误，而不是静默使用不存在的默认模型
            if not analyst_model or not debate_model:
                raise ValueError("未添加任何启用的模型，请先在 设置 → 模型配置 中添加并启用模型")

            # DeepSeek 旧模型弃用提醒
            for _mn in [analyst_model, debate_model]:
                if _mn in _DEPRECATED_MODELS:
                    _repl, _date = _DEPRECATED_MODELS[_mn]
                    logger.warning(f"[Deprecation] 模型 '{_mn}' 将于 {_date} 弃用，请迁移至 '{_repl}'")

            analyst_provider_info = get_provider_and_url_by_model_sync(analyst_model)
            debate_provider_info = get_provider_and_url_by_model_sync(debate_model)
            analyst_provider = analyst_provider_info["provider"]

            # 获取市场类型 - 优先使用 StockUtils 自动识别
            if request.parameters and request.parameters.market_type:
                market_type = request.parameters.market_type
            else:
                try:
                    # 自动识别市场类型
                    market_info = StockUtils.get_market_info(request.get_symbol())
                    if market_info.get("is_china"):
                        market_type = "A股"
                    elif market_info.get("is_hk"):
                        market_type = "港股"
                    elif market_info.get("is_us"):
                        market_type = "美股"
                    else:
                        market_type = "A股"  # 默认兜底
                    logger.info(f"📊 [自动识别] 股票 {request.get_symbol()} 市场类型: {market_type}")
                except Exception as e:
                    logger.warning(f"⚠️ 无法识别股票市场类型: {e}，使用默认值 'A股'")
                    market_type = "A股"

            config = create_analysis_config(
                selected_analysts=selected_analysts,
                analyst_model=analyst_model,
                debate_model=debate_model,
                llm_provider=analyst_provider,
                market_type=market_type,
            )

            # 注入MCP工具加载器（惰性加载，避免提前长连接）
            selected_mcp_tools: List[str] = []
            if mcp_tool_ids:
                selected_mcp_tools = list(mcp_tool_ids)
            elif request.parameters:
                selected_mcp_tools = (
                    getattr(request.parameters, "mcp_tool_ids", None)
                    or getattr(request.parameters, "mcp_tools", [])
                    or []
                )

            config["historical_mode"] = historical
            if historical:
                config["enable_mcp"] = False
                config["mcp_tool_ids"] = []
            elif selected_mcp_tools:
                # 新层 MCPManager：启用 MCP，工具发现与按 id 过滤由 orchestrator pipeline 执行
                config["enable_mcp"] = True
                config["mcp_tool_ids"] = selected_mcp_tools
                logger.info(f"启用MCP工具（按选择过滤）: {len(selected_mcp_tools)}个")

            # 若未显式选择但外部 MCP 工具已配置，则自动启用
            if not historical:
                self._auto_enable_mcp(config, selected_mcp_tools)

            if request.parameters:
                config["phase2_enabled"] = getattr(request.parameters, "phase2_enabled", False)
                config["phase2_debate_rounds"] = getattr(request.parameters, "phase2_debate_rounds", 2)
                config["phase3_enabled"] = getattr(request.parameters, "phase3_enabled", False)
                config["phase3_debate_rounds"] = getattr(request.parameters, "phase3_debate_rounds", 2)
                config["phase4_enabled"] = True
                config["phase4_debate_rounds"] = 1
            else:
                # 默认阶段配置：交易员始终执行
                config.setdefault("phase2_enabled", False)
                config.setdefault("phase3_enabled", False)
                config.setdefault("phase4_enabled", True)
                config.setdefault("phase2_debate_rounds", 1)
                config.setdefault("phase3_debate_rounds", 1)
                config.setdefault("phase4_debate_rounds", 1)

            # 统一轮次配置到 ConditionalLogic
            config["max_debate_rounds"] = config.get("phase2_debate_rounds", 1)
            config["max_risk_discuss_rounds"] = config.get("phase3_debate_rounds", 1)

            # 工作流通用化（P5-c）：workflow_slug 与显式 stage_overrides 直通编译层
            # （params_from_legacy_config 中按字段级优先合并 phaseN_* legacy 映射）
            config["workflow_slug"] = getattr(request, "workflow_slug", None)
            if request.parameters and getattr(request.parameters, "stage_overrides", None):
                config["stage_overrides"] = dict(request.parameters.stage_overrides)

            # 期限贯通：仅显式指定时携带（None 不设键，deps.config 通道直达
            # executor 物化点，不进 state/事件/spec）
            if request.parameters and getattr(request.parameters, "horizon", None):
                config["horizon"] = request.parameters.horizon

            # 注入模型 provider 路由信息
            config["analyst_provider"] = analyst_provider
            config["debate_provider"] = debate_provider_info["provider"]
            config["analyst_backend_url"] = analyst_provider_info["backend_url"]
            config["debate_backend_url"] = debate_provider_info["backend_url"]
            config["backend_url"] = analyst_provider_info["backend_url"]

            # 注入任务级 MCP 管理器
            config["task_mcp_manager"] = task_mcp_manager
            config["task_id"] = task_id
            logger.info(f"🔧 [任务管理器] 已将 MCP 管理器注入配置: task_id={task_id}")

            update_progress_sync(8, "🚀 初始化AI分析引擎", "engine_initialization")

            from app.services.analysis.prefetch import summarize_prefetch_result

            _market = {"A股": "CN", "港股": "HK", "美股": "US"}.get(market_type, "CN")
            _prefetch_enabled = getattr(request.parameters, "prefetch_data", True)
            if _prefetch_enabled:
                update_progress_sync(10, "预拉取股票数据...", "data_prefetch")
                try:
                    _, refresh = self._prefetch_stock_data(
                        _market,
                        self._normalize_symbol_for_data(request.get_symbol(), _market),
                        include_details=True,
                        as_of=_resolve_prefetch_as_of(request),
                        guard=lambda start: self._while_owned(task_id, run_id, halt_event, start),
                    )
                    prefetch_status = summarize_prefetch_result(refresh)
                except _OwnershipLostError:
                    raise
                except Exception as exc:
                    logger.warning("分析预取失败，沿用库内数据", exc_info=True)
                    failure = "分析前刷新等待超时" if isinstance(exc, TimeoutError) else "分析前数据刷新失败"
                    prefetch_status = summarize_prefetch_result(None, error=failure)
                if prefetch_status["status"] == "failed":
                    update_progress_sync(12, "数据刷新失败，使用库内可用数据", "data_prefetch_failed")
                elif prefetch_status["degraded_domains"]:
                    update_progress_sync(12, "部分数据域未刷新或无数据，详见报告", "data_prefetch_degraded")
                else:
                    update_progress_sync(12, "数据预拉取完成", "data_prefetch_done")
            else:
                prefetch_status = summarize_prefetch_result(None, enabled=False)
                update_progress_sync(12, "跳过数据预拉取（使用库内数据）", "data_prefetch_skipped")

            # 使用最终库状态计算一次可用性。工具目录异常不应覆盖已取得的分域结果。
            try:
                from app.core.async_utils import run_async
                from app.engine.tools.datasources.domain_checker import AvailabilityCache
                from app.engine.tools.datasources.registry import DATASOURCE_REGISTRY

                run_async(AvailabilityCache.get_instance().compute(_market, DATASOURCE_REGISTRY))
            except Exception:
                logger.warning("工具可用性计算失败", exc_info=True)

            # 🔥 添加时间戳日志，精确定位耗时
            import time

            graph_init_start = time.time()
            logger.info("⏱️ [性能追踪] 开始创建 AnalysisRuntime...")

            trading_graph = self._get_trading_graph(config)

            graph_init_elapsed = time.time() - graph_init_start
            logger.info(
                f"⏱️ [性能追踪] AnalysisRuntime 创建完成，耗时: {graph_init_elapsed:.2f} 秒 ({graph_init_elapsed / 60:.2f} 分钟)"
            )

            if graph_init_elapsed > 60:
                logger.warning("⚠️ [性能瓶颈] AnalysisRuntime 初始化耗时超过 1 分钟！这是主要性能瓶颈！")

            start_time = now_config_tz()
            analysis_date = _resolve_prefetch_as_of(request) or format_date_short(start_time)

            # 🔧 智能日期范围处理：获取最近10天的数据，自动处理周末/节假日
            data_start_date, data_end_date = get_trading_date_range(analysis_date, lookback_days=10)
            logger.info(f"📅 分析目标日期: {analysis_date}, 数据范围: {data_start_date} 至 {data_end_date}")

            update_progress_sync(15, "🤖 开始多智能体协作分析", "agent_analysis")

            # 结构化进度回调：pipeline 完成驱动计数（payload: completed/total/percent/step_text），
            # 经 EventSink.on_progress 通道转发至此，写入 tracker 供 5s 轮询兜底；
            # 前端实时进度直接消费 WS agent_event 流中的 progress 事件。
            def graph_progress_callback(payload: dict):
                try:
                    if not progress_tracker or halt_event.is_set():
                        return
                    percent = int(payload.get("percent") or 0)
                    step_text = str(payload.get("step_text") or "")
                    completed = payload.get("completed")
                    total = payload.get("total")
                    message = f"{step_text}（{completed}/{total}）" if completed and total else step_text
                    current_progress = progress_tracker.progress_data.get("progress_percentage", 0)
                    if percent >= current_progress:
                        update_progress_sync(percent, message, step_text)
                    else:
                        # 单调保护：乱序回退仅更新文案，且仍须持有任务
                        if self._run_is_active_sync(task_id, run_id):
                            progress_tracker.update_progress({"last_message": message})
                        else:
                            halt_event.set()
                except Exception as e:
                    logger.debug(f"进度回调更新失败: {e}")

            # 执行分析（事件汇聚点：实时 WS + Mongo 落库，供过程面板/回放）
            from app.services.analysis_events import create_event_sink, release_event_sink

            event_sink = create_event_sink(task_id, server_loop=server_loop, on_progress=graph_progress_callback)

            def start_graph():
                return trading_graph.propagate(
                    request.get_symbol(),
                    analysis_date,
                    task_id=task_id,
                    event_sink=event_sink,
                    user_id=user_id,
                    progress_range=(15, 92),
                )

            try:
                # run_in_executor 不继承调用者的上下文，在实际工作线程中限制按需补数。
                with nullcontext() if _prefetch_enabled else database_reads_only():
                    state, decision = asyncio.run(self._while_owned(task_id, run_id, halt_event, start_graph))
            finally:
                release_event_sink(task_id, server_loop=server_loop)

            update_progress_sync(95, "处理分析结果...", "result_processing")
            execution_time = (now_config_tz() - start_time).total_seconds()

            # 提取 reports 从 state
            reports = self._extract_reports_from_state(state)

            # 提取结构化总结
            structured_summary = state.get("structured_summary") or {}

            # 优先从结构化总结中获取摘要和建议
            summary_text = ""
            if structured_summary and structured_summary.get("analysis_summary"):
                summary_text = structured_summary.get("analysis_summary")
            elif isinstance(decision, dict):
                summary_text = str(decision.get("summary", ""))[:200]

            recommendation_text = ""
            if structured_summary and structured_summary.get("investment_recommendation"):
                recommendation_text = structured_summary.get("investment_recommendation")
            elif isinstance(decision, dict):
                recommendation_text = str(decision.get("recommendation", ""))

            confidence_score, risk_level = _derive_confidence_and_risk(decision, structured_summary)

            # 构建结果 (简化版，完整版在 _save_analysis_result_web_style 中重构)
            # 这里直接返回字典
            result = {
                "stock_code": request.get_symbol(),
                "stock_symbol": request.get_symbol(),
                "analysis_date": analysis_date,
                "market_type": market_type,
                "summary": summary_text,
                "recommendation": recommendation_text,
                "confidence_score": confidence_score,
                "risk_level": risk_level,
                "detailed_analysis": decision,
                "execution_time": execution_time,
                "state": state,
                "structured_summary": structured_summary,  # 🔥 显式添加到顶层结果
                "reports": reports,  # 🔥 添加提取的报告
                "decision": decision,
                "model_info": decision.get("model_info", "Unknown") if isinstance(decision, dict) else "Unknown",
                "analysts": selected_analysts,
                # 期限贯通：结算登记从内存 result 直接读取（register_from_result），
                # parameters 快照为 durable 备份；None=旧任务（结算回落默认 7 日）
                "horizon": request.parameters.horizon if request.parameters else None,
                # 分析前数据刷新状态（每域 status/record_count/error 与降级域清单）
                "prefetch_status": prefetch_status,
            }
            return result

        except _OwnershipLostError:
            logger.info(f"ℹ️ 分析任务失去执行权，停止后续计算: {task_id}")
            raise
        except Exception as e:
            logger.error(f"❌ 分析执行失败: {task_id} - {e}", exc_info=True)
            raise

        finally:
            # 清理任务级 MCP 管理器
            if task_mcp_manager is not None:
                try:
                    # 探测当前是否有运行中的事件循环（无则抛 RuntimeError）
                    asyncio.get_running_loop()
                    # 用 task_registry 持强引用，避免 task 被 GC 中断
                    from app.core.task_registry import task_registry

                    task_registry.register(
                        remove_task_mcp_manager(task_id),
                        name=f"mcp_cleanup_{task_id}",
                        critical=False,
                    )
                    logger.info(f"🔧 [任务管理器] 已调度清理任务级 MCP 管理器: {task_id}")
                except RuntimeError:
                    # 无运行中的事件循环（worker thread）：同步从 LRU 失效
                    # BoundedLRUCache.invalidate 会触发 on_evict 回调，
                    # 但 on_evict 内部 get_running_loop 也会抛 RuntimeError 被吞掉，
                    # 此时只能依赖 OS 回收进程资源
                    try:
                        from app.llm.mcp.task_manager import _task_managers

                        _task_managers.invalidate(task_id)
                        logger.info(f"🔧 [任务管理器] 已同步失效任务级 MCP 管理器: {task_id}")
                    except Exception as e:
                        logger.warning(f"⚠️ [任务管理器] 同步清理失败: {e}")
                except Exception as e:
                    logger.warning(f"⚠️ [任务管理器] 清理任务管理器失败: {e}")
