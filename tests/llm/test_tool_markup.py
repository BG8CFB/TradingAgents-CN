"""验证 DSML 未执行工具标记的识别、报告分类以及真实提交与降级行为。"""

import pytest

from app.engine.orchestrator.invoker import empty_response_reason
from app.engine.orchestrator.workflow.submission import (
    SUBMISSION_FALLBACK,
    SubmissionBox,
    SubmissionError,
    finalize_submission,
    make_submit_report_tool,
    validate_submission,
)
from app.engine.report_integrity import classify_summary_input
from app.llm.runner import TOOL_MARKUP_STOP_REASON, has_tool_markup


def _tag(body: str, closing: bool = False) -> str:
    return "<" + ("/" if closing else "") + body + ">"


class TestHasToolMarkup:
    def test_detects_observed_dsml_calls_text(self):
        text = (
            _tag("｜DSML｜ calls")
            + chr(10)
            + _tag('｜DSML｜ invoke name="calc_batch"')
            + '{"symbol": "600519"}'
            + _tag("｜DSML｜ invoke", closing=True)
            + chr(10)
            + _tag("｜DSML｜ calls", closing=True)
        )
        assert has_tool_markup(text) is True

    def test_detects_canonical_dsml_tags(self):
        for body in (
            "｜DSML｜function_calls",
            '｜DSML｜invoke name="calc_batch"',
            '｜DSML｜parameter name="symbol" string="true"',
            "｜DSML｜ function_calls",
            "｜DSML｜ function calls",
        ):
            assert has_tool_markup(_tag(body)) is True, body
            assert has_tool_markup(_tag(body, closing=True)) is True, body

    def test_detects_literal_dsml_prefix(self):
        assert has_tool_markup(_tag("dsml calls")) is True
        assert has_tool_markup(_tag("DSML invoke", closing=True)) is True
        assert has_tool_markup(_tag("dsml:parameter")) is True

    def test_detects_fullwidth_variants(self):
        # 全角括号、全角斜杠与全角字母经 NFKC 归一后仍识别
        for text in (
            "＜｜DSML｜ calls＞",
            "＜／｜DSML｜ invoke＞",
            "＜ＤＳＭＬ calls＞",
            "＜｜DSML｜parameter name=＂x＂＞",
        ):
            assert has_tool_markup(text) is True, text

    def test_detects_truncated_fragments(self):
        for text in (
            "分析正文<｜DSML｜",
            "分析正文</｜DSML｜",
            "分析正文<｜DSML｜ calls",
            '分析正文<｜DSML｜ invoke name="calc_batch"',
            "分析正文<｜DSML｜ inv",
            "分析正文</｜DSML｜ par",
            "＜｜DSML｜ calls",
        ):
            assert has_tool_markup(text) is True, text

    def test_ignores_normal_markdown_and_names(self):
        for text in (
            "## 结论\n\n- 主力资金 **净流入**\n- 参考 [invoke 文档](https://example.com/invoke)\n",
            "调用 invoke() 与 parameter 参数，calls 计数为 3。",
            "<div>invoke calls parameter</div>",
            "<https://example.com/calls>",
            "正常 < 5 且 > 3，名称 function_calls 不是标记。",
            "<dsmlchart>indicator</dsmlchart>",
            "<dsml custom-field>普通标签</dsml custom-field>",
        ):
            assert has_tool_markup(text) is False, text

    def test_empty_and_none_like_text(self):
        assert has_tool_markup("") is False
        assert has_tool_markup("   \n") is False


class TestToolMarkupInvokerReason:
    def test_stop_reason_constant(self):
        assert TOOL_MARKUP_STOP_REASON == "invalid_tool_markup"

    def test_invoker_reason_mentions_tool_markup(self):
        reason = empty_response_reason(TOOL_MARKUP_STOP_REASON)
        assert reason == "模型输出伪工具调用标记，未返回正式正文"
        assert reason != empty_response_reason("")
        assert not any(ch.isdigit() for ch in reason)


