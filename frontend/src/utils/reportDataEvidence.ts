/**
 * 分析报告中本地数据证据快照的解析、合并与展示纯函数。
 *
 * 契约对齐 app/engine/orchestrator/data_evidence.py 与服务端附加字段：
 * `structured_summary.data_evidence` 为数组，每项含 ref / tool_id / label / symbol /
 * as_of / sha256 / excerpt，以及服务端附加的 report_key 与 cited。
 * - 只有 ref 形如 D + 8 位小写十六进制且 sha256 为 64 位小写十六进制的条目才保留；
 * - 同一 ref 与同一完整 sha256 合并为一条，使用情况按 report_key 保留（同报告多次出现
 *   时 cited 取或）；ref 相同但 sha256 不同视为不同快照，不合并；
 * - 非数组、非对象与畸形项安全忽略，excerpt 超过 1000 字截断；
 * - `market_quotes` 的 index_stats 只保留通过日期、正有限点位与涨跌幅关系校验的窗口。
 *
 * 本文件不依赖任何运行时模块或路径别名，可由 node --test 直接加载 TypeScript。
 */

export const MAX_EXCERPT_CHARS = 1000

const REF_RE = /^D[0-9a-f]{8}$/
const SHA256_RE = /^[0-9a-f]{64}$/

export interface ReportDataEvidenceUse {
  report_key: string
  cited: boolean
}

/** 原始日线窗口的服务端复核值，末日成交量与日均量沿用相同的标准库单位。 */
export interface DailyWindowStats {
  days: number
  start_date: string
  end_date: string
  mean_close: number
  mean_volume: number
  latest_volume: number
  latest_volume_ratio: number | null
  price_change?: { base_date: string; base_close: number; end_close: number; pct: number }
}

export interface IndexWindowStats {
  days: number
  start_date: string
  end_date: string
  price_change: { base_date: string; base_close: number; end_close: number; pct: number }
}

export interface ReportDataEvidenceItem {
  ref: string
  tool_id: string
  label: string
  symbol: string
  as_of: string
  sha256: string
  excerpt: string
  daily_stats?: DailyWindowStats[]
  index_stats?: IndexWindowStats[]
  uses: ReportDataEvidenceUse[]
}

export interface ReportDataEvidenceUsage {
  cited: boolean
  text: string
}

/** 指数快照可读行，字段值与原始 Markdown 表格文字一致。 */
export interface IndexEvidenceRow {
  symbol: string
  name: string
  trade_date: string
  close: string
  data_source: string
}

const INDEX_NAMES: Record<string, string> = {
  '000001.SH': '上证指数',
  '399001.SZ': '深证成指',
  '399006.SZ': '创业板指',
}
const INDEX_HEADER = ['symbol', 'trade_date', 'close', 'data_source']
const INDEX_SEPARATOR = ['---', '---', '---', '---']
const INDEX_SOURCE_RE = /^[A-Za-z0-9._-]{1,64}$/
const INDEX_CLOSE_RE = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function toText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

const validDay = (value: string) => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const day = new Date(value)
  return Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === value
}

