"""submit_report 终端工具成功结束与失败重试的回归测试。

全部经真实 make_submit_report_tool、ToolRegistry 与 runner._execute_partitioned 执行，
真实输出按调用 ID 组装为数据类消息；不构造模型客户端。
"""

from dataclasses import replace

from app.engine.orchestrator.workflow.submission import (
    SUBMISSION_FALLBACK,
    SUBMISSION_STRUCTURED,
    SubmissionBox,
    finalize_submission,
    make_submit_report_tool,
)
from app.llm.core.types import Message, Role, ToolDef, ToolResultBlock, ToolUseBlock
from app.llm.runner import _execute_partitioned, _terminal_tool_succeeded
from app.llm.tools.registry import ToolRegistry, get_current_time


def _result_blocks(tool_uses, outputs):
    """按 Runner 的形状用实际输出构造 ToolResultBlock，并核对数据类消息块序。"""
    blocks = [
        ToolResultBlock(
            tool_use_id=tu.id,
            content=out,
            is_error=out.startswith("错误") or out.startswith("工具执行失败"),
        )
        for tu, out in zip(tool_uses, outputs)
    ]
    assistant = Message(role=Role.ASSISTANT, content=list(tool_uses))
    tool_message = Message(role=Role.USER, content=blocks)
    assert assistant.blocks() == list(tool_uses)
    assert tool_message.blocks() == blocks
    return blocks


async def _run_tools(tools, tool_uses):
    registry = ToolRegistry()
    registry.extend(tools)
    safe_map = {tool.name: tool.is_concurrency_safe for tool in tools}
    outputs = await _execute_partitioned(registry, tool_uses, safe_map, task_id="test-terminal-tool")
    return outputs, _result_blocks(tool_uses, outputs)


def test_terminal_flag_defaults_false_and_submit_tool_enables_it():
    plain = ToolDef(name="plain", description="普通工具")
    assert plain.stop_on_success is False

    submit = make_submit_report_tool(SubmissionBox(), node_type="analyst", report_key="market_report")
    assert submit.stop_on_success is True
    assert submit.is_concurrency_safe is False
    assert "stop_on_success" not in submit.params_schema["properties"]


async def test_real_submit_success_is_terminal():
    box = SubmissionBox()
    state = {"reports": {}}
    tool = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    use = ToolUseBlock(id="call-submit-ok", name=tool.name, input={"content": "# 正式报告\n正文"})

    outputs, blocks = await _run_tools([tool], [use])

    assert "已收到报告提交" in outputs[0]
    assert blocks[0].is_error is False
    assert _terminal_tool_succeeded([tool], [use], blocks) is True
    assert box.value is not None
    assert box.value.source == SUBMISSION_STRUCTURED
    assert box.value.content == "# 正式报告\n正文"
    assert state["reports"]["market_report"] == "# 正式报告\n正文"


async def test_rejected_submit_falls_back_and_same_tool_can_retry():
    box = SubmissionBox()
    state = {"reports": {}}
    tool = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    rejected = ToolUseBlock(id="call-submit-invalid", name=tool.name, input={"content": "   "})

    outputs, blocks = await _run_tools([tool], [rejected])

    assert outputs[0].startswith("工具执行失败")
    assert blocks[0].is_error is True
    assert _terminal_tool_succeeded([tool], [rejected], blocks) is False
    assert box.value is None
    assert "market_report" not in state["reports"]

    fallback = finalize_submission(box, final_text="尚未提交的草稿")
    assert fallback.source == SUBMISSION_FALLBACK
    assert fallback.content == "尚未提交的草稿"

    corrected = ToolUseBlock(
        id="call-submit-retry",
        name=tool.name,
        input={"content": "修正后的正式报告"},
    )
    retry_outputs, retry_blocks = await _run_tools([tool], [corrected])

    assert "已收到报告提交" in retry_outputs[0]
    assert _terminal_tool_succeeded([tool], [corrected], retry_blocks) is True
    final = finalize_submission(box, final_text="不应再降级")
    assert final.source == SUBMISSION_STRUCTURED
    assert final.content == "修正后的正式报告"
    assert state["reports"]["market_report"] == "修正后的正式报告"


