"""投资期限锚点段：short/mid/long 三档运行时注入 system prompt，压过角色定义里的默认周期硬文案。

设计（期限贯通方案 A）：
- None/非法值 → 空串（零注入，缺省任务 prompt 与历史字节一致）
- 锚点置于 system 尾部（最高显著位），逐条点名 trader/bull/bear 角色定义中
  写死的「未来 3 天买入 / 未来 7 天卖出 / 未来 7 天协同性」等周期条款，
  要求一律按本次分析持有期重新解读
- short 档按 7 个交易日单独成文：区分历史回看窗口与预测期限，约束买入区与止损位、
  收益风险比价格锚与收益不承诺，不携带长线条款
- risk-manager / summary 随档位注入（复核并落款期限）；风险组辩手同样注入 debater 锚点

行业参照：ai-hedge-fund 的期限不进 prompt（人格语言天然对齐），我们因
seeds 角色定义存在硬文案而需要此锚点线；见 docs/投资期限贯通.md。
"""
from typing import Literal, Optional

from app.core.horizons import horizon_days_of, horizon_label

HorizonRole = Literal["analyst", "debater", "judge", "trader", "terminal", "risk_manager", "summary"]

# 交易决策的正文可区分仓位，工具的三值 action 则统一表达当前不交易。
HOLD_ACTION_HINT = '正文结论为观望、等待或暂不交易时，仍须调用 submit_report，填写 action="持有"（最终信号 Hold）'
HOLD_POSITION_HINT = "空仓观望时省略入场区间、目标价和止损价。如已有持仓，“持有”表示维持原头寸。"

_HEADER = (
    "【投资期限指令｜优先级高于角色定义中的一切周期表述】\n"
    "本次分析的投资期限为 {n} 个交易日（{label}口径）。"
    "持有期自决策日后的首个交易日起算，至第 {n} 个交易日收盘结束。"
    "基准日不计入持有期，无法核实未来开市日时仅标注交易日序号。"
)

_TRADER_OVERRIDE = """
角色定义中的以下周期条款一律按本期限重新解读，不得照抄原文天数：
- 「未来 3 天每天买入价格区间」→ 前 {entry_window} 个交易日的分批建仓参考价；
- 「未来 7 天每天卖出价格区间」→ 第 {n_minus_2} 至第 {n} 个交易日的分批止盈参考价；
- 「持有周期 短线≤7/中线≤30 个交易日」→ 本计划持有期固定为 {n} 个交易日，到期未达预期按现价择机离场；
- 单笔亏损上限与强制止损等风控纪律保持不变；止损位须匹配 {n} 日级别波动（{stop_anchor}），禁止用日内波动止损截断更长持有期。
关键点位与目标价必须与 {n} 个交易日匹配：不得以 3~7 日的短线盘口锚作为主目标位。{long_extra}"""

_SHORT_TRADER_OVERRIDE = """
角色定义中的以下周期条款一律按本期限重新解读，不得照抄原文天数：
- 「未来 3 天每天买入价格区间」→ 前 {entry_window} 个交易日的分批建仓参考价；
- 「未来 7 天每天卖出价格区间」→ 第 {n_minus_2} 至第 {n} 个交易日的分批止盈参考价；
- 「持有周期 短线≤7/中线≤30 个交易日」→ 本计划持有期固定为 {n} 个交易日，到期未达预期按现价择机离场；
- 单笔亏损上限与强制止损等风控纪律保持不变；止损位须匹配 {n} 日级别波动（{stop_anchor}），禁止用日内波动止损截断持有期。
关键点位与目标价必须与 {n} 个交易日匹配，不得另给与本次持有期冲突的预测期限。
角色定义中「过去 N 日 / 近 N 日」等历史回看窗口只作取数与证据，不得当作预测期限。
做多计划的买入区下沿必须严格高于同期生效的止损位，否则必须撤销该买入区。
收益风险比必须使用同一价格锚（入场价、止损价、目标价的同一取价时点与口径），仅作情景估算，不得承诺收益；同时写明入场、止损与止盈的触发条件。"""

_STOP_ANCHOR = {7: "参考 5 日均线破位", 20: "参考 20 日均线破位", 60: "参考 60 日均线或季度趋势破位"}
_LONG_EXTRA = (
    "长线止损参考 60 日均线/季度趋势破位；目标价以季度基本面与估值中枢为主锚，技术点位仅作建仓与止盈节奏。"
)
_TIER_FOCUS = {
    7: "以 7 个交易日窗口内的趋势、资金与事件节奏为主，明确区分历史回看窗口与 7 个交易日预测期限，给出该窗口内的关键时间点。",
    20: "以月度级别的趋势、资金与事件节奏为主，淡化日内与隔日噪声，给出 20 个交易日窗口内的关键时间点。",
    60: "以季度级别的基本面、行业景气与估值中枢为主锚，技术信号仅用于建仓与止盈节奏，给出 60 个交易日窗口内的催化剂时间线。",
}

_DEBATER_OVERRIDE = """
「短期协同性分析（未来 7 天）」「7 个交易日内上行/下行至[价格区间]」等周期表述，
一律按 {n} 个交易日窗口重新解读：协同性证据与上行/下行目标区间必须以 {n} 个交易日为评估期；
在{label}窗口内不可兑现的论据应降权（隔日资金异动仅作节奏参考，不作核心论据）。"""

_SHORT_HORIZON_SCOPE = (
    "\n历史回看窗口（如「过去 N 日 / 近 N 日」）只作取数与证据，不得当作预测期限；"
    "不得另给与本次持有期冲突的预测期限。"
)

