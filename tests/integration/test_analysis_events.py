"""analysis_events 集成测试（真实 MongoDB，无 mock）

覆盖：事件落库/回放读取（分页与过滤）、活动 sink 注册表的 running 校验
（WS 上行 user_message 的门禁）、release 清理。
"""

import asyncio
import uuid

import pytest

from app.services.analysis_events import (
    EVENTS_COLLECTION,
    create_event_sink,
    persist_events,
    enqueue_user_message,
    get_active_sink,
    is_agent_running,
    lifecycle_snapshot,
    pending_snapshot,
    load_events,
    release_event_sink,
    running_agents,
)


def _mk_event(task_id: str, seq: int, agent_key: str, event_type: str):
    return {
        "task_id": task_id,
        "seq": seq,
        "ts": 1700000000.0 + seq,
        "phase": "analysts",
        "agent_key": agent_key,
        "event_type": event_type,
        "payload": {"n": seq},
    }


@pytest.fixture(autouse=True)
async def _real_mongo(mongodb_available):
    """每用例重建真实 MongoDB 客户端（motor 客户端绑定事件循环，
    pytest-asyncio 每用例新循环，必须重新初始化避免跨循环游标错误）"""
    import app.core.database as db_mod
    from app.core.database import close_database, init_database

    await init_database()
    yield
    await close_database()
    db_mod.mongo_db = None
    db_mod.mongo_client = None


@pytest.mark.requires_db
class TestAnalysisEventsMongo:
    async def test_persist_and_load_roundtrip(self):
        from app.core.database import get_mongo_db

        task_id = f"evt-it-{uuid.uuid4().hex[:8]}"
        db = get_mongo_db()
        try:
            from app.services.analysis_events import persist_events

            await persist_events([
                _mk_event(task_id, 1, "Market Analyst", "agent_start"),
                _mk_event(task_id, 2, "Market Analyst", "tool_call"),
                _mk_event(task_id, 3, "News Analyst", "agent_start"),
            ])

            events = await load_events(task_id)
            assert [e["seq"] for e in events] == [1, 2, 3]

            # 按 agent 过滤
            only_news = await load_events(task_id, agent_key="News Analyst")
            assert len(only_news) == 1 and only_news[0]["seq"] == 3

            # 增量拉取
            tail = await load_events(task_id, after_seq=2)
            assert [e["seq"] for e in tail] == [3]
        finally:
            await db[EVENTS_COLLECTION].delete_many({"task_id": task_id})

    async def test_load_empty_task(self):
        # 与上一用例合并断言：motor 客户端绑定首个事件循环，
        # pytest-asyncio 每用例新循环会导致跨循环游标报错
        events = await load_events(f"no-such-{uuid.uuid4().hex[:8]}")
        assert events == []
        # 清理本用例数据（同循环内完成）
        from app.core.database import get_mongo_db

        task_id = f"evt-empty-{uuid.uuid4().hex[:8]}"
        await persist_events([_mk_event(task_id, 1, "X", "agent_start")])
        assert len(await load_events(task_id)) == 1
        await get_mongo_db()[EVENTS_COLLECTION].delete_many({"task_id": task_id})


@pytest.mark.requires_db
class TestActiveSinkRegistry:
    def test_running_gate_and_release(self):
        task_id = f"evt-sink-{uuid.uuid4().hex[:8]}"
        sink = create_event_sink(task_id, server_loop=None)
        try:
            assert get_active_sink(task_id) is sink

            sink.mark_running("Market Analyst")
            assert is_agent_running(task_id, "Market Analyst")
            assert running_agents(task_id) == ["Market Analyst"]

            # running 的 agent 可入队
            assert enqueue_user_message(task_id, "Market Analyst", "请关注资金面") is True
            from app.llm.message_queue import message_queues

            msgs = message_queues.drain(task_id, "Market Analyst")
            assert len(msgs) == 1 and msgs[0].text == "请关注资金面"

            sink.mark_completed("Market Analyst")
            assert not is_agent_running(task_id, "Market Analyst")
            # 完成后拒绝入队（用户消息门禁核心约束）
            assert enqueue_user_message(task_id, "Market Analyst", "late") is False
        finally:
            release_event_sink(task_id, server_loop=None)

        assert get_active_sink(task_id) is None
        assert running_agents(task_id) == []