async def test_same_name_success_without_flag_is_not_terminal():
    box = SubmissionBox()
    state = {"reports": {}}
    marked = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    unmarked = replace(marked, stop_on_success=False)
    use = ToolUseBlock(
        id="call-unmarked",
        name=unmarked.name,
        input={"content": "同名工具成功提交报告"},
    )

    outputs, blocks = await _run_tools([unmarked], [use])

    assert "已收到报告提交" in outputs[0]
    assert blocks[0].is_error is False
    assert _terminal_tool_succeeded([unmarked], [use], blocks) is False
    assert box.value is not None
    assert box.value.content == "同名工具成功提交报告"


async def test_terminal_decision_uses_flag_not_tool_name():
    box = SubmissionBox()
    state = {"reports": {}}
    marked = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    renamed = replace(marked, name="publish_custom")
    use = ToolUseBlock(
        id="call-custom-name",
        name=renamed.name,
        input={"content": "自定义名称报告"},
    )

    outputs, blocks = await _run_tools([renamed], [use])

    assert "已收到报告提交" in outputs[0]
    assert _terminal_tool_succeeded([renamed], [use], blocks) is True
    assert box.value.content == "自定义名称报告"


async def test_swapped_results_and_mismatched_ids_do_not_false_positive():
    box = SubmissionBox()
    state = {"reports": {}}
    submit = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    clock = ToolDef(name="clock", description="当前时间", handler=get_current_time)
    submit_use = ToolUseBlock(id="call-invalid-submit", name=submit.name, input={"content": ""})
    clock_use = ToolUseBlock(id="call-clock", name=clock.name, input={})

    outputs, blocks = await _run_tools([submit, clock], [submit_use, clock_use])

    assert outputs[0].startswith("工具执行失败")
    assert not outputs[1].startswith(("错误", "工具执行失败"))
    assert [block.tool_use_id for block in blocks] == [submit_use.id, clock_use.id]
    assert _terminal_tool_succeeded([submit, clock], [submit_use, clock_use], blocks) is False
    # 结果块顺序颠倒但 ID 不变：仍须按 ID 配对，不能把 clock 的成功算给提交工具
    assert _terminal_tool_succeeded([submit, clock], [submit_use, clock_use], list(reversed(blocks))) is False
    assert _terminal_tool_succeeded([submit, clock], [submit_use, clock_use], []) is False

    ok_box = SubmissionBox()
    ok_state = {"reports": {}}
    ok_tool = make_submit_report_tool(ok_box, node_type="analyst", report_key="market_report", state=ok_state)
    ok_use = ToolUseBlock(id="call-submit-ok", name=ok_tool.name, input={"content": "有效报告"})
    _, ok_blocks = await _run_tools([ok_tool], [ok_use])
    assert ok_blocks[0].is_error is False
    mismatched = [replace(ok_blocks[0], tool_use_id="call-elsewhere")]
    assert _terminal_tool_succeeded([ok_tool], [ok_use], mismatched) is False
    assert _terminal_tool_succeeded([ok_tool], [ok_use], []) is False


async def test_final_round_duplicate_keeps_first_submission():
    box = SubmissionBox()
    state = {"reports": {}}
    tool = make_submit_report_tool(box, node_type="analyst", report_key="market_report", state=state)
    first = ToolUseBlock(id="call-first", name=tool.name, input={"content": "第一版定稿"})
    duplicate = ToolUseBlock(id="call-duplicate", name=tool.name, input={"content": "第二版不应覆盖"})

    outputs, blocks = await _run_tools([tool], [first, duplicate])

    assert "已收到报告提交" in outputs[0]
    assert outputs[1].startswith("工具执行失败")
    assert "重复提交" in outputs[1]
    assert blocks[0].is_error is False
    assert blocks[1].is_error is True
    assert _terminal_tool_succeeded([tool], [first, duplicate], blocks) is True
    assert box.value is not None
    assert box.value.content == "第一版定稿"
    assert state["reports"]["market_report"] == "第一版定稿"
    assert finalize_submission(box, final_text="末尾文本").content == "第一版定稿"


async def test_reused_id_does_not_turn_failed_submission_into_success():
    """同轮 ID 冲突时，时钟工具的成功不能掩盖提交失败。"""
    box = SubmissionBox()
    submit = make_submit_report_tool(box, node_type="analyst")
    clock = ToolDef(name="clock", description="当前时间", handler=get_current_time)
    uses = [
        ToolUseBlock(id="reused", name=submit.name, input={"content": ""}),
        ToolUseBlock(id="reused", name=clock.name, input={}),
    ]
    _, blocks = await _run_tools([submit, clock], uses)
    assert blocks[0].is_error and not blocks[1].is_error
    assert box.value is None
    assert not _terminal_tool_succeeded([submit, clock], uses, blocks)
