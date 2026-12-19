/** 报告与预测验证共用的完整性说明。旧报告仅检查明确的整篇失败标记，不输出异常正文。 */
const knownReports: Record<string, string> = {
  market_report: '市场报告',
  news_report: '新闻报告',
  fundamentals_report: '基本面报告',
  sentiment_report: '情绪报告',
  short_term_capital_report: '短线资金报告',
  trader_investment_plan: '交易计划',
}

/** 判断历史报告是否含有模型写入的工具控制标签，不把请求参数当作分析结果。 */
function hasToolMarkup(value: unknown): boolean {
  if (typeof value !== 'string' || !/[<＜]/u.test(value)) return false
  return /<\s*\/?\s*\|?\s*dsml(?=[\s|:_/>-]|$)[\s|:_-]*(?:(?:function[\s_:-]*)?calls?\b|invokes?\b|parameters?\b|(?:inv|par)?$)/iu.test(value.normalize('NFKC'))
}

/** 仅替换无效的展示正文，原始报告和回放记录保留供复查。 */
export function readableReport<T>(value: T): T | string {
  return hasToolMarkup(value) ? '该节点输出了未执行的工具请求，未形成有效报告。' : value
}

/** 合并服务端完整性清单和旧报告中的明确失败标记，未选择的可选阶段不算失败。 */
export function analysisIntegrity(raw: unknown, reports?: Record<string, unknown> | null) {
  const source = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {}
  const fallback = source.summary_fallback === true
  const inputs = source.degraded_inputs
  const labels = new Set<string>()
  if (Array.isArray(inputs)) {
    for (const label of inputs) {
      if (typeof label === 'string' && label.trim()) labels.add(label.trim())
    }
  }
  if (reports) {
    for (const [name, report] of Object.entries(reports)) {
      const failed = typeof report === 'string' && /^\s*(?:❌\s*分析失败|⚠️\s*分析师未生成有效报告)/u.test(report)
      if (hasToolMarkup(report) || (!Array.isArray(inputs) && failed)) {
        labels.add(knownReports[name] ?? name)
      }
    }
  }
  const missing = labels.size ? `缺失内容包括${[...labels].join('、')}。` : ''
  let notice = ''
  if (fallback) {
    notice = `未生成有效的汇总结论。默认值不能作为预测依据。${missing}`
  } else if (labels.size) {
    notice = `部分分析未完成。${missing}请结合现有资料评估结论。`
  } else if (source.degraded === true) {
    notice = '这份报告记录了分析异常，请核对原始报告后再使用。'
  }
  return { fallback, notice }
}
