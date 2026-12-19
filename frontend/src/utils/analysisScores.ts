/** 同一指标在摘要中以分数表示，在交易员原始提交中以比例表示。 */
type Summary = Record<string, unknown> | null | undefined

const levels = new Map([
  ['low', '低'], ['medium', '中等'], ['high', '高'],
  ...['低', '中低', '中等', '中高', '高'].map(label => [label, label] as const),
])

/** 只带行情证据时没有运行总结，允许显示独立决策。 */
export function hasSummary(summary: Summary): boolean {
  return !!summary && (summary.summary_fallback === true ||
    ['final_signal', 'analysis_summary', 'model_confidence', 'risk_assessment', 'investment_recommendation']
      .some(key => key in summary))
}

function numeric(value: unknown, max: number): number | null {
  if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return null
  const score = Number(value)
  return Number.isFinite(score) && score >= 0 && score <= max ? score : null
}

/** 返回百分制分数。有摘要时不从其它来源补分，兼容无摘要的存档比例。 */
export function analysisPoints(summary: Summary, legacy: unknown): number | null {
  if (summary && hasSummary(summary)) {
    return summary.summary_fallback === true ? null : numeric(summary.model_confidence, 100)
  }
  const score = numeric(legacy, 100)
  if (score == null) return null
  return score <= 1 ? Number((score * 100).toFixed(10)) : score
}

/** 展示模型评分，缺分不显示百分号，小数分不截断为零分。 */
export function confidenceLabel(points: number | null): string {
  if (points == null) return '暂无'
  return String(Number.isInteger(points) ? points.toFixed(1) : points) + '%'
}

/** 风险分制为 0–10，档位与数值各自可缺，不以中等替代未知。 */
export function riskDisplay(summary: Summary, legacyLevel?: unknown) {
  const active = hasSummary(summary)
  const assessment = active && summary?.summary_fallback !== true
    ? summary?.risk_assessment as { level?: unknown; score?: unknown } | null
    : null
  const source = active ? assessment?.level : legacyLevel
  const level = typeof source === 'string' ? levels.get(source.trim().toLowerCase()) ?? null : null
  return { level, score: numeric(assessment?.score, 10) }
}
