"""报告内容完整性与报告事件判定（纯函数 + 统一事件发射助手）。

摘要输入体检与报告就绪事件共用同一套“占位/失败说明”判别规则：
- 以已知整篇失败标记开头的说明文本
- 含 DSML/XML 伪工具控制标签（has_tool_markup）
- 短于阈值且含失败关键字：整体失败说明，而非正常长篇中的个别小节失败
- 空白内容/None：视为空报告

依赖方向：本模块只依赖 app.llm 与公共工具，不反向依赖 app.engine 其它模块，避免循环导入。
"""

import re
from typing import Any

from app.llm.events import REPORT_CONTENT_MAX_CHARS
from app.utils.report_scores import is_placeholder_summary
from app.utils.tool_markup import has_tool_markup

# 输入体检：占位/失败报告的确定性识别（不依赖 LLM 判断）
_PLACEHOLDER_PREFIXES = ("⚠️ 分析师未生成有效报告", "❌ 分析失败")
_NODE_FAILURE = re.compile(
    r"⚠️ [^\n]*未能生成有效(?:裁决报告|报告|投资计划|辩论内容|内容)|❌ [^\n]*研究员节点执行失败："
)
# 辩论报告由多轮正文拼接，自动添加的标题不能单独充当有效内容。
_DEBATE_HEADING = re.compile(r"^## (?:初始报告|初始观点|第 \d+ 轮辩论(?:报告)?)：[^\n]*$", re.MULTILINE)
_VALID_ACTIONS = {"买入", "卖出", "持有", "观望", "看多", "看空", "中性", "buy", "sell", "hold"}
_FALLBACK_REASONS = {
    "无建议",
    "暂无建议",
    "输入信号无效，默认持有建议",
    "输入数据无效，默认持有建议",
    "未开启深度决策阶段，未生成最终决策",
    "信号处理初始化失败",
}
_FAILURE_KEYWORDS = (
    "数据获取失败",
    "获取数据失败",
    "工具调用失败",
    "分析失败",
)
_FAILURE_ONLY = re.compile(r"[^，。；,;：:\n]*(?:" + "|".join(_FAILURE_KEYWORDS) + r")(?:[：:][^，。；,;\n]*)?")
# 短于该长度且含失败关键字 → 整体失败说明；长报告仅个别小节失败不算无效
_INVALID_REPORT_MAX_LEN = 200
_MISSING_PLACEHOLDER = "（该项数据缺失）"
_INPUT_MISSING = "missing"
_INPUT_FAILED = "failed"
_INPUT_VALID = "valid"

# 报告事件类型与固定失败原因
REPORT_EVENT_READY = "report_ready"
REPORT_EVENT_FAILED = "report_failed"
REPORT_REASON_INVALID = "invalid_report"
REPORT_REASON_EMPTY = "empty_report"

REPORT_CONTENT_VALID = "valid"
REPORT_CONTENT_EMPTY = "empty"
REPORT_CONTENT_INVALID = "invalid"


def _is_failure_notice(text: str) -> bool:
    text = text.rstrip("。.")
    return (
        not text
        or text == _MISSING_PLACEHOLDER
        or text in _FALLBACK_REASONS
        or text.startswith(_PLACEHOLDER_PREFIXES)
        or _NODE_FAILURE.match(text) is not None
        or is_placeholder_summary({"analysis_summary": text})
        or has_tool_markup(text)
    )


def _is_invalid_report(text: object) -> bool:
    """判断报告是否为占位/整体失败说明。

    - 仅匹配明确的整篇失败标记，保留开头有风险提示的正常报告。
      （如"分析师未生成有效报告（工具调用轮数达到上限）"、
      "❌ 分析失败：带工具模式下模型输出不是合法 JSON"）
    - 含失败关键字且长度低于阈值：整体即为失败说明，而非正常报告中个别小节失败
    """
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    if _is_failure_notice(stripped):
        return True
    if _DEBATE_HEADING.match(stripped):
        return all(_is_invalid_report(section) for section in _DEBATE_HEADING.split(stripped))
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


