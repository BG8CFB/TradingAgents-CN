import copy
import json
import logging

from app.engine.orchestrator.invoker import run_node_turn
from app.engine.orchestrator.workflow.submission import (
    SUBMISSION_FAILURES,
    SUBMISSION_FALLBACK,
    Submission,
    commit_submission,
    parse_submission_object,
)
from app.engine.prompts.parts import SUMMARY_SYSTEM_PROMPT as SYSTEM_PROMPT
from app.engine.report_integrity import (
    _is_invalid_report as _is_invalid_report,
    assess_summary_inputs,
    classify_summary_input as classify_summary_input,
)
from app.utils.report_scores import optional_score

logger = logging.getLogger(__name__)


# 结构完整性兜底默认值（与 submit_report summarizer schema 的 structured_summary 契约一致）
_DEFAULT_STRUCTURED_DATA = {
    "key_indicators": {
        "entry_price": "N/A",
        "target_price": "N/A",
        "stop_loss": "N/A",
        "support_level": "N/A",
        "resistance_level": "N/A",
    },
    "model_confidence": None,
    "risk_assessment": {"level": None, "score": None, "description": "生成失败"},
    "analysis_summary": "系统错误：无法生成分析摘要",
    "investment_recommendation": "暂无建议",
    "analysis_reference": [],
    "final_signal": "Hold",
    "data_cutoff": "",
    "freshness": {},
    "uncertainty": "",
    "non_investment_advice": True,
    "experience_refs": [],
    "data_sources": [],
    "degraded": True,
    "degraded_inputs": [],
    "summary_fallback": True,
}

def _default_structured_data(state: dict | None = None) -> dict:
    """构造一份独立的兜底结构；data_cutoff 回退 state 的 trade_date。"""
    data = copy.deepcopy(_DEFAULT_STRUCTURED_DATA)
    trade_date = (state or {}).get("trade_date")
    if trade_date:
        data["data_cutoff"] = str(trade_date)
    return data


def _ensure_required_fields(
    data: dict, state: dict | None = None, *, degraded_inputs: list[str] | None = None
) -> dict:
    """补齐 LLM 返回 JSON 中缺失的字段，已有字段保留 LLM 值。

    新契约字段（data_cutoff/freshness/uncertainty/non_investment_advice/
    experience_refs/data_sources）缺失时回退默认值；data_cutoff 为空时回退
    state 的 trade_date；non_investment_advice 恒为 True。
    """
    # 必须在补齐字段前识别缺省决策，避免下游将界面兼容用的 Hold 当成有效预测。
    missing_signal = not str(data.get("final_signal") or "").strip()
    raw_risk = data.get("risk_assessment")
    defaults = _default_structured_data(state)
    for key, default_val in defaults.items():
        if key not in data or data.get(key) is None:
            data[key] = default_val
    if not isinstance(data.get("data_cutoff"), str) or not data.get("data_cutoff"):
        trade_date = (state or {}).get("trade_date")
        data["data_cutoff"] = str(trade_date) if trade_date else ""
    if not isinstance(data.get("freshness"), dict):
        data["freshness"] = {}
    if not isinstance(data.get("uncertainty"), str):
        data["uncertainty"] = ""
    if not isinstance(data.get("experience_refs"), list):
        data["experience_refs"] = []
    if not isinstance(data.get("data_sources"), list):
        data["data_sources"] = []
    if "analysis_reference" in data:
        try:
            from app.engine.orchestrator.workflow.submission import normalize_analysis_reference

            data["analysis_reference"] = normalize_analysis_reference(data.get("analysis_reference"))
        except Exception as e:  # noqa: BLE001 - 兜底解析路径不因字段归一中断
            logger.warning(f"⚠️ [Summary Agent] analysis_reference 归一失败，保留原值: {e}")
    data["non_investment_advice"] = True
    # 旧文本 JSON 绕过工具的数值校验。占位方向不能附上貌似有效的评分。
    data["model_confidence"] = None if missing_signal else optional_score(data.get("model_confidence"))
    risk = raw_risk if isinstance(raw_risk, dict) else {}
    data["risk_assessment"] = {
        **risk,
        "level": None if missing_signal else risk.get("level"),
        "score": None if missing_signal else optional_score(risk.get("score"), 10),
        "description": risk.get("description", ""),
    }
    data["summary_fallback"] = missing_signal
    data["degraded_inputs"] = list(degraded_inputs or [])
    data["degraded"] = missing_signal or bool(degraded_inputs)
    return data


def _truncate(text: str, limit: int) -> str:
    """原样返回完整文本（不截断）。

    历史上此处按 limit 截断（报告 500/决策 1500 字符），会丢弃报告后半段的
    关键结论与数据，导致结构化总结基于残缺输入生成。limit 参数保留仅为
    兼容调用签名，不再生效。
    """
    if not text or not isinstance(text, str):
        return ""
    return text