function nonnegative(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

const PCT_TOLERANCE = 0.000051

function parseDailyStats(raw: unknown, asOf: string): DailyWindowStats[] {
  if (!Array.isArray(raw) || !validDay(asOf)) return []
  const windows = new Map<number, DailyWindowStats>()
  for (const row of raw) {
    const obj = asRecord(row)
    if (!obj) continue
    const { days, mean_close, mean_volume, latest_volume, latest_volume_ratio } = obj
    const start = toText(obj.start_date)
    const end = toText(obj.end_date)
    if (typeof days !== 'number' || ![3, 5, 10, 20, 60].includes(days) || windows.has(days)) continue
    if (!validDay(start) || !validDay(end) || start >= end || end > asOf) continue
    if (!nonnegative(mean_close) || !nonnegative(mean_volume) || !nonnegative(latest_volume)) continue
    if (latest_volume_ratio !== null && !nonnegative(latest_volume_ratio)) continue
    const stats: DailyWindowStats = {
      days, start_date: start, end_date: end, mean_close, mean_volume, latest_volume, latest_volume_ratio,
    }
    const change = asRecord(obj.price_change)
    if (change) {
      const base = toText(change.base_date)
      const { base_close, end_close, pct } = change
      if (
        validDay(base) && base < start &&
        nonnegative(base_close) && base_close > 0 && nonnegative(end_close) && end_close > 0 &&
        typeof pct === 'number' && Number.isFinite(pct) &&
        Math.abs((end_close / base_close - 1) * 100 - pct) <= PCT_TOLERANCE
      ) {
        stats.price_change = { base_date: base, base_close, end_close, pct }
      }
    }
    windows.set(days, stats)
  }
  return [...windows.values()].sort((a, b) => a.days - b.days)
}

function parseIndexStats(raw: unknown, asOf: string): IndexWindowStats[] {
  if (!Array.isArray(raw) || !validDay(asOf)) return []
  const windows = new Map<number, IndexWindowStats>()
  for (const row of raw) {
    const obj = asRecord(row)
    if (!obj) continue
    const { days } = obj
    const start = toText(obj.start_date)
    const end = toText(obj.end_date)
    if (typeof days !== 'number' || ![3, 5, 10, 20, 60].includes(days) || windows.has(days)) continue
    if (!validDay(start) || !validDay(end) || start > end || end > asOf) continue
    const change = asRecord(obj.price_change)
    if (!change) continue
    const base = toText(change.base_date)
    const { base_close, end_close, pct } = change
    if (
      !validDay(base) || base >= start ||
      !nonnegative(base_close) || base_close <= 0 || !nonnegative(end_close) || end_close <= 0 ||
      typeof pct !== 'number' || !Number.isFinite(pct) ||
      Math.abs((end_close / base_close - 1) * 100 - pct) > PCT_TOLERANCE
    ) continue
    windows.set(days, {
      days,
      start_date: start,
      end_date: end,
      price_change: { base_date: base, base_close, end_close, pct },
    })
  }
  return [...windows.values()].sort((a, b) => a.days - b.days)
}

/** 解析并合并 data_evidence；非数组或畸形条目忽略。 */
export function parseReportDataEvidence(raw: unknown): ReportDataEvidenceItem[] {
  if (!Array.isArray(raw)) return []
  const items: ReportDataEvidenceItem[] = []
  const bySnapshot = new Map<string, ReportDataEvidenceItem>()

  for (const entry of raw) {
    const obj = asRecord(entry)
    if (!obj) continue
    const ref = toText(obj.ref)
    const sha256 = toText(obj.sha256)
    if (!REF_RE.test(ref) || !SHA256_RE.test(sha256)) continue

    const toolId = toText(obj.tool_id)
    const label = toText(obj.label)
    const symbol = toText(obj.symbol)
    const asOf = toText(obj.as_of)
    const excerpt =
      typeof obj.excerpt === 'string' ? obj.excerpt.slice(0, MAX_EXCERPT_CHARS) : ''
    const reportKey = toText(obj.report_key)
    const cited = obj.cited === true

    const snapshotKey = `${ref}\u0000${sha256}`
    let item = bySnapshot.get(snapshotKey)
    if (!item) {
      item = {
        ref,
        tool_id: toolId,
        label,
        symbol,
        as_of: asOf,
        sha256,
        excerpt,
        uses: [],
      }
      bySnapshot.set(snapshotKey, item)
      items.push(item)
    } else {
      // 同一指纹下的冲突记录不能把其他标的的摘要、窗口或引用归到当前快照。
      if (
        (toolId && item.tool_id && toolId !== item.tool_id) ||
        (symbol && item.symbol && symbol !== item.symbol) ||
        (asOf && item.as_of && asOf !== item.as_of)
      ) continue
      if (!item.tool_id) item.tool_id = toolId
      if (!item.label) item.label = label
      if (!item.symbol) item.symbol = symbol
      if (!item.as_of) item.as_of = asOf
      if (!item.excerpt) item.excerpt = excerpt
    }

    if (symbol && toolId === 'daily_quotes' && !item.daily_stats?.length) {
      const stats = parseDailyStats(obj.daily_stats, asOf)
      if (stats.length) item.daily_stats = stats
    }
    if (symbol && toolId === 'market_quotes' && !item.index_stats?.length) {
      const stats = parseIndexStats(obj.index_stats, asOf)
      if (stats.length) item.index_stats = stats
    }
    if (reportKey) {
      const existing = item.uses.find((use) => use.report_key === reportKey)
      if (existing) {
        existing.cited = existing.cited || cited
      } else {
        item.uses.push({ report_key: reportKey, cited })
      }
    }
  }
  return items
}

/** 从 structured_summary 解析本地数据证据；老报告无该字段时返回空数组。 */
export function resolveReportDataEvidence(structuredSummary: unknown): ReportDataEvidenceItem[] {
  const summary = asRecord(structuredSummary)
  if (!summary) return []
  return parseReportDataEvidence(summary.data_evidence)
}

/** 报告键对应的展示名称；无映射时退回原始键。 */
export function labelForReportKey(
  reportKey: string,
  reportTitles?: Record<string, string>,
): string {
  const title = reportTitles?.[reportKey]
  return typeof title === 'string' && title.trim() ? title.trim() : reportKey
}

/**
 * 计算证据的引用状态文案：正文中有引用时列出具体报告名称，
 * 仅提供给报告而正文未引用时统一标为「仅提供未引用」。
 */
export function formatEvidenceUsage(
  item: ReportDataEvidenceItem,
  reportTitles?: Record<string, string>,
): ReportDataEvidenceUsage {
  const citedKeys: string[] = []
  for (const use of item.uses) {
    if (use.cited && !citedKeys.includes(use.report_key)) citedKeys.push(use.report_key)
  }
  if (citedKeys.length) {
    return {
      cited: true,
      text: `正文引用：${citedKeys.map((key) => labelForReportKey(key, reportTitles)).join('、')}`,
    }
  }
  return { cited: false, text: '仅提供未引用' }
}

function tableCells(line: string): string[] | null {
  const text = line.trim()
  if (text.length < 2 || !text.startsWith('|') || !text.endsWith('|')) return null
  return text.slice(1, -1).split('|').map((cell) => cell.trim())
}

/**
 * 将 `china_market` 的标准指数快照摘录解析为可读行；任一校验失败返回空数组，
 * 由调用方回退到原始文本。摘录须为固定四列表头、分隔行和 1 至 3 行数据，
 * 指数代码在支持列表内且不重复，交易日不晚于 as_of，收盘价为有限正数文字。
 */
export function parseIndexEvidenceRows(
  item: Pick<ReportDataEvidenceItem, 'tool_id' | 'as_of' | 'excerpt'>,
): IndexEvidenceRow[] {
  if (
    !item ||
    item.tool_id !== 'china_market' ||
    typeof item.as_of !== 'string' ||
    !validDay(item.as_of) ||
    typeof item.excerpt !== 'string'
  ) {
    return []
  }
  const lines = item.excerpt.split(/\r?\n/)
  while (lines.length && lines[lines.length - 1].trim() === '') lines.pop()
  if (lines.length < 3 || lines.length > 5) return []
  const header = tableCells(lines[0])
  if (!header || header.length !== INDEX_HEADER.length || header.some((cell, i) => cell !== INDEX_HEADER[i])) {
    return []
  }
  const separator = tableCells(lines[1])
  if (
    !separator ||
    separator.length !== INDEX_SEPARATOR.length ||
    separator.some((cell, i) => cell !== INDEX_SEPARATOR[i])
  ) {
    return []
  }
  const rows: IndexEvidenceRow[] = []
  const seen = new Set<string>()
  for (const line of lines.slice(2)) {
    const cells = tableCells(line)
    if (!cells || cells.length !== 4) return []
    const [symbol, tradeDate, close, source] = cells
    const name = INDEX_NAMES[symbol]
    if (typeof name !== 'string' || seen.has(symbol)) return []
    if (!validDay(tradeDate) || tradeDate > item.as_of) return []
    if (!INDEX_CLOSE_RE.test(close)) return []
    const closeValue = Number(close)
    if (!Number.isFinite(closeValue) || closeValue <= 0) return []
    if (!INDEX_SOURCE_RE.test(source)) return []
    seen.add(symbol)
    rows.push({ symbol, name, trade_date: tradeDate, close, data_source: source })
  }
  return rows.length ? rows : []
}

/** 判断证据文本行是否为 Markdown 表格行（需要保持等宽与独立横向滚动）。 */
export function isTableExcerptLine(line: string): boolean {
  return line.trim().startsWith('|')
}
