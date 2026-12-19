import copy
import json
import logging
from app.engine.orchestrator.invoker import run_node_turn
from app.llm.runner import has_tool_markup

logger = logging.getLogger("default")


# System prompt 常量收敛至 prompts/parts.py（唯一来源，注入安全约束见该文件注释）
from app.engine.prompts.parts import SUMMARY_SYSTEM_PROMPT as SYSTEM_PROMPT  # noqa: E402


# 结构完整性兜底默认值（与 submit_report summarizer schema 的 structured_summary 契约一致）
_DEFAULT_STRUCTURED_DATA = {
    "key_indicators": {
        "entry_price": "N/A",
        "target_price": "N/A",
        "stop_loss": "N/A",
        "support_level": "N/A",
        "resistance_level": "N/A",
    },
    "model_confidence": 0,
    "risk_assessment": {"level": "High", "score": 10.0, "description": "生成失败"},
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

# 输入体检：占位/失败报告的确定性识别（不依赖 LLM 判断）
_PLACEHOLDER_PREFIXES = ("⚠️", "❌")
_FAILURE_KEYWORDS = (
    "数据获取失败",
    "获取数据失败",
    "工具调用失败",
    "分析失败",
)
# 短于该长度且含失败关键字 → 整体失败说明；长报告仅个别小节失败不算无效
_INVALID_REPORT_MAX_LEN = 200
_MISSING_PLACEHOLDER = "（该项数据缺失）"
_INPUT_MISSING = "missing"
_INPUT_FAILED = "failed"
_INPUT_VALID = "valid"


def _is_invalid_report(text: str) -> bool:
    """判断报告是否为占位/整体失败说明。

    - 去除首部空白后以 `⚠️` / `❌` 开头：上游节点降级或显式失败时写入的说明文本
      （如"分析师未生成有效报告（工具调用轮数达到上限）"、
      "❌ 分析失败：带工具模式下模型输出不是合法 JSON"）
    - 含失败关键字且长度低于阈值：整体即为失败说明，而非正常报告中个别小节失败
    """
    if not text or not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith(_PLACEHOLDER_PREFIXES) or has_tool_markup(stripped):
        return True
    if len(stripped) < _INVALID_REPORT_MAX_LEN and any(k in stripped for k in _FAILURE_KEYWORDS):
        return True
    return False


def classify_summary_input(text: object) -> str:
    """确定性区分摘要输入的三类状态：未选/空槽、显式失败、有效分析。

    空字符串、纯空白、None 视为未配置或未选阶段的空槽，不计入失败；
    非空且命中占位/失败特征（如首部空白 + `❌ 分析失败`）视为显式失败；
    其余视为有效分析。长文本仅局部出现失败字样时仍按有效处理。
    """
    if text is None:
        return _INPUT_MISSING
    if not isinstance(text, str):
        text = str(text)
    if not text.strip():
        return _INPUT_MISSING
    if _is_invalid_report(text):
        return _INPUT_FAILED
    return _INPUT_VALID


def assess_summary_inputs(entries: list[tuple[str, object]]) -> dict:
    """对一组摘要输入做确定性体检（纯函数，摘要节点与单测共用）。

    entries 为 (标签, 原始文本) 列表，保持顺序。返回：
    - sanitized：标签 → 写入 prompt 的文本；缺失/失败项替换为 _MISSING_PLACEHOLDER，
      有效项原样保留，避免把异常细节送给模型
    - missing_labels：缺失与失败项标签（供提示词说明数据缺失）
    - degraded_inputs：仅实际非空失败项标签（如 ["市场报告"]），空槽不计入
    - all_non_empty_failed：存在非空输入且全部为显式失败，用于跳过 LLM 直接降级
    """
    sanitized: dict[str, str] = {}
    missing_labels: list[str] = []
    degraded_inputs: list[str] = []
    non_empty_count = 0
    failed_count = 0
    for label, raw in entries:
        status = classify_summary_input(raw)
        if status == _INPUT_MISSING:
            sanitized[label] = _MISSING_PLACEHOLDER
            missing_labels.append(label)
            continue
        non_empty_count += 1
        if status == _INPUT_FAILED:
            failed_count += 1
            degraded_inputs.append(label)
            missing_labels.append(label)
            sanitized[label] = _MISSING_PLACEHOLDER
        else:
            sanitized[label] = raw if isinstance(raw, str) else str(raw)
    return {
        "sanitized": sanitized,
        "missing_labels": missing_labels,
        "degraded_inputs": degraded_inputs,
        "all_non_empty_failed": non_empty_count > 0 and failed_count == non_empty_count,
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
) -> str:
    """构建用户消息：可控内容用 XML 边界符包裹，便于 LLM 区分指令与数据。

    占位/失败的输入已在调用前替换为 _MISSING_PLACEHOLDER，missing_labels
    记录缺失项名称，作为元信息随消息传递（避免 LLM 自行判定输入有效性）。
    trade_date 为分析基准日，供模型填写 data_cutoff。
    extra_inputs: 工作流声明的任意输入槽（非核心四报告/三字段），追加为
    <extra_inputs> 段纳入汇总。
    """
    parts = [f"请为以下公司生成结构化总结数据：{company_name}\n"]
    if trade_date:
        parts.append(f"分析基准日：{trade_date}（data_cutoff 请使用该日期或报告中的数据截止时间）\n")
    if missing_labels:
        parts.append(
            f"注：以下输入数据缺失：{'、'.join(missing_labels)}。"
            '请基于现有有效数据正常生成总结，缺失项对应字段填 "N/A"，'
            "并在 risk_assessment.description 中简要注明数据缺失。"
        )
    parts.append(f"<trader_plan>{_truncate(trader_plan, 1500)}</trader_plan>")
    parts.append(f"<final_decision>{_truncate(final_decision, 1500)}</final_decision>")
    parts.append(f"<market_report>{_truncate(market_report, 500)}</market_report>")
    parts.append(f"<news_report>{_truncate(news_report, 500)}</news_report>")
    parts.append(f"<fundamentals_report>{_truncate(fundamentals_report, 500)}</fundamentals_report>")
    parts.append(f"<sentiment_report>{_truncate(sentiment_report, 500)}</sentiment_report>")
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
    if all(isinstance(v, str) for v in value.values()):
        return False
    return any(k in value for k in ("rounds", "judge_decision", "history"))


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


def build_summary_system_prompt(horizon: str | None = None) -> str:
    """结构化总结 system prompt：基础提示词 + 投资期限锚点（显式选择期限时注入）。"""
    from app.engine.prompts.horizon import build_horizon_anchor

    return SYSTEM_PROMPT + build_horizon_anchor(horizon, role="summary")


def create_summary_agent(llm, horizon: str | None = None):
    """
    创建结构化总结智能体，负责生成前端展示所需的 JSON 数据
    """

    summary_system_prompt = build_summary_system_prompt(horizon)

    async def summary_node(state):
        logger.info("📊 [Summary Agent] 开始生成结构化总结数据...")

        # 1. 收集上下文（stage.inputs 声明化消费，P3 §4.6：输入可见性 = 声明集；
        #    不硬编码槽名：任意报告集合槽并入汇总，标量槽作为额外输入，辩论
        #    state 槽派生历史；既有 analyst_reports/trader_plan/final_decision/
        #    risk_debate_history 四槽行为逐字兼容）
        company_name = state.get("company_of_interest", "Unknown")

        stage_inputs = state.get("_stage_inputs") or {}
        all_reports: dict = {}
        extra_inputs: dict = {}
        debate_histories: list[str] = []
        for _slot_name, _value in stage_inputs.items():
            if _slot_name == "risk_debate_history":
                continue  # 既有辩论历史槽单独处理（保持旧文案顺序）
            if isinstance(_value, dict):
                if _is_debate_state(_value):
                    text = _debate_state_text(_value)
                    if text:
                        debate_histories.append(text)
                else:
                    for k, v in _value.items():
                        if isinstance(v, str):
                            if v:
                                all_reports[k] = v
                        elif v is not None:
                            extra_inputs[f"{_slot_name}.{k}"] = str(v)
            elif _value is not None and _slot_name not in ("trader_plan", "final_decision"):
                extra_inputs[_slot_name] = str(_value)

        # 核心报告（固定四键仍在对应标签位；缺项走输入体检的缺失占位）
        # 内置 default-4stage 的分析师报告键为 financial_news_report /
        # social_media_report，旧键 news_report / sentiment_report 保留兼容。
        _core_aliases = {
            "market_report": (),
            "news_report": ("financial_news_report",),
            "fundamentals_report": (),
            "sentiment_report": ("social_media_report",),
        }
        core_reports: dict = {}
        consumed_report_keys: set = set()
        for canonical_key, aliases in _core_aliases.items():
            value = all_reports.get(canonical_key, "")
            if value:
                consumed_report_keys.add(canonical_key)
            else:
                for alias in aliases:
                    if all_reports.get(alias):
                        value = all_reports[alias]
                        consumed_report_keys.add(alias)
                        break
            core_reports[canonical_key] = value
        market_report = core_reports["market_report"]
        news_report = core_reports["news_report"]
        fundamentals_report = core_reports["fundamentals_report"]
        sentiment_report = core_reports["sentiment_report"]

        # 交易计划与最终决策（field 槽）
        trader_plan = str(stage_inputs.get("trader_plan") or "")
        final_decision = str(stage_inputs.get("final_decision") or "")

        # 辩论历史（槽绑定 debate_state 整体；canonical 无 history 存储，
        # 经派生视图读取；旧形状透传；任意额外辩论 state 槽追加）
        legacy_history = _debate_state_text(stage_inputs.get("risk_debate_history"))
        risk_debate_history = "\n\n".join(t for t in [legacy_history, *debate_histories] if t)

        # 其他报告（剔除已占用核心槽的报告键，避免同一报告重复注入）
        other_reports = {
            k: v for k, v in all_reports.items() if k not in consumed_report_keys
        }

        # 输入体检（代码层确定性判断，不依赖 LLM）：
        # 占位/显式失败的报告替换为缺失占位，避免 LLM 见到失败字样或异常细节后
        # 按"真实性检查"规则把整个总结判死（历史回归：多空辩论 8k+ 字符
        # 完整，仅因市场报告为空响应占位 + 新闻小节失败即整体输出失败）。
        # 空槽（未配置/未选阶段）只记缺失，不计入 degraded_inputs。
        input_entries: list[tuple[str, object]] = [
            ("交易计划", trader_plan),
            ("最终决策", final_decision),
            ("市场报告", market_report),
            ("新闻报告", news_report),
            ("基本面报告", fundamentals_report),
            ("情绪报告", sentiment_report),
            ("风险辩论", risk_debate_history or ""),
            *other_reports.items(),
            *extra_inputs.items(),
        ]
        assessment = assess_summary_inputs(input_entries)
        sanitized = assessment["sanitized"]
        missing_labels = assessment["missing_labels"]
        degraded_inputs = assessment["degraded_inputs"]

        trader_plan_s = sanitized["交易计划"]
        final_decision_s = sanitized["最终决策"]
        market_report_s = sanitized["市场报告"]
        news_report_s = sanitized["新闻报告"]
        fundamentals_report_s = sanitized["基本面报告"]
        sentiment_report_s = sanitized["情绪报告"]
        risk_debate_s = sanitized["风险辩论"]
        other_reports_s = {k: sanitized[k] for k in other_reports}
        extra_inputs_s = {k: sanitized[k] for k in extra_inputs}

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
                        "level": "High",
                        "score": 10.0,
                        "description": "数据获取失败，无法生成报告",
                    },
                    "degraded_inputs": list(degraded_inputs),
                }
            }

        # 2. 构建 HumanMessage：可控内容用 XML 边界符包裹，便于 LLM 区分指令与数据
        user_prompt = _build_user_message(
            company_name=company_name,
            trader_plan=trader_plan_s,
            final_decision=final_decision_s,
            market_report=market_report_s,
            news_report=news_report_s,
            fundamentals_report=fundamentals_report_s,
            sentiment_report=sentiment_report_s,
            risk_debate_history=risk_debate_s,
            other_reports=other_reports_s,
            missing_labels=missing_labels,
            trade_date=str(state.get("trade_date") or ""),
            extra_inputs=extra_inputs_s or None,
        )

        # 3. 调用 LLM（submit_report 提交协议：structured_summary 的 8 字段
        #    schema 前置到工具参数，字段级校验由工具层强制；模型未调用工具 →
        #    fallback_text 降级，正文 JSON 解析降为 fallback 分支）
        try:
            submission = await run_node_turn(
                llm,
                [],
                user_prompt,
                system=summary_system_prompt,
                node_type="summarizer",
                task_id=state.get("task_id") or "",
                agent_key="summary",
                phase="summary",
                user_id=state.get("user_id") or "",
                event_sink=state.get("_event_sink"),
            )

            if submission.fields:
                # structured 提交：字段经工具 schema 校验并规范化（§4.7 表）
                structured_data = _ensure_required_fields(
                    dict(submission.fields), state, degraded_inputs=degraded_inputs
                )
            else:
                # fallback_text 提交：解析正文 JSON（原兜底链的唯一存留分支）
                content = submission.content.strip()

                # 清理可能的 markdown 标记
                if content.startswith("```json"):
                    content = content[7:]
                if content.endswith("```"):
                    content = content[:-3]
                content = content.strip()

                # 解析 JSON
                structured_data = json.loads(content)

                # 结构完整性校验：LLM 可能返回合法 JSON 但缺少必需字段
                required_keys = {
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
                missing = required_keys - set(structured_data.keys())
                if missing:
                    logger.warning(f"⚠️ [Summary Agent] LLM 返回 JSON 缺少必需字段: {missing}，使用兜底值补齐")
                structured_data = _ensure_required_fields(structured_data, state, degraded_inputs=degraded_inputs)

            logger.info(f"✅ [Summary Agent] 成功生成结构化数据（{submission.source}）: {list(structured_data.keys())}")

        except json.JSONDecodeError as e:
            logger.error(f"❌ [Summary Agent] JSON 解析失败: {e}", exc_info=True)
            logger.debug("摘要解析失败，响应字符数 %d", len(content))
            # 回退默认值（口径与其他兜底一致：confidence=0 / risk=High，
            # 不再给 50/Medium 的"看似正常"数值）
            structured_data = {
                **_default_structured_data(state),
                "risk_assessment": {"level": "High", "score": 10.0, "description": "解析失败，无法生成分析摘要"},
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