@pytest.mark.requires_db
async def test_service_lifecycle_snapshot_and_immediate_real_persistence():
    from app.core.database import get_mongo_db

    task_id = f"msg-lifecycle-{uuid.uuid4().hex[:12]}"
    real_mongo_db = get_mongo_db()
    loop = asyncio.get_running_loop()
    assert lifecycle_snapshot(task_id) == []
    sink = create_event_sink(task_id, server_loop=loop)
    try:
        assert lifecycle_snapshot(task_id) == []

        sink.mark_running("market", accepts_messages=True)
        await sink.emit(
            "agent_start",
            agent_key="market",
            phase="analysts",
            name="Market Analyst",
            accepts_messages=True,
            internal_note="不应进入快照",
        )
        start_events = await load_events(task_id)
        assert [e["event_type"] for e in start_events] == ["agent_start"]
        assert start_events[0]["payload"]["internal_note"] == "不应进入快照"

        sink.mark_running("news", accepts_messages=False)
        await sink.emit(
            "agent_start",
            agent_key="news",
            phase="analysts",
            name="News Analyst",
            accepts_messages=False,
            internal_note="news-secret",
        )
        assert len(await load_events(task_id)) == 2

        snapshot = lifecycle_snapshot(task_id)
        by_agent = {entry["agent_key"]: entry for entry in snapshot}
        assert set(by_agent) == {"market", "news"}
        assert set(by_agent["market"]) == {
            "task_id",
            "seq",
            "ts",
            "agent_key",
            "phase",
            "event_type",
            "payload",
        }
        assert by_agent["market"]["task_id"] == task_id
        assert by_agent["market"]["event_type"] == "agent_start"
        assert by_agent["market"]["payload"] == {
            "name": "Market Analyst",
            "accepts_messages": True,
        }
        assert by_agent["news"]["payload"] == {
            "name": "News Analyst",
            "accepts_messages": False,
        }
        assert "不应进入快照" not in repr(snapshot)
        assert "news-secret" not in repr(snapshot)

        market_seq = by_agent["market"]["seq"]
        by_agent["market"]["payload"]["name"] = "被篡改"
        by_agent["market"]["seq"] = -1
        by_agent["market"]["task_id"] = "tampered"
        fresh = {entry["agent_key"]: entry for entry in lifecycle_snapshot(task_id)}
        assert fresh["market"]["payload"]["name"] == "Market Analyst"
        assert fresh["market"]["seq"] == market_seq
        assert fresh["market"]["task_id"] == task_id

        sink.mark_completed("market")
        await sink.emit(
            "agent_end",
            agent_key="market",
            phase="analysts",
            duration_ms=321,
            internal_note="end-secret",
        )
        events = await load_events(task_id)
        assert [e["event_type"] for e in events] == [
            "agent_start",
            "agent_start",
            "agent_end",
        ]
        assert events[2]["payload"]["duration_ms"] == 321
        final_snapshot = {
            entry["agent_key"]: entry for entry in lifecycle_snapshot(task_id)
        }
        assert final_snapshot["market"]["event_type"] == "agent_end"
        assert final_snapshot["market"]["payload"] == {
            "name": "Market Analyst",
            "accepts_messages": False,
        }
        assert final_snapshot["news"]["event_type"] == "agent_start"
        assert final_snapshot["news"]["payload"]["accepts_messages"] is False
        assert "duration_ms" not in final_snapshot["market"]["payload"]
        assert "end-secret" not in repr(final_snapshot)
        assert enqueue_user_message(task_id, "market", "迟到", "late") is False
        assert enqueue_user_message(task_id, "news", "普通节点", "normal") is False
    finally:
        await asyncio.to_thread(release_event_sink, task_id, loop)
        await real_mongo_db[EVENTS_COLLECTION].delete_many({"task_id": task_id})
    assert lifecycle_snapshot(task_id) == []
    assert get_active_sink(task_id) is None
    assert enqueue_user_message(task_id, "news", "释放后", "after-release") is False


