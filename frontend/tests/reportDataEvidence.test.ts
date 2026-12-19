import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAX_EXCERPT_CHARS,
  formatEvidenceUsage,
  isTableExcerptLine,
  labelForReportKey,
  parseIndexEvidenceRows,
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

const INDEX_HEADER = '| symbol | trade_date | close | data_source |'
const INDEX_SEPARATOR = '| --- | --- | --- | --- |'
const indexRow = (
  symbol = '000001.SH',
  tradeDate = '2024-12-31',
  close = '3351.76',
  source = 'tushare',
) => `| ${symbol} | ${tradeDate} | ${close} | ${source} |`
const indexItem = (rows: string[] = [indexRow()], overrides: Record<string, unknown> = {}) => ({
  tool_id: 'china_market',
  as_of: '2024-12-31',
  excerpt: [INDEX_HEADER, INDEX_SEPARATOR, ...rows].join('\n'),
  ...overrides,
})

test('指数快照解析单行与多行，保留原始日期和数值文字', () => {
  assert.deepEqual(parseIndexEvidenceRows(indexItem()), [
    {
      symbol: '000001.SH',
      name: '上证指数',
      trade_date: '2024-12-31',
      close: '3351.76',
      data_source: 'tushare',
    },
  ])
  const rows = parseIndexEvidenceRows(
    indexItem([
      indexRow('000001.SH', '2024-12-30', '3351.50', 'AKShare'),
      indexRow('399001.SZ', '2024-12-30', '10500.0', 'baostock-1'),
      indexRow('399006.SZ', '2024-12-30', '2200.123456', 'src_2'),
    ]),
  )
  assert.deepEqual(
    rows.map((row) => [row.symbol, row.name, row.trade_date, row.close, row.data_source]),
    [
      ['000001.SH', '上证指数', '2024-12-30', '3351.50', 'AKShare'],
      ['399001.SZ', '深证成指', '2024-12-30', '10500.0', 'baostock-1'],
      ['399006.SZ', '创业板指', '2024-12-30', '2200.123456', 'src_2'],
    ],
  )
})

test('指数快照拒绝错误表头、错误分隔行与行数越界', () => {
  const base = indexItem()
  assert.deepEqual(parseIndexEvidenceRows({ ...base, excerpt: base.excerpt.replace('close', 'close_point') }), [])
  assert.deepEqual(
    parseIndexEvidenceRows({
      ...base,
      excerpt: [INDEX_HEADER.replace(INDEX_HEADER, '| trade_date | symbol | close | data_source |'), INDEX_SEPARATOR, indexRow()].join('\n'),
    }),
    [],
  )
  assert.deepEqual(
    parseIndexEvidenceRows({
      ...base,
      excerpt: [INDEX_HEADER, '| -- | --- | --- | --- |', indexRow()].join('\n'),
    }),
    [],
  )
  assert.deepEqual(
    parseIndexEvidenceRows({
      ...base,
      excerpt: '| symbol | trade_date | close | data_source | extra |\n| --- | --- | --- | --- | --- |\n',
    }),
    [],
  )
  assert.deepEqual(
    parseIndexEvidenceRows({
      ...base,
      excerpt: [INDEX_HEADER, INDEX_SEPARATOR].join('\n'),
    }),
    [],
  )
  assert.deepEqual(parseIndexEvidenceRows(indexItem(Array.from({ length: 4 }, () => indexRow()))), [])
})

test('指数快照校验交易日合法且不晚于截止日', () => {
  const read = (tradeDate: string, asOf = '2024-12-31') =>
    parseIndexEvidenceRows(
      indexItem([indexRow('000001.SH', tradeDate, '3351.76', 'tushare')], { as_of: asOf }),
    )
  assert.equal(read('2024-12-30').length, 1)
  for (const bad of ['2025-01-01', '2024-11-31', '2024-02-30', '20241231', '2024-1-2', '']) {
    assert.deepEqual(read(bad), [])
  }
  assert.deepEqual(read('2024-12-30', '2024-11-31'), [])
  assert.deepEqual(read('2024-12-30', '20241231'), [])
})

test('指数快照校验有限正收盘价与来源标识', () => {
  const read = (close: string, source = 'tushare') =>
    parseIndexEvidenceRows(
      indexItem([indexRow('000001.SH', '2024-12-31', close, source)]),
    )
  assert.equal(read('1e3', 'AKShare_1.2-x').length, 1)
  assert.equal(read('0.01').length, 1)
  for (const bad of ['0', '-1', 'abc', 'NaN', 'Infinity', '1e309', '10,000', '']) {
    assert.deepEqual(read(bad), [])
  }
  for (const bad of ['', 'bad source', 'source/1', 'a'.repeat(65), '来源']) {
    assert.deepEqual(read('3351.76', bad), [])
  }
})

