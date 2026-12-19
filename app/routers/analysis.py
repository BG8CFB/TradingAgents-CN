"""
股票分析API路由
增强版本，支持优先级、进度跟踪、任务管理等功能
"""

from fastapi import APIRouter, HTTPException, Depends, Query, BackgroundTasks, WebSocket, WebSocketDisconnect
from typing import Optional, Dict, Any
import logging
import asyncio

from app.routers.auth_db import get_current_user
from app.services.queue_service import get_queue_service, QueueService
from app.services.websocket_manager import get_websocket_manager
from app.engine.orchestrator.workflow.loader import WorkflowLoadError, load_analysis_workflow
from app.models.analysis import SingleAnalysisRequest, BatchAnalysisRequest
from app.core.response import safe_error_message
from app.utils.secret_masking import token_fingerprint

router = APIRouter(prefix="/api/analysis", tags=["Analysis"])
logger = logging.getLogger(__name__)

# 保存后台任务的引用，防止 GC 提前回收
_background_tasks: set = set()

async def _bind_workflow(request: SingleAnalysisRequest | BatchAnalysisRequest) -> None:
    """入队前解析默认分析流程，整个批次复用同一名称。执行时仍复核是否启用。"""
    try:
        spec, _ = await asyncio.to_thread(load_analysis_workflow, request.workflow_slug)
    except WorkflowLoadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.workflow_slug = spec.slug


async def _run_analysis_task(task_id: str, user_id: str, request: SingleAnalysisRequest) -> None:
    """BackgroundTasks 包装：在后台运行一次分析任务（首次提交与失败重试共用）。"""
    try:
        from app.services.analysis import get_analysis_service

        service = get_analysis_service()
        if await service.execute_analysis_background(task_id, user_id, request):
            logger.info("分析任务完成: %s", task_id)
    except Exception as e:
        logger.error(f"❌ [BackgroundTask] 分析任务失败: {task_id}, 错误: {e}", exc_info=True)