def _build_user_message(
    company_name: str,
    trader_plan: str,
    final_decision: str,
    market_report: str,
    news_report: str,
    fundamentals_report: str,
    sentiment_report: str,
    risk_debate_history: str,
    other_reports: dict,
    missing_labels: list[str] | None = None,
    trade_date: str = "",
    extra_inputs: dict | None = None,
    omitted_fields: set[str] | None = None,
) -> str:
    """构建用户消息：可控内容用 XML 边界符包裹，便于 LLM 区分指令与数据。

    占位/失败的输入已在调用前替换为 _MISSING_PLACEHOLDER，missing_labels
    记录缺失项名称，作为元信息随消息传递（避免 LLM 自行判定输入有效性）。
    trade_date 为分析基准日，供模型填写 data_cutoff。
    extra_inputs: 工作流声明的任意输入槽（非核心四报告/三字段），追加为
    <extra_inputs> 段纳入汇总。
    omitted_fields: 本次计划中未启用的字段名（如 risk_debate），不输出对应空标签。
    """
    omitted = omitted_fields or set()
    parts = [f"请为以下公司生成结构化总结数据：{company_name}\n"]
    if trade_date:
        parts.append(f"分析基准日：{trade_date}（data_cutoff 请使用该日期或报告中的数据截止时间）\n")
    if missing_labels:
        parts.append(
            f"注：以下输入数据缺失：{'、'.join(missing_labels)}。"
            '请基于现有有效数据正常生成总结，缺失项对应字段填 "N/A"，'
            "并在 risk_assessment.description 中简要注明数据缺失。"
        )
    if "trader_plan" not in omitted:
        parts.append(f"<trader_plan>{_truncate(trader_plan, 1500)}</trader_plan>")
    if "final_decision" not in omitted:
        parts.append(f"<final_decision>{_truncate(final_decision, 1500)}</final_decision>")
    if "market_report" not in omitted:
        parts.append(f"<market_report>{_truncate(market_report, 500)}</market_report>")
    if "news_report" not in omitted:
        parts.append(f"<news_report>{_truncate(news_report, 500)}</news_report>")
    if "fundamentals_report" not in omitted:
        parts.append(f"<fundamentals_report>{_truncate(fundamentals_report, 500)}</fundamentals_report>")
    if "sentiment_report" not in omitted:
        parts.append(f"<sentiment_report>{_truncate(sentiment_report, 500)}</sentiment_report>")
    if "risk_debate" not in omitted:
        parts.append(f"<risk_debate>{_truncate(risk_debate_history, 1500)}</risk_debate>")
    if other_reports:
        extra_lines = []
        for k, v in other_reports.items():
            extra_lines.append(f"- {k}: {_truncate(v, 300)}")
        parts.append(f"<other_reports>{chr(10).join(extra_lines)}</other_reports>")
    if extra_inputs:
        extra_lines = []
        for k, v in extra_inputs.items():
            extra_lines.append(f"<{k}>{_truncate(v, 1500)}</{k}>")
        parts.append(f"<extra_inputs>{chr(10).join(extra_lines)}</extra_inputs>")
    return "\n".join(parts)


def _is_debate_state(value: object) -> bool:
    """判断输入槽值是否为辩论 state（rounds/judge_decision/history 结构）。"""
    if not isinstance(value, dict) or not value:
        return False
    return any(key in value for key in ("rounds", "judge_decision", "history"))


def _debate_state_text(value: object) -> str:
    """辩论 state 槽值 → 汇总文本（内置三方走 risk_history；任意组按 rounds 拼接）。"""
    if not value:
        return ""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return str(value)
    from app.engine.orchestrator.state import risk_history

    text = risk_history(value)
    if text:
        return text
    parts: list[str] = []
    if value.get("judge_decision"):
        parts.append(str(value["judge_decision"]))
    for idx, round_data in enumerate(value.get("rounds") or []):
        if isinstance(round_data, dict):
            for side, content in round_data.items():
                if content:
                    parts.append(f"[第 {idx + 1} 轮 · {side}]\n{content}")
    return "\n\n".join(parts)


_CORE_REPORTS = {
    "market_report": ("市场报告",),
    "news_report": ("新闻报告", "financial_news_report"),
    "fundamentals_report": ("基本面报告",),
    "sentiment_report": ("情绪报告", "social_media_report"),
}