test('指数快照拒绝重复项、未知指数、非对应工具与部分行异常', () => {
  assert.deepEqual(parseIndexEvidenceRows(indexItem([indexRow(), indexRow()])), [])
  assert.deepEqual(parseIndexEvidenceRows(indexItem([indexRow('000002.SZ')])), [])
  assert.deepEqual(
    parseIndexEvidenceRows(indexItem([indexRow(), indexRow('399001.SZ', '2025-01-01')])),
    [],
  )
  assert.deepEqual(parseIndexEvidenceRows({ ...indexItem(), tool_id: 'daily_quotes' }), [])
  assert.deepEqual(
    parseIndexEvidenceRows(
      indexItem(['| 000001.SH | 2024-12-31 | 3351.76 | tushare | extra |']),
    ),
    [],
  )
  assert.equal(parseIndexEvidenceRows({ ...indexItem(), excerpt: `${indexItem().excerpt}\n` }).length, 1)
})

const indexWindow = (overrides: Record<string, unknown> = {}) => ({
  days: 5,
  start_date: '2024-12-25',
  end_date: '2024-12-31',
  price_change: { base_date: '2024-12-24', base_close: 100, end_close: 110, pct: 10 },
  ...overrides,
})
const parseIndexStats = (index_stats: unknown, overrides: Record<string, unknown> = {}) =>
  parseReportDataEvidence([
    entry({ tool_id: 'market_quotes', label: '基准指数日线', index_stats, ...overrides }),
  ])[0]

test('指数窗口只保留有效复算字段，按周期排序并忽略重复窗口', () => {
  const change = { base_date: '2024-12-26', base_close: 3, end_close: 4, pct: 33.3333 }
  const three = { days: 3, start_date: '2024-12-27', end_date: '2024-12-31', price_change: change }
  const five = indexWindow()
  const item = parseIndexStats([
    { ...indexWindow({ days: 60 }), extra: 'x' },
    { ...indexWindow({ days: 20, start_date: '2024-12-31', price_change: { base_date: '2024-12-30', base_close: 100, end_close: 100, pct: 0 } }) },
    { ...three, price_change: { ...change, extra: 'y' } },
    five,
    five,
    { ...indexWindow({ days: 10 }), price_change: { base_date: '2024-12-24', base_close: 100, end_close: 110, pct: 10.00004 } },
  ])
  assert.deepEqual(item.index_stats, [
    three,
    five,
    indexWindow({ days: 10, price_change: { base_date: '2024-12-24', base_close: 100, end_close: 110, pct: 10.00004 } }),
    indexWindow({ days: 20, start_date: '2024-12-31', price_change: { base_date: '2024-12-30', base_close: 100, end_close: 100, pct: 0 } }),
    indexWindow({ days: 60 }),
  ])
})

test('指数窗口拒绝畸形日期、点位、涨幅关系与非 market_quotes 工具', () => {
  const change = indexWindow().price_change
  const bad = [
    indexWindow({ days: 1 }),
    indexWindow({ days: '5' }),
    indexWindow({ start_date: '2024-02-30' }),
    indexWindow({ start_date: '2024-12-24' }),
    indexWindow({ start_date: '2024-12-31', end_date: '2024-12-30' }),
    indexWindow({ end_date: '2025-01-01' }),
    indexWindow({ price_change: null }),
    indexWindow({ price_change: { ...change, base_date: '2024-12-25' } }),
    indexWindow({ price_change: { ...change, base_close: 0 } }),
    indexWindow({ price_change: { ...change, end_close: -1 } }),
    indexWindow({ price_change: { ...change, pct: Number.NaN } }),
    indexWindow({ price_change: { ...change, pct: 10.00006 } }),
  ]
  assert.equal(parseIndexStats(bad).index_stats, undefined)
  assert.equal(parseIndexStats('bad').index_stats, undefined)
  assert.equal(parseIndexStats([indexWindow()], { as_of: '2024-13-01' }).index_stats, undefined)
  assert.equal(parseReportDataEvidence([entry({ index_stats: [indexWindow()] })])[0].index_stats, undefined)
  assert.equal(
    parseReportDataEvidence([entry({ tool_id: 'china_market', index_stats: [indexWindow()] })])[0].index_stats,
    undefined,
  )
  const daily = { days: 5, start_date: '2024-12-25', end_date: '2024-12-31', mean_close: 10, mean_volume: 0, latest_volume: 0, latest_volume_ratio: null }
  const kept = parseReportDataEvidence([entry({ daily_stats: [daily], index_stats: [indexWindow()] })])[0]
  assert.deepEqual(kept.daily_stats, [daily])
  assert.equal(kept.index_stats, undefined)
})

