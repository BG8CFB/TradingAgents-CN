"""
测试 SignalProcessor 信号处理模块（agents/postprocess/signal_processor.py，async 化）

业务逻辑测试：直接调用纯逻辑函数（无需 LLM）
LLM 集成测试：标记 @pytest.mark.ai，使用真实 API
"""

import pytest

from app.engine.agents.postprocess.signal_processor import SignalProcessor, _resolve_action


def _create_sp():
    """创建用于纯逻辑测试的 SignalProcessor（不涉及 LLM 调用）"""
    return SignalProcessor(llm=None)


class TestSignalProcessorInit:
    def test_init_stores_llm(self):
        sp = SignalProcessor(llm="test_llm")
        assert sp.llm == "test_llm"


class TestProcessSignalInvalidInput:
    """process_signal 的无效输入处理（不调用 LLM）"""

    async def test_none_input(self):
        sp = _create_sp()
        result = await sp.process_signal(None)
        assert result["action"] == "持有"
        assert result["target_price"] is None
        assert result["confidence"] is None
        assert result["risk_score"] is None

    async def test_empty_string_input(self):
        sp = _create_sp()
        result = await sp.process_signal("")
        assert result["action"] == "持有"

    async def test_whitespace_only_input(self):
        sp = _create_sp()
        result = await sp.process_signal("   \n\t  ")
        assert result["action"] == "持有"

    async def test_non_string_input(self):
        sp = _create_sp()
        result = await sp.process_signal(123)
        assert result["action"] == "持有"


