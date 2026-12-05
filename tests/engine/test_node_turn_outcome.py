"""run_node_turn 停止原因透传与空响应占位文案的守卫测试。

真实代码路径：手写 BaseLLMClient 真实子类（项目既有的 RecordingLLM 模式，
非 mock 库）驱动 invoker.run_node_turn → run_conversation 完整会话循环。
占位文案必须反映真实停止原因（max_turns / end_turn …），且不含内部配置数值。
"""

import pytest

from app.engine.orchestrator.invoker import NodeTurnOutcome, empty_response_reason, run_node_turn
from app.llm.core.base import BaseLLMClient, StreamEvent
from app.llm.core.types import ChatResponse, Message, Role, StopReason, TextBlock, ToolUseBlock


class _LoopForeverLLM(BaseLLMClient):
    """带工具时每轮发起一个不存在的工具调用（耗尽 max_turns）；无工具时返回空正文。"""

    protocol = "openai"

    def __init__(self):
        self.model = "loop-model"
        self.calls = 0

    async def chat_stream(self, messages, *, system=None, tools=None, **kwargs):
        self.calls += 1
        if tools:
            content = [ToolUseBlock(id=f"c{self.calls}", name="loop_forever", input={})]
            stop = StopReason.TOOL_USE
        else:
            content = [TextBlock(text="")]
            stop = StopReason.END_TURN
        resp = ChatResponse(message=Message(role=Role.ASSISTANT, content=content), stop_reason=stop)
        yield StreamEvent("message", response=resp)

    async def chat(self, messages, *, system=None, **kwargs):
        raise NotImplementedError

    async def count_tokens(self, messages):
        return 1


class _EmptyResponseLLM(BaseLLMClient):
    """每轮都返回空正文（自然结束）。"""

    protocol = "openai"

    def __init__(self):
        self.model = "empty-model"

    async def chat_stream(self, messages, *, system=None, tools=None, **kwargs):
        resp = ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text="")]),
            stop_reason=StopReason.END_TURN,
        )
        yield StreamEvent("message", response=resp)

    async def chat(self, messages, *, system=None, **kwargs):
        raise NotImplementedError

    async def count_tokens(self, messages):
        return 1


class TestEmptyResponseReason:
    def test_known_reasons_mapped(self):
        assert empty_response_reason("max_turns") == "工具调用轮数达到上限"
        assert empty_response_reason("max_tokens") == "输出长度达到上限被截断"
        assert empty_response_reason("context_window_exceeded") == "上下文长度超出模型上限"

    def test_unknown_and_empty_fall_back(self):
        assert empty_response_reason("stop_sequence") == "模型未返回正文内容"
        assert empty_response_reason("") == "模型未返回正文内容"

    def test_no_internal_config_values_leak(self):
        """占位原因不得携带内部参数值（轮数/窗口等配置数字）。"""
        for reason in ("max_turns", "max_tokens", "context_window_exceeded", "other"):
            text = empty_response_reason(reason)
            assert not any(ch.isdigit() for ch in text), text


@pytest.mark.asyncio
async def test_run_node_turn_exposes_max_turns_stop_reason():
    """工具循环耗尽的会话：outcome.stop_reason=max_turns，content 为空（降级）。"""
    outcome = await run_node_turn(
        _LoopForeverLLM(),
        [],
        "请分析",
        system="你是分析师",
        node_type="analyst",
    )
    assert isinstance(outcome, NodeTurnOutcome)
    assert outcome.stop_reason == "max_turns"
    assert outcome.content == ""
    assert outcome.source == "fallback_text"
    # 占位文案使用真实停止原因，而非一律「LLM 返回空响应」
    assert empty_response_reason(outcome.stop_reason) == "工具调用轮数达到上限"


@pytest.mark.asyncio
async def test_run_node_turn_exposes_end_turn_stop_reason():
    outcome = await run_node_turn(
        _EmptyResponseLLM(),
        [],
        "请分析",
        system="你是分析师",
        node_type="analyst",
    )
    assert outcome.stop_reason == "end_turn"
    assert outcome.content == ""
    assert empty_response_reason(outcome.stop_reason) == "模型未返回正文内容"