test('同一快照下工具、标的或截止日冲突的记录整条忽略，兼容的缺省字段仍可补全', () => {
  const first = entry({ label: '', excerpt: '', report_key: 'market_report', cited: false })
  const compatibleExcerpt = '| close |\n| --- |\n| 10.8 |'
  const compatible = entry({
    label: '日线行情',
    excerpt: compatibleExcerpt,
    symbol: '000001.SZ',
    as_of: '2024-12-31',
    report_key: 'market_report',
    cited: true,
  })
  const stat = {
    days: 5, start_date: '2024-12-25', end_date: '2024-12-31', mean_close: 10,
    mean_volume: 100, latest_volume: 100, latest_volume_ratio: 1,
  }
  const conflictBase = {
    tool_id: 'daily_quotes',
    label: '冲突描述',
    symbol: '000001.SZ',
    as_of: '2024-12-31',
    excerpt: '| close |\n| --- |\n| 99.9 |',
    report_key: 'capital_report',
    cited: true,
  }
  const items = parseReportDataEvidence([
    first,
    compatible,
    entry({ ...conflictBase, symbol: '600000.SH', daily_stats: [stat] }),
    entry({
      ...conflictBase, tool_id: 'market_quotes', excerpt: '冲突工具摘录',
      index_stats: [indexWindow()],
    }),
    entry({ ...conflictBase, as_of: '2025-01-05', excerpt: '冲突截止日摘录' }),
  ])
  assert.equal(items.length, 1)
  assert.equal(items[0].label, '日线行情')
  assert.equal(items[0].symbol, '000001.SZ')
  assert.equal(items[0].as_of, '2024-12-31')
  assert.equal(items[0].tool_id, 'daily_quotes')
  assert.equal(items[0].excerpt, compatibleExcerpt)
  assert.deepEqual(items[0].uses, [{ report_key: 'market_report', cited: true }])
  assert.equal(items[0].daily_stats, undefined)
  assert.equal(items[0].index_stats, undefined)
})

test('窗口只用该条记录自身的截止日校验，不借用同快照其他记录', () => {
  const stat = {
    days: 5, start_date: '2024-12-25', end_date: '2024-12-31', mean_close: 10,
    mean_volume: 100, latest_volume: 100, latest_volume_ratio: 1,
  }
  const base = entry()
  const borrowed = parseReportDataEvidence([
    base,
    entry({ ...base, as_of: '', excerpt: '', daily_stats: [stat] }),
    entry({ ...base, symbol: '', excerpt: '', daily_stats: [stat] }),
  ])
  assert.equal(borrowed.length, 1)
  assert.equal(borrowed[0].as_of, '2024-12-31')
  assert.equal(borrowed[0].daily_stats, undefined)

  const ownCutoff = parseReportDataEvidence([
    entry({ ...base, as_of: '' }),
    entry({ ...base, as_of: '2024-12-31', daily_stats: [stat] }),
  ])
  assert.equal(ownCutoff[0].as_of, '2024-12-31')
  assert.deepEqual(ownCutoff[0].daily_stats, [stat])
})

test('前后端百分数容差统一为 0.000051 个百分点', () => {
  const daily = (days: number, startDate: string, baseDate: string, pct: number) => ({
    days,
    start_date: startDate,
    end_date: '2024-12-31',
    mean_close: 10,
    mean_volume: 100,
    latest_volume: 100,
    latest_volume_ratio: 1,
    price_change: { base_date: baseDate, base_close: 100, end_close: 110, pct },
  })
  const dailyAccepted = daily(3, '2024-12-27', '2024-12-26', 10.0000505)
  const dailyRejected = daily(10, '2024-12-18', '2024-12-17', 10.0000511)
  assert.deepEqual(
    parseReportDataEvidence([entry({ daily_stats: [dailyAccepted, dailyRejected] })])[0].daily_stats,
    // 涨幅与均值分别校验，超容差的涨幅不牵连可用的均量、均价。
    [dailyAccepted, {
      days: 10, start_date: '2024-12-18', end_date: '2024-12-31', mean_close: 10,
      mean_volume: 100, latest_volume: 100, latest_volume_ratio: 1,
    }],
  )

  const indexAccepted = indexWindow({
    days: 5,
    price_change: { base_date: '2024-12-24', base_close: 100, end_close: 110, pct: 10.0000505 },
  })
  const indexRejected = indexWindow({
    days: 20,
    start_date: '2024-12-12',
    price_change: { base_date: '2024-12-11', base_close: 100, end_close: 110, pct: 10.0000511 },
  })
  assert.deepEqual(parseIndexStats([indexRejected, indexAccepted]).index_stats, [indexAccepted])
})
