import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAX_EXCERPT_CHARS,
  formatEvidenceUsage,
  isTableExcerptLine,
  labelForReportKey,
  parseIndexEvidenceRows,
  parseMacd,
  parseReportDataEvidence,
  parseRsi14,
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

const RSI_AS_OF = '2024-01-08'
const rsiSample = (overrides: Record<string, unknown> = {}) => ({
  method: 'sma',
  periods: 14,
  base_date: '2023-12-25',
  start_date: '2023-12-26',
  end_date: '2024-01-08',
  gain_sum: 20,
  loss_sum: 18,
  value: 52.6316,
  ...overrides,
})
const parseRsiItem = (rsi14: unknown, overrides: Record<string, unknown> = {}) =>
  parseReportDataEvidence([
    entry({ as_of: RSI_AS_OF, rsi14, ...overrides }),
  ])[0].rsi14

test('RSI(14) 按真实字段解析跨年快照并只保留八个契约字段', () => {
  const expected = rsiSample()
  assert.deepEqual(parseRsiItem({ ...rsiSample(), extra: 'x' }), expected)
  assert.deepEqual(parseRsi14(rsiSample(), RSI_AS_OF), expected)
  // 旧证据没有 rsi14 字段时正常展示且不生成空对象。
  assert.equal(parseRsiItem(undefined), undefined)
  assert.equal(parseRsiItem(null), undefined)
})

test('RSI(14) 接受单边涨跌、同涨同跌与最小自然日跨度', () => {
  const up = rsiSample({ gain_sum: 14, loss_sum: 0, value: 100 })
  assert.deepEqual(parseRsiItem(up), up)
  const down = rsiSample({ gain_sum: 0, loss_sum: 14, value: 0 })
  assert.deepEqual(parseRsiItem(down), down)
  const balanced = rsiSample({ gain_sum: 0.86419749, loss_sum: 0.86419749, value: 50 })
  assert.deepEqual(parseRsiItem(balanced), balanced)
  const minSpan = rsiSample({
    base_date: '2024-01-01',
    start_date: '2024-01-02',
    end_date: '2024-01-15',
    gain_sum: 6,
    loss_sum: 6,
    value: 50,
  })
  const item = parseReportDataEvidence([
    entry({ as_of: '2024-01-15', rsi14: minSpan }),
  ])[0]
  assert.deepEqual(item.rsi14, minSpan)
})

test('RSI(14) 拒绝非日线工具、缺失标的与超过截止日的快照', () => {
  const rsi = rsiSample()
  assert.equal(parseRsiItem(rsi, { tool_id: 'daily_indicators' }), undefined)
  assert.equal(parseRsiItem(rsi, { tool_id: 'money_flow' }), undefined)
  assert.equal(parseRsiItem(rsi, { symbol: '' }), undefined)
  assert.equal(parseRsiItem(rsi, { as_of: '2024-01-07' }), undefined)
  assert.equal(parseRsiItem(rsi, { as_of: '' }), undefined)
  assert.equal(parseRsiItem(rsiSample({ end_date: '2024-01-09' })), undefined)
  assert.equal(parseRsi14(rsi, '2024-13-01'), null)
  assert.equal(parseRsi14(rsi, '20240108'), null)
})

test('RSI(14) 拒绝方法错误、错日期与不足自然日跨度', () => {
  const bad: Record<string, unknown>[] = [
    rsiSample({ method: 'wilder' }),
    rsiSample({ method: 'SMA' }),
    rsiSample({ periods: 6 }),
    rsiSample({ periods: '14' }),
    rsiSample({ base_date: '2024-02-30' }),
    rsiSample({ start_date: '2023-12-25' }),
    rsiSample({ start_date: '2024-01-08' }),
    rsiSample({ base_date: '2023-12-26', start_date: '2023-12-25' }),
    rsiSample({ base_date: '2024-01-01', start_date: '2024-01-02', end_date: '2024-01-14' }),
    rsiSample({ base_date: '2024-01-01', start_date: '2024-01-03', end_date: '2024-01-15' }),
    rsiSample({ base_date: '20240101' }),
  ]
  for (const rsi of bad) {
    assert.equal(parseRsiItem(rsi), undefined)
  }
})

