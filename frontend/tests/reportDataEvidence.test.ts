import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAX_EXCERPT_CHARS,
  formatEvidenceUsage,
  isTableExcerptLine,
  labelForReportKey,
  parseReportDataEvidence,
  resolveReportDataEvidence,
} from '../src/utils/reportDataEvidence.ts'

const SHA_A = 'a'.repeat(64)
const SHA_B = 'b'.repeat(64)

function entry(overrides: Record<string, unknown> = {}) {
  return {
    ref: 'D1234abcd',
    tool_id: 'daily_quotes',
    label: '日线行情',
    symbol: '000001.SZ',
    as_of: '2024-12-31',
    sha256: SHA_A,
    excerpt: '| trade_date | close |\n| --- | --- |\n| 2024-12-31 | 10.8 |',
    report_key: 'market_report',
    cited: true,
    ...overrides,
  }
}

test('相同 ref 与完整指纹合并，并按 report_key 保留使用情况', () => {
  const items = parseReportDataEvidence([
    entry({ report_key: 'market_report', cited: true }),
    entry({ report_key: 'capital_report', cited: false }),
    entry({ report_key: 'market_report', cited: false }),
    entry({ report_key: 'news_report', cited: true }),
  ])
  assert.equal(items.length, 1)
  assert.deepEqual(items[0].uses, [
    { report_key: 'market_report', cited: true },
    { report_key: 'capital_report', cited: false },
    { report_key: 'news_report', cited: true },
  ])
  assert.equal(items[0].sha256, SHA_A)
})

test('历史日线复核只展示真实窗口，兼容旧快照并剔除跨日、无效数字及重复项', () => {
  const stat = {
    days: 5, start_date: '2024-12-25', end_date: '2024-12-31', mean_close: 10,
    mean_volume: 0, latest_volume: 0, latest_volume_ratio: null,
  }
  const items = parseReportDataEvidence([
    entry(),
    entry({ daily_stats: [
      { ...stat, days: 10, mean_close: Number.NaN },
      { ...stat, days: 20, end_date: '2025-01-01' },
      { ...stat, days: 60, start_date: '2024-11-31' },
      stat, stat,
    ] }),
  ])
  assert.deepEqual(items[0].daily_stats, [stat])
  assert.equal(parseReportDataEvidence([entry()])[0].daily_stats, undefined)
  assert.equal(parseReportDataEvidence([entry({ tool_id: 'money_flow', daily_stats: [stat] })])[0].daily_stats, undefined)
})

test('均价窗口与收益基期分列，错误基期和无法复算的涨幅不展示', () => {
  const stat = {
    days: 3, start_date: '2024-12-27', end_date: '2024-12-31', mean_close: 10,
    mean_volume: 100, latest_volume: 100, latest_volume_ratio: 1,
  }
  const change = { base_date: '2024-12-26', base_close: 10, end_close: 9, pct: -10 }
  const read = (price_change: unknown) =>
    parseReportDataEvidence([entry({ daily_stats: [{ ...stat, price_change }] })])[0].daily_stats?.[0]
  assert.deepEqual(read(change)?.price_change, change)
  for (const invalid of [{ base_date: stat.start_date }, { base_close: 0 }, { pct: 10 }, { end_close: NaN }]) {
    assert.deepEqual(read({ ...change, ...invalid }), stat)
  }
})

test('同报告先出现未引用后出现引用时 cited 取或', () => {
  const items = parseReportDataEvidence([
    entry({ report_key: 'market_report', cited: false }),
    entry({ report_key: 'market_report', cited: true }),
  ])
  assert.equal(items.length, 1)
  assert.deepEqual(items[0].uses, [{ report_key: 'market_report', cited: true }])
})

test('ref 相同但指纹不同不合并，指纹相同但 ref 不同也不合并', () => {
  const items = parseReportDataEvidence([
    entry({ ref: 'D1234abcd', sha256: SHA_A, report_key: 'market_report', cited: true }),
    entry({ ref: 'D1234abcd', sha256: SHA_B, report_key: 'capital_report', cited: false }),
    entry({ ref: 'Ddeadbeef', sha256: SHA_A, report_key: 'news_report', cited: true }),
  ])
  assert.equal(items.length, 3)
  assert.deepEqual(
    items.map((item) => [item.ref, item.sha256, item.uses.length]),
    [
      ['D1234abcd', SHA_A, 1],
      ['D1234abcd', SHA_B, 1],
      ['Ddeadbeef', SHA_A, 1],
    ],
  )
})