def prepare_summary_input(
    state: dict, input_scope: dict[str, tuple[str, ...]] | None = None
) -> tuple[str, dict]:
    """只汇总本次连线的输入，返回提示词与缺项体检结果。无计划时兼容原有七个必查字段。"""
    inputs = state.get("_stage_inputs") or {}
    expected = input_scope or {}
    if input_scope is not None:
        # 重跑时黑板可能留有已关闭阶段的旧值。连线存在也不能绕过本轮编译结果。
        inputs = {slot: inputs.get(slot) for slot, keys in expected.items() if keys}
    reports: dict[str, str] = {}
    extra: dict[str, str] = {}
    histories: list[str] = []
    risk_text = _debate_state_text(inputs.get("risk_debate_history"))
    if risk_text:
        histories.append(risk_text)
    # 列表绑定在 resolve_inputs 时会省略空值。仅对本次启用的报告补回空项。
    for slot, value in inputs.items():
        if slot in ("trader_plan", "final_decision", "risk_debate_history"):
            continue
        keys = expected.get(slot, ())
        if _is_debate_state(value) and not any(key in value for key in keys):
            history = _debate_state_text(value)
            if history:
                histories.append(history)
            elif expected.get(slot):
                extra[slot] = ""
        elif isinstance(value, dict) or (value is None and slot == "analyst_reports"):
            bundle = value or {}
            for key in keys:
                reports.setdefault(key, "")
            for key, text in bundle.items():
                if input_scope is not None and key not in keys:
                    continue
                if isinstance(text, str):
                    reports[key] = text
                elif text is not None:
                    extra[f"{slot}.{key}"] = str(text)
        elif value is not None or expected.get(slot):
            extra[slot] = str(value) if value is not None else ""

    # 标签用于稳定的提示词结构，缺失、失败与未选择保持三种语义。
    fields: dict[str, tuple[str, str]] = {
        "trader_plan": ("交易计划", str(inputs.get("trader_plan") or "")),
        "final_decision": ("最终决策", str(inputs.get("final_decision") or "")),
    }
    enabled = {slot for slot, keys in expected.items() if keys}
    for key, (label, *aliases) in _CORE_REPORTS.items():
        candidates = (key, *aliases)
        if any(name in reports for name in candidates):
            enabled.add(key)
        source = next((name for name in candidates if reports.get(name)), key)
        fields[key] = (label, reports.pop(source, ""))
        for name in candidates:
            if not reports.get(name):
                reports.pop(name, None)
    fields["risk_debate"] = ("风险辩论", "\n\n".join(histories))
    if expected.get("risk_debate_history"):
        enabled.add("risk_debate")
    omitted = {
        key for key, (_, value) in fields.items()
        if input_scope is not None and key not in enabled and not value
    }
    entries = [pair for key, pair in fields.items() if key not in omitted]
    assessment = assess_summary_inputs([*entries, *reports.items(), *extra.items()])
    clean = assessment["sanitized"]
    prompt = _build_user_message(
        company_name=state.get("company_of_interest", "Unknown"),
        trader_plan=clean.get("交易计划", ""),
        final_decision=clean.get("最终决策", ""),
        market_report=clean.get("市场报告", ""),
        news_report=clean.get("新闻报告", ""),
        fundamentals_report=clean.get("基本面报告", ""),
        sentiment_report=clean.get("情绪报告", ""),
        risk_debate_history=clean.get("风险辩论", ""),
        other_reports={k: clean[k] for k in reports},
        extra_inputs={k: clean[k] for k in extra},
        missing_labels=assessment["missing_labels"],
        trade_date=str(state.get("trade_date") or ""),
        omitted_fields=omitted,
    )
    return prompt, assessment


def build_summary_system_prompt(horizon: str | None = None) -> str:
    """结构化总结 system prompt：基础提示词 + 投资期限锚点（显式选择期限时注入）。"""
    from app.engine.prompts.horizon import build_horizon_anchor

    return SYSTEM_PROMPT + build_horizon_anchor(horizon, role="summary")


_SUMMARY_REQUIRED_KEYS = {
    "key_indicators",
    "model_confidence",
    "risk_assessment",
    "analysis_summary",
    "investment_recommendation",
    "final_signal",
    "data_cutoff",
    "freshness",
    "uncertainty",
    "non_investment_advice",
}


def _evidence_failure_summary(
    state: dict | None, degraded_inputs: list[str] | None, reason: str
) -> dict:
    """核验失败时只保留固定说明，不展示未经核准的数字。"""
    return {
        **_default_structured_data(state),
        "risk_assessment": {"level": None, "score": None, "description": reason},
        "analysis_summary": reason,
        "investment_recommendation": "无建议",
        "degraded": True,
        "degraded_inputs": list(degraded_inputs or []),
    }


async def _emit_structured_summary_failed(state: dict | None, reason: str) -> None:
    """证据核验失败时仅发射一次 structured_summary 的 report_failed，不写黑板。"""
    event_sink = (state or {}).get("_event_sink")
    if event_sink is None:
        return
    await commit_submission(
        Submission(content=reason, fields={}, source=SUBMISSION_FALLBACK),
        state=None,
        report_key="structured_summary",
        event_sink=event_sink,
        agent_key="summary",
        phase="summary",
    )


