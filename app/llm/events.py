"""
事件流（面向分析过程面板：agent 上下文与工具调用实时展示 + 落库回放）

事件类型：
- agent_start / agent_end        智能体节点开始/结束（payload: 名称、阶段、耗时）
- llm_request / llm_response     每轮模型调用（payload: 消息数、估算 token、工具数；
                                  request 首轮附完整 messages 数组、response 附本轮文本全文；
                                  超大文本按事件级上限截断，见下方截断常量）
- text_delta                     流式文本增量（payload: text）——仅实时通道，不落库
- thinking_delta                 流式思考增量（payload: text）——仅实时通道，不落库；
                                  聚合完整段由 thinking 事件落库回放
- thinking                       推理模型 thinking/reasoning 块（payload: text）——落库+实时
- status                         阶段状态提示（payload: text，如"正在生成最终交易信号..."）——
                                  仅实时通道，不落库、不建 agent tab
- tool_call / tool_result        工具调用与结果（payload: name、tool_use_id、input、output、耗时、is_error）
- compact                        上下文压缩发生（payload: 层级 micro/auto/reactive、前后 token）
- user_message_injected          用户消息注入运行中的智能体（payload: agent_key、text 全文、message_id）
- report_ready                   单份报告就绪（payload: report_key、title、content）——
                                  pipeline 在节点增量合并时 diff reports 字典发射
- progress                       流水线进度消息（payload: completed/total/percent/step_text，
                                  完成驱动计数）——经 on_event 通道实时下发 + on_progress 通道
                                  转发给服务层落盘（不进 Mongo 落库缓冲）
"""

import asyncio
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, Iterable, List, Optional

import logging

if TYPE_CHECKING:
    from .message_queue import QueuedMessage

logger = logging.getLogger(__name__)

# ── payload 截断上限（集中管理，供 runner / pipeline 复用）──────────────
# 为何截断：事件 payload 走 WS 实时下发 + Mongo analysis_events 落库回放，
# 超大 payload 会撑爆 WS 帧与单条文档；截断保留的前缀已足够前端还原过程上下文，
# 完整原文仍保存在主数据存储（reports 结果文档）中，不因截断丢失。
TOOL_RESULT_MAX_CHARS = 8000  # 工具结果：8000 覆盖绝大多数行情/搜索返回，前端可直读
REPORT_CONTENT_MAX_CHARS = 30000  # report_ready 报告内容：单份报告展示上限（总结报告偶发超长）
MESSAGES_FULL_MAX_CHARS = 16000  # llm_request 首轮 messages 全文：全部 content 累计上限
LLM_RESPONSE_TEXT_MAX_CHARS = 8000  # llm_response 本轮 assistant 正文
THINKING_TEXT_MAX_CHARS = 4000  # thinking/reasoning 全文（推理模型思考块）

# user_message_injected 不截断：用户消息本身体量可控，全文回放是消息审计的依据

# system-reminder 包装（message_queue 注入用户消息时的包裹层，回放时解包出原文）
_SYSTEM_REMINDER_PATTERN = re.compile(
    r"^\s*<system-reminder>\s*(.*?)\s*</system-reminder>\s*$", re.DOTALL
)


def unwrap_system_reminder(text: str) -> str:
    """如整条消息被 <system-reminder> 包裹则解包出内层原文，否则原样返回"""
    try:
        m = _SYSTEM_REMINDER_PATTERN.match(text or "")
        return m.group(1) if m else (text or "")
    except Exception:  # noqa: BLE001 - 解包失败不影响原文本
        return text or ""


def flatten_message_content(content: Any) -> str:
    """消息 content 防御式展平为文本（str 直返；block 列表逐块取文本/摘要；异常安全）"""
    try:
        if isinstance(content, str):
            return content
        if content is None:
            return ""
        if isinstance(content, (list, tuple)):
            parts: List[str] = []
            for b in content:
                if isinstance(b, str):
                    parts.append(b)
                    continue
                text = getattr(b, "text", None)
                if isinstance(text, str) and text:
                    parts.append(text)
                elif hasattr(b, "name") and hasattr(b, "id"):
                    parts.append(f"[tool_use:{getattr(b, 'name', '')}]")
                elif hasattr(b, "tool_use_id"):
                    parts.append(f"[tool_result:{getattr(b, 'content', '')}]")
                else:
                    parts.append(str(b))
            return "".join(parts)
        return str(content)
    except Exception:  # noqa: BLE001 - 展平失败降级 str()
        try:
            return str(content)
        except Exception:
            return ""