@router.post("/single", response_model=Dict[str, Any])
async def submit_single_analysis(
    request: SingleAnalysisRequest,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user)
):
    """提交单股分析任务 - 使用 BackgroundTasks 异步执行"""
    await _bind_workflow(request)
    try:
        logger.info(f"🎯 收到单股分析请求, 用户: {user.get('username', 'unknown')}")

        # 延迟导入，避免循环引用
        from app.services.analysis import get_analysis_service

        # 立即创建任务记录并返回，不等待执行完成
        analysis_service = get_analysis_service()
        result = await analysis_service.create_analysis_task(user["id"], request)

        # 使用 BackgroundTasks 执行异步任务
        background_tasks.add_task(_run_analysis_task, result["task_id"], user["id"], request)

        logger.info(f"✅ 分析任务已在后台启动: {result}")

        return {
            "success": True,
            "data": result,
            "message": "分析任务已在后台启动"
        }
    except Exception as e:
        logger.error(f"❌ 提交单股分析任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=safe_error_message(e, "提交分析任务失败"))


@router.post("/tasks/{task_id}/retry", response_model=Dict[str, Any])
async def retry_analysis_task(
    task_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
):
    """用失败/已取消任务的原始参数快照创建一个新分析任务并后台执行。"""
    from app.services.analysis import get_analysis_service
    from app.services.analysis.retry import RetryNotAllowedError, build_retry_request

    try:
        request = await build_retry_request(task_id, user)
    except LookupError:
        raise HTTPException(status_code=404, detail="任务不存在")
    except RetryNotAllowedError as e:
        raise HTTPException(status_code=409, detail=str(e))
    await _bind_workflow(request)

    try:
        service = get_analysis_service()
        result = await service.create_analysis_task(user["id"], request)
        background_tasks.add_task(_run_analysis_task, result["task_id"], user["id"], request)
        return {
            "success": True,
            "data": result,
            "message": "已创建重试任务并启动",
        }
    except Exception as e:  # noqa: BLE001
        logger.error(f"❌ 重试分析任务失败: {task_id}, 错误: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=safe_error_message(e, "重试分析任务失败"))


@router.get("/tasks/{task_id}/status", response_model=Dict[str, Any])
async def get_task_status_new(
    task_id: str,
    user: dict = Depends(get_current_user)
):
    """获取分析任务状态（新版异步实现）"""
    try:
        # 延迟导入，避免循环引用
        from app.services.analysis import get_analysis_service
        analysis_service = get_analysis_service()

        # 管理员不限制所有权；普通用户仅能查自己的任务状态
        user_id = None if user.get("is_admin") else user["id"]
        result = await analysis_service.get_task_with_status_fallback(task_id, user_id)

        if result:
            message = "任务状态获取成功"
            source = result.get("source", "")
            if source == "mongodb_tasks":
                message = "任务状态获取成功（从任务记录恢复）"
            elif source == "mongodb_reports":
                message = "任务状态获取成功（从历史记录恢复）"
            return {
                "success": True,
                "data": result,
                "message": message,
            }
        else:
            logger.warning(f"❌ [STATUS] 所有数据源都未找到任务: {task_id}")
            raise HTTPException(status_code=404, detail=f"任务不存在: {task_id}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ 获取任务状态失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取任务状态失败"))

@router.get("/tasks/{task_id}/result", response_model=Dict[str, Any])
async def get_task_result(task_id: str, user: dict = Depends(get_current_user)):
    """返回归属已校验的任务结果。存档来源与内部时间戳只供服务层使用。"""
    from app.services.analysis import get_analysis_service
    from app.services.report_titles import build_report_titles

    try:
        user_id = None if user.get("is_admin") else user["id"]
        result = await get_analysis_service().get_task_result_data(task_id, user_id)
        if not result:
            raise HTTPException(status_code=404, detail="分析结果不存在")
        data = {key: result[key] for key in (
            "analysis_id", "stock_symbol", "stock_code", "analysis_date", "summary", "recommendation",
            "confidence_score", "risk_level", "key_points", "execution_time", "tokens_used", "analysts",
            "detailed_analysis", "state", "decision", "structured_summary", "reports",
        )}
        try:
            data["report_titles"] = await build_report_titles(task_id, list(data["reports"]))
        except Exception:
            logger.warning("任务 %s 的报告标题不可用", task_id, exc_info=True)
            data["report_titles"] = {}
        return {"success": True, "data": data, "message": "分析结果获取成功"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("获取任务 %s 的分析结果失败", task_id, exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "获取分析结果时发生内部错误")) from exc


@router.get("/tasks", response_model=Dict[str, Any])
async def list_user_tasks(
    user: dict = Depends(get_current_user),
    status: Optional[str] = Query(None, description="任务状态过滤"),
    limit: int = Query(20, ge=1, le=100, description="返回数量限制"),
    offset: int = Query(0, ge=0, description="偏移量")
):
    """获取用户的任务列表"""
    try:
        from app.services.analysis import get_analysis_service
        logger.info(f"📋 查询用户任务列表: {user['id']}")

        tasks = await get_analysis_service().list_user_tasks(
            user_id=user["id"],
            status=status,
            limit=limit,
            offset=offset
        )

        return {
            "success": True,
            "data": {
                "tasks": tasks,
                "total": len(tasks),
                "limit": limit,
                "offset": offset
            },
            "message": "任务列表获取成功"
        }

    except Exception as e:
        logger.error(f"❌ 获取任务列表失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "获取任务列表失败"))

@router.post("/batch", response_model=Dict[str, Any])
async def submit_batch_analysis(
    request: BatchAnalysisRequest,
    user: dict = Depends(get_current_user)
):
    """先保存有序清单，再把分析交给现有线程池，不重复投递到旧队列。"""
    from app.services.analysis import get_analysis_service

    await _bind_workflow(request)
    service = get_analysis_service()
    user_id = user["id"]
    try:
        created = await service.create_direct_batch(user_id, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="批量参数有误，请核对股票列表") from exc
    except Exception as exc:
        logger.error("未能保存分析批次", exc_info=True)
        raise HTTPException(status_code=503, detail="批次保存失败，请稍后重试") from exc

    requests = created.pop("requests")
    task_ids = created["task_ids"]
    batch_id = created["batch_id"]

    async def run_concurrent_analysis() -> None:
        """隔离单只股票的运行失败，等待其余任务正常结束。"""
        try:
            results = await asyncio.gather(
                *(service.execute_analysis_background(tid, user_id, req)
                  for tid, req in zip(task_ids, requests, strict=True)),
                return_exceptions=True,
            )
            for tid, outcome in zip(task_ids, results, strict=True):
                if isinstance(outcome, BaseException):
                    logger.error("批次 %s 子任务 %s 异常退出", batch_id, tid, exc_info=outcome)
                    await service.fail_unstarted_batch_tasks([tid])
        except asyncio.CancelledError:
            await service.fail_unstarted_batch_tasks(task_ids)
            raise

    work = run_concurrent_analysis()
    try:
        bg_task = asyncio.create_task(work)
    except Exception as exc:
        work.close()
        await service.fail_unstarted_batch_tasks(task_ids)
        logger.error("批次 %s 无法启动", batch_id, exc_info=True)
        raise HTTPException(status_code=503, detail="批次启动失败，请稍后重试") from exc
    _background_tasks.add(bg_task)

    def on_batch_done(task: asyncio.Task) -> None:
        _background_tasks.discard(task)
        if task.cancelled():
            logger.warning("批次 %s 后台执行已取消", batch_id)
        elif (exc := task.exception()) is not None:
            logger.error("批次 %s 后台执行失败", batch_id, exc_info=exc)

    bg_task.add_done_callback(on_batch_done)
    logger.info("已提交分析批次 %s，共 %d 个任务", batch_id, len(task_ids))
    return {
        "success": True,
        "data": {**created, "status": "submitted"},
        "message": f"已提交 {len(task_ids)} 个分析任务",
    }


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: str, user: dict = Depends(get_current_user)):
    """按登录人读取已提交的批次。旧 Redis 批次只在无清单时查询。"""
    from app.services.analysis import get_analysis_service

    lookup_failed = False
    try:
        manifest = await get_analysis_service().get_batch_manifest(batch_id, user["id"])
        if manifest is not None:
            return manifest
    except Exception:
        logger.warning("无法读取批次 %s 清单，尝试旧队列", batch_id, exc_info=True)
        lookup_failed = True
    try:
        legacy = await get_queue_service().get_batch(batch_id)
    except Exception:
        logger.warning("无法查询旧队列批次 %s", batch_id, exc_info=True)
        lookup_failed = True
        legacy = None
    if legacy and legacy.get("user") and legacy["user"] == user["id"]:
        return legacy
    if lookup_failed:
        raise HTTPException(status_code=503, detail="批次查询暂不可用，请重试")
    raise HTTPException(status_code=404, detail="批次不存在或不可见")

@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    user: dict = Depends(get_current_user),
    svc: QueueService = Depends(get_queue_service)
):
    """取消任务"""
    try:
        from app.services.analysis import get_analysis_service

        service = get_analysis_service()
        lookup_user_id = None if user.get("is_admin") else user["id"]
        if not await service.can_cancel_task(task_id, lookup_user_id, queue=svc):
            raise HTTPException(status_code=404, detail="任务不存在")
        if not await service.cancel_task(task_id, queue=svc):
            raise HTTPException(status_code=409, detail="任务已结束或正在保存报告，无法取消，请刷新查看")
        return {"success": True, "message": "任务已取消"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("取消任务 %s 失败", task_id, exc_info=True)
        raise HTTPException(status_code=503, detail="暂时无法取消，请稍后重试") from exc

@router.get("/user/history")
async def get_user_analysis_history(
    user: dict = Depends(get_current_user),
    status: Optional[str] = Query(None, description="任务状态过滤"),
    start_date: Optional[str] = Query(None, description="开始日期，YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="结束日期，YYYY-MM-DD"),
    symbol: Optional[str] = Query(None, description="股票代码"),
    stock_code: Optional[str] = Query(None, description="股票代码(已废弃,使用symbol)"),
    market_type: Optional[str] = Query(None, description="市场类型"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页大小")
):
    """按任务创建时的上海自然日查询本人分析历史，包含起止两日。"""
    from app.services.analysis import get_analysis_service
    from app.services.analysis.tasks import TaskDateError

    try:
        result = await get_analysis_service().query_user_tasks(
            user_id=user["id"],
            status=status,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol or stock_code,
            market_type=market_type,
            page=page,
            page_size=page_size
        )

        return {
            "success": True,
            "data": result,
            "message": "历史查询成功"
        }
    except TaskDateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("获取用户分析历史失败", exc_info=True)
        raise HTTPException(status_code=500, detail="获取分析历史失败") from exc

# WebSocket 端点
async def _handle_task_ws_message(websocket, task_id: str, data: str) -> None:
    """仅回执是否入队。是否加入模型上下文由后续 agent_event 表示。"""
    import json
    import re
    from uuid import uuid4

    from app.services.analysis_events import enqueue_user_message, running_agents

    try:
        msg = json.loads(data)
    except (TypeError, ValueError):
        return  # 心跳等非 JSON 消息忽略

    if not isinstance(msg, dict) or msg.get("type") != "user_message":
        return

    agent_key = msg.get("agent_key")
    text = msg.get("text")
    message_id = msg.get("message_id", uuid4().hex)
    agent_key = agent_key.strip() if isinstance(agent_key, str) else ""
    text = text.strip() if isinstance(text, str) else ""
    receipt = {
        "type": "user_message_rejected",
        "message_id": "",
        "task_id": task_id,
        "agent_key": agent_key,
    }
    if not isinstance(message_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", message_id):
        receipt["reason"] = "消息编号格式无效，请重新发送"
    else:
        receipt["message_id"] = message_id
        if not agent_key or not text:
            receipt["reason"] = "请选择分析师并输入消息"
        elif enqueue_user_message(task_id, agent_key, text, message_id=message_id):
            receipt["type"] = "user_message_queued"
        else:
            receipt["reason"] = "消息未送达，仅当前服务中运行的实时分析师可接收消息"
            receipt["running_agents"] = running_agents(task_id)
    await websocket.send_text(json.dumps(receipt, ensure_ascii=False))


@router.websocket("/ws/task/{task_id}")
async def websocket_task_progress(websocket: WebSocket, task_id: str):
    """WebSocket 端点：实时获取任务进度。

    鉴权方式（推荐）：使用 ``Sec-WebSocket-Protocol`` 子协议传递 token::

        new WebSocket(wsUrl, ['bearer', jwtToken])

    向后兼容回退：``?token=<jwt>`` query string。

    鉴权错误码约定（与 RFC 6455 1000-2999 正常关闭区段错开，使用 4xxx 应用层错误）：
    - 4404 task authentication required：未提供 token
    - 4401 authentication failed：token 无效/过期/用户不存在
    - 4404 task not found：任务不存在或用户无权访问（不泄露存在性，避免枚举攻击）
    - 1011 internal error：权限校验过程异常
    """
    import json
    from app.services.auth_service import AuthService
    from app.routers.websocket_notifications import _extract_token_from_websocket

    # 提取 token：优先子协议头，回退 query string（与 websocket_notifications 一致）
    token = _extract_token_from_websocket(websocket)
    if not token:
        logger.warning(f"🔌 [WS] 连接拒绝：缺少 token, task_id={task_id}")
        await websocket.close(code=4404, reason="task authentication required")
        return

    # 用不可逆指纹记录 token，避免日志泄露原文
    logger.debug(f"🔌 [WS] 收到连接：task_id={task_id}, token_fp={token_fingerprint(token)}")

    token_data = AuthService.verify_token(token)
    if not token_data:
        logger.warning(f"🔌 [WS] 连接拒绝：token 无效, task_id={task_id}, token_fp={token_fingerprint(token)}")
        await websocket.close(code=4401, reason="authentication failed")
        return

    # token_data.sub 是 username，需要查出 ObjectId 才能与 task 的 user_id 比较
    try:
        from app.services.user_service import user_service
        ws_user = await user_service.get_user_by_username(token_data.sub)
        if not ws_user:
            await websocket.close(code=4401, reason="authentication failed")
            return
        user_id = str(ws_user.id)
        is_admin = getattr(ws_user, "is_admin", False)
    except Exception as e:
        # fail-closed：用户查询异常时不能降级为 token subject（username 字符串），
        # 否则 user_id 类型不匹配（username vs ObjectId）且跳过 admin 判定，导致 fail-open。
        logger.warning(f"🔌 [WS] 用户查询异常，拒绝连接: {e}, task_id={task_id}")
        try:
            await websocket.accept()
            await websocket.close(code=1011, reason="鉴权服务异常")
        except Exception:
            pass
        return

    logger.info(f"🔌 [WS] 认证成功: user={user_id}, admin={is_admin}, task_id={task_id}")

    try:
        from app.services.analysis import get_analysis_service
        analysis_service = get_analysis_service()
        # 管理员不限制所有权；普通用户仅能查自己的任务状态（与 HTTP 路径一致）
        effective_user_id = None if is_admin else user_id
        task = await analysis_service.get_task_with_status_fallback(task_id, effective_user_id)
        # 任务不存在或无权访问：直接拒绝连接，避免空转
        if not task:
            logger.warning(f"🔌 [WS] 连接拒绝：任务不存在或无权访问, task_id={task_id}, user={user_id}")
            # 必须先 accept 再 close，否则 Starlette 在握手未完成时回退为 HTTP 403，
            # 自定义关闭码 4404 无法到达浏览器（与下方 except 路径同因）
            try:
                await websocket.accept()
                await websocket.close(code=4404, reason="task not found")
            except Exception:
                pass
            return
    except Exception as e:
        logger.warning(f"🔌 [WS] 任务权限检查失败: {e}")
        # fail-closed：权限校验异常时必须关闭连接，不能继续接受/处理消息
        # 注意：此时握手尚未完成（accept 未调用），直接 close 会让 Starlette 回退为
        # HTTP 403，1011 关闭码无法送达客户端。先 accept 再 close 才能让浏览器
        # onClose 拿到 1011 code，便于前端区分"系统异常"与"鉴权失败"。
        try:
            await websocket.accept()
            await websocket.close(code=1011, reason="权限校验失败")
        except Exception:
            # accept/close 自身失败时，Starlette 会兜底返回 HTTP 403
            pass
        return

    websocket_manager = get_websocket_manager()

    try:
        # ⚠️ 关键修复：
        # 1. websocket_manager.connect 内部会调用 websocket.accept()
        # 2. 403 错误通常是因为没有及时 accept，或者中间件拦截
        # 3. 这里我们直接调用 connect，让它处理握手
        logger.info(f"🔌 [WS] 尝试建立连接: task_id={task_id}, user={user_id}")

        # 注意：如果 websocket_manager.connect 内部抛出异常，连接会失败
        # 我们需要确保在 connect 之前没有其他操作阻塞
        from app.services.analysis_events import lifecycle_snapshot, pending_snapshot

        await websocket_manager.connect(websocket, task_id)
        # 先注册接收实时事件，再取尚未写入的记录，最后由客户端增量读取已持久化事件。
        pending = pending_snapshot(task_id)

        # 发送连接确认消息
        await websocket.send_text(json.dumps({
            "type": "connection_established",
            "task_id": task_id,
            "message": "WebSocket 连接已建立",
            "lifecycle": lifecycle_snapshot(task_id),
        }))
        for event in pending:
            await websocket.send_text(json.dumps({
                **event, "type": "agent_event", "pending_replay": True,
            }))

        # 保持连接活跃（支持上行：用户向运行中的智能体发消息）
        while True:
            try:
                # 接收客户端的心跳/控制消息
                data = await websocket.receive_text()
                logger.debug("收到任务消息 task=%s length=%d", task_id, len(data))
                await _handle_task_ws_message(websocket, task_id, data)
            except WebSocketDisconnect:
                break
            except Exception as e:
                logger.warning(f"⚠️ WebSocket 消息处理错误: {e}")
                break

    except WebSocketDisconnect:
        logger.info(f"🔌 WebSocket 客户端断开连接: task_id={task_id}")
    except Exception as e:
        logger.error(f"❌ WebSocket 连接错误: {e}", exc_info=True)
    finally:
        await websocket_manager.disconnect(websocket, task_id)

# 任务详情查询路由（放在最后避免与 /tasks/{task_id}/status 冲突）
@router.get("/tasks/{task_id}/events")
async def get_task_events(
    task_id: str,
    agent_key: Optional[str] = None,
    event_type: Optional[str] = None,
    after_seq: int = 0,
    limit: int = 500,
    before_seq: Optional[int] = None,
    order: str = "asc",
    user: dict = Depends(get_current_user),
):
    """获取任务分析过程事件（回放）：默认按 seq 升序 + after_seq 增量拉取；
    order=desc + before_seq 支持"最近优先 + 向前翻页"（分析详情页）。
    支持按 agent/类型过滤。

    管理员可查任意任务；普通用户仅能查自己的。
    """
    from app.services.analysis_events import load_events
    from app.services.analysis import get_analysis_service

    if order not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="order 仅支持 asc/desc")

    try:
        task = await get_analysis_service().get_task_with_status_fallback(
            task_id, None if user.get("is_admin") else user["id"]
        )
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在或无权访问")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"任务校验失败: {e}")

    events = await load_events(
        task_id,
        agent_key=agent_key,
        event_type=event_type,
        after_seq=after_seq,
        limit=limit,
        before_seq=before_seq,
        order=order,
    )
    return {"success": True, "data": events, "count": len(events)}


@router.get("/tasks/{task_id}/overview", response_model=Dict[str, Any])
async def get_task_overview(
    task_id: str,
    user: dict = Depends(get_current_user),
):
    """获取任务概览聚合：任务参数档案 + 股票基础信息（分析详情页头部）。

    管理员可查任意任务；普通用户仅能查自己的。
    股票信息统一走 DataInterface（basic_info + daily_quotes 最新收盘价），
    读取失败或无数据时 stock_info=null，不影响任务信息返回。
    """
    from app.services.analysis import get_analysis_service

    try:
        user_id = None if user.get("is_admin") else user["id"]
        task = await get_analysis_service().get_task_overview(task_id, user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"任务校验失败: {e}")

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或无权访问")

    stock_info = None
    try:
        from app.data.core.interface import DataInterface

        market_map = {"A股": "CN", "港股": "HK", "美股": "US"}
        market = market_map.get(task.get("market_type"), "CN")
        symbol = task.get("symbol")
        if market == "CN" and symbol:
            symbol = str(symbol).zfill(6)

        if symbol:
            di = DataInterface.get_instance()
            b_result = await di.read(market, "basic_info", symbol=symbol)
            b = b_result.get("data")
            if isinstance(b, list):
                b = b[0] if b else None

            # 历史分析任务按任务基准日取价，避免展示分析日之后的「未来」收盘价
            params = task.get("parameters") or {}
            raw_analysis_date = params.get("analysis_date") if isinstance(params, dict) else None
            as_of_date = None
            if isinstance(raw_analysis_date, str) and len(raw_analysis_date) >= 10:
                as_of_date = raw_analysis_date[:10]
            elif hasattr(raw_analysis_date, "strftime"):
                as_of_date = raw_analysis_date.strftime("%Y-%m-%d")

            latest = await di.read_latest(
                market,
                "daily_quotes",
                symbol,
                projection={"close": 1, "trade_date": 1},
                as_of_date=as_of_date,
            )

            if b or latest:
                stock_info = {
                    "symbol": (b or {}).get("symbol") or symbol,
                    "name": (b or {}).get("name"),
                    "market": (b or {}).get("market") or task.get("market_type"),
                    "industry": (b or {}).get("industry"),
                    "latest_price": (latest or {}).get("close"),
                    "price_date": (latest or {}).get("trade_date"),
                }
    except Exception as e:
        logger.warning(f"⚠️ [OVERVIEW] 读取股票基础信息失败 task={task_id}: {e}")

    return {
        "success": True,
        "data": {"task": task, "stock_info": stock_info},
        "message": "任务概览获取成功",
    }


@router.get("/tasks/{task_id}/details")
async def get_task_details(
    task_id: str,
    user: dict = Depends(get_current_user),
    svc: QueueService = Depends(get_queue_service)
):
    """获取任务详情。

    优先查 Redis 队列（活跃任务），未命中时回退 MongoDB（历史任务）。
    管理员可查任意任务；普通用户仅能查自己的。
    """
    t = await svc.get_task(task_id)
    if t and (user.get("is_admin") or t.get("user") == user["id"]):
        return t

    # 回退 MongoDB：队列数据过期后仍可查历史任务详情
    from app.services.analysis import get_analysis_service
    analysis_service = get_analysis_service()
    user_id = None if user.get("is_admin") else user["id"]
    fallback = await analysis_service.get_task_with_status_fallback(task_id, user_id)
    if fallback:
        return {"success": True, "data": fallback, "source": "mongodb_fallback"}

    raise HTTPException(status_code=404, detail="任务不存在")


@router.post("/tasks/{task_id}/mark-failed")
async def mark_task_as_failed(
    task_id: str,
    user: dict = Depends(get_current_user),
):
    """将指定任务标记为失败

    用于手动清理卡住的任务
    """
    try:
        from app.services.analysis import get_analysis_service

        analysis_svc = get_analysis_service()
        if not await analysis_svc.validate_task_ownership(task_id, user["id"]):
            raise HTTPException(status_code=404, detail="任务不存在")

        modified = await analysis_svc.mark_task_failed(task_id, error_message="用户手动标记为失败")

        if modified:
            logger.info(f"✅ 任务 {task_id} 已标记为失败")
            return {
                "success": True,
                "message": "任务已标记为失败"
            }
        raise HTTPException(status_code=409, detail="任务已结束或正在保存报告，无法标记失败")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ 标记任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "标记任务失败"))


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: str,
    user: dict = Depends(get_current_user)
):
    """删除指定任务

    从内存和数据库中删除任务记录。
    持久化记录是所有权依据，活跃任务需先取消或等待执行结束。
    """
    try:
        from app.services.analysis import get_analysis_service
        from app.services.analysis.tasks import ActiveTaskError

        analysis_svc = get_analysis_service()

        try:
            deleted = await analysis_svc.delete_task_by_id(task_id, user_id=user["id"])
        except ActiveTaskError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        if deleted:
            logger.info(f"✅ 任务 {task_id} 已删除")
            return {
                "success": True,
                "message": "任务已删除"
            }
        else:
            raise HTTPException(status_code=404, detail="任务不存在或无权限")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"❌ 删除任务失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "删除任务失败"))


