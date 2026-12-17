/**
 * 将后端 check_required_inputs 的逐节点警告合并为可读摘要：
 * 按缺失报告键聚合受影响节点，避免同一缺失在界面上重复铺满列表。
 */
const REPORT_KEY_LABELS: Record<string, string> = {
  market_report: '市场技术报告',
  short_term_capital_report: '短线资金报告',
  fundamentals_report: '基本面报告',
  news_report: '财经新闻报告',
  social_media_report: '新闻舆情报告',
  china_market_report: '中国市场报告',
  bull_researcher: '多头研究报告',
  bear_researcher: '空头研究报告',
  research_team_decision: '研究部主管裁决',
  trader_investment_plan: '交易员投资计划',
  risk_manager_decision: '风险管理裁决',
  risk_debate_history: '风险管理辩论记录',
}

const NODE_WARNING_RE = /节点 '([^']+)' 的必需输入 '([^']+)'/

export function summarizeWorkflowWarnings(
  warnings: string[] | undefined,
  displayNames?: Record<string, string>,
): string {
  if (!warnings?.length) return ''
  const byKey = new Map<string, Set<string>>()
  const extras: string[] = []
  for (const warning of warnings) {
    const matched = NODE_WARNING_RE.exec(warning)
    if (!matched) {
      extras.push(warning)
      continue
    }
    const [, node, key] = matched
    if (!byKey.has(key)) byKey.set(key, new Set())
    byKey.get(key)!.add(node)
  }
  const parts: string[] = []
  for (const [key, nodes] of byKey) {
    const label = REPORT_KEY_LABELS[key] || key
    const nodeNames = [...nodes].map((node) => displayNames?.[node] || node).join('、')
    parts.push(`缺少「${label}」，影响 ${nodeNames}`)
  }
  const summary = parts.join('；')
  if (extras.length) {
    return [summary, ...extras].filter(Boolean).join('；')
  }
  return summary
}