test('RSI(14) 拒绝同价零合计、非有限负数、越界与复算不符的数值', () => {
  const bad: Record<string, unknown>[] = [
    rsiSample({ gain_sum: 0, loss_sum: 0, value: 50 }),
    rsiSample({ gain_sum: 0, loss_sum: 0, value: 0 }),
    rsiSample({ gain_sum: -1, loss_sum: 18, value: 52.6316 }),
    rsiSample({ gain_sum: 20, loss_sum: -1, value: 52.6316 }),
    rsiSample({ gain_sum: Number.NaN }),
    rsiSample({ gain_sum: Number.MAX_VALUE, loss_sum: Number.MAX_VALUE, value: 50 }),
    rsiSample({ loss_sum: Number.POSITIVE_INFINITY }),
    rsiSample({ value: Number.NaN }),
    rsiSample({ value: -1 }),
    rsiSample({ value: 100.0001 }),
    rsiSample({ value: 52.6317 }),
    rsiSample({ value: 52.63 }),
    rsiSample({ gain_sum: '20' }),
    rsiSample({ loss_sum: '18' }),
    rsiSample({ value: '52.6316' }),
    rsiSample({ gain_sum: 14, loss_sum: 0, value: 99.9999 }),
  ]
  for (const rsi of bad) {
    assert.equal(parseRsiItem(rsi), undefined)
  }
  assert.equal(parseRsiItem('bad'), undefined)
  assert.equal(parseRsiItem([]), undefined)
  // 4 位舍入容差内接受，超出容差拒绝。
  assert.equal(parseRsi14(rsiSample(), RSI_AS_OF)?.value, 52.6316)
  assert.equal(parseRsi14(rsiSample({ value: 52.6317 }), RSI_AS_OF), null)
})

test('RSI(14) 只用记录自身截止日，冲突记录与其他工具不挂载', () => {
  const rsi = rsiSample()
  const firstWithout = entry({ as_of: RSI_AS_OF, rsi14: rsi })
  const conflict = entry({ symbol: '600000.SH', as_of: RSI_AS_OF, rsi14: rsi, report_key: 'capital_report' })
  const items = parseReportDataEvidence([firstWithout, conflict])
  assert.equal(items.length, 1)
  assert.deepEqual(items[0].rsi14, rsi)

  const borrowed = parseReportDataEvidence([
    entry({ as_of: '', excerpt: '', rsi14: rsi }),
    entry({ as_of: RSI_AS_OF, rsi14: rsi }),
  ])[0]
  assert.deepEqual(borrowed.rsi14, rsi)

  const nonDaily = parseReportDataEvidence([entry({ as_of: RSI_AS_OF, tool_id: 'daily_indicators', rsi14: rsi })])[0]
  assert.equal(nonDaily.rsi14, undefined)
})

test('RSI 只接受按已披露合计四舍五入的四位结果，拒绝中点向下和额外精度', () => {
  const rsi = rsiSample({ gain_sum: 1, loss_sum: 127, value: 0.7813 })
  assert.equal(parseRsi14(rsi, RSI_AS_OF)?.value, 0.7813)
  for (const changes of [{ value: 0.7812 }, { value: 0.78125 }, { gain_sum: 1.000000001 }]) {
    assert.equal(parseRsi14({ ...rsi, ...changes }, RSI_AS_OF), null)
  }
  const tiny = rsiSample({ gain_sum: 1e-8, loss_sum: 1.27e-6, value: 0.7813 })
  assert.equal(parseRsi14(tiny, RSI_AS_OF)?.value, 0.7813)
})