class TestHasToolMarkupMultiBar:
    def test_detects_multiple_bars_for_control_words(self):
        for bars in ("|" * 3, "｜｜"):
            for word in ("calls", "parameter", "invoke"):
                opening = _tag(bars + "DSML" + bars + " " + word)
                closing = _tag(bars + "DSML" + bars + " " + word, closing=True)
                with_attr = _tag(bars + "DSML" + bars + " " + word + ' name="x"')
                assert has_tool_markup(opening) is True, opening
                assert has_tool_markup(closing) is True, closing
                assert has_tool_markup(with_attr) is True, with_attr

    def test_detects_fullwidth_letters_and_truncated_multi_bar_tags(self):
        fullwidth = _tag("|||DSML||| ｃａｌｌｓ")
        assert has_tool_markup(fullwidth) is True
        for bars, tail in (
            ("|" * 3, " inv"),
            ("｜｜", " par"),
            ("|" * 3, " ｃａｌ"),
        ):
            truncated = "分析正文" + _tag(bars + "DSML" + bars + tail)[:-1]
            assert has_tool_markup(truncated) is True, truncated

    def test_ignores_non_control_and_plain_bar_text(self):
        for text in (
            _tag("|||DSML||| chart"),
            _tag("｜｜DSML｜｜ custom"),
            "表格 " + "|" * 3 + " calls 列",
            "调用 invoke 与 parameter，calls 计数为 3。",
        ):
            assert has_tool_markup(text) is False, text


class TestSummaryInputClassifyToolMarkup:
    def test_marks_multi_bar_markup_as_failed(self):
        for markup in (
            "分析正文" + _tag("|||DSML||| calls"),
            "分析正文" + _tag("｜｜DSML｜｜" + ' parameter name="x"'),
            "分析正文" + _tag("|||DSML||| invoke", closing=True),
            "分析正文" + _tag("｜｜DSML｜｜ inv")[:-1],
        ):
            assert classify_summary_input(markup) == "failed", markup

    def test_keeps_normal_text_valid(self):
        for text in (
            "调用 invoke() 与 parameter，calls 计数为 3，含表格 " + "|" * 3 + " calls 列。",
            "正文 < 5 且 > 3，标签 " + _tag("|||DSML||| chart"),
        ):
            assert classify_summary_input(text) == "valid", text
        assert classify_summary_input("") == "missing"
        assert classify_summary_input(None) == "missing"


class TestSubmissionToolMarkupRejection:
    def test_validate_submission_rejects_markup_in_content(self):
        markup = "分析正文" + _tag("|||DSML||| calls")
        with pytest.raises(SubmissionError) as exc:
            validate_submission("analyst", markup, {})
        assert "未执行" in str(exc.value)

    def test_validate_submission_rejects_markup_in_nested_fields(self):
        markup = "参考" + _tag("｜｜DSML｜｜" + ' parameter name="x"')
        fields = {
            "key_indicators": {"target_price": markup},
            "model_confidence": 80,
            "risk_assessment": {"level": "中"},
            "analysis_summary": "摘要",
            "investment_recommendation": "持有",
            "final_signal": "Hold",
            "data_cutoff": "2026-12-19",
            "freshness": {"daily_quotes": "fresh"},
            "uncertainty": "无",
            "non_investment_advice": True,
        }
        with pytest.raises(SubmissionError, match="未执行"):
            validate_submission("summarizer", "正常正文", fields)
        assert fields["key_indicators"] == {"target_price": markup}

        list_fields = dict(fields)
        list_fields["key_indicators"] = {}
        list_fields["analysis_reference"] = [
            {
                "title": "x",
                "url": "",
                "summary": "分析正文" + _tag("|||DSML||| invoke", closing=True),
            }
        ]
        with pytest.raises(SubmissionError, match="未执行"):
            validate_submission("summarizer", "正常正文", list_fields)

    def test_finalize_submission_falls_back_on_markup_in_text(self):
        markup = "分析正文" + _tag("|||DSML||| invoke")
        box = SubmissionBox()
        result = finalize_submission(box, final_text=markup)
        assert result.source == SUBMISSION_FALLBACK
        assert result.fields == {}
        assert "未执行" in result.content
        assert has_tool_markup(result.content) is False
        assert box.value is None

    def test_finalize_submission_falls_back_on_nested_fields_markup(self):
        markup = "分析正文" + _tag("｜｜DSML｜｜ calls")
        fallback_fields = {"reasoning": {"note": markup}}
        box = SubmissionBox()
        result = finalize_submission(
            box, final_text="正常正文", fallback_fields=fallback_fields
        )
        assert result.source == SUBMISSION_FALLBACK
        assert result.fields == {}
        assert "未执行" in result.content
        assert has_tool_markup(result.content) is False
        assert fallback_fields == {"reasoning": {"note": markup}}
        assert box.value is None

    async def test_failed_submission_does_not_pollute_state(self):
        markup = "分析正文" + _tag("|||DSML||| calls")
        state = {"reports": {}}
        box = SubmissionBox()
        tool = make_submit_report_tool(
            box,
            node_type="analyst",
            report_key="market",
            state=state,
            event_sink=None,
        )
        with pytest.raises(SubmissionError, match="未执行"):
            await tool.handler(content=markup)
        assert box.value is None
        assert state == {"reports": {}}
