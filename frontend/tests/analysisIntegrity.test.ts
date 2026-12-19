import assert from 'node:assert/strict'
import test from 'node:test'
import { analysisIntegrity, readableReport } from '../src/utils/analysisIntegrity.ts'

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
