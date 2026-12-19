"""运行中用户消息原子投递、跨线程竞争与历史隔离回归（真实队列与事件汇聚点，无 mock）。

覆盖：EventSink 可收门禁与原子入队/结束取回、AgentMessageInbox 原文与 ID 保留、
多任务/多智能体隔离、有界线程并发下不丢不串、is_historical_analyst 三类历史限制。
"""

import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.engine.orchestrator.agents import AnalystSpec, is_historical_analyst
from app.llm.events import PENDING_EVENTS_LIMIT, EventSink
from app.llm.message_queue import (
    AgentMessageInbox,
    QueuedMessage,
    message_queues,
    wrap_user_message,
)
from app.services.analysis_events import (
    create_event_sink,
    enqueue_user_message,
    get_active_sink,
    release_event_sink,
)


def _task_id(prefix: str) -> str:
    return f"msg-{prefix}-{uuid.uuid4().hex[:12]}"


def _analyst_spec(*, historical: bool = False) -> AnalystSpec:
    return AnalystSpec(
        internal_key="market",
        name="Market Analyst",
        system_prompt="",
        historical=historical,
    )


def test_historical_analyst_rejects_date_mode_and_spec_switch():
    normal = _analyst_spec()
    assert is_historical_analyst({"trade_date": "2020-01-02"}, normal) is True
    assert (
        is_historical_analyst({"trade_date": "", "_historical_mode": True}, normal) is True
    )
    assert (
        is_historical_analyst({"trade_date": ""}, _analyst_spec(historical=True)) is True
    )
    assert is_historical_analyst({"trade_date": ""}, normal) is False


def test_event_sink_gate_and_completion_returns_pending_once():
    task_id = _task_id("gate")
    sink = EventSink(task_id=task_id)
    try:
        assert sink.try_enqueue_user_message("market", "未启动", "id-unstarted") is False

        sink.mark_running("market", accepts_messages=False)
        assert sink.try_enqueue_user_message("market", "普通节点", "id-normal") is False
        assert sink.mark_completed("market") == []

        sink.mark_running("market")
        assert sink.try_enqueue_user_message("market", "实时原文甲", "id-a") is True
        assert sink.try_enqueue_user_message("market", "实时原文乙", "id-b") is True
        returned = sink.mark_completed("market")
        assert isinstance(returned, list) and all(
            isinstance(msg, QueuedMessage) for msg in returned
        )
        assert [(msg.text, msg.message_id) for msg in returned] == [
            ("实时原文甲", "id-a"),
            ("实时原文乙", "id-b"),
        ]
        assert sink.mark_completed("market") == []
        assert sink.try_enqueue_user_message("market", "结束之后", "id-late") is False
        assert AgentMessageInbox(task_id, "market").drain_pending() == []
    finally:
        message_queues.clear_task(task_id)


def test_inbox_preserves_original_text_message_id_and_priority():
    task_id = _task_id("inbox")
    inbox = AgentMessageInbox(task_id, "market")
    try:
        message_queues.enqueue(task_id, "market", "旧签名")
        assert [(m.text, m.message_id, m.priority) for m in inbox.drain_pending()] == [
            ("旧签名", "", "next")
        ]

        message_queues.enqueue(task_id, "market", "优先原文", "now", "id-priority")
        assert [(m.text, m.message_id, m.priority) for m in inbox.drain_pending()] == [
            ("优先原文", "id-priority", "now")
        ]

        sink = EventSink(task_id=task_id)
        sink.mark_running("market")
        assert sink.try_enqueue_user_message("market", "注入前原文", "id-raw") is True
        raw = inbox.drain_pending()
        assert [(m.text, m.message_id) for m in raw] == [("注入前原文", "id-raw")]
        assert inbox.drain_pending() == []

        assert sink.try_enqueue_user_message("market", "包裹原文", "id-wrap") is True
        wrapped = inbox.drain()
        assert len(wrapped) == 1
        assert wrapped[0].content == wrap_user_message("包裹原文")
        assert "包裹原文" in wrapped[0].content
    finally:
        message_queues.clear_task(task_id)


