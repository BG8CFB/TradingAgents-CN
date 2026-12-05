"""预加载载荷三态分类的守卫测试。

预加载结果若是**错误载荷**（工具不抛异常、只返回 {"status":"error",...}），
必须能被识别出来，否则日志会把错误载荷记成「预加载成功」；no_data 载荷
（正常无记录）也要与 success 分开记，日志口径与报告标注口径对齐。
"""

import json

from app.engine.orchestrator.agents import _classify_preload_payload


class TestPayloadClassification:
    """三态分类（决定日志记「成功 / 无数据 / 错误载荷」）。"""

    def test_detects_status_error_payload(self):
        assert (
            _classify_preload_payload(
                '{\n  "status": "error",\n  "data": "指数行情数据暂不可用: 002747（请先同步 market_quotes 数据）",\n'
                '  "error_code": "DATA_FETCH_ERROR"\n}'
            )
            == "error"
        )

    def test_detects_compact_error_payload(self):
        assert _classify_preload_payload('{"status":"error","error_code":"DATA_FETCH_ERROR"}') == "error"

    def test_detects_no_data_payload(self):
        assert (
            _classify_preload_payload(
                '{"status": "no_data", "data": "000001 无龙虎榜记录", "error_code": null, "suggestion": "这是正常状态"}'
            )
            == "no_data"
        )

    def test_multi_section_overview_with_one_failed_section_is_success(self):
        """多段概览只有一段失败：顶层 status=success，不整包误判为错误。"""
        payload = (
            '{"status": "success", "data": "# 000001 基本面分析\\n\\n## A股基本面财务数据\\n'
            "无记录：查询范围内无 financial_data 数据（未同步或该股无披露）\\n"
            '## 港股基础信息\\n**名称**: 测试", "error_code": null, "suggestion": null}'
        )
        assert _classify_preload_payload(payload) == "success"

    def test_real_data_is_success(self):
        assert (
            _classify_preload_payload(
                "[{\"ts_code\": \"002747.SZ\", \"trade_date\": \"20261008\", \"close\": 26.86}]"
            )
            == "success"
        )
        assert _classify_preload_payload("# Index: 000001.SH\nclose=3842.19") == "success"

    def test_plain_text_empty_marker_falls_back_to_no_data(self):
        """非 JSON 载荷回退启发式：「暂无」类空数据文案记 no_data 而非 success。"""
        assert _classify_preload_payload("### 新闻数据\n暂无新闻数据") == "no_data"

    def test_composite_all_sections_failed_is_error(self):
        """组合视图全部段落「获取失败」→ 按 error 归类（顶层 success 掩盖整体不可用）。"""
        data = (
            "# 000001 基本面分析\n\n## A股基本面财务数据\n获取失败: CN/financial_data 取数失败\n"
            "## 美股基本面信息\n获取失败: 数据源补数失败"
        )
        payload = json.dumps({"status": "success", "data": data, "error_code": None, "suggestion": None})
        assert _classify_preload_payload(payload) == "error"

    def test_single_section_tool_failure_is_error(self):
        """单段工具（情绪）只有一段且写「获取失败」→ error；段后的脚注不影响判定。"""
        data = (
            "# 000001 市场情绪分析\n\n**股票类型**: A股\n\n## 新闻舆情情绪\n获取失败: CN/news 取数失败\n\n"
            "---\n*数据来源: 新闻舆情数据*\n"
        )
        payload = json.dumps({"status": "success", "data": data, "error_code": None, "suggestion": None})
        assert _classify_preload_payload(payload) == "error"

    def test_composite_mixed_sections_stay_success(self):
        """组合视图部分段落失败/无记录：仍是 success（部分可用，以段内文案为准）。"""
        data = (
            "# 000001 基本面分析\n\n## A股基本面财务数据\n获取失败: CN/financial_data 取数失败\n"
            "## 港股基础信息\n**名称**: 测试"
        )
        payload = json.dumps({"status": "success", "data": data, "error_code": None, "suggestion": None})
        assert _classify_preload_payload(payload) == "success"

    def test_composite_no_record_sections_not_treated_as_failure(self):
        """段落写「无记录」不是「获取失败」：全无记录段不判 error。"""
        data = "# 000001 情绪分析\n\n## 新闻舆情情绪\n无记录：该股无新闻数据，无法统计情绪"
        payload = json.dumps({"status": "success", "data": data, "error_code": None, "suggestion": None})
        assert _classify_preload_payload(payload) == "success"
