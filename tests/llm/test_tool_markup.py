"""DSML 伪工具调用标记检测与停止原因映射的纯函数测试。

只调用真实纯函数（runner.has_tool_markup / invoker.empty_response_reason），
不构造任何客户端、替身或模拟函数。
"""

from app.engine.orchestrator.invoker import empty_response_reason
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
