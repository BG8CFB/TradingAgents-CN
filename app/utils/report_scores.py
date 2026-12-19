"""报告分数的来源和量纲。缺失、无效与真实零分必须可区分。"""

import math
from typing import Any


_RISK_LABELS = {"low": "低", "medium": "中等", "high": "高", "低": "低", "中等": "中等", "高": "高"}


# 无降级标记的历史摘要只匹配完整占位文案，避免误伤披露了部分输入失败的有效结论。
_PLACEHOLDER_SUMMARIES = {
    "解析失败", "系统错误", "数据获取失败", "无法生成",
    "JSON解析失败，无法生成分析摘要", "解析失败，无法生成分析摘要",
    "系统错误：无法生成分析摘要", "数据获取失败，无法生成报告",
}


def is_placeholder_summary(summary: dict) -> bool:
    """按显式标记或旧版完整失败文案识别占位摘要，保留局部数据缺失的正常报告。"""
    text = str(summary.get("analysis_summary") or "").strip().rstrip("。.")
    return summary.get("summary_fallback") is True or text in _PLACEHOLDER_SUMMARIES


def summary_for_read(raw: Any) -> dict:
    """给未标记的旧失败摘要附上降级标志，不修改原始存档。"""
    if not isinstance(raw, dict):
        return {}
    if is_placeholder_summary(raw):
        return {**raw, "summary_fallback": True}
    return raw


def optional_score(value: Any, maximum: float = 100.0) -> float | None:
    """解析指定上限以内的非负有限数。保留零，拒绝布尔和不合法的旧档数值。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return score if math.isfinite(score) and 0 <= score <= maximum else None


def decision_ratio(value: Any) -> float | None:
    """交易决策以比例保存，兼容明确超过 1 的早期百分数。"""
    score = optional_score(value)
    return score / 100 if score is not None and score > 1 else score


def decision_percentage(value: Any) -> str:
    """把决策比例格式化为可读百分数，缺失的结果不加单位。"""
    ratio = decision_ratio(value)
    return f"{ratio:.1%}" if ratio is not None else "暂无"


def report_scores(doc: dict, *, report_api: bool = False) -> tuple[float | None, str | None]:
    """按报告来源返回置信度与风险档位，任务按分制，报告 API 的摘要按比例。

    历史无摘要的顶层分数沿用存档单位。存在真实摘要时，缺分也不从
    另一决策借用。老版本失败摘要中的零和最高风险只用于占位。
    """
    summary = doc.get("structured_summary")
    if isinstance(summary, dict) and is_placeholder_summary(summary):
        return None, None
    # 未运行总结时也会有 data_evidence；它不能取代独立的交易决策。
    summary_fields = {"final_signal", "analysis_summary", "model_confidence", "risk_assessment", "investment_recommendation"}
    if isinstance(summary, dict) and not summary_fields.isdisjoint(summary):
        points = optional_score(summary.get("model_confidence"))
        risk = summary.get("risk_assessment")
        level = risk.get("level") if isinstance(risk, dict) else None
        label = _RISK_LABELS.get(str(level or "").strip().lower())
        if report_api and points is not None:
            points /= 100
        return points, label

    decision = doc.get("decision")
    if not isinstance(decision, dict):
        decision = {}
    if decision.get("decision_fallback") is True:
        return None, None
    ratio = decision_ratio(decision.get("confidence"))
    if ratio is not None and decision.get("confidence_score") is None:
        score = ratio if report_api else ratio * 100
    else:
        score = optional_score(doc.get("confidence_score", decision.get("confidence_score")))
    level = doc.get("risk_level") or decision.get("risk_level")
    return score, level.strip() if isinstance(level, str) and level.strip() else None