const MACD_AS_OF = '2026-11-09'
const macdSample = (overrides: Record<string, unknown> = {}) => ({
  method: 'ema_sma_seed_12_26_9_double',
  samples: 60,
  start_date: '2026-08-10',
  dif_start_date: '2026-09-14',
  signal_start_date: '2026-09-24',
  previous: { date: '2026-11-06', dif: -15.1070, dea: -20.7772, histogram: 11.3404 },
  latest: { date: '2026-11-09', dif: -14.0755, dea: -19.4369, histogram: 10.7227 },
  last_cross: {
    direction: 'up',
    previous_date: '2026-10-30',
    date: '2026-11-02',
    previous_histogram: -0.3762,
    histogram: 2.1388,
  },
  ...overrides,
})
const macdEntry = (overrides: Record<string, unknown> = {}) => entry({
  ref: 'D62390bf9',
  sha256: 'ceb9033ba381f174e76d19a1aabc941f971d07680c6270c08e96a8f38c9038f0',
  symbol: '300750',
  as_of: MACD_AS_OF,
  excerpt: '| trade_date | open | high | low | close | pre_close | volume | amount | pct_chg | turnover_rate |',
  ...overrides,
})
const parseMacdItem = (macd: unknown, overrides: Record<string, unknown> = {}) =>
  parseReportDataEvidence([macdEntry({ macd, ...overrides })])[0].macd

test('MACD 按 300750 的 60 日样本解析，嵌套字段只保留约定内容', () => {
  const expected = macdSample()
  const raw = {
    ...expected,
    extra: 'x',
    previous: { ...expected.previous, extra: 'y' },
    last_cross: { ...expected.last_cross, label: '<b>未经核验</b>' },
  }
  assert.deepEqual(parseMacdItem(raw), expected)
  assert.deepEqual(parseMacd(raw, MACD_AS_OF), expected)
  for (const invalid of [undefined, null, 'bad', []]) {
    assert.equal(parseMacdItem(invalid), undefined)
  }
})

test('MACD 允许负数、零值和两个方向，识别由零上穿、下穿与可能被舍入的零柱', () => {
  const { previous, latest, last_cross } = macdSample()
  const flat = { dif: 0, dea: 0, histogram: 0 }
  const zero = macdSample({ latest: { ...latest, ...flat } })
  assert.deepEqual(parseMacdItem(zero)?.latest, zero.latest)
  const down = macdSample({
    previous: { ...previous, dif: 0.25, dea: 0, histogram: 0.5 },
    latest: { ...latest, dif: -0.15, dea: 0, histogram: -0.3 },
    last_cross: {
      direction: 'down', previous_date: previous.date, date: latest.date,
      previous_histogram: 0.5, histogram: -0.3,
    },
  })
  assert.deepEqual(parseMacdItem(down), down)
  for (const sample of [macdSample(), down]) {
    const fromZero = {
      ...sample,
      previous: { ...previous, ...flat },
      last_cross: {
        direction: sample.last_cross.direction, previous_date: previous.date, date: latest.date,
        previous_histogram: 0, histogram: sample.latest.histogram,
      },
    }
    assert.deepEqual(parseMacdItem(fromZero), fromZero)
    const omitted: Record<string, unknown> = { ...fromZero }
    delete omitted.last_cross
    assert.deepEqual(parseMacdItem(omitted), omitted)
  }
  // 原样本最近两根都为正，不能把更早的下穿称为末次交叉。
  assert.equal(parseMacdItem(macdSample({
    last_cross: { ...last_cross, direction: 'down', previous_histogram: 0.5, histogram: -0.3 },
  })), undefined)
  const withoutCross: Record<string, unknown> = { ...macdSample() }
  delete withoutCross.last_cross
  assert.deepEqual(parseMacdItem(withoutCross), withoutCross)
  assert.equal(parseMacdItem({ ...withoutCross, last_cross: null }), undefined)
})

test('MACD 拒绝非 daily_quotes、缺标的、无效截止日与晚于截止日的快照', () => {
  const macd = macdSample()
  assert.equal(parseMacdItem(macd, { tool_id: 'daily_indicators' }), undefined)
  assert.equal(parseMacdItem(macd, { tool_id: 'money_flow' }), undefined)
  assert.equal(parseMacdItem(macd, { symbol: '' }), undefined)
  assert.equal(parseMacdItem(macd, { as_of: '2026-11-08' }), undefined)
  assert.equal(parseMacdItem(macd, { as_of: '' }), undefined)
  assert.equal(parseMacdItem(macd, { as_of: '2026-11-09 ' }), undefined)
  assert.equal(parseMacdItem(macd, { as_of: null }), undefined)
  assert.equal(parseMacd(macd, '2026-11-08'), null)
  assert.equal(parseMacd(macd, '2026-13-01'), null)
  assert.equal(parseMacd(macd, '20261109'), null)
  assert.ok(parseMacd(macd, MACD_AS_OF))
})

