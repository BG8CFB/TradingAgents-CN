"""run_chat_turn 真实 LLM 调用（-m ai；需已配置模型）。

单轮「000001 的因子怎么样」：验证工具装配（query_stock_factors 被执行）
与最终回答非空。未配置模型时 skip。
"""
import pytest

pytestmark = [pytest.mark.ai, pytest.mark.requires_db]

from app.data.storage.mongo.repositories.chat_repo import ChatRepo
from app.services.chat.conversation_runner import run_chat_turn


async def test_run_chat_turn_single_question_with_tools(real_mongo_db, require_model_config):
    """单轮真实调用：模型选股数据工具被执行、final_text 非空、run_meta 完整。"""
    from app.llm.providers import get_engine_clients

    with require_model_config():
        assert (await get_engine_clients())["analyst"] is not None

    repo = ChatRepo()
    session = await repo.create_session("chat_ai_user")
    settings = {"model": "", "prompt": "", "enable_mcp": False}
    # prompt 为空串时 run_chat_turn 传 None → run_conversation 用客户端默认；测试用内置默认更贴近线上
    from app.services.chat.prompts import DEFAULT_CHAT_SYSTEM_PROMPT
    settings["prompt"] = DEFAULT_CHAT_SYSTEM_PROMPT

    result = await run_chat_turn(
        session["session_id"], "chat_ai_user", "000001 的因子怎么样？", "run_ai_test", None, settings,
    )

    text = result["text"]
    assert isinstance(text, str)
    assert text.strip(), "模型未返回内容"
    meta = result["run_meta"]
    assert meta["run_id"] == "run_ai_test"
    assert meta["turns"] >= 1
    assert meta["tool_calls_executed"] >= 1, "期望模型至少调用一次选股数据工具"
    assert meta["total_tokens"] > 0

    # 第二轮：会话已有上轮 user/assistant 消息 → history 带上文再回答
    await repo.insert_message(session["session_id"], "chat_ai_user", "user", "000001 的因子怎么样？")
    await repo.insert_message(session["session_id"], "chat_ai_user", "assistant", text)
    follow_up = await run_chat_turn(
        session["session_id"], "chat_ai_user", "它的估值水平如何？", "run_ai_test_2", None, settings,
    )
    assert follow_up["text"].strip()
    assert follow_up["run_meta"]["turns"] >= 1
