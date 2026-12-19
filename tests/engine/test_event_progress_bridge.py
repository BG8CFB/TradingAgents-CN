"""进度经实时和结构化回调传递，只有可回放事件持久化。"""

import asyncio
import inspect
from uuid import uuid4

import pytest

from app.llm.events import EventSink
from app.services.analysis_events import load_events, persist_events


@pytest.mark.asyncio
async def test_progress_forwards_structured_payload(isolated_mongo_db):
    """两个独立队列接收进度与实时事件，回放从当前独立 MongoDB 读取。"""
    task_id = uuid4().hex
    progress = asyncio.Queue()
    realtime = asyncio.Queue()

    async def persist(batch):
        return await persist_events([event.to_dict() for event in batch])

    sink = EventSink(task_id=task_id, on_event=realtime.put, on_persist=persist, on_progress=progress.put)
    await sink.emit(
        "progress", agent_key="market", phase="analysts",
        completed=1, total=8, percent=5, step_text="📈 市场分析师",
    )
    await sink.emit("agent_start", agent_key="market", phase="analysts", name="市场分析师")
    await sink.flush()

    assert progress.get_nowait() == {"completed": 1, "total": 8, "percent": 5, "step_text": "📈 市场分析师"}
    assert progress.empty()
    assert [realtime.get_nowait().event_type for _ in range(2)] == ["progress", "agent_start"]
    assert realtime.empty()
    assert [event["event_type"] for event in await load_events(task_id)] == ["agent_start"]


def test_pipeline_wraps_bare_callback_into_sink():
    """保留管道的独立进度回调、事件汇聚点与进度范围入口。"""
    from app.engine.orchestrator.pipeline import run_pipeline

    sig = inspect.signature(run_pipeline)
    assert "progress_callback" in sig.parameters
    assert "event_sink" in sig.parameters
    assert "progress_range" in sig.parameters