def test_service_enqueue_gate_active_sink_and_release_cleanup():
    task_id = _task_id("service")
    sink = create_event_sink(task_id, server_loop=None)
    try:
        assert get_active_sink(task_id) is sink
        sink.mark_running("normal", accepts_messages=False)
        assert enqueue_user_message(task_id, "normal", "普通节点", "id-normal") is False

        sink.mark_running("market", accepts_messages=True)
        assert enqueue_user_message(task_id, "market", "实时消息", "id-live") is True
        assert (
            enqueue_user_message("missing-" + task_id, "market", "异任务", "id-other")
            is False
        )
        drained = AgentMessageInbox(task_id, "market").drain_pending()
        assert [(m.text, m.message_id) for m in drained] == [("实时消息", "id-live")]

        assert enqueue_user_message(task_id, "market", "残留消息", "id-left") is True
    finally:
        release_event_sink(task_id, server_loop=None)
        message_queues.clear_task(task_id)
    assert get_active_sink(task_id) is None
    assert AgentMessageInbox(task_id, "market").drain_pending() == []


async def test_generic_event_sink_keeps_default_batching():
    batches = []

    def _on_persist(batch):
        batches.append([ev.event_type for ev in batch])

    sink = EventSink(task_id=_task_id("batch"), on_persist=_on_persist)
    await sink.emit(
        "agent_start",
        agent_key="market",
        phase="analysts",
        name="Market Analyst",
        accepts_messages=True,
    )
    assert batches == []
    await sink.flush()
    assert batches == [["agent_start"]]


def test_tasks_and_agents_are_isolated():
    task_a = _task_id("iso-a")
    task_b = _task_id("iso-b")
    sink_a = EventSink(task_id=task_a)
    sink_b = EventSink(task_id=task_b)
    try:
        for sink in (sink_a, sink_b):
            sink.mark_running("market")
            sink.mark_running("news")
        assert sink_a.try_enqueue_user_message("market", "A-market", "a-m") is True
        assert sink_a.try_enqueue_user_message("news", "A-news", "a-n") is True
        assert sink_b.try_enqueue_user_message("market", "B-market", "b-m") is True

        drained_a_market = AgentMessageInbox(task_a, "market").drain_pending()
        assert [(m.text, m.message_id) for m in drained_a_market] == [("A-market", "a-m")]
        drained_a_news = AgentMessageInbox(task_a, "news").drain_pending()
        assert [(m.text, m.message_id) for m in drained_a_news] == [("A-news", "a-n")]
        drained_b_market = AgentMessageInbox(task_b, "market").drain_pending()
        assert [(m.text, m.message_id) for m in drained_b_market] == [
            ("B-market", "b-m")
        ]

        assert sink_a.mark_completed("market") == []
        assert sink_b.try_enqueue_user_message("market", "B-late", "b-late") is True
        drained_late = AgentMessageInbox(task_b, "market").drain_pending()
        assert [(m.text, m.message_id) for m in drained_late] == [("B-late", "b-late")]
    finally:
        message_queues.clear_task(task_a)
        message_queues.clear_task(task_b)


