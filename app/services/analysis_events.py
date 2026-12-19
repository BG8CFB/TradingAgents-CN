"""分析过程事件服务（Phase C1/C2）

- 为每个分析任务构建 EventSink：实时事件经 WebSocketManager 下发（type=agent_event），
  批量事件落库 Mongo analysis_events（append-only，text_delta 不落库）
- 维护 task → EventSink 活动注册表，供 WS 上行 user_message 校验 running 状态
- 历史回放：GET /api/analysis/tasks/{id}/events（分页/过滤）从 Mongo 读取
"""
# data-access-exempt: 应用层集合（analysis_events 事件持久化）

import asyncio
import threading
import time
from typing import Any, Dict, List, Optional

import logging

logger = logging.getLogger(__name__)

EVENTS_COLLECTION = "analysis_events"
# 跨事件循环落库的等待上限：网络/数据库变慢时不得无限阻塞分析主流程
PERSIST_EVENT_WAIT_TIMEOUT = 10.0

# task_id → EventSink（活动任务注册表，跨线程读写互斥）
_active_sinks: Dict[str, Any] = {}
_active_sinks_lock = threading.Lock()


def get_active_sink(task_id: str):
    """取活动任务的 EventSink（无则 None）"""
    with _active_sinks_lock:
        return _active_sinks.get(task_id)


def lifecycle_snapshot(task_id: str) -> List[Dict[str, Any]]:
    """取活动任务的最新节点开始/结束快照；任务不存在或已释放返回空列表"""
    with _active_sinks_lock:
        sink = _active_sinks.get(task_id)
        if sink is None:
            return []
        return sink.lifecycle_snapshot()


def pending_snapshot(task_id: str) -> List[Dict[str, Any]]:
    """取活动任务尚未完成持久化的事件快照（seq 升序）；不存在或已释放返回空列表"""
    with _active_sinks_lock:
        sink = _active_sinks.get(task_id)
        if sink is None:
            return []
        return sink.pending_snapshot()


def is_agent_running(task_id: str, agent_key: str) -> bool:
    sink = get_active_sink(task_id)
    return bool(sink) and sink.is_running(agent_key)


def running_agents(task_id: str) -> List[str]:
    sink = get_active_sink(task_id)
    return sink.running_agents if sink else []