@pytest.mark.requires_db
async def test_worker_pending_snapshot_and_flush_with_live_server_loop():
    """分析线程须在真实主循环落库，未持久化的非流式帧可在重连期间恢复。"""
    from app.core.database import get_mongo_db

    task_id = f"msg-worker-{uuid.uuid4().hex}"
    loop = asyncio.get_running_loop()
    sink = create_event_sink(task_id, server_loop=loop)
    db = get_mongo_db()

    async def produce():
        sink.mark_running("market", accepts_messages=True)
        await sink.emit("agent_start", "market", name="市场技术", accepts_messages=True)
        await sink.emit("text_delta", "market", text="这段属于实时流")
        await sink.emit("thinking_delta", "market", text="即时片段")
        await sink.emit("progress", "market", percent=10)
        await sink.emit("tool_call", "market", name="daily_quotes")
        await sink.emit("tool_result", "market", name="daily_quotes", content="收盘价")

    try:
        await asyncio.to_thread(asyncio.run, produce())
        assert [e["seq"] for e in await load_events(task_id)] == [1]
        snapshot = pending_snapshot(task_id)
        assert [e["seq"] for e in snapshot] == [5, 6]
        assert all("created_at" not in e for e in snapshot)
        assert pending_snapshot(f"{task_id}-other") == []
        snapshot[0]["payload"]["name"] = "客户端改动"
        assert pending_snapshot(task_id)[0]["payload"]["name"] == "daily_quotes"
        await asyncio.to_thread(
            asyncio.run, sink.emit("user_message_injected", "market", message_id="id1", text="核对日期")
        )
        assert [e["seq"] for e in await load_events(task_id)] == [1, 5, 6, 7]
        assert not pending_snapshot(task_id)
        await asyncio.to_thread(asyncio.run, sink.emit("llm_request", "market", messages=5))
        await asyncio.to_thread(release_event_sink, task_id, loop)
        assert get_active_sink(task_id) is None
        assert not sink.try_enqueue_user_message("market", "收尾中")
        assert pending_snapshot(task_id) == []
        rows = await load_events(task_id, after_seq=1)
        assert [e["seq"] for e in rows] == [5, 6, 7, 8]
        assert rows[0]["payload"]["name"] == "daily_quotes"
    finally:
        if get_active_sink(task_id) is sink:
            await asyncio.to_thread(release_event_sink, task_id, loop)
        await db[EVENTS_COLLECTION].delete_many({"task_id": task_id})


@pytest.mark.requires_db
async def test_release_reports_a_message_left_in_queue_without_persisting_its_text():
    """任务在节点的结束通知之前退出，仍应能按消息编号查询最终状态。"""
    from app.core.database import get_mongo_db

    task_id = f"msg-exit-{uuid.uuid4().hex}"
    loop = asyncio.get_running_loop()
    sink = create_event_sink(task_id, server_loop=loop)
    try:
        sink.mark_running("market")
        await sink.emit("agent_start", "market", accepts_messages=True)
        assert enqueue_user_message(task_id, "market", "不应回放的内容", "left-at-exit")
        await asyncio.to_thread(release_event_sink, task_id, loop)
        assert not enqueue_user_message(task_id, "market", "迟到", "late")
        assert get_active_sink(task_id) is None
        dropped = await load_events(task_id, event_type="user_message_dropped")
        assert len(dropped) == 1
        assert dropped[0]["agent_key"] == "market"
        payload = dropped[0]["payload"]
        assert set(payload) == {"message_id", "reason"}
        assert payload["message_id"] == "left-at-exit"
        assert "未加入" in payload["reason"]
        assert "不应回放的内容" not in str(dropped)
    finally:
        if get_active_sink(task_id) is sink:
            await asyncio.to_thread(release_event_sink, task_id, loop)
        await get_mongo_db()[EVENTS_COLLECTION].delete_many({"task_id": task_id})
