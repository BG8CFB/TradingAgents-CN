"""期限贯通 prompt 注入测试：short/mid/long 注入锚点、None/非法值零注入、state 键集不变。

红线（golden 基线零重生成）：horizon 不进 state 顶层键、不进事件序列——
本文件内置键集一致性断言局部复验该红线。
"""
from typing import Any, Dict, List, Optional

import pytest

from app.engine.orchestrator.pipeline import PipelineDeps, run_pipeline
from app.engine.prompts.horizon import build_horizon_anchor
from app.llm.core.base import BaseLLMClient, StreamEvent
from app.llm.core.types import (
    ChatResponse,
    Message,
    Role,
    StopReason,
    TextBlock,
    Usage,
)

BASKET = [
    "market-analyst",
    "financial-news-analyst",
    "china-market-analyst",
    "short-term-capital-analyst",
]

ANCHOR_MARK = "【投资期限指令"
ROLES = ("analyst", "debater", "judge", "trader", "risk_manager", "summary", "terminal")


class _RecordingClient(BaseLLMClient):
    """固定单轮回复并录制每次调用的 system prompt（真实子类，非 mock 库）"""

    protocol = "test"
    model = "test-model"

    def __init__(self, text: str):
        self._text = text
        self.systems: List[Optional[str]] = []

    async def chat(self, messages, system=None, **kwargs) -> ChatResponse:
        self.systems.append(system)
        return self._resp()

    async def chat_stream(self, messages, system=None, **kwargs):
        self.systems.append(system)
        yield StreamEvent("message", response=self._resp())

    async def count_tokens(self, messages) -> int:
        return 16

    def _resp(self) -> ChatResponse:
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text=self._text)]),
            stop_reason=StopReason.END_TURN,
            usage=Usage(input_tokens=10, output_tokens=5),
            model="test-model",
        )


async def _run_with_horizon(horizon: Any):
    analyst = _RecordingClient("分析师报告：均线多头排列。")
    debate = _RecordingClient("阶段输出：综合判断为积极。")
    config: Dict[str, Any] = {
        "phase2_enabled": True,
        "phase3_enabled": False,
        "phase2_debate_rounds": 1,
    }
    if horizon is not None:
        config["horizon"] = horizon
    state = await run_pipeline(
        deps=PipelineDeps(analyst_client=analyst, debate_client=debate, toolkit=None, config=config),
        company_name="000001",
        trade_date="2026-10-28",
        selected_analysts=BASKET,
    )
    return state, analyst, debate


