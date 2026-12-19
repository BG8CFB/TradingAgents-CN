"""原生 SDK 消息和事件的离线用量转换，不连接模型服务。"""

import asyncio

import pytest
from anthropic.types import (
    Message,
    MessageDeltaUsage,
    RawContentBlockDeltaEvent,
    RawContentBlockStartEvent,
    RawContentBlockStopEvent,
    RawMessageDeltaEvent,
    RawMessageStartEvent,
    RawMessageStopEvent,
    Usage as MessageUsage,
)
from anyio import ClosedResourceError, create_memory_object_stream
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from openai.types.completion_usage import CompletionUsage, PromptTokensDetails

from app.llm.core.types import StopReason, Usage
from app.llm.protocols.anthropic_client import AnthropicLLMClient
from app.llm.protocols.openai_client import OpenAILLMClient


@pytest.fixture
async def anthropic():
    """只调用消息转换方法，客户端不发请求。"""
    client = AnthropicLLMClient(api_key="", base_url="http://127.0.0.1", model="claude-sonnet-4-5")
    try:
        yield client
    finally:
        await client._client.close()


@pytest.fixture
async def openai():
    """只调用消息转换方法，客户端不发请求。"""
    client = OpenAILLMClient(api_key="", base_url="http://127.0.0.1", model="gpt-4o")
    try:
        yield client
    finally:
        await client._client.close()


def _message(usage, *, start=False):
    return Message(
        id="msg_usage",
        model="claude-sonnet-4-5",
        type="message",
        role="assistant",
        content=[] if start else [{"type": "text", "text": "hello"}],
        stop_reason=None if start else "end_turn",
        usage=usage,
    )


def _completion(usage):
    return ChatCompletion(
        id="chatcmpl-usage",
        created=0,
        model="gpt-4o",
        object="chat.completion",
        usage=usage,
        choices=[{"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
    )


async def _final_message(client, *events):
    """用本地通道逐条传递原生事件，验证生产转换器只在关闭后给出一次完整结果。"""
    send, receive = create_memory_object_stream(len(events))
    with send:
        for event in events:
            send.send_nowait(event)
    converted = [event async for event in client._stream_to_canonical(receive)]
    assert [event.type for event in converted] == ["text_delta", "message"]
    assert converted[0].text == "hello"
    final = converted[-1].response
    assert final is not None
    assert final.text() == "hello"
    assert final.stop_reason == StopReason.END_TURN
    assert send.statistics().open_receive_streams == 0
    return final


def test_default_cache_fields_zero():
    usage = Usage()
    assert usage.cache_creation_input_tokens == 0
    assert usage.cache_read_input_tokens == 0
    assert usage.total == 0


def test_anthropic_cache_fields_parsed(anthropic):
    api = MessageUsage(
        input_tokens=1000, output_tokens=50, cache_creation_input_tokens=200, cache_read_input_tokens=3000
    )
    resp = anthropic._response_to_canonical(_message(api))
    assert resp.usage.input_tokens == 4200
    assert resp.usage.cache_creation_input_tokens == 200
    assert resp.usage.cache_read_input_tokens == 3000
    assert resp.usage.total == 4250
    assert api.input_tokens == 1000


def test_anthropic_cache_fields_default_zero(anthropic):
    resp = anthropic._response_to_canonical(_message(MessageUsage(input_tokens=100, output_tokens=50)))
    assert resp.usage == Usage(input_tokens=100, output_tokens=50)


@pytest.mark.parametrize(
    "usage, expected",
    [
        (
            CompletionUsage(
                prompt_tokens=5000,
                completion_tokens=50,
                total_tokens=5050,
                prompt_tokens_details=PromptTokensDetails(cached_tokens=4000),
            ),
            Usage(input_tokens=5000, output_tokens=50, cache_read_input_tokens=4000),
        ),
        (
            CompletionUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
            Usage(input_tokens=100, output_tokens=50),
        ),
        (None, Usage()),
    ],
)
async def test_openai_chats_and_final_usage_chunk(openai, usage, expected):
    resp = openai._response_to_canonical(_completion(usage))
    assert resp.usage == expected
    header = dict(id="chatcmpl-usage", created=0, model="gpt-4o", object="chat.completion.chunk")
    text = ChatCompletionChunk(**header, choices=[{"index": 0, "delta": {"content": "hello"}, "finish_reason": "stop"}])
    # include_usage 的末块没有 choices；缺报用量的网关可能直接结束。
    chunks = [text]
    if usage is not None:
        chunks.append(ChatCompletionChunk(**header, choices=[], usage=usage))
    final = await _final_message(openai, *chunks)
    assert final.usage == expected
    assert final.text() == resp.text() == "hello"


@pytest.mark.parametrize(
    "update, expected",
    [
        (MessageDeltaUsage(output_tokens=64), Usage(2900, 64, 100, 2000)),
        (
            MessageDeltaUsage(input_tokens=825, output_tokens=64, cache_read_input_tokens=2100),
            Usage(3025, 64, 100, 2100),
        ),
        (MessageDeltaUsage(output_tokens=0, cache_creation_input_tokens=0), Usage(2800, 0, 0, 2000)),
    ],
)
async def test_anthropic_stream_cumulative_usage(anthropic, update, expected):
    initial = MessageUsage(
        input_tokens=800, output_tokens=1, cache_creation_input_tokens=100, cache_read_input_tokens=2000
    )
    final = await _final_message(
        anthropic,
        RawMessageStartEvent(type="message_start", message=_message(initial, start=True)),
        RawContentBlockStartEvent(type="content_block_start", index=0, content_block={"type": "text", "text": ""}),
        RawContentBlockDeltaEvent(type="content_block_delta", index=0, delta={"type": "text_delta", "text": "hello"}),
        RawContentBlockStopEvent(type="content_block_stop", index=0),
        RawMessageDeltaEvent(type="message_delta", delta={}, usage=MessageDeltaUsage(output_tokens=8)),
        RawMessageDeltaEvent(type="message_delta", delta={"stop_reason": "end_turn"}, usage=update),
        RawMessageStopEvent(type="message_stop"),
    )
    assert final.usage == expected
    assert final.usage.total == expected.input_tokens + expected.output_tokens


@pytest.fixture(params=["anthropic", "openai"])
def stream_client(request):
    """在事件循环启动前选定协议客户端。"""
    return request.getfixturevalue(request.param)


async def test_stream_cancellation_releases_reader(stream_client):
    send, receive = create_memory_object_stream()
    with send:
        pending = asyncio.create_task(anext(stream_client._stream_to_canonical(receive)))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert send.statistics().open_receive_streams == 0


async def test_closed_stream_fails_without_final_message(stream_client):
    """读取异常必须传回调用方，不能把中断当成正常结束。"""
    send, receive = create_memory_object_stream()
    with send:
        receive.close()
        with pytest.raises(ClosedResourceError):
            await anext(stream_client._stream_to_canonical(receive))
