"""通过未监听的独占回环端口统计 SDK 建连次数，另以实模核验首段交付后的断流。"""

import asyncio
import logging
import secrets
import socket

import pytest

from app.llm.compact.auto_compactor import AutoCompactor
from app.llm.compact.token_counter import TokenCounter
from app.llm.core.errors import LLMError
from app.llm.core.factory import create_client
from app.llm.core.types import Message, Role
from app.llm.orchestration.subagent import make_dispatch_agent_tool
from app.llm.protocols.anthropic_client import AnthropicLLMClient
from app.llm.protocols.openai_client import OpenAILLMClient
from app.llm.runner import run_conversation
from app.llm.tools.registry import ToolRegistry
from tests.utils.environment import env_vars


@pytest.fixture
def loopback(caplog):
    """两个 SDK 均经 httpcore 建连，按独占端口计数可观察 SDK 内层的额外请求。"""
    with socket.socket() as reserved, env_vars(
        {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1", "ARK_API_KEY": " ", "ANALYST_MODEL": None}
    ):
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]

        def attempts():
            return sum(
                "connect_tcp.started" in line and f"port={port} " in line
                for line in caplog.messages
            )

        with caplog.at_level(logging.DEBUG, logger="httpcore.connection"):
            yield f"http://127.0.0.1:{port}/v1", attempts


@pytest.fixture(params=[OpenAILLMClient, AnthropicLLMClient])
async def client(request, loopback):
    url, _ = loopback
    # Anthropic 拒绝空认证，随机串只供当前进程的未监听端口使用。
    protocol = request.param(api_key=secrets.token_urlsafe(24), base_url=url, model="local-retry", timeout=0.3)
    try:
        yield protocol
    finally:
        await protocol._client.close()


async def test_direct_chat_attempts_once(client, loopback):
    _, attempts = loopback
    with pytest.raises(LLMError):
        await client.chat([Message(role=Role.USER, content="hello")])
    assert attempts() == 1


@pytest.mark.parametrize("retry_times", [0, 1])
async def test_stream_respects_model_limit(client, loopback, retry_times):
    _, attempts = loopback
    with pytest.raises(LLMError):
        await run_conversation(client, "hello", tools=[], max_turns=1, retry_times=retry_times)
    assert attempts() == 1 + retry_times


async def test_cancel_during_connection_does_not_retry(client, loopback, caplog):
    """等首个真实 TCP 连接开始再取消，不依赖终端速度或任意休眠。"""
    _, attempts = loopback
    started = asyncio.Event()

    def observe(record):
        if record.name == "httpcore.connection" and "connect_tcp.started" in record.getMessage():
            started.set()
        return True

    caplog.handler.addFilter(observe)
    pending = asyncio.create_task(run_conversation(client, "hello", tools=[], retry_times=1))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert attempts() == 1
    finally:
        caplog.handler.removeFilter(observe)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.ai
async def test_visible_delta_error_does_not_replay(require_model_config):
    """首段文字送到已关闭写端的真实连接后，网络异常必须原样返回，禁止重放。"""
    with require_model_config():
        protocol = create_client()
    received = []
    try:
        writer, reader = socket.socketpair()
        with writer, reader:
            writer.shutdown(socket.SHUT_WR)
            with pytest.raises(BrokenPipeError):
                writer.sendall(b"check")

            def deliver(text):
                if text:
                    received.append(text)
                    writer.sendall(text.encode())

            with pytest.raises(BrokenPipeError):
                await run_conversation(
                    protocol, "只回复一个词：收到", tools=[], max_turns=1, retry_times=1, on_text_delta=deliver
                )
    finally:
        await protocol._client.close()
    assert len(received) == 1


async def test_salvage_stream_does_not_retry_when_disabled(client, loopback):
    _, attempts = loopback
    result = await run_conversation(client, "hello", tools=[], max_turns=0, retry_times=0)
    assert result.stop_reason == "max_turns" and not result.salvaged_after_max_turns
    assert attempts() == 1


@pytest.mark.parametrize(("retry_times", "expected"), [(0, 1), (1, 2), (None, 3)])
async def test_compact_chat_respects_model_limit(client, loopback, retry_times, expected):
    _, attempts = loopback
    compactor = AutoCompactor(client, TokenCounter(), retry_times=retry_times)
    history = [Message(role=Role.USER, content="hello")]
    assert await compactor.compact(history) == (history, False)
    assert compactor.consecutive_failures == 1
    assert attempts() == expected


async def test_dispatch_inherits_model_limit(client, loopback):
    _, attempts = loopback
    tool = make_dispatch_agent_tool(client, ToolRegistry(), retry_times=0)
    with pytest.raises(LLMError):
        await asyncio.wait_for(tool.handler(description="offline", prompt="hello"), timeout=5)
    assert attempts() == 1


@pytest.mark.parametrize("retry_times", [0, 1])
async def test_insight_and_config_export_preserve_limit(threaded_mongo_db, loopback, retry_times):
    from app.services.config.system_service import SystemService
    from app.services.screening.insight_service import ScreeningInsightService

    url, attempts = loopback
    model = {
        "model_name": "local-insight",
        "provider": "openai",
        "suitable_roles": ["analyst"],
        "api_base": url,
        "api_key": secrets.token_urlsafe(24),
        "timeout": 1,
        "retry_times": retry_times,
    }
    await threaded_mongo_db.system_configs.insert_one({"is_active": True, "version": 1, "llm_configs": [model]})
    exported = await SystemService().export_config()
    assert exported["system_configs"]["llm_configs"][0]["retry_times"] == retry_times
    with pytest.raises(LLMError):
        await asyncio.wait_for(
            ScreeningInsightService()._call_llm("hello", {"model": model["model_name"], "prompt": "offline"}),
            timeout=12,
        )
    assert attempts() == 1 + retry_times