# ==================== 补充端点（前端需要但原缺失） ====================

@router.get("/stats", response_model=Dict[str, Any])
async def get_analysis_stats(
    start_date: Optional[str] = Query(None, description="开始日期 YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYY-MM-DD"),
    market_type: Optional[str] = Query(None, description="市场类型过滤"),
    user: dict = Depends(get_current_user)
):
    """按本人任务创建时的上海自然日统计，包含起止两日。"""
    from app.services.analysis import get_analysis_service
    from app.services.analysis.tasks import TaskDateError

    try:
        stats = await get_analysis_service().get_analysis_stats(
            user_id=user["id"],
            start_date=start_date,
            end_date=end_date,
            market_type=market_type,
        )
        return {"success": True, "data": stats, "message": "统计获取成功"}
    except TaskDateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("获取分析统计失败", exc_info=True)
        raise HTTPException(status_code=500, detail="获取分析统计失败") from exc

@router.get("/search", response_model=Dict[str, Any])
async def search_stocks(
    query: str = Query(..., description="搜索关键词"),
    market: Optional[str] = Query(None, description="市场类型"),
    limit: int = Query(20, ge=1, le=50),
    user: dict = Depends(get_current_user)
):
    """搜索股票"""
    try:
        from app.services.analysis import get_analysis_service
        svc = get_analysis_service()

        results = await svc.search_stock_basic_info(query, market, limit)

        return {"success": True, "data": results, "message": f"搜索完成，共 {len(results)} 条"}
    except Exception as e:
        logger.error(f"❌ 搜索股票失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(e, "搜索股票失败"))
