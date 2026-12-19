"""结果反思的真实提示构造、回复校验和客户端故障边界。"""

import asyncio
import secrets
import socket
from contextlib import asynccontextmanager

import pytest

from app.engine.agents.postprocess.reflector import Reflector
from app.engine.prompts.parts import OUTCOME_REFLECTION_SYSTEM_PROMPT
from app.services.model_capability_service import resolve_role_bundle
from tests.utils.environment import env_vars

BRIEF = "[2026-10-10] 平安银行(000001)【Buy·置信度80】 基本面与市场结构共振，短线动能占优。"


@asynccontextmanager
async def unavailable_debate(db):
    """保留一个未监听的回环端口，真实客户端连接被拒，不触碰外部提供商。"""
    with socket.socket() as reserved, env_vars({
        "ARK_API_KEY": " ", "ANALYST_MODEL": None, "DEBATE_MODEL": None,
        "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
    }):
        reserved.bind(("127.0.0.1", 0))
        model = {
            "provider": "openai",
            "model_name": "local-debate",
            "suitable_roles": ["debate"],
            "api_base": f"http://127.0.0.1:{reserved.getsockname()[1]}/v1",
            "api_key": secrets.token_urlsafe(24),
            "timeout": 1,
            "retry_times": 0,
        }
        await db.system_configs.insert_one({"is_active": True, "version": 1, "llm_configs": [model]})
        async with asyncio.timeout(30):
            yield


def test_prompt_contains_real_numbers():
    system, prompt = Reflector._outcome_prompts(
        BRIEF,
        {
            "return_pct": 5.4,
            "benchmark_symbol": "000300.SH",
            "benchmark_return_pct": 2.0,
            "alpha_pct": 3.4,
            "horizon_days": 7,
        },
    )
    assert system == OUTCOME_REFLECTION_SYSTEM_PROMPT
    assert BRIEF in prompt
    assert "+5.40%" in prompt
    assert "000300.SH" in prompt and "+2.00%" in prompt
    assert "+3.40%" in prompt
    assert "7 个交易日" in prompt


def test_missing_fields_skipped_in_prompt():
    _, prompt = Reflector._outcome_prompts(BRIEF, {"return_pct": -1.2})
    assert "-1.20%" in prompt
    assert "基准" not in prompt.split("结算结果")[1]
    assert "超额" not in prompt


@pytest.mark.requires_db
async def test_llm_failure_returns_none(threaded_mongo_db, caplog):
    async with unavailable_debate(threaded_mongo_db):
        bundle = await resolve_role_bundle("debate")
        assert bundle.retry_times == 0 and bundle.fallback is None
        assert await Reflector(bundle).reflect_on_outcome(BRIEF, {"return_pct": 1.0}) is None
    assert sum("结果反思失败" in line for line in caplog.messages) == 1
    assert not any("[retry]" in line for line in caplog.messages)


@pytest.mark.parametrize("content", [None, "   ", "<tool_call>fetch()</tool_call>"])
def test_empty_or_tool_response_returns_none(content):
    assert Reflector._outcome_lesson(content) is None