_RISK_MANAGER_OVERRIDE = """
本次风控裁决的服务对象是 {n} 个交易日（{label}）持有期的交易计划：
- 复核交易计划的止损位、目标位与仓位节奏是否与 {n} 个交易日窗口匹配；
  以更短周期（3~7 日盘口）为依据的止损或目标必须按 {n} 日级别波动重新校准（{stop_anchor}）。
- 风控裁决摘要与执行指令中明确写出 {n} 个交易日持有期，不得继续沿用角色定义中
  「短线」「未来 7 天」等默认周期表述。"""

_SHORT_RISK_MANAGER_OVERRIDE = """
本次风控裁决的服务对象是 {n} 个交易日（{label}）持有期的交易计划：
- 复核交易计划的止损位、目标位与仓位节奏是否与 {n} 个交易日窗口匹配；
  止损位与目标位须按 {n} 日级别波动校准（{stop_anchor}）。
- 复核做多计划的买入区下沿是否严格高于同期生效的止损位；否则必须撤销该买入区。
- 复核收益风险比是否使用同一价格锚（入场价、止损价、目标价的同一取价时点与口径）、是否写明触发条件，并要求不得承诺收益。
- 风控裁决摘要与执行指令中明确写出 {n} 个交易日持有期，不得另给与本次持有期冲突的预测期限；
  历史回看窗口只作取数与证据。"""

_SUMMARY_OVERRIDE = """
本次分析的投资期限为 {n} 个交易日（{label}口径）：投资建议与风险描述必须与该持有期一致，
不得在结论中给出与之矛盾的短线或超长期限建议。"""

_SHORT_SUMMARY_OVERRIDE = """
本次分析的投资期限为 {n} 个交易日（{label}口径）：投资建议与风险描述必须与该持有期一致，
不得另给与本次持有期冲突的预测期限；历史回看窗口只作证据，不得当作预测期限。"""

_ANALYST_OVERRIDE = """
你的报告将服务于一个持有期 {n} 个交易日（{label}）的投资决策，
评估窗口与结论必须落在该期限内：{focus}
角色定义中的具体天数锚（如「短线 1-5 日」「短期 1-3 天/中期 1-2 周/长期 1-3 月」）
一律按 {n} 个交易日重新解读。"""


def _entry_window(n: int) -> int:
    """分批建仓参考窗口按期限分档：短线 3 / 中线 5 / 长线 10 个交易日"""
    if n <= 7:
        return 3
    if n <= 20:
        return 5
    return 10


def build_horizon_anchor(horizon: Optional[str], role: HorizonRole) -> str:
    """期限锚点段（以空行分隔、可直接 append 到 system prompt 末尾）。

    horizon=None 或非法值 → 空串（零注入）；short/mid/long → 按对应交易日数注入
    该角色的期限条款（short 走 7 日短线专用条款，不携带长线文案）。
    """
    n = horizon_days_of(horizon)
    if not n:
        return ""
    label = horizon_label(horizon)
    head = _HEADER.format(n=n, label=label)
    if role == "trader":
        if n == 7:
            body = _SHORT_TRADER_OVERRIDE.format(
                entry_window=_entry_window(n),
                n_minus_2=max(n - 2, 1),
                n=n,
                stop_anchor=_STOP_ANCHOR.get(n, "20 日均线破位"),
            )
        else:
            body = _TRADER_OVERRIDE.format(
                entry_window=_entry_window(n),
                n_minus_2=max(n - 2, 1),
                n=n,
                stop_anchor=_STOP_ANCHOR.get(n, "20 日均线破位"),
                long_extra=_LONG_EXTRA if n >= 60 else "",
            )
        body += (
            "\n全期只保留一套以原始价格计价的条件计划。分日安排沿用同一入场区间，"
            "禁止按固定百分比平移支撑位、贴着止损价抬高一档或另列第二组逐日价格。"
            "止损位一律取实际触发线。当前做多条件满足时，正文和 submit_report 保持"
            " 0 < stop_loss < entry_low <= entry_high < target_price，使用第一目标价。"
            "条件未满足时以观望为当前结论，写明反例、缺少的证据和重新评估条件。"
        )
    elif role in ("debater", "judge", "terminal"):
        body = _DEBATER_OVERRIDE.format(n=n, label=label)
        if n == 7:
            body += _SHORT_HORIZON_SCOPE
    elif role == "risk_manager":
        if n == 7:
            body = _SHORT_RISK_MANAGER_OVERRIDE.format(
                n=n, label=label, stop_anchor=_STOP_ANCHOR.get(n, "20 日均线破位")
            )
        else:
            body = _RISK_MANAGER_OVERRIDE.format(
                n=n, label=label, stop_anchor=_STOP_ANCHOR.get(n, "20 日均线破位")
            )
    elif role == "summary":
        template = _SHORT_SUMMARY_OVERRIDE if n == 7 else _SUMMARY_OVERRIDE
        body = template.format(n=n, label=label)
        body += "\n分清当前结论与尚未触发的情景。点位仅摘录最终获采纳的同一方案，未提供时标为缺失。"
    else:
        body = _ANALYST_OVERRIDE.format(n=n, label=label, focus=_TIER_FOCUS.get(n, ""))
    if role in ("trader", "terminal", "risk_manager"):
        body += f"\n{HOLD_ACTION_HINT}。{HOLD_POSITION_HINT}"
    return f"\n\n{head}{body}"