def truncate_text(text: str, limit: int) -> str:
    """事件 payload 文本截断：超限时保留前缀并标注原始长度（对齐 tool_result 截断写法）"""
    if len(text) <= limit:
        return text
    return text[:limit] + f"...[已截断，共 {len(text)} 字符]"


def messages_event_payload(
    messages: List[Any], max_total_chars: int = MESSAGES_FULL_MAX_CHARS
) -> List[Dict[str, str]]:
    """llm_request 的 messages 数组：[{role, content}]，content 经展平为纯文本。

    体积控制：首轮大上下文（辩论历史/长新闻注入）全部 content 累计不超过
    max_total_chars，预算耗尽后剩余消息只保留角色与截断标记。
    """
    out: List[Dict[str, str]] = []
    remaining = max_total_chars
    for m in messages or []:
        role = getattr(m, "role", "")
        role = getattr(role, "value", role)  # Role 枚举 → 字符串
        content = flatten_message_content(getattr(m, "content", ""))
        if len(content) > remaining:
            content = content[:remaining] + f"...[已截断，共 {len(content)} 字符]"
            remaining = 0
        else:
            remaining -= len(content)
        out.append({
            "role": str(role),
            "content": content,
        })
    return out


# 不落库、仅实时下发的事件（高频 delta + 瞬时状态提示）
REALTIME_ONLY = {"text_delta", "thinking_delta", "status"}
# 仅经 on_progress 通道转发的事件（进度消息，走旧 progress_callback 兼容出口）
PROGRESS_ONLY = {"progress"}
# 断线重连补发窗口：保留最近若干条尚未完成落库的事件（不含纯实时/进度事件）
PENDING_EVENTS_LIMIT = 64
# 实际任务需要立即提交缓冲的关键事件；通用 EventSink 默认保持批处理
LIFECYCLE_EVENT_TYPES: FrozenSet[str] = frozenset({
    "agent_start",
    "agent_end",
    "user_message_injected",
    "user_message_dropped",
})

# emit 级超大文本字段截断规则：event_type → {payload 字段: 上限}
# （messages 全文截断在 messages_event_payload 内按累计预算处理，不在此表）
_EVENT_TEXT_TRUNCATION: Dict[str, Dict[str, int]] = {
    "llm_response": {"text": LLM_RESPONSE_TEXT_MAX_CHARS},
    "thinking": {"text": THINKING_TEXT_MAX_CHARS},
}


def _truncate_payload_text(event_type: str, payload: Dict[str, Any]) -> None:
    """按规则截断事件 payload 中的超大文本字段（实时与落库双通道同时生效）。"""
    rules = _EVENT_TEXT_TRUNCATION.get(event_type)
    if not rules:
        return
    for key, limit in rules.items():
        value = payload.get(key)
        if isinstance(value, str):
            payload[key] = truncate_text(value, limit)


@dataclass
class Event:
    task_id: str
    seq: int
    ts: float
    agent_key: str
    event_type: str
    phase: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    # 落库通道专用时间戳（BSON Date，flush 时补写）：analysis_events 的 TTL
    # 索引按此字段过期清理；不进实时通道（WS 的 json.dumps 不支持 datetime）
    created_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        doc = {
            "task_id": self.task_id,
            "seq": self.seq,
            "ts": self.ts,
            "phase": self.phase,
            "agent_key": self.agent_key,
            "event_type": self.event_type,
            "payload": self.payload,
        }
        if self.created_at is not None:
            doc["created_at"] = self.created_at
        return doc