class TestAnchorBuilder:
    def test_none_and_invalid_return_empty(self):
        for horizon in (None, "", "bogus", "week", " "):
            for role in ROLES:
                assert build_horizon_anchor(horizon, role) == ""

    def test_short_anchor_all_roles(self):
        for role in ROLES:
            a = build_horizon_anchor("short", role)
            assert ANCHOR_MARK in a
            assert "7 个交易日" in a
            assert "短线口径" in a
            # 7 日档不得携带长线条款
            assert "长线" not in a
            assert "60 日均线" not in a
            assert "季度" not in a

    @pytest.mark.parametrize("horizon", ["short", "mid", "long"])
    def test_price_conditions_are_consistent_across_horizons(self, horizon):
        plan = build_horizon_anchor(horizon, "trader")
        assert "0 < stop_loss < entry_low <= entry_high < target_price" in plan
        assert "分日安排沿用同一入场区间" in plan and "止损位一律取实际触发线" in plan
        assert "尚未触发的情景" in build_horizon_anchor(horizon, "summary")

    @pytest.mark.parametrize("horizon", ["short", "mid", "long"])
    def test_observation_date_rule_reaches_all_roles(self, horizon):
        for role in ROLES:
            anchor = build_horizon_anchor(horizon, role)
            assert anchor.count("无法核实未来开市日时仅标注交易日序号") == 1
            assert "基准日不计入" in anchor

    @pytest.mark.parametrize("horizon", ["short", "mid", "long"])
    def test_hold_action_guidance_only_reaches_decision_roles(self, horizon):
        from app.engine.agents.generic_node import _horizon_anchor
        from app.engine.agents.stage_3.risk_manager import build_risk_manager_system_prompt

        judge = build_horizon_anchor(horizon, "judge")
        terminal = _horizon_anchor(horizon, "terminal")
        assert terminal.startswith(judge) and terminal == build_horizon_anchor(horizon, "terminal")
        for prompt in (
            build_horizon_anchor(horizon, "trader"),
            terminal,
            build_risk_manager_system_prompt("环境", "角色定义", horizon),
        ):
            assert prompt.count('action="持有"') == 1
            assert all(word in prompt for word in ("观望", "等待", "暂不交易", "submit_report", "Hold"))
            assert "空仓" in prompt and "已有持仓" in prompt
            assert "省略入场区间、目标价和止损价" in prompt
        for role in ("analyst", "debater", "judge", "summary"):
            assert 'action="持有"' not in build_horizon_anchor(horizon, role)

    def test_short_trader_plan_constraints(self):
        t = build_horizon_anchor("short", "trader")
        # 角色定义硬文案按 7 日重解读，卖出窗口落在第 5–7 个交易日
        assert "未来 3 天每天买入价格区间" in t
        assert "未来 7 天每天卖出价格区间" in t
        assert "第 5 至第 7 个交易日" in t
        assert "持有期固定为 7 个交易日" in t
        assert "参考 5 日均线破位" in t
        # 不得另给冲突期限，历史回看与预测期限分离
        assert "不得另给与本次持有期冲突的预测期限" in t
        assert "2–6 周" not in t
        assert "历史回看窗口" in t and "不得当作预测期限" in t
        # 做多买入区下沿严格高于同期止损位，否则撤销
        assert "买入区下沿必须严格高于" in t
        assert "必须撤销该买入区" in t
        # 收益风险比同一价格锚，说明触发条件，不承诺收益
        assert "同一价格锚" in t
        assert "不得承诺收益" in t
        assert "触发条件" in t
        assert "更长持有期" not in t

    def test_short_risk_debater_summary_constraints(self):
        r = build_horizon_anchor("short", "risk_manager")
        assert ANCHOR_MARK in r and "7 个交易日" in r
        assert "参考 5 日均线破位" in r
        assert "买入区下沿是否严格高于" in r and "必须撤销该买入区" in r
        assert "同一价格锚" in r and "触发条件" in r and "不得承诺收益" in r
        assert "更短周期" not in r and "不得继续沿用角色定义" not in r
        assert "2–6 周" not in r
        assert "长线" not in r and "60 日均线" not in r

        for role in ("debater", "judge"):
            d = build_horizon_anchor("short", role)
            assert ANCHOR_MARK in d and "7 个交易日" in d
            assert "历史回看窗口" in d and "不得当作预测期限" in d
            assert "不得另给与本次持有期冲突的预测期限" in d
            assert "2–6 周" not in d
            assert "长线" not in d and "60 日均线" not in d

        s = build_horizon_anchor("short", "summary")
        assert ANCHOR_MARK in s and "7 个交易日" in s
        assert "不得另给与本次持有期冲突的预测期限" in s and "历史回看窗口" in s
        assert "2–6 周" not in s
        assert "长线" not in s and "60 日均线" not in s

        a = build_horizon_anchor("short", "analyst")
        assert "7 个交易日窗口" in a and "历史回看窗口" in a
        assert "短线 1-5 日" in a

    def test_mid_long_anchor_content(self):
        for horizon, n in (("mid", 20), ("long", 60)):
            for role in ("analyst", "debater", "judge", "trader"):
                a = build_horizon_anchor(horizon, role)
                assert ANCHOR_MARK in a
                assert f"{n} 个交易日" in a
        # trader 版逐条重解读硬文案
        t = build_horizon_anchor("mid", "trader")
        assert "未来 3 天每天买入价格区间" in t
        assert "未来 7 天每天卖出价格区间" in t
        assert "持有周期" in t
        assert "20 日均线破位" in t
        assert "以更短周期（3~7 日盘口）" not in t
        # long 版止损锚升级
        long_t = build_horizon_anchor("long", "trader")
        assert "60 日均线" in long_t
        assert "长线止损参考 60 日均线/季度趋势破位" in long_t
        # mid 保留原风控表述，不混入 short 专用买入区条款
        mid_r = build_horizon_anchor("mid", "risk_manager")
        assert "以更短周期（3~7 日盘口）" in mid_r
        assert "撤销该买入区" not in mid_r


