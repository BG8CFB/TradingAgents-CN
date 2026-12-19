"""SDK 消息经 runner 记账到独立 MongoDB。成功响应的实网请求另行验收。"""

import asyncio

import pytest
from anthropic.types import Message as AnthropicMessage
from anthropic.types import Usage as AnthropicUsage
from openai import APIConnectionError
from openai.types.chat import ChatCompletion
from openai.types.completion_usage import CompletionUsage, PromptTokensDetails

from app.engine.orchestrator.invoker import run_agent_turn
from app.llm import runner
from app.llm.core.errors import LLMError
from app.llm.core.types import Message, Role
from app.llm.protocols.anthropic_client import AnthropicLLMClient
from app.llm.protocols.openai_client import OpenAILLMClient
from app.llm.providers import EngineClientBundle
from app.services.token_usage_recorder import TokenUsageRecorder


@pytest.fixture
def ledger(isolated_mongo_db):
    """与应用启动使用相同的注入入口，后台写入由当前测试循环调度。"""
    previous = runner._usage_recorder
    recorder = TokenUsageRecorder()
    runner.set_usage_recorder(recorder.record)
    try:
        yield isolated_mongo_db.token_usage
    finally:
        runner.set_usage_recorder(previous)


@pytest.fixture
async def openai():
    """真实协议客户端只用于本地转换和关闭后的断路检查。"""
    client = OpenAILLMClient(api_key="", base_url="http://127.0.0.1", model="configured-model")
    try:
        yield client
    finally:
        await client._client.close()


def _completion():
    return ChatCompletion(
        id="chatcmpl-usage",
        created=0,
        model="test-model",
        object="chat.completion",
        choices=[{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        usage=CompletionUsage(
            prompt_tokens=120,
            completion_tokens=30,
            total_tokens=150,
            prompt_tokens_details=PromptTokensDetails(cached_tokens=80),
        ),
    )


async def _record(result, client, response, **context):
    # 两次取任务集合之间没有 await，只等待本次同步入口新调度的写入，不靠固定延时猜测完成。
    before = asyncio.all_tasks()
    runner._record_usage(result, client, response, **context)
    pending = asyncio.all_tasks() - before
    if pending:
        await asyncio.wait_for(asyncio.gather(*pending), timeout=5)


@pytest.mark.parametrize(
    "context",
    [
        dict(task_id="task_rec_1", agent_key="market_analyst", phase="analysts", user_id="u1"),
        {},
    ],
)
async def test_usage_recorded_once_with_or_without_context(ledger, openai, context):
    response = openai._response_to_canonical(_completion())
    result = runner.RunResult()
    await _record(result, openai, response, **context)
    assert response.text() == "ok"
    assert result.total_tokens == 150
    [doc] = await ledger.find({}).to_list(length=2)
    assert doc["provider"] == "openai"
    assert doc["model_name"] == "test-model"
    for key in ("task_id", "agent_key", "phase", "user_id"):
        assert doc[key] == context.get(key, "")
    assert doc["session_id"] == doc["task_id"]
    assert (doc["input_tokens"], doc["output_tokens"], doc["cache_read_input_tokens"]) == (120, 30, 80)


async def test_trader_context_and_model_fallback(ledger):
    client = AnthropicLLMClient(api_key="", base_url="http://127.0.0.1", model="test-model")
    message = AnthropicMessage(
        id="msg_usage",
        model="",
        type="message",
        role="assistant",
        stop_reason="end_turn",
        content=[{"type": "text", "text": "ok"}],
        usage=AnthropicUsage(
            input_tokens=30, output_tokens=30, cache_creation_input_tokens=10, cache_read_input_tokens=80
        ),
    )
    try:
        response = client._response_to_canonical(message)
        result = runner.RunResult()
        await _record(result, client, response, task_id="task_rec_2", agent_key="trader", phase="trader", user_id="u2")
    finally:
        await client._client.close()
    assert response.text() == "ok"
    assert result.total_tokens == 150
    [doc] = await ledger.find({}).to_list(length=2)
    assert (doc["provider"], doc["model_name"]) == ("anthropic", "test-model")
    assert (doc["task_id"], doc["agent_key"], doc["phase"], doc["user_id"]) == ("task_rec_2", "trader", "trader", "u2")
    assert (doc["input_tokens"], doc["cache_creation_input_tokens"], doc["cache_read_input_tokens"]) == (120, 10, 80)


async def test_no_recorder_still_counts_tokens(ledger, openai):
    runner.set_usage_recorder(None)
    result = runner.RunResult(total_tokens=20)
    await _record(result, openai, openai._response_to_canonical(_completion()))
    assert result.total_tokens == 170
    assert await ledger.count_documents({}) == 0


async def test_write_failure_does_not_discard_turn_tokens(ledger, openai, caplog):
    """仅在本例独立集合加唯一约束，让第二次真实插入触发重复键错误。"""
    await ledger.create_index("task_id", unique=True)
    result = runner.RunResult()
    for _ in range(2):
        await _record(result, openai, openai._response_to_canonical(_completion()), task_id="same-task")
    assert result.total_tokens == 300
    assert await ledger.count_documents({"task_id": "same-task"}) == 1
    assert any("MongoDB 写入失败" in message and "E11000" in message for message in caplog.messages)


@pytest.mark.parametrize("entry", ["conversation", "agent"])
async def test_closed_client_never_bills_a_failed_turn(ledger, openai, entry):
    """两个公开入口都经过真实 SDK，已关闭的客户端在出站之前失败。"""
    await openai._client.close()
    assert openai._client.is_closed()
    with pytest.raises(LLMError) as caught:
        if entry == "conversation":
            await runner.run_conversation(openai, "你好", tools=[], retry_times=0, task_id="task_rec_1")
        else:
            await run_agent_turn(
                EngineClientBundle(primary=openai, retry_times=0),
                [Message(role=Role.USER, content="背景报告")],
                "你好",
                system="s",
                task_id="task_rec_2",
                agent_key="trader",
                phase="trader",
                user_id="u2",
            )
    assert isinstance(caught.value.__cause__, APIConnectionError)
    assert isinstance(caught.value.__cause__.__cause__, RuntimeError)
    assert "closed" in str(caught.value.__cause__.__cause__).lower()
    assert await ledger.count_documents({}) == 0
