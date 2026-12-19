import assert from 'node:assert/strict'
import test from 'node:test'
import { tokenCount, usageCost, usagePeriod, usageQuery, usageSummary } from '../src/utils/usageStatistics.ts'

// 取自 tests/services/test_token_usage_recorder.py 的两条记录，缓存读写已在输入里。
const group = { requests: 2, input_tokens: 300, output_tokens: 130, cost_by_currency: { CNY: 0.3 } }
const stats = {
  total_requests: 2, total_input_tokens: 300, total_output_tokens: 130,
  total_cache_read_tokens: 70, total_cache_creation_tokens: 10,
  total_cost: 0.3, cost_by_currency: group.cost_by_currency,
  by_date: { '2026-08-19': group }, by_provider: { openai: group }, by_model: { 'openai/m1': group }
}

test('概览与模型按原分组字段计数，缓存不重复计入 Token', () => {
  const summary = usageSummary(stats)
  assert.equal(summary.tokens, 430)
  assert.equal(summary.average, '0.15 CNY')
  assert.deepEqual(summary.models, [{ name: 'openai/m1', requests: 2, tokens: 430, costs: '0.3 CNY' }])
  assert.deepEqual(summary.providers.map(item => item.name), ['openai'])
})

test('缓存读取占全部输入的比例，区分未读缓存、缺失数据和无分母', () => {
  assert.equal(usageSummary(stats).cacheReadShare, '23.3%')
  assert.equal(usageSummary({ ...stats, total_cache_read_tokens: 0 }).cacheReadShare, '0%')
  assert.equal(usageSummary({ ...stats, total_cache_read_tokens: undefined }).cacheReadShare, '—')
  assert.equal(usageSummary({ ...stats, total_input_tokens: 0, total_cache_read_tokens: 0 }).cacheReadShare, '—')
  assert.equal(usageSummary({ ...stats, total_cache_read_tokens: 301 }).cacheReadShare, '—')
  assert.equal(usageSummary({ ...stats, total_cache_read_tokens: 295 }).cacheReadShare, '—')
  const historical = usageSummary({ ...stats, total_cache_inconsistent_requests: 1 })
  assert.equal(historical.cacheReadShare, '—')
  assert.equal(historical.incompatible, true)
})

test('任务分组缺失、空、未达上限和触顶分别展示', () => {
  assert.equal(usageSummary(stats).taskCount, '—')
  assert.equal(usageSummary({ ...stats, by_task: {} }).taskCount, '0')
  assert.equal(usageSummary({ ...stats, by_task: { task: group } }).taskCount, '1')
  const byTask = Object.fromEntries(Array.from({ length: 200 }, (_, i) => [String(i), group]))
  assert.equal(usageSummary({ ...stats, by_task: byTask }).taskCount, '至少 200')
})

test('多币种费用分列，未提供各币种请求数时不计算混合均价', () => {
  const second = { requests: 1, input_tokens: 100, output_tokens: 20, cost_by_currency: { USD: 0.01 } }
  const summary = usageSummary({
    ...stats, total_requests: 3, total_input_tokens: 400, total_output_tokens: 150,
    total_cost: 0.31, cost_by_currency: { USD: 0.01, CNY: 0.3 },
    by_provider: { other: second, openai: group }, by_model: { 'other/m2': second, 'openai/m1': group },
    by_date: { '2026-08-20': second, '2026-08-19': group }
  })
  assert.equal(summary.costs, '0.3 CNY · 0.01 USD')
  assert.equal(summary.average, '—')
  assert.deepEqual(summary.dates.map(([date]) => date), ['2026-08-19', '2026-08-20'])
  assert.deepEqual(summary.providers.map(row => row.requests), [2, 1])
  assert.deepEqual(summary.models.map(row => row.costs), ['0.3 CNY', '0.01 USD'])
})

test('真实零值、缺失值与微小费用分开显示，不回退到废弃总额', () => {
  assert.equal(tokenCount(0, 0), 0)
  assert.equal(tokenCount(undefined, 0), null)
  assert.equal(usageCost(0, 'USD'), '0 USD')
  assert.equal(usageCost(0.00000001, 'CNY'), '0.00000001 CNY')
  assert.equal(usageCost(1), '—')
  assert.equal(usageSummary({ ...stats, cost_by_currency: {} }).costs, '—')
  assert.equal(usageSummary({ ...stats, cost_by_currency: { USD: null } }).average, '—')
  assert.equal(usageSummary({ ...stats, cost_by_currency: { USD: 0 } }).average, '0 USD')
  assert.equal(usageSummary({ ...stats, total_requests: 0 }).average, '—')
})

test('最近一天为连续 24 小时，UTC 明细边界跨年仍对应同一窗口', () => {
  assert.deepEqual(usagePeriod(1, Date.parse('2026-01-01T12:34:56Z')), {
    start_date: '2025-12-31T12:34:56.000+00:00',
    end_date: '2026-01-01T12:34:56.000+00:00'
  })
})

test('任务精确查询沿用同一供应商和截止时间，任务 ID 仅进入明细请求', () => {
  const query = usageQuery(7, 'openai', Date.parse('2026-08-20T12:34:56Z'))
  const end_date = '2026-08-20T12:34:56.000+00:00'
  const start_date = '2026-08-13T12:34:56.000+00:00'
  assert.deepEqual(query.records('  task-1 '), {
    provider: 'openai', start_date, end_date, task_id: 'task-1', limit: 1000
  })
  assert.equal(query.records('   ').task_id, undefined)
  assert.deepEqual(query.statistics, { days: 7, provider: 'openai', end_date })
  assert.deepEqual(query.filters, { ...query.statistics, start_date })
  const all = usageQuery(30, '', Date.parse(end_date))
  assert.equal(all.statistics.provider, undefined)
  assert.equal(all.records('').provider, undefined)
})
