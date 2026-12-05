"""tool 消息顺序约束的守卫测试。

OpenAI 协议要求每个 `assistant.tool_calls` 之后**紧邻**应答它的 `tool` 消息：

    An assistant message with 'tool_calls' must be followed by tool messages
    responding to each tool_call_id

历史里的典型形态是 `assistant(tool_calls) → user(tool_result) → assistant(文本)`：
工具结果挂在 user 消息上、需要重排产出，而 assistant 文本若先落盘就会插进
tool_calls 与其结果之间，导致整轮请求被拒。本测试锁定该顺序不被破坏。
"""

from __future__ import annotations

from app.llm.core.types import (
    Message,
    Role,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from app.llm.protocols.openai_client import OpenAILLMClient


def _client() -> OpenAILLMClient:
    return OpenAILLMClient(api_key="test-key", base_url="http://127.0.0.1:9/v1", model="m")


def _assert_tool_order(out):
    """每个 assistant.tool_calls 的 id 都必须被紧随其后的 tool 消息应答。"""
    pending: set = set()
    for m in out:
        if m["role"] == "tool":
            assert m.get("tool_call_id") in pending, f"tool 消息无对应 tool_call: {m}"
            pending.discard(m["tool_call_id"])
        else:
            assert not pending, f"tool_calls 之后未紧跟 tool 消息，缺 {pending}"
            if m["role"] == "assistant":
                pending = {c["id"] for c in (m.get("tool_calls") or [])}
    assert not pending, f"结尾仍有未应答的 tool_calls: {pending}"


def test_assistant_text_after_tool_loop_does_not_break_ordering():
    """工具循环后模型直接给结论（最常见形态）时，tool 结果不得被挤到最后。"""
    hist = [
        Message(role=Role.USER, content="查一下"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c1", name="t1", input={})]),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="c1", content="v1")]),
        Message(role=Role.ASSISTANT, content=[TextBlock(text="结论")]),
    ]
    out = _client()._to_api_messages(hist, None)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "assistant"], out
    _assert_tool_order(out)


def test_multi_round_tool_loop_keeps_each_call_answered():
    hist = [
        Message(role=Role.USER, content="开始"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c1", name="t1", input={})]),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="c1", content="v1")]),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c2", name="t2", input={})]),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="c2", content="v2")]),
        Message(role=Role.ASSISTANT, content=[TextBlock(text="结论")]),
    ]
    out = _client()._to_api_messages(hist, None)
    _assert_tool_order(out)


def test_serial_rounds_not_merged_into_one_assistant():
    """串行多轮工具调用不得并成一条 assistant：c1 的结果落地之后才出现 c2。

    修复前输出 `assistant(tool_calls=[c1,c2])`——历史被改写成「看到 c1 结果
    之前就同时发起了 c1、c2」，后端复用 tool_call id 时同一条消息里出现重复 id。
    """
    hist = [
        Message(role=Role.USER, content="开始"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c1", name="t1", input={})]),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="c1", content="v1")]),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c2", name="t2", input={})]),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="c2", content="v2")]),
        Message(role=Role.ASSISTANT, content=[TextBlock(text="结论")]),
    ]
    out = _client()._to_api_messages(hist, None)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "assistant", "tool", "assistant"], out
    # 每条 assistant 只携带自己那一轮的 tool_call
    calls_per_assistant = [
        [c["id"] for c in (m.get("tool_calls") or [])] for m in out if m["role"] == "assistant"
    ]
    assert calls_per_assistant == [["c1"], ["c2"], []], calls_per_assistant


def test_orphan_tool_use_repaired_before_send():
    """孤儿 tool_use（无对应结果）经 ensure_pairing 补合成 error 结果，载荷不再被 API 拒收。"""
    hist = [
        Message(role=Role.USER, content="查一下"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c9", name="t9", input={})]),
        # 没有对应 tool_result（会话被截断的形态）
    ]
    out = _client()._to_api_messages(hist, None)
    _assert_tool_order(out)
    tool_msgs = [m for m in out if m["role"] == "tool"]
    assert len(tool_msgs) == 1 and tool_msgs[0]["tool_call_id"] == "c9"


def test_orphan_tool_use_mid_history_result_inserted_in_place():
    """孤儿 tool_use 后面还有消息（外部注入的历史形态）。

    合成的 tool_result 必须插在孤儿所在消息之后：追加到末尾会产出
    `assistant[c9] → user(文本) → … → tool(c9)`，工具结果与它的调用被
    后续消息隔开，OpenAI 与 Anthropic 载荷都会被 400 拒收。
    """
    from app.llm.tools.pairing import ensure_pairing

    hist = [
        Message(role=Role.USER, content="查一下"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c9", name="t9", input={})]),
        Message(role=Role.USER, content="补充一下条件"),
        Message(role=Role.ASSISTANT, content=[TextBlock(text="结论")]),
    ]
    fixed = ensure_pairing(hist)
    assert len(fixed) == 5
    # 位置：合成结果紧跟孤儿所在消息（索引 2），先于其后的任何消息
    synth = fixed[2]
    assert synth.role == Role.USER
    blocks = synth.blocks()
    assert len(blocks) == 1 and blocks[0].tool_use_id == "c9" and blocks[0].is_error
    assert fixed[3].content == "补充一下条件"

    # 协议载荷：tool 消息紧随 assistant(c9)，先于其后的 user 文本
    out = _client()._to_api_messages(hist, None)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "user", "assistant"], out
    _assert_tool_order(out)


def test_stale_tool_result_dropped_before_send():
    """无主 tool_result（对应调用不存在）被剔除，不产出悬空 tool 消息。"""
    hist = [
        Message(role=Role.USER, content="开始"),
        Message(role=Role.USER, content=[ToolResultBlock(tool_use_id="ghost", content="v")]),
    ]
    out = _client()._to_api_messages(hist, None)
    _assert_tool_order(out)
    assert not [m for m in out if m["role"] == "tool"]


def test_user_text_message_still_flushes_before_text():
    """回归：user 文本分支原有的冲刷行为不得被破坏。"""
    hist = [
        Message(role=Role.USER, content="开始"),
        Message(role=Role.ASSISTANT, content=[ToolUseBlock(id="c1", name="t1", input={})]),
        Message(
            role=Role.USER,
            content=[ToolResultBlock(tool_use_id="c1", content="v1"), TextBlock(text="继续")],
        ),
    ]
    out = _client()._to_api_messages(hist, None)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "user"], out
    _assert_tool_order(out)