test('MACD 拒绝方法、样本数、日期格式与非严格升序', () => {
  const bad: Record<string, unknown>[] = [
    macdSample({ method: 'ema_sma_seed_12_26_9_single' }),
    macdSample({ method: '' }),
    macdSample({ samples: 59 }),
    macdSample({ samples: 61 }),
    macdSample({ samples: '60' }),
    macdSample({ start_date: '2026-02-30' }),
    macdSample({ start_date: '0000-01-01' }),
    macdSample({ start_date: ' 2026-08-10' }),
    macdSample({ previous: { ...macdSample().previous, date: '2026-11-06 ' } }),
    macdSample({ dif_start_date: '2026-08-10' }),
    macdSample({ signal_start_date: '2026-09-14' }),
    macdSample({ signal_start_date: '2026-11-06' }),
    macdSample({ previous: { ...macdSample().previous, date: '2026-11-09' } }),
    macdSample({ latest: { ...macdSample().latest, date: '2026-11-06' } }),
    macdSample({ latest: { ...macdSample().latest, date: '2026-11-11' } }),
  ]
  for (const macd of bad) {
    assert.equal(parseMacdItem(macd), undefined)
  }
})

test('MACD 拒绝缺失、非有限、超四位精度与柱差不符的数值', () => {
  const base = macdSample()
  const bad: Record<string, unknown>[] = [
    macdSample({ previous: { date: '2026-11-06', dif: -15.1070, dea: -20.7772 } }),
    macdSample({ latest: { ...base.latest, histogram: null } }),
    macdSample({ latest: { ...base.latest, dif: '0' } }),
    macdSample({ latest: { ...base.latest, dea: Number.NaN } }),
    macdSample({ previous: { ...base.previous, histogram: Number.POSITIVE_INFINITY } }),
    macdSample({ previous: { ...base.previous, dif: Number.NEGATIVE_INFINITY } }),
    macdSample({ latest: { ...base.latest, dif: -14.07555 } }),
    macdSample({ latest: { ...base.latest, histogram: 10.72275 } }),
    macdSample({ previous: null }),
    macdSample({ latest: [] }),
    // 2 × (-14.0755 - (-19.4369)) = 10.7228；展示柱偏差超过 0.00025 即拒绝。
    macdSample({ latest: { ...base.latest, histogram: 10.7225 } }),
  ]
  for (const macd of bad) {
    assert.equal(parseMacdItem(macd), undefined)
  }
  assert.equal(parseMacdItem(macdSample({ latest: { ...base.latest, histogram: 10.7226 } }))?.latest.histogram, 10.7226)
  assert.equal(parseMacdItem(macdSample({ latest: { ...base.latest, histogram: 10.7228 } }))?.latest.histogram, 10.7228)
})

test('MACD 交叉拒绝错误方向、越界日期、符号不符与损坏柱值', () => {
  const cross = macdSample().last_cross
  const bad: Record<string, unknown>[] = [
    macdSample({ last_cross: { ...cross, direction: 'flat' } }),
    macdSample({ last_cross: { ...cross, previous_date: '2026-09-23' } }),
    macdSample({ last_cross: { ...cross, previous_date: '2026-11-02' } }),
    macdSample({ last_cross: { ...cross, date: '2026-11-10' } }),
    macdSample({ last_cross: { ...cross, date: '2026-11-31' } }),
    macdSample({ last_cross: { ...cross, previous_histogram: 0.2 } }),
    macdSample({ last_cross: { ...cross, histogram: 0 } }),
    macdSample({ last_cross: { ...cross, direction: 'down', previous_histogram: -0.4, histogram: 0.3 } }),
    macdSample({ last_cross: { ...cross, direction: 'down', histogram: 0 } }),
    macdSample({ last_cross: { ...cross, previous_histogram: -0.37625 } }),
    macdSample({ last_cross: { ...cross, histogram: Number.NaN } }),
    macdSample({ last_cross: { ...cross, histogram: '2.1388' } }),
    macdSample({ last_cross: [] }),
  ]
  for (const macd of bad) {
    assert.equal(parseMacdItem(macd), undefined)
  }
  // 交叉首日可与 DEA 起始日相同。
  const atSignalStart = macdSample({
    last_cross: { ...cross, previous_date: '2026-09-24', date: '2026-09-25' },
  })
  assert.ok(parseMacdItem(atSignalStart)?.last_cross)
})