def classify_report_content(content: object) -> str:
    """报告内容 → 报告事件判定（valid / empty / invalid）。

    复用摘要输入判别逻辑区分“明确失败/工具控制标签”与正常长篇局部失败；
    空白（含 None/纯空白）单独归为 empty，供事件携带 empty_report 原因。
    """
    status = classify_summary_input(content)
    if status == _INPUT_MISSING:
        return REPORT_CONTENT_EMPTY
    if status == _INPUT_FAILED:
        return REPORT_CONTENT_INVALID
    return REPORT_CONTENT_VALID


def _has_conclusion(text: object) -> bool:
    """短摘要和理由可能同时交代局部失败与结论，不能套用整篇报告的短文关键词规则。"""
    if not isinstance(text, str):
        return False
    stripped = text.strip().rstrip("。.")
    return not _is_failure_notice(stripped) and _FAILURE_ONLY.fullmatch(stripped) is None


def has_analysis_output(result: dict) -> bool:
    """判断保存前结果是否有可交付正文、非占位摘要或独立交易决策，不改写原始数据。

    只含证据的摘要、缺省方向与失败说明均不能代表分析完成。旧接口在没有分项
    产物时允许仅提供顶层摘要，避免自动派生的摘要掩盖明确失败。
    """
    if not isinstance(result, dict):
        return False
    reports = result.get("reports")
    if isinstance(reports, dict) and any(not _is_invalid_report(text) for text in reports.values()):
        return True

    summary = result.get("structured_summary")
    if isinstance(summary, dict) and summary.get("summary_fallback") is not True:
        if _has_conclusion(summary.get("analysis_summary")):
            return True

    decision = result.get("decision")
    if isinstance(decision, dict) and decision.get("decision_fallback") is not True:
        action = decision.get("action") or decision.get("signal")
        if isinstance(action, str) and action.strip().lower() in _VALID_ACTIONS:
            # 兼容仅提交动作的结构化决策，但旧版失败说明不能为默认 Hold 背书。
            return all(
                _has_conclusion(text)
                for text in (decision.get("reasoning"), decision.get("reason"), decision.get("summary"))
                if isinstance(text, str) and text.strip()
            )

    if reports or decision or summary:
        return False
    return _has_conclusion(result.get("summary"))


async def emit_report_event(
    event_sink: Any,
    *,
    agent_key: str,
    phase: str,
    report_key: str,
    title: str,
    content: object,
    submission: str | None = None,
) -> None:
    """按统一完整性规则发射报告事件（pipeline 与 submission 共用）。

    有效稿保持 report_ready 原字段与顺序（submission 仅在提供时附加在末尾）；
    空白内容仅发 report_failed/empty_report，明确失败、占位与工具控制标签仅发
    report_failed/invalid_report；失败事件携带原 agent_key、phase、report_key、
    title 与固定 reason，不携带报告原文。异常由调用方按既有策略捕获。
    """
    status = classify_report_content(content)
    if status == REPORT_CONTENT_VALID:
        text = content if isinstance(content, str) else str(content)
        payload: dict[str, Any] = {
            "agent_key": agent_key,
            "phase": phase,
            "report_key": report_key,
            "title": title,
            "content": text[:REPORT_CONTENT_MAX_CHARS],
        }
        if submission is not None:
            payload["submission"] = submission
        await event_sink.emit(REPORT_EVENT_READY, **payload)
        return
    reason = REPORT_REASON_EMPTY if status == REPORT_CONTENT_EMPTY else REPORT_REASON_INVALID
    await event_sink.emit(
        REPORT_EVENT_FAILED,
        agent_key=agent_key,
        phase=phase,
        report_key=report_key,
        title=title,
        reason=reason,
    )