@pytest.mark.asyncio
@pytest.mark.usefixtures("workflow_replay_db")
class TestPipelineInjection:
    async def test_mid_injects_all_roles(self):
        _, analyst, debate = await _run_with_horizon("mid")
        # 分析师（analyst client）与辩论链（debate client：trader 也走 debate_client）
        assert analyst.systems and all(s and ANCHOR_MARK in s and "20 个交易日" in s for s in analyst.systems)
        assert debate.systems and all(s and ANCHOR_MARK in s and "20 个交易日" in s for s in debate.systems)

    async def test_short_injects_all_roles(self):
        _, analyst, debate = await _run_with_horizon("short")
        assert analyst.systems and all(
            s and ANCHOR_MARK in s and "7 个交易日" in s and "短线口径" in s for s in analyst.systems
        ), "分析师未注入 7 日短线锚点"
        assert debate.systems and all(
            s and ANCHOR_MARK in s and "7 个交易日" in s and "短线口径" in s for s in debate.systems
        ), "trader/辩手/裁决未注入 7 日短线锚点"

    async def test_none_and_invalid_inject_nothing(self):
        for horizon in (None, "bogus"):
            _, analyst, debate = await _run_with_horizon(horizon)
            assert not any(s and ANCHOR_MARK in s for s in analyst.systems)
            assert not any(s and ANCHOR_MARK in s for s in debate.systems)

    async def test_state_top_level_keys_unchanged(self):
        """golden 红线局部复验：horizon 不进 state 顶层键集"""
        base_state, _, _ = await _run_with_horizon(None)
        mid_state, _, _ = await _run_with_horizon("mid")
        short_state, _, _ = await _run_with_horizon("short")
        assert set(base_state.keys()) == set(mid_state.keys()) == set(short_state.keys())


class TestRiskManagerAndSummaryInjection:
    def test_builder_new_roles(self):
        r = build_horizon_anchor("mid", "risk_manager")
        s = build_horizon_anchor("long", "summary")
        assert ANCHOR_MARK in r and "止损位" in r and "20 日均线破位" in r
        assert ANCHOR_MARK in s and "60 个交易日" in s
        assert ANCHOR_MARK in build_horizon_anchor("short", "risk_manager")
        assert "7 个交易日" in build_horizon_anchor("short", "risk_manager")
        assert "7 个交易日" in build_horizon_anchor("short", "summary")
        assert build_horizon_anchor(None, "summary") == ""

    def test_system_prompt_builders(self):
        from app.engine.agents.stage_3.risk_manager import build_risk_manager_system_prompt
        from app.engine.agents.stage_4.summary_agent import build_summary_system_prompt

        rm_mid = build_risk_manager_system_prompt("ctx", "角色定义", "mid")
        assert ANCHOR_MARK in rm_mid and "20 个交易日" in rm_mid
        rm_short = build_risk_manager_system_prompt("ctx", "角色定义", "short")
        assert ANCHOR_MARK in rm_short and "7 个交易日" in rm_short
        assert "参考 5 日均线破位" in rm_short

        sum_long = build_summary_system_prompt("long")
        assert ANCHOR_MARK in sum_long and "60 个交易日" in sum_long
        sum_short = build_summary_system_prompt("short")
        assert ANCHOR_MARK in sum_short and "7 个交易日" in sum_short
        sum_none = build_summary_system_prompt(None)
        assert ANCHOR_MARK not in sum_none

    def test_risk_debator_factory_horizon_contract(self):
        import inspect

        from app.engine.agents.stage_3.debator_factory import create_debator

        param = inspect.signature(create_debator).parameters["horizon"]
        assert param.kind is inspect.Parameter.KEYWORD_ONLY
        assert param.default is None
        assert 'build_horizon_anchor(horizon, role="debater")' in inspect.getsource(create_debator)
        # 无 horizon 参数兼容旧调用
        node = create_debator(None, side="risky")
        assert callable(node)

    def test_materializer_passes_horizon(self):
        import inspect

        from app.engine.orchestrator.workflow import node_types

        src = inspect.getsource(node_types)
        assert "create_risk_manager(\n            deps.debate_client, deps.risk_manager_memory, horizon=_horizon(deps)" in src
        assert "side=_BUILTIN_RISK_SIDES[node.slug],\n            group=context.group,\n            horizon=horizon," in src

    @pytest.mark.parametrize(("horizon", "days"), [("short", 7), ("long", 60)])
    def test_summary_materializer_applies_horizon(self, horizon, days):
        """用实际物化得到的系统提示检查期限，避免依赖工厂调用的换行或参数顺序。"""
        import inspect

        from app.engine.orchestrator.workflow import node_types
        from app.engine.orchestrator.workflow.plan import PlannedNode

        node = PlannedNode(slug="summary", kind="summarizer", node_name="Summary", event_key="summary")
        deps = PipelineDeps(
            analyst_client=None, debate_client=None, toolkit=None, config={"horizon": horizon}
        )
        agent = node_types._materialize_summarizer(node, deps, node_types.NodeMaterializeContext())
        prompt = inspect.getclosurevars(agent).nonlocals["summary_system_prompt"]
        assert ANCHOR_MARK in prompt and f"{days} 个交易日" in prompt