test('MACD 交叉与最近两日重合时柱值须一致，且不得与最近两日交叉矛盾', () => {
  const recentCross = {
    direction: 'up',
    previous_date: '2026-11-06',
    date: '2026-11-09',
    previous_histogram: -0.5,
    histogram: 0.8,
  }
  const recent = macdSample({
    previous: { date: '2026-11-06', dif: -0.25, dea: 0, histogram: -0.5 },
    latest: { date: '2026-11-09', dif: 0.4, dea: 0, histogram: 0.8 },
    last_cross: recentCross,
  })
  assert.equal(parseMacdItem(recent)?.last_cross?.direction, 'up')
  const omitted: Record<string, unknown> = { ...recent }
  delete omitted.last_cross
  assert.equal(parseMacdItem(omitted), undefined)
  for (const last_cross of [
    { ...recentCross, previous_histogram: -0.4 },
    { ...recentCross, histogram: 0.7 },
    { ...recentCross, direction: 'down' },
    {
      ...recentCross,
      previous_date: '2026-10-30',
      date: '2026-11-02',
    },
  ]) {
    assert.equal(parseMacdItem({ ...recent, last_cross }), undefined)
  }
})

test('MACD 交叉两端不得在最后两根日线间插入日期，前一日的柱必须与记录相同', () => {
  const { previous, latest, last_cross } = macdSample()
  const onPrevious = { ...last_cross, date: previous.date, histogram: previous.histogram }
  assert.deepEqual(parseMacdItem(macdSample({ last_cross: onPrevious }))?.last_cross, onPrevious)
  for (const invalid of [
    { ...onPrevious, histogram: 0.7 },
    { ...onPrevious, date: latest.date, histogram: latest.histogram },
    { ...last_cross, date: '2026-11-07' },
    { ...last_cross, previous_date: previous.date, date: '2026-11-07', previous_histogram: 0 },
    { ...last_cross, previous_date: '2026-11-07', date: latest.date, histogram: latest.histogram },
  ]) {
    assert.equal(parseMacdItem(macdSample({ last_cross: invalid })), undefined)
  }
})

test('MACD 只用记录自身截止日，不借用后续快照的标的和截止日', () => {
  const macd = macdSample()
  const borrowed = parseReportDataEvidence([
    macdEntry({ as_of: '', excerpt: '', macd }),
    macdEntry({ symbol: '', macd }),
    macdEntry(),
  ])[0]
  assert.equal(borrowed.macd, undefined)
  const filled = parseReportDataEvidence([
    macdEntry({ as_of: '', excerpt: '' }),
    macdEntry({ macd }),
  ])[0]
  assert.deepEqual(filled.macd, macd)
  const items = parseReportDataEvidence([
    macdEntry(),
    macdEntry({ symbol: '600000.SH', macd, report_key: 'capital_report' }),
  ])
  assert.equal(items.length, 1)
  assert.equal(items[0].macd, undefined)
})

test('MACD 损坏时仅隐藏该指标，同条证据的 RSI 与其他字段仍保留', () => {
  const rsi = rsiSample({
    base_date: '2026-10-20', start_date: '2026-10-21', end_date: MACD_AS_OF,
    gain_sum: 52.58, loss_sum: 63.02, value: 45.4844,
  })
  const item = parseReportDataEvidence([
    macdEntry({
      rsi14: rsi,
      macd: macdSample({ samples: 59 }),
      daily_stats: [{
        days: 5, start_date: '2026-11-03', end_date: '2026-11-09', mean_close: 10,
        mean_volume: 100, latest_volume: 100, latest_volume_ratio: 1,
      }],
    }),
  ])[0]
  assert.equal(item.macd, undefined)
  assert.deepEqual(item.rsi14, rsi)
  assert.equal(item.daily_stats?.length, 1)
})