def _race_enqueue_and_complete(
    task_id: str, agent_key: str, text: str, message_id: str
) -> tuple[EventSink, bool, list[QueuedMessage]]:
    sink = EventSink(task_id=task_id)
    sink.mark_running(agent_key)
    barrier = threading.Barrier(2)

    def _enqueue() -> bool:
        barrier.wait(timeout=5)
        return sink.try_enqueue_user_message(agent_key, text, message_id)

    def _complete() -> list[QueuedMessage]:
        barrier.wait(timeout=5)
        return sink.mark_completed(agent_key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        enqueue_future = pool.submit(_enqueue)
        complete_future = pool.submit(_complete)
        queued = enqueue_future.result(timeout=10)
        completed = complete_future.result(timeout=10)
    return sink, queued, completed


def test_enqueue_vs_completion_race_is_reject_or_retrieve():
    task_id = _task_id("race")
    try:
        for round_no in range(20):
            text = f"竞争原文-{round_no}"
            message_id = f"race-{round_no}"
            sink, queued, completed = _race_enqueue_and_complete(
                task_id, "market", text, message_id
            )
            if queued:
                assert [(m.text, m.message_id) for m in completed] == [
                    (text, message_id)
                ]
            else:
                assert completed == []
            assert (
                sink.try_enqueue_user_message("market", "结束之后", f"late-{round_no}")
                is False
            )
            assert sink.mark_completed("market") == []
            assert message_queues.drain(task_id, "market") == []
    finally:
        message_queues.clear_task(task_id)


def _race_inbox_drain_and_complete(
    sink: EventSink, inbox: AgentMessageInbox, agent_key: str
) -> tuple[list[QueuedMessage], list[QueuedMessage]]:
    barrier = threading.Barrier(2)

    def _drain() -> list[QueuedMessage]:
        barrier.wait(timeout=5)
        return inbox.drain_pending()

    def _complete() -> list[QueuedMessage]:
        barrier.wait(timeout=5)
        return sink.mark_completed(agent_key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        drain_future = pool.submit(_drain)
        complete_future = pool.submit(_complete)
        return drain_future.result(timeout=10), complete_future.result(timeout=10)


def test_inbox_drain_vs_completion_delivers_exactly_once():
    task_id = _task_id("drain-race")
    sink = EventSink(task_id=task_id)
    inbox = AgentMessageInbox(task_id, "market")
    try:
        for round_no in range(20):
            message_id = f"deliver-{round_no}"
            sink.mark_running("market")
            assert sink.try_enqueue_user_message(
                "market", f"投递原文-{round_no}", message_id
            ) is True
            drained, completed = _race_inbox_drain_and_complete(sink, inbox, "market")
            assert [m.message_id for m in [*drained, *completed]] == [message_id]
            assert inbox.drain_pending() == []
            assert sink.mark_completed("market") == []
    finally:
        message_queues.clear_task(task_id)


def test_concurrent_enqueues_do_not_lose_or_cross_messages():
    task_ids = [_task_id("conc-a"), _task_id("conc-b")]
    agents = ("market", "news")
    routes = [(0, agents[0]), (0, agents[1]), (1, agents[0]), (1, agents[1])]
    sinks = {task_id: EventSink(task_id=task_id) for task_id in task_ids}
    for sink in sinks.values():
        for agent_key in agents:
            sink.mark_running(agent_key)
    per_route = 12
    barrier = threading.Barrier(len(routes))

    def _enqueue_route(route_index: int) -> list[bool]:
        task_index, agent_key = routes[route_index]
        sink = sinks[task_ids[task_index]]
        barrier.wait(timeout=5)
        return [
            sink.try_enqueue_user_message(
                agent_key, f"原文-{route_index}-{n}", f"id-{route_index}-{n}"
            )
            for n in range(per_route)
        ]

    try:
        with ThreadPoolExecutor(max_workers=len(routes)) as pool:
            futures = [
                pool.submit(_enqueue_route, route_index)
                for route_index in range(len(routes))
            ]
            outcomes = [future.result(timeout=10) for future in futures]
        assert all(all(batch) for batch in outcomes)

        seen_ids = set()
        for route_index, (task_index, agent_key) in enumerate(routes):
            returned = sinks[task_ids[task_index]].mark_completed(agent_key)
            assert [(m.text, m.message_id) for m in returned] == [
                (f"原文-{route_index}-{n}", f"id-{route_index}-{n}")
                for n in range(per_route)
            ]
            seen_ids.update(m.message_id for m in returned)
        assert len(seen_ids) == per_route * len(routes)
        for task_id in task_ids:
            for agent_key in agents:
                assert message_queues.drain(task_id, agent_key) == []
    finally:
        for task_id in task_ids:
            message_queues.clear_task(task_id)


def test_closed_database_loop_keeps_a_bounded_snapshot_until_release():
    """主循环关闭后不能跨循环写入，也不能把未确认写入的批次当作成功。"""
    task_id = _task_id("stopped-loop")
    server_loop = asyncio.new_event_loop()
    server_loop.close()
    sink = create_event_sink(task_id, server_loop=server_loop)

    async def emit_records():
        for index in range(PENDING_EVENTS_LIMIT + 3):
            await sink.emit("tool_result", "market", index=index)
        await sink.flush()

    try:
        asyncio.run(emit_records())
        pending = sink.pending_snapshot()
        assert [row["payload"]["index"] for row in pending] == list(range(3, PENDING_EVENTS_LIMIT + 3))
        assert all("created_at" not in row for row in pending)
    finally:
        release_event_sink(task_id, server_loop)
    assert get_active_sink(task_id) is None
