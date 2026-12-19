import assert from 'node:assert/strict'
import test from 'node:test'
import {
  analysisIntegrity,
  applyReportEvent,
  readableReport,
  reportFailureReason,
  type ReportEntry,
} from '../src/utils/analysisIntegrity.ts'

test('旧报告的未执行工具请求独立于旧降级清单，保留正常工具名称', () => {
  const raw = '<｜DSML｜ calls>\n<｜DSML｜ invoke name="calc_batch">\n</｜DSML｜ calls>'
  const result = analysisIntegrity({ degraded: false, degraded_inputs: [] }, {
    market_report: raw, short_term_capital_report: '＜｜ＤＳＭＬ｜ parameter',
  })
  assert.match(result.notice, /市场报告、短线资金报告/)
  assert.match(String(readableReport(raw)), /未形成有效报告/)
  assert.doesNotMatch(String(readableReport(raw)), /calc_batch|DSML/)
  assert.equal(readableReport('已用 calc_batch 计算均线。'), '已用 calc_batch 计算均线。')
})

test('多竖线的工具请求在旧正文、摘要和历史就绪事件中均判为未完成', () => {
  const originals = [
    '<tool_call>submit_report</tool_call>',
    '＜／ＴＯＯＬ＿ＣＡＬＬＳ＞',
    '<｜tool▁calls▁begin｜>',
    '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="calc_batch">\n</｜｜DSML｜｜ calls>',
    '分析正文＜／｜｜ＤＳＭＬ｜｜ parameter name="tasks"＞',
    '正常开头</|||dsml|||function_calls>',
    '<|||DSML:para',
    '</｜｜DSML｜｜ inv',
  ]
  for (const raw of originals) {
    assert.equal(reportFailureReason(raw), 'invalid_report')
    assert.match(analysisIntegrity({ degraded: false, degraded_inputs: [] }, { market_report: raw }).notice, /市场报告/)
    assert.equal(analysisIntegrity({}, {}, raw).fallback, true)
    assert.equal(analysisIntegrity({ analysis_summary: raw }).fallback, true)
    assert.doesNotMatch(String(readableReport(raw)), /calc_batch|DSML/)
    const previous = applyReportEvent([], {
      event_type: 'report_ready', agent_key: 'market', seq: 27,
      payload: { report_key: 'market_report', content: raw, submission: 'fallback_text' },
    })
    assert.equal(previous[0].status, 'failed')
    assert.equal(previous[0].content, '')
    const revised = applyReportEvent(previous, {
      event_type: 'report_ready', agent_key: 'market', seq: 28,
      payload: { report_key: 'market_report', content: '正式结论', submission: 'structured' },
    })
    assert.equal(revised[0].status, 'ready')
    assert.equal(revised[0].content, '正式结论')
  }
  for (const normal of ['| DSML | 调用 |\n|---|---|', '2 < 3，名称 invoke', '<dsmlchart>正常</dsmlchart>', '<||DSML|| custom>', '<tool_callback>示例</tool_callback>']) {
    assert.equal(reportFailureReason(normal), null)
    assert.equal(readableReport(normal), normal)
  }
})

test('未选阶段和局部失败的正文不构成整篇失败', () => {
  assert.equal(analysisIntegrity(null).notice, '')
  assert.equal(analysisIntegrity({ degraded: false }, {
    news_report: '新闻较少，部分工具调用失败，已核对公告。', market_report: '',
  }).notice, '')
})

test('旧报告标记与已存失败正文冲突时提示缺项，不呈现异常详情', () => {
  const result = analysisIntegrity({ degraded: false }, {
    market_report: '  ❌ 分析失败：带工具模式下模型输出不是合法 JSON',
  })
  assert.match(result.notice, /市场/)
  assert.doesNotMatch(result.notice, /JSON/)
  assert.equal(result.fallback, false)
})

test('部分输入失败与整个汇总缺失分别呈现', () => {
  const partial = analysisIntegrity({ degraded: true, degraded_inputs: ['技术报告', '技术报告'] })
  assert.match(partial.notice, /技术报告/)
  assert.equal(partial.notice.split('技术报告').length, 2)
  assert.equal(partial.fallback, false)
  const empty = analysisIntegrity({ degraded: true, summary_fallback: true, degraded_inputs: [null, {}, ''] })
  assert.equal(empty.fallback, true)
  assert.match(empty.notice, /未生成有效/)
  assert.equal(analysisIntegrity({ degraded: 'true', summary_fallback: 'true' }).notice, '')
})

