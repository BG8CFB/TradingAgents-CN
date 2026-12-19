"""真实批算从并发调度到模型消息及 MongoDB 事件回放的逐项状态。"""

import uuid
from dataclasses import replace

import pytest

from app.engine.tools.builtin.calc import calc_batch, calc_tool_defs
from app.llm import runner
from app.llm.core.types import Message, Role, ToolUseBlock
from app.llm.events import TOOL_RESULT_MAX_CHARS, EventSink
from app.llm.protocols.anthropic_client import AnthropicLLMClient
from app.llm.protocols.openai_client import OpenAILLMClient
from app.llm.tools.registry import ToolRegistry
from app.llm.tools.result_budget import apply_result_budget
from app.services.analysis_events import EVENTS_COLLECTION, load_events, persist_events
from tests.data import conftest as data_fixtures

real_mongo_db = data_fixtures.real_mongo_db

_MA = {"id": "MA", "op": "moving_average", "args": {"prices": "10,11,12", "window": 3}}
_DEA = {"id": "DEA_1027", "op": "ema", "args": {"prices": "1,2,3,4,5,6,7,8", "window": 9}}


def _batch(tool_id, tasks):
    return ToolUseBlock(id=tool_id, name="calc_batch", input={"tasks": tasks})


@pytest.mark.parametrize("registered", [False, True])
async def test_same_turn_statuses_and_protocol_messages(registered):
    """注册表与分析师直接传入的工具走相同通路，两个协议均只带规定字段。"""
    defs = {tool.name: tool for tool in calc_tool_defs()}
    registry = ToolRegistry()
    if registered:
        registry.extend(list(defs.values()))
    uses = [
        _batch("ok", [_MA]), _batch("mixed", [_MA, _DEA]), _batch("failed", [_DEA]),
        _batch("invalid", []),
        ToolUseBlock(id="single", name="calc_expression", input={"expression": "1/0"}),
        ToolUseBlock(id="note", name="calc_expression", input={"expression": "2 # [注释] 错误：样本不足"}),
    ]
    events = []
    sink = EventSink(on_event=events.append)
    outputs = await runner._execute_partitioned(
        registry, uses, {name: tool.is_concurrency_safe for name, tool in defs.items()},
        extra_defs=None if registered else defs, emit=sink.emit,
    )
    payloads = {event.payload["tool_use_id"]: event.payload for event in events if event.event_type == "tool_result"}
    assert set(payloads) == {use.id for use in uses}
    assert payloads["mixed"].get("partial") is True
    assert all("partial" not in payloads[key] for key in ("ok", "failed", "invalid", "single", "note"))
    assert [payloads[use.id]["is_error"] for use in uses] == [False, False, True, True, True, False]
    assert "failed_count" not in payloads["single"] and "total_count" not in payloads["single"]
    assert "[注释] 错误：样本不足 = 2.0000" in outputs[-1]
    for use, output, counts in zip(uses, outputs, [(0, 1), (1, 2), (1, 1)]):
        event = payloads[use.id]
        assert (event["failed_count"], event["total_count"]) == counts
        assert (output.failed_count, output.total_count) == counts
        assert output == event["output"] == calc_batch(use.input["tasks"])

    blocks = [runner._tool_result_block(use.id, out) for use, out in zip(uses, outputs)]
    assert [block.is_error for block in blocks] == [False, False, True, True, True, False]
    assert [block.partial for block in blocks] == [False, True, False, False, False, False]
    assert [(b.failed_count, b.total_count) for b in blocks[:3]] == [(0, 1), (1, 2), (1, 1)]
    assert "部分失败" in blocks[1].content and "仅修正失败项" in blocks[1].content
    assert blocks[1].content.endswith(outputs[1])
    assert blocks[0].content == outputs[0] and blocks[2].content == outputs[2]
    terminal = replace(defs["calc_batch"], stop_on_success=True)
    assert runner._terminal_tool_succeeded([terminal], uses[:1], blocks[:1])
    assert not runner._terminal_tool_succeeded([terminal], uses[1:], blocks[1:])

    messages = [Message(Role.ASSISTANT, uses), Message(Role.USER, blocks)]
    # 转换器只读消息，不创建 SDK 会话或请求模型。
    openai = OpenAILLMClient._to_api_messages(None, messages, system=None)
    anthropic = AnthropicLLMClient._to_api_messages(None, messages)
    assert openai[1:] == [
        {"role": "tool", "tool_call_id": block.tool_use_id, "content": block.content}
        for block in blocks
    ]
    assert anthropic[-1]["content"] == [
        {"type": "tool_result", "tool_use_id": block.tool_use_id, "content": block.content, "is_error": block.is_error}
        for block in blocks
    ]


@pytest.mark.requires_db
async def test_event_preview_preserves_failure_beyond_cutoff_and_replays(real_mongo_db):
    """失败项在事件预览之外，模型仍收到全文，实时和落库事件都保留计数。"""
    task_id = f"batch-score-{uuid.uuid4().hex}"
    registry = ToolRegistry()
    registry.extend(calc_tool_defs())
    tasks = [{**_MA, "id": "M" * TOOL_RESULT_MAX_CHARS}, _DEA]
    full = calc_batch(tasks)
    budgeted = apply_result_budget("calc_batch", full, max_chars=16)
    assert budgeted == full and "样本不足" in budgeted

    async def persist(batch):
        return await persist_events([event.to_dict() for event in batch])

    live = []
    sink = EventSink(task_id=task_id, on_event=live.append, on_persist=persist)
    try:
        uses = [_batch("ok", [_MA]), _batch("long", tasks), _batch("failed", [_DEA])]
        outputs = await runner._execute_partitioned(registry, uses, {"calc_batch": True}, task_id=task_id, emit=sink.emit)
        await sink.flush()
        saved = await load_events(task_id, event_type="tool_result")
        assert len(saved) == 3
        assert [item["payload"] for item in saved] == [event.payload for event in live if event.event_type == "tool_result"]
        results = {item["payload"]["tool_use_id"]: item["payload"] for item in saved}
        assert results["ok"]["is_error"] is False and "partial" not in results["ok"]
        assert results["failed"]["is_error"] is True and "partial" not in results["failed"]
        payload = results["long"]
        assert payload["output"] == full[:TOOL_RESULT_MAX_CHARS]
        assert "样本不足" not in payload["output"]
        assert payload.get("partial") is True and payload["is_error"] is False
        assert (payload["failed_count"], payload["total_count"]) == (1, 2)
        assert (budgeted.failed_count, budgeted.total_count) == (1, 2)
        assert runner._tool_result_block("long", outputs[1]).content.endswith(full)
    finally:
        await real_mongo_db[EVENTS_COLLECTION].delete_many({"task_id": task_id})