def create_event_sink(task_id: str, server_loop=None, on_progress=None):
    """创建并注册事件汇聚点（propagate 传入；finally 必须调 release_event_sink）

    Args:
        server_loop: FastAPI 主事件循环。分析在工作线程的事件循环中执行，
            WS 发送调度回主循环（asyncio.run_coroutine_threadsafe）；落库在
            同循环或无主循环时直接 await，跨循环时调度回主循环并有限等待。
        on_progress: 结构化进度回调（payload: completed/total/percent/step_text），
            由服务层写入 progress_tracker 供轮询兜底。
    """
    from app.llm.events import LIFECYCLE_EVENT_TYPES, EventSink
    from app.services.websocket_manager import get_websocket_manager

    ws_manager = get_websocket_manager()

    def _schedule(coro):
        if server_loop is not None and server_loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(coro, server_loop)
            fut.add_done_callback(
                lambda f: (
                    logger.warning(f"⚠️ [analysis_events] 回调失败: {f.exception()}")
                    if f.exception()
                    else None
                )
            )
        else:
            # 无主循环（脚本/测试）：直接在当前循环执行
            async def _run():
                try:
                    await co
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"⚠️ [analysis_events] 回调失败: {e}")

            co = coro
            try:
                asyncio.get_running_loop().create_task(_run())
            except RuntimeError:
                asyncio.run(co)

    def _on_event(ev) -> None:
        # 实时下发到该任务的所有 WS 订阅者（前端 ProcessPanel 消费 agent_event）
        _schedule(ws_manager.send_progress_update(task_id, {"type": "agent_event", **ev.to_dict()}))

    async def _on_persist(batch) -> bool:
        """跨线程回到 Motor 所属循环落库，只有确认成功才释放待回放事件。"""
        events = [e.to_dict() for e in batch]
        if server_loop is None or server_loop is asyncio.get_running_loop():
            write = persist_events(events)
        elif server_loop.is_running():
            write = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(persist_events(events), server_loop))
        else:
            logger.warning("事件主循环已关闭，任务 %s 的 %d 条事件暂留重连快照", task_id, len(events))
            return False
        try:
            return await asyncio.wait_for(write, timeout=PERSIST_EVENT_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("等待事件写入超时，任务 %s 的 %d 条事件暂留重连快照", task_id, len(events))
            return False

    sink = EventSink(
        task_id=task_id,
        on_event=_on_event,
        on_persist=_on_persist,
        on_progress=on_progress,
        persist_batch=20,
        persist_interval=2.0,
        immediate_persist_events=LIFECYCLE_EVENT_TYPES,
        retain_pending=True,
    )
    with _active_sinks_lock:
        _active_sinks[task_id] = sink
    return sink


def release_event_sink(task_id: str, server_loop=None, timeout: float = 15.0) -> None:
    """任务结束：关闭投递、flush 余量后按身份注销（在工作线程中调用，同步等待）"""
    from app.llm.message_queue import message_queues

    with _active_sinks_lock:
        sink = _active_sinks.get(task_id)
        if sink is None:
            return
        # 与 enqueue 使用相同锁序，防止收尾时确认入队却再无人取走。
        abandoned = sink.close_delivery()
        message_queues.clear_task(task_id)

    async def finish():
        for pending in abandoned:
            await sink.emit(
                "user_message_dropped",
                agent_key=pending.agent_key,
                message_id=pending.message_id,
                reason="任务已结束，消息未加入本次分析",
            )
        await sink.flush()

    future = None
    try:
        if server_loop is not None and server_loop.is_running():
            future = asyncio.run_coroutine_threadsafe(finish(), server_loop)
            future.result(timeout=timeout)
        else:
            asyncio.run(finish())
    except Exception as e:  # noqa: BLE001
        logger.warning("任务 %s 结束时刷新事件失败：%s", task_id, e)
        if future is not None:
            future.cancel()
    finally:
        with _active_sinks_lock:
            if _active_sinks.get(task_id) is sink:
                del _active_sinks[task_id]


async def persist_events(events: List[Dict[str, Any]]) -> bool:
    """追加事件，写入失败时告警并返回 False，不中断模型分析。"""
    if not events:
        return True
    try:
        from app.core.database import get_mongo_db

        db = get_mongo_db()
        await db[EVENTS_COLLECTION].insert_many([dict(e) for e in events])
        return True
    except Exception as e:  # noqa: BLE001 - 落库失败不阻断分析
        logger.warning("事件写入失败，批次共 %d 条：%s", len(events), e)
        return False


async def load_events(
    task_id: str,
    *,
    agent_key: Optional[str] = None,
    event_type: Optional[str] = None,
    after_seq: int = 0,
    limit: int = 500,
    before_seq: Optional[int] = None,
    order: str = "asc",
) -> List[Dict[str, Any]]:
    """读取任务事件（回放）；asc 升序 + after_seq 增量拉取（默认，行为不变），
    desc 降序 + before_seq 支持详情页『最近优先 + 向前翻页』"""
    from app.core.database import get_mongo_db

    db = get_mongo_db()
    if order.lower() == "desc":
        # desc：取 seq 小于 before_seq 的（未给则全部），最新在前
        seq_cond = {"$lt": before_seq} if before_seq is not None else {"$gte": 0}
        sort_dir = -1
    else:
        seq_cond = {"$gt": after_seq}
        sort_dir = 1
    query: Dict[str, Any] = {"task_id": task_id, "seq": seq_cond}
    if agent_key:
        query["agent_key"] = agent_key
    if event_type:
        query["event_type"] = event_type

    cursor = db[EVENTS_COLLECTION].find(query).sort("seq", sort_dir).limit(max(1, min(limit, 5000)))
    out: List[Dict[str, Any]] = []
    async for doc in cursor:
        doc.pop("_id", None)
        out.append(doc)
    return out


def enqueue_user_message(
    task_id: str, agent_key: str, text: str, message_id: str = ""
) -> bool:
    """WS 上行入口：在同一注册表短锁内查找活动 sink 并经其原子入口投递。"""
    with _active_sinks_lock:
        sink = _active_sinks.get(task_id)
        if sink is None:
            return False
        return sink.try_enqueue_user_message(agent_key, text, message_id)


def utc_now() -> float:  # pragma: no cover - 供测试对时
    return time.time()