class EventSink:
    """事件汇聚点：实时回调（WS 下发）+ 可选批量落库回调"""

    def __init__(
        self,
        task_id: str = "",
        on_event: Optional[Callable[[Event], Any]] = None,
        on_persist: Optional[Callable[[List[Event]], Any]] = None,
        persist_batch: int = 20,
        persist_interval: float = 2.0,
        on_progress: Optional[Callable[[str], Any]] = None,
        immediate_persist_events: Optional[Iterable[str]] = None,
        retain_pending: bool = False,
    ):
        self.task_id = task_id
        self._on_event = on_event  # 实时回调（同步或异步）
        self._on_persist = on_persist  # 落库回调（批量）
        self._on_progress = on_progress  # 进度回调（旧 progress_callback 兼容出口）
        self._persist_batch = persist_batch
        self._persist_interval = persist_interval
        self._immediate_persist_events = frozenset(immediate_persist_events or ())
        self._retain_pending = bool(retain_pending)
        self._buffer: List[Event] = []
        self._pending: List[Event] = []  # 已发 WS、尚未完成落库的事件（重连补发用）
        self._seq = 0
        self._last_flush = time.time()
        self._agent_status: Dict[str, str] = {}  # agent_key -> running|completed
        self._agent_accepts: Dict[str, bool] = {}  # agent_key -> 是否接收用户消息
        self._lifecycle: Dict[str, Dict[str, Any]] = {}  # agent_key -> 最新开始/结束快照
        self._delivery_closed = False
        # 状态读写、入队、结束取回、生命周期快照与待持久事件共用短锁；锁内不做任何 await
        self._message_lock = threading.Lock()

    # ---- agent 状态跟踪与消息投递（用户消息发送校验依据）----

    def mark_running(self, agent_key: str, *, accepts_messages: bool = True) -> None:
        with self._message_lock:
            self._agent_status[agent_key] = "running"
            self._agent_accepts[agent_key] = bool(accepts_messages)

    def mark_completed(self, agent_key: str) -> List["QueuedMessage"]:
        """关闭投递入口并一次性取回未送达消息；重复调用返回空列表"""
        from .message_queue import message_queues

        with self._message_lock:
            self._agent_status[agent_key] = "completed"
            self._agent_accepts[agent_key] = False
            return message_queues.drain(self.task_id, agent_key)

    def try_enqueue_user_message(
        self, agent_key: str, text: str, message_id: str = ""
    ) -> bool:
        """仅运行中且可接收消息的 agent 可入队；与 mark_completed 原子互斥"""
        from .message_queue import message_queues

        with self._message_lock:
            if self._delivery_closed:
                return False
            if self._agent_status.get(agent_key) != "running":
                return False
            if not self._agent_accepts.get(agent_key, False):
                return False
            message_queues.enqueue(
                self.task_id, agent_key, text, message_id=message_id
            )
            return True

    def _record_lifecycle(self, ev: Event) -> None:
        """记录每个 agent 最新的开始/结束事件快照（仅保留展示字段，锁内无 await）"""
        if ev.event_type not in ("agent_start", "agent_end"):
            return
        raw_payload = ev.payload if isinstance(ev.payload, dict) else {}
        with self._message_lock:
            previous = self._lifecycle.get(ev.agent_key)
            previous_payload = previous.get("payload") if previous else None
            name = raw_payload.get("name")
            if name is None and isinstance(previous_payload, dict):
                name = previous_payload.get("name")
            payload: Dict[str, Any] = {}
            if isinstance(name, str):
                payload["name"] = name
            payload["accepts_messages"] = (
                False
                if ev.event_type == "agent_end"
                else raw_payload.get("accepts_messages") is True
            )
            self._lifecycle[ev.agent_key] = {
                "task_id": ev.task_id,
                "seq": ev.seq,
                "ts": ev.ts,
                "agent_key": ev.agent_key,
                "phase": ev.phase,
                "event_type": ev.event_type,
                "payload": payload,
            }

    def lifecycle_snapshot(self) -> List[Dict[str, Any]]:
        """返回按 agent_key 各保留最新开始/结束事件的独立副本（仅用于显示）"""
        with self._message_lock:
            entries = sorted(self._lifecycle.values(), key=lambda item: item["seq"])
            return [{**item, "payload": dict(item["payload"])} for item in entries]

    def close_delivery(self) -> List["QueuedMessage"]:
        """任务异常结束时原子关闭入口，取回未被节点收走的消息以通知发送方。"""
        from .message_queue import message_queues

        with self._message_lock:
            self._delivery_closed = True
            abandoned = []
            for key in self._agent_status:
                self._agent_accepts[key] = False
                self._agent_status[key] = "completed"
                abandoned.extend(message_queues.drain(self.task_id, key))
            for snapshot in self._lifecycle.values():
                snapshot["payload"]["accepts_messages"] = False
            return abandoned

    def is_running(self, agent_key: str) -> bool:
        with self._message_lock:
            return self._agent_status.get(agent_key) == "running"

    @property
    def running_agents(self) -> List[str]:
        with self._message_lock:
            return [k for k, v in self._agent_status.items() if v == "running"]

    # ---- 待持久事件快照（断线重连补发）----

    def _retain_pending_event(self, ev: Event) -> None:
        """实时下发前保留待持久事件；仅保留最近 PENDING_EVENTS_LIMIT 条"""
        if not self._retain_pending or self._on_persist is None:
            return
        if ev.event_type in REALTIME_ONLY or ev.event_type in PROGRESS_ONLY:
            return
        with self._message_lock:
            self._pending.append(ev)
            overflow = len(self._pending) - PENDING_EVENTS_LIMIT
            if overflow > 0:
                del self._pending[:overflow]

    def _drop_pending_events(self, batch: List[Event]) -> None:
        seqs = {ev.seq for ev in batch}
        with self._message_lock:
            self._pending = [ev for ev in self._pending if ev.seq not in seqs]

    def pending_snapshot(self) -> List[Dict[str, Any]]:
        """按 seq 升序返回尚未完成落库的事件副本（字段同 WS 事件，不含 created_at）"""
        with self._message_lock:
            events = sorted(self._pending, key=lambda item: item.seq)
        out: List[Dict[str, Any]] = []
        for ev in events:
            doc = ev.to_dict()
            doc.pop("created_at", None)
            payload = doc.get("payload")
            if isinstance(payload, dict):
                doc["payload"] = dict(payload)
            out.append(doc)
        return out

    # ---- 发射 ----

    async def emit(self, event_type: str, agent_key: str = "", phase: str = "", **payload: Any) -> Event:
        _truncate_payload_text(event_type, payload)
        self._seq += 1
        ev = Event(
            task_id=self.task_id,
            seq=self._seq,
            ts=time.time(),
            agent_key=agent_key,
            event_type=event_type,
            phase=phase,
            payload=payload,
        )
        self._record_lifecycle(ev)
        # 断线重连补发窗口：从实时下发前保留，直到 on_persist 实际结束
        self._retain_pending_event(ev)
        # 实时下发
        if self._on_event is not None:
            try:
                result = self._on_event(ev)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:  # noqa: BLE001 - 事件失败不阻断对话
                logger.warning(f"⚠️ [events] 实时回调失败: {e}")
        # 进度转发（progress 事件专走 on_progress 通道，payload 为结构化计数：
        # {completed, total, percent, step_text}；经 on_event 通道同时下发 WS 供前端实时消费）
        if event_type in PROGRESS_ONLY and self._on_progress is not None:
            try:
                result = self._on_progress(payload)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:  # noqa: BLE001
                logger.warning(f"⚠️ [events] 进度回调失败: {e}")
        # 落库缓冲（text_delta 等高频事件不落库）
        if self._on_persist is not None and event_type not in REALTIME_ONLY and event_type not in PROGRESS_ONLY:
            self._buffer.append(ev)
            if (
                len(self._buffer) >= self._persist_batch
                or event_type in self._immediate_persist_events
                or (self._buffer and time.time() - self._last_flush >= self._persist_interval)
            ):
                await self.flush()
        return ev

    async def flush(self) -> None:
        """把缓冲事件批量交给落库回调"""
        if not self._buffer or self._on_persist is None:
            return
        batch, self._buffer = self._buffer, []
        self._last_flush = time.time()
        # 落库批次补写 BSON Date 时间戳（analysis_events TTL 过期依据）；
        # 实时通道已在 emit 时序列化完毕，不受此补写影响
        now_dt = datetime.now(timezone.utc)
        for ev in batch:
            ev.created_at = now_dt
        try:
            result = self._on_persist(batch)
            if asyncio.iscoroutine(result):
                result = await result
            # 旧回调以 None 表示成功。显式失败时仅保留有界重连快照，避免重试造成重复写入。
            if self._retain_pending and result is not False:
                self._drop_pending_events(batch)
        except Exception as e:  # noqa: BLE001
            logger.warning("事件写入失败，批次共 %d 条：%s", len(batch), e)