async def _process_summary_result(
    submission, state: dict, *, degraded_inputs: list[str] | None = None
) -> dict:
    """将一次提交/降级结果转为 structured_summary。

    证据核验失败占位保留固定失败说明、标记 degraded、发出一条键为
    structured_summary 的 report_failed，且不写黑板；其余降级文本经
    parse_submission_object 统一解析直接 JSON 与 JSON 代码块，解析失败抛
    JSONDecodeError，由调用方按原逻辑降级为 JSON 解析失败结构。
    """
    content = (submission.content or "").strip()
    if content in SUBMISSION_FAILURES:
        await _emit_structured_summary_failed(state, content)
        return _evidence_failure_summary(state, degraded_inputs, content)
    if submission.fields:
        return _ensure_required_fields(
            dict(submission.fields), state, degraded_inputs=degraded_inputs
        )
    structured_data = parse_submission_object(content)
    if structured_data is None:
        raise json.JSONDecodeError("无法解析总结 JSON", content, 0)
    missing = _SUMMARY_REQUIRED_KEYS - set(structured_data.keys())
    if missing:
        logger.warning(f"⚠️ [Summary Agent] LLM 返回 JSON 缺少必需字段: {missing}，使用兜底值补齐")
    return _ensure_required_fields(structured_data, state, degraded_inputs=degraded_inputs)


def create_summary_agent(
    llm, horizon: str | None = None, *, input_scope: dict[str, tuple[str, ...]] | None = None
):
    """
    创建结构化总结智能体，负责生成前端展示所需的 JSON 数据
    """

    summary_system_prompt = build_summary_system_prompt(horizon)

    async def summary_node(state):
        logger.info("📊 [Summary Agent] 开始生成结构化总结数据...")

        user_prompt, assessment = prepare_summary_input(state, input_scope)
        missing_labels = assessment["missing_labels"]
        degraded_inputs = assessment["degraded_inputs"]

        # 全部非空输入均显式失败 → 不调 LLM，直接返回诚实失败结构。
        # 输入全为空（如上游未产出任何报告）时不短路，仍交给 LLM 按
        # SYSTEM_PROMPT 的真实性检查处理，保持既有空态行为不变。
        if assessment["all_non_empty_failed"]:
            logger.warning(f"⚠️ [Summary Agent] 全部输入无效（{missing_labels}），跳过 LLM 调用，直接返回失败结构")
            return {
                "structured_summary": {
                    **_default_structured_data(state),
                    "analysis_summary": "数据获取失败，无法生成报告",
                    "investment_recommendation": "无建议",
                    "risk_assessment": {
                        "level": None,
                        "score": None,
                        "description": "数据获取失败，无法生成报告",
                    },
                    "degraded_inputs": list(degraded_inputs),
                }
            }

        # 调用 LLM（submit_report 提交协议：structured_summary 的 8 字段
        #    schema 前置到工具参数，字段级校验由工具层强制；模型未调用工具 →
        #    fallback_text 降级，正文 JSON 解析降为 fallback 分支）
        submission = None
        try:
            submission = await run_node_turn(
                llm,
                [],
                user_prompt,
                system=summary_system_prompt,
                node_type="summarizer",
                state=state,
                task_id=state.get("task_id") or "",
                agent_key="summary",
                phase="summary",
                user_id=state.get("user_id") or "",
                event_sink=state.get("_event_sink"),
            )
            structured_data = await _process_summary_result(
                submission, state, degraded_inputs=degraded_inputs
            )
            if structured_data.get("summary_fallback"):
                logger.warning("总结缺少可用信号，返回降级结果（%s）", submission.source)
            else:
                logger.info("总结生成完成（%s）", submission.source)

        except json.JSONDecodeError as e:
            logger.error(f"❌ [Summary Agent] JSON 解析失败: {e}", exc_info=True)
            logger.debug("摘要解析失败，响应字符数 %d", len(submission.content) if submission else 0)
            structured_data = {
                **_default_structured_data(state),
                "risk_assessment": {"level": None, "score": None, "description": "解析失败，无法生成分析摘要"},
                "analysis_summary": "JSON解析失败，无法生成分析摘要",
                "degraded": True,
                "degraded_inputs": list(degraded_inputs),
            }
        except Exception as e:
            logger.error(f"❌ [Summary Agent] 生成失败: {e}", exc_info=True)
            # 即使失败也要返回空字典，防止图执行中断
            structured_data = {
                **_default_structured_data(state),
                "analysis_summary": "系统错误：无法生成分析摘要",
                "degraded": True,
                "degraded_inputs": list(degraded_inputs),
            }

        return {"structured_summary": structured_data}

    return summary_node