class TestExtractSimpleDecision:
    """简单决策提取纯逻辑"""

    def test_extract_buy(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议买入该股票，目标价位：45.50", True)
        assert result["action"] == "买入"
        assert result["target_price"] == 45.50

    def test_extract_sell(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议SELL卖出该股票", True)
        assert result["action"] == "卖出"

    def test_extract_hold(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议HOLD持有观望", True)
        assert result["action"] == "持有"

    def test_qualitative_text_does_not_invent_scores(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议持有，置信度较高，风险中等，目标价位：45.50", True)
        assert result["action"] == "持有"
        assert "decision_fallback" not in result
        assert result["target_price"] == 45.50
        assert result["confidence"] is None
        assert result["risk_score"] is None

    @pytest.mark.parametrize(
        ("text", "confidence", "risk"),
        [
            ("建议买入，置信度为0，风险评分：1", 0.0, 1.0),
            ("建议卖出，决策信心 100%，风险评分 0%", 1.0, 0.0),
            ('建议持有，"confidence": 0.72, "risk_score": null', 0.72, None),
            ("建议持有，置信度：暂无，风险评分：0.35", None, 0.35),
            ("建议持有，置信度：NaN，风险评分：Infinity", None, None),
            ("建议持有，confidence: true, risk_score: false", None, None),
            ("建议持有，风险评分 8/10，model_confidence: 30", None, 0.8),
            ("建议持有，置信度 1/2，风险评分 0/0", 0.5, None),
            ("建议持有，置信度 0.65 至 0.8，风险评分 0.3~0.4", None, None),
            ("建议持有，无置信度 0.7，止损风险评分 0.3", None, None),
            ("建议持有，例如：置信度 0.7，风险评分 0.5", None, None),
            ("建议持有，置信度 12/18/2026，风险评分 0.6 元", None, None),
            ("建议持有，置信度 0.3，置信度 0.6，风险评分 0.25", None, 0.25),
            ("建议持有，摘要风险评分 8/10", None, None),
            ("建议持有。示例：\n置信度 0.7\n风险评分 0.5", None, None),
            ("建议持有，置信度75%，风险评分0.3", 0.75, 0.3),
            ("建议持有，**置信度**：**85%**，**风险评分**：0", 0.85, 0.0),
            ("建议持有，置信度：0.5*2，风险评分：1,200", None, None),
            ("建议持有，置信度：1.8，风险评分：-0.3", 1.0, 0.0),
            ("建议持有，置信度：1e999，风险评分：0.8", None, 0.8),
            ('{"action":"持有","confidence":"90%","risk_score":0.4}', 0.9, 0.4),
        ],
    )
    def test_explicit_scores_are_independent(self, text, confidence, risk):
        result = _create_sp()._extract_simple_decision(text)
        assert result["confidence"] == confidence
        assert result["risk_score"] == risk
        assert "decision_fallback" not in result

    def test_price_from_yuan_pattern(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议买入，价格88.50元", True)
        assert result["target_price"] == 88.50


class TestDecisionFallbackMarking:
    """占位决策打标：仅缺少真实方向时标记 decision_fallback，真实方向不标记"""

    async def test_invalid_inputs_marked_fallback(self):
        sp = _create_sp()
        for raw in (None, "", "   \n\t  ", 123):
            result = await sp.process_signal(raw)
            assert result["action"] == "持有"
            assert result["decision_fallback"] is True
            assert result["confidence"] is None
            assert result["risk_score"] is None

    def test_real_hold_text_not_marked(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("建议HOLD持有观望", True)
        assert result["action"] == "持有"
        assert "decision_fallback" not in result

    def test_no_direction_marked_fallback(self):
        sp = _create_sp()
        result = sp._extract_simple_decision("市场中性，暂无明确的操作方向，置信度 0.8，风险评分 0.6", True)
        assert result["action"] == "持有"
        assert result["decision_fallback"] is True
        assert result["confidence"] is None
        assert result["risk_score"] is None

    def test_explicit_buy_sell_not_marked(self):
        sp = _create_sp()
        for text in ("建议买入该股票", "建议卖出该股票"):
            assert "decision_fallback" not in sp._extract_simple_decision(text, True)

    def test_default_decision_marked_fallback(self):
        assert _create_sp()._get_default_decision()["decision_fallback"] is True


class TestResolveAction:
    """模型 action 解析：缺失/无法识别才按兜底持有处理"""

    def test_missing_or_unknown_marks_fallback(self):
        for raw in (None, "", "unknown", 123, ["买入"]):
            assert _resolve_action(raw) == ("持有", True)

    def test_valid_directions_not_fallback(self):
        assert _resolve_action("买入") == ("买入", False)
        assert _resolve_action("卖出") == ("卖出", False)
        assert _resolve_action("持有") == ("持有", False)
        assert _resolve_action("观望") == ("持有", False)
        assert _resolve_action("buy") == ("买入", False)
        assert _resolve_action("SELL") == ("卖出", False)
        assert _resolve_action(" Buy ") == ("买入", False)
        assert _resolve_action("Sell") == ("卖出", False)
        assert _resolve_action("Hold") == ("持有", False)


class TestGetDefaultDecision:
    """默认决策结构测试"""

    def test_returns_correct_structure(self):
        sp = _create_sp()
        result = sp._get_default_decision()
        assert result["action"] == "持有"
        assert result["target_price"] is None
        assert result["confidence"] is None
        assert result["risk_score"] is None
        assert "reasoning" in result


class TestProcessSignalFallback:
    """LLM 不可用时的降级处理"""

    async def test_llm_none_falls_back_to_simple(self):
        """LLM 为 None 时降级到简单决策提取"""
        sp = _create_sp()
        result = await sp.process_signal("建议买入，目标价位50元", stock_symbol="000001")
        assert result["action"] == "买入"
        assert result["target_price"] == 50.0
        assert result["confidence"] is None
        assert result["risk_score"] is None


class TestSignalResponse:
    """二次提取不能成为新的评分来源，异常评分也不影响有效的方向或价格。"""

    def test_json_response_cannot_supply_missing_scores(self):
        result = _create_sp()._parse_response(
            '{"action":"Sell","target_price":45,"confidence":0.7,"risk_score":0.5,"reasoning":"波动加大"}',
            "波动加大，建议卖出，目标价45元，风险较高",
            True,
            "000001",
        )
        assert result["confidence"] is None
        assert result["risk_score"] is None
        assert result["reasoning"] == "波动加大"
        assert result["action"] == "卖出"
        assert result["target_price"] == 45.0
        assert "decision_fallback" not in result

    @pytest.mark.parametrize(
        "response",
        [
            '{"action":"Hold","confidence":null,"risk_score":true}',
            "建议持有，置信度 0.7，风险评分 0.5",
            '{"action":"Hold","confidence":',
        ],
    )
    def test_original_scores_survive_json_and_text_paths(self, response):
        result = _create_sp()._parse_response(response, "建议持有，置信度 0，风险评分 1", True, "000001")
        assert result["action"] == "持有"
        assert "decision_fallback" not in result
        assert result["confidence"] == 0
        assert result["risk_score"] == 1

    def test_unknown_direction_discards_scores(self):
        result = _create_sp()._parse_response('{"action":"unknown"}', "置信度 0.7，风险评分 0.5", True, "000001")
        assert result["decision_fallback"] is True
        assert result["confidence"] is None
        assert result["risk_score"] is None


class TestProcessSignalWithLLM:
    """
    使用真实 LLM API 的信号处理测试

    标记 @pytest.mark.ai，需要有效的 API Key
    """

    @pytest.mark.ai
    async def test_buy_signal_with_real_llm(self):
        """使用真实 LLM 处理买入信号（app/llm 新层客户端）"""
        from tests.engine.test_engine_reflection import _build_real_llm_client

        llm = _build_real_llm_client()
        if llm is None:
            pytest.skip("无可用 LLM 凭据（DEEPSEEK_API_KEY 或 ARK_API_KEY）")
        sp = SignalProcessor(llm=llm)
        result = await sp.process_signal(
            "基于技术分析，建议买入平安银行，目标价位16.50元",
            stock_symbol="000001",
        )
        assert result["action"] in ("买入", "持有")
        assert result["confidence"] is None
        assert result["risk_score"] is None