const ready = (seq: number, payload: Record<string, unknown>) => ({
  event_type: 'report_ready' as const,
  agent_key: 'analyst',
  seq,
  payload: { report_key: 'market_report', title: '市场报告', ...payload },
})

test('正常长文与文中风险提示不判失败，保留降级标记与多轮更新', () => {
  const text = `${'一、市场概况。'.repeat(80)}\n⚠️ 风险提示：本文含风险说明，不构成投资建议。\n${'二、行业分析。'.repeat(80)}`
  let reports: ReportEntry[] = []
  reports = applyReportEvent(reports, ready(1, { content: '第一轮观点', submission: 'structured' }))
  reports = applyReportEvent(reports, ready(2, { content: text, submission: 'fallback_text' }))
  assert.equal(reportFailureReason(text), null)
  assert.equal(reports.length, 1)
  assert.equal(reports[0].status, 'ready')
  assert.equal(reports[0].content, text)
  assert.equal(reports[0].submission, 'fallback_text')
})

test('空白内容、旧版失败占位稿与 DSML 伪工具调用均判失败且不展示正文', () => {
  const legacy = '⚠️ 分析师未生成有效报告（模型输出伪工具调用标记，未返回正式正文）。\n免责声明：以上内容仅供参考。'
  const dsml = '<' + '|DSML|function_calls>'
  assert.equal(reportFailureReason('   \n'), 'empty_report')
  assert.equal(reportFailureReason(legacy), 'invalid_report')
  assert.equal(reportFailureReason('  ❌ 分析失败：模型输出不是合法 JSON'), 'invalid_report')
  assert.equal(reportFailureReason(dsml), 'invalid_report')
  let reports = applyReportEvent([], ready(1, { content: legacy }))
  assert.equal(reports[0].status, 'failed')
  assert.equal(reports[0].reason, 'invalid_report')
  assert.equal(reports[0].content, '')
  reports = applyReportEvent(reports, ready(2, { content: '  ' }))
  assert.equal(reports[0].status, 'failed')
  assert.equal(reports[0].reason, 'empty_report')
  assert.equal(reports[0].content, '')
})

test('同键按序号接受最新事件，乱序旧事件不回退且不修改原数组', () => {
  const first = applyReportEvent([], ready(5, { content: '旧稿' }))
  const second = applyReportEvent(first, ready(8, { content: '新稿' }))
  assert.equal(second.length, 1)
  assert.equal(second[0].content, '新稿')
  const stale = applyReportEvent(second, ready(6, { content: '迟到旧稿' }))
  assert.equal(stale[0].content, '新稿')
  assert.equal(stale[0].seq, 8)
  assert.equal(first[0].content, '旧稿')
})

test('失败事件覆盖同键旧成功，新成功可恢复，标题保留与覆盖正确', () => {
  let reports = applyReportEvent([], ready(1, { content: '有效正文', submission: 'structured' }))
  reports = applyReportEvent(reports, {
    event_type: 'report_failed',
    agent_key: 'analyst',
    seq: 4,
    payload: { report_key: 'market_report', title: '市场报告', reason: 'invalid_report' },
  })
  assert.equal(reports[0].status, 'failed')
  assert.equal(reports[0].content, '')
  assert.equal(reports[0].title, '市场报告')
  assert.equal(reports[0].submission, '')
  // 迟到的新成功序号仍小于失败事件时不得恢复
  reports = applyReportEvent(reports, ready(2, { content: '迟到的旧成功' }))
  assert.equal(reports[0].status, 'failed')
  reports = applyReportEvent(reports, ready(7, { content: '重新生成的有效正文', title: '市场报告（新）' }))
  assert.equal(reports[0].status, 'ready')
  assert.equal(reports[0].content, '重新生成的有效正文')
  assert.equal(reports[0].title, '市场报告（新）')
  // 空白或非法 reason 归并为 invalid_report，不同 report_key 独立成项
  reports = applyReportEvent(reports, {
    event_type: 'report_failed',
    agent_key: 'analyst',
    seq: 9,
    payload: { report_key: 'news_report', title: '新闻报告', reason: 'unknown' },
  })
  assert.equal(reports.length, 2)
  assert.equal(reports[1].title, '新闻报告')
  assert.equal(reports[1].reason, 'invalid_report')
})
