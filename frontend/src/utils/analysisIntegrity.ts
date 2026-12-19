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
  // NFKC 保留竖线数量。完整控制词或输入末尾的残缺前缀均按未执行请求处理。
  const normalized = value.normalize('NFKC').toLowerCase()
  if (/<\s*\/?\s*(?:tool_calls?(?=[\s/>]|$)|\|+tool▁calls?▁(?:begin|end)\|+>)/u.test(normalized)) return true
  const tags = /<\s*(?:\/\s*)?(?:\|+\s*)?dsml(?=[\s|:_/>-]|$)[\s|:_-]*((?:function[\s_:-]+)?[a-z_]*)/gu
  const controls = ['functioncalls', 'calls', 'call', 'invoke', 'invokes', 'parameter', 'parameters']
  let match: RegExpExecArray | null
  while ((match = tags.exec(normalized)) !== null) {
    const word = match[1].replace(/[\s_:-]/gu, '')
    if (controls.includes(word)) return true
    if (tags.lastIndex === normalized.length && controls.some(name => name.startsWith(word))) return true
  }
  return false
}

/** 旧版失败占位报告的整篇失败前缀（失败说明开头，可附免责声明） */
const WHOLE_REPORT_FAILURE = /^\s*(?:❌\s*分析失败|⚠️\s*分析师未生成有效报告)/u

/** 报告事件失败原因 */
export type ReportFailureReason = 'invalid_report' | 'empty_report'

/** 实时报告条目：状态由最新序号的报告事件决定 */
export interface ReportEntry {
  key: string
  title: string
  content: string
  /** 提交来源（P3 submit_report 协议）：structured = 工具参数提交；fallback_text = 回复文本降级；'' = 旧事件无标记 */
  submission: 'structured' | 'fallback_text' | ''
  status: 'ready' | 'failed'
  reason?: ReportFailureReason
  /** 决定当前视图的报告事件序号，用于同键乱序到达时只接受最新 */
  seq: number
}

/** 报告事件输入（report_ready / report_failed） */
export interface ReportEventInput {
  event_type: 'report_ready' | 'report_failed'
  agent_key: string
  seq: number
  payload?: Record<string, unknown> | null
}

/** 仅替换无效的展示正文，原始报告和回放记录保留供复查。 */
export function readableReport<T>(value: T): T | string {
  return hasToolMarkup(value) ? '该节点输出了未执行的工具请求，未形成有效报告。' : value
}

/**
 * 判定报告正文是否为失败：空白为 empty_report，伪工具调用标签或整篇失败标记为 invalid_report。
 * 仅匹配开头的明确失败标记，正常长文中的风险提示不判失败。
 */
export function reportFailureReason(value: unknown): ReportFailureReason | null {
  if (typeof value !== 'string' || !value.trim()) return 'empty_report'
  if (hasToolMarkup(value) || WHOLE_REPORT_FAILURE.test(value)) return 'invalid_report'
  return null
}

/**
 * 按报告键合并一条 report_ready / report_failed 事件。
 * 同键只接受序号不小于当前条目的事件；成功与失败互相覆盖；失败不保留正文。
 * 返回新数组，条目按首次出现顺序排列。
 */
export function applyReportEvent(reports: ReportEntry[], event: ReportEventInput): ReportEntry[] {
  const p = event.payload ?? {}
  const key = typeof p.report_key === 'string' && p.report_key
    ? p.report_key
    : `${event.agent_key}:${event.seq}`
  const idx = reports.findIndex(r => r.key === key)
  const existing = idx >= 0 ? reports[idx] : undefined
  if (existing && event.seq < existing.seq) return reports
  const title = typeof p.title === 'string' && p.title ? p.title : existing?.title ?? key
  const seq = event.seq
  let next: ReportEntry
  if (event.event_type === 'report_failed') {
    next = {
      key,
      title,
      content: '',
      submission: '',
      status: 'failed',
      reason: p.reason === 'empty_report' ? 'empty_report' : 'invalid_report',
      seq,
    }
  } else {
    const content = typeof p.content === 'string' ? p.content : ''
    const failure = reportFailureReason(content)
    const submission = p.submission === 'structured' || p.submission === 'fallback_text' ? p.submission : ''
    if (failure) {
      next = { key, title, content: '', submission: '', status: 'failed', reason: failure, seq }
    } else {
      next = {
        key,
        title,
        content,
        submission: submission || existing?.submission || '',
        status: 'ready',
        seq,
      }
    }
  }
  if (idx < 0) return [...reports, next]
  const updated = reports.slice()
  updated[idx] = next
  return updated
}

/** 合并服务端完整性清单和旧报告中的明确失败标记，未选择的可选阶段不算失败。 */
export function analysisIntegrity(
  raw: unknown,
  reports?: Record<string, unknown> | null,
  summary?: unknown,
) {
  const source = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {}
  const fallback = source.summary_fallback === true
    || [summary, source.analysis_summary, source.investment_recommendation, source.final_signal].some(hasToolMarkup)
  const inputs = source.degraded_inputs
  const labels = new Set<string>()
  if (Array.isArray(inputs)) {
    for (const label of inputs) {
      if (typeof label === 'string' && label.trim()) labels.add(label.trim())
    }
  }
  if (reports) {
    for (const [name, report] of Object.entries(reports)) {
      const failed = typeof report === 'string' && WHOLE_REPORT_FAILURE.test(report)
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