test('非数组与畸形项安全忽略，非法字段不进入结果', () => {
  assert.deepEqual(parseReportDataEvidence(undefined), [])
  assert.deepEqual(parseReportDataEvidence(null), [])
  assert.deepEqual(parseReportDataEvidence({ data_evidence: [] }), [])
  assert.deepEqual(parseReportDataEvidence('bad'), [])
  const items = parseReportDataEvidence([
    null,
    1,
    'text',
    ['x'],
    {},
    entry({ ref: 'D1234' }),
    entry({ ref: 'd1234abcd' }),
    entry({ sha256: 'A'.repeat(64) }),
    entry({ sha256: 'a'.repeat(63) }),
    entry({ excerpt: { nested: true }, report_key: 7, cited: 'true' }),
  ])
  assert.equal(items.length, 1)
  assert.equal(items[0].excerpt, '')
  assert.deepEqual(items[0].uses, [])
  const validKey = parseReportDataEvidence([entry({ cited: 'true' })])
  assert.deepEqual(validKey[0].uses, [{ report_key: 'market_report', cited: false }])
})

test('合并时补全先出现条目的缺失字段，不覆盖已有描述', () => {
  const items = parseReportDataEvidence([
    entry({ label: '', symbol: '', as_of: '', excerpt: '', report_key: 'market_report' }),
    entry({
      label: '日线行情',
      symbol: '000001.SZ',
      as_of: '2024-12-31',
      excerpt: '| close |\n| --- |\n| 10.8 |',
      report_key: 'market_report',
    }),
    entry({ label: '后到的名称', symbol: '600000.SH' }),
  ])
  assert.equal(items.length, 1)
  assert.equal(items[0].label, '日线行情')
  assert.equal(items[0].symbol, '000001.SZ')
  assert.equal(items[0].as_of, '2024-12-31')
  assert.equal(items[0].excerpt, '| close |\n| --- |\n| 10.8 |')
  assert.equal(items[0].tool_id, 'daily_quotes')
})

test('过长的 excerpt 截断到上限，resolveReportDataEvidence 容忍老报告与非法摘要', () => {
  const long = 'x'.repeat(MAX_EXCERPT_CHARS + 200)
  const items = parseReportDataEvidence([entry({ excerpt: long })])
  assert.equal(items[0].excerpt.length, MAX_EXCERPT_CHARS)
  assert.equal(MAX_EXCERPT_CHARS, 1000)

  assert.deepEqual(resolveReportDataEvidence(undefined), [])
  assert.deepEqual(resolveReportDataEvidence(null), [])
  assert.deepEqual(resolveReportDataEvidence({}), [])
  assert.deepEqual(resolveReportDataEvidence({ data_evidence: 'bad' }), [])
  const resolved = resolveReportDataEvidence({ data_evidence: [entry()] })
  assert.equal(resolved.length, 1)
})

test('引用状态列出正文引用的具体报告，未引用时标为仅提供未引用', () => {
  const items = parseReportDataEvidence([
    entry({ report_key: 'market_report', cited: true }),
    entry({ report_key: 'capital_report', cited: false }),
  ])
  const usage = formatEvidenceUsage(items[0], {
    market_report: '市场分析师',
    capital_report: '资金分析师',
  })
  assert.deepEqual(usage, { cited: true, text: '正文引用：市场分析师' })

  const uncited = parseReportDataEvidence([entry({ report_key: 'capital_report', cited: false })])
  assert.deepEqual(formatEvidenceUsage(uncited[0], { capital_report: '资金分析师' }), {
    cited: false,
    text: '仅提供未引用',
  })

  const noUses = parseReportDataEvidence([entry({ report_key: '', cited: true })])
  assert.deepEqual(formatEvidenceUsage(noUses[0]), { cited: false, text: '仅提供未引用' })
})

test('多份正文引用都列出，缺标题映射时退回报告键', () => {
  const items = parseReportDataEvidence([
    entry({ report_key: 'market_report', cited: true }),
    entry({ report_key: 'capital_report', cited: true }),
    entry({ report_key: 'news_report', cited: true }),
  ])
  assert.deepEqual(
    formatEvidenceUsage(items[0], {
      market_report: ' 市场分析师 ',
      capital_report: '   ',
    }),
    { cited: true, text: '正文引用：市场分析师、capital_report、news_report' },
  )
  assert.equal(labelForReportKey('market_report', { market_report: ' 市场分析师 ' }), '市场分析师')
  assert.equal(labelForReportKey('market_report', {}), 'market_report')
})

test('表格行判定只识别以竖线开头的行，普通文本保持普通行', () => {
  assert.equal(isTableExcerptLine('| trade_date | close |'), true)
  assert.equal(isTableExcerptLine('  | --- | --- |'), true)
  assert.equal(isTableExcerptLine('# 日线行情'), false)
  assert.equal(isTableExcerptLine('trade_date close'), false)
  assert.equal(isTableExcerptLine(''), false)
})
