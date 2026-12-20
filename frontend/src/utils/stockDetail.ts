/** 股票详情只展示各自记录提供的信息，交易日、行情时刻和入库时间不可互相填补。 */
import type { FundamentalsResponse, QuoteResponse, QuotesSyncStatus } from '@/api/stocks'

type Metric = number | null | undefined

function finite(value: Metric): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

/** 倍数、价格和百分数已是展示口径，只有涨跌幅额外标正号。 */
export function stockValue(value: Metric, unit = '', signed = false): string {
  return finite(value) ? `${signed && value > 0 ? '+' : ''}${value.toFixed(2)}${unit}` : '--'
}

/** 成交量、成交额单位分别为股和元，与已经用亿元表示的市值分开处理。 */
export function compactTradeValue(value: Metric, unit: '股' | '元'): string {
  if (!finite(value)) return '--'
  if (value >= 1e12) return stockValue(value / 1e12, '万亿' + unit)
  if (value >= 1e8) return stockValue(value / 1e8, '亿' + unit)
  if (value >= 1e4) return stockValue(value / 1e4, '万' + unit)
  return value.toString() + unit
}

const domains = {
  market_quotes: '行情快照',
  daily_quotes: '日线',
  daily_indicators: '日指标',
  basic_info: '基础资料'
}

function sourceLabel(domain: keyof typeof domains | null | undefined, provider?: string | null) {
  const name = provider?.trim() || '--'
  return domain && domains[domain] ? `${domains[domain]} · ${name}` : name
}

function tradingDay(raw?: string | null) {
  const day = raw?.trim().replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3')
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return '--'
  const parsed = new Date(day)
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().startsWith(day) ? day : '--'
}

/** 换手率来自当天快照、日线或日指标，共用交易日而不借用价格的供应商。 */
export function quoteDetails(quote?: QuoteResponse) {
  const price = quote?.price ?? quote?.close
  return {
    price: stockValue(price),
    priceSource: finite(price) ? sourceLabel(quote?.price_source, quote?.data_source) : '--',
    turnoverSource: finite(quote?.turnover_rate)
      ? sourceLabel(quote.turnover_rate_source, quote.turnover_rate_data_source) : '--',
    tradeDate: tradingDay(quote?.trade_date),
    quoteTime: finite(price) ? quote?.last_updated || null : null,
    storedAt: finite(price) ? quote?.updated_at || null : null
  }
}

/** 旧基础资料没有指标交易日。仅在实际使用滚动值时标注 TTM。 */
export function valuationDetails(data?: FundamentalsResponse) {
  const daily = data?.pe_source === 'daily_indicators'
  const provider = data?.indicator_data_source ?? (data?.pe_source === 'basic_info' ? data.data_source : null)
  return {
    source: sourceLabel(data?.pe_source, provider),
    tradeDate: daily ? tradingDay(data?.indicator_trade_date) : '--',
    total: stockValue(data?.total_mv, '亿元'),
    circulating: stockValue(data?.circ_mv, '亿元'),
    peLabel: finite(data?.pe_ttm) ? 'PE (TTM)' : 'PE',
    pe: stockValue(finite(data?.pe_ttm) ? data.pe_ttm : data?.pe),
    psLabel: finite(data?.ps_ttm) ? 'PS (TTM)' : 'PS',
    ps: stockValue(finite(data?.ps_ttm) ? data.ps_ttm : data?.ps)
  }
}

const syncLabels = {
  never: { label: '暂无记录', tone: 'info' },
  unknown: { label: '结果未知', tone: 'info' },
  running: { label: '同步中', tone: 'primary' },
  skipped: { label: '已跳过', tone: 'warning' },
  success: { label: '同步成功', tone: 'success' },
  partial: { label: '部分成功', tone: 'warning' },
  failed: { label: '同步失败', tone: 'danger' }
} as const

function syncInterval(seconds: Metric) {
  if (!finite(seconds) || seconds <= 0) return null
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`
  return `${seconds} 秒`
}

/** 只有全市场任务的终态记录能证明写入量和同步时间，间隔只读实际启用的盘中任务。 */
export function marketSyncDetails(data?: QuotesSyncStatus) {
  const state = data?.status ?? 'unknown'
  const completed = state === 'success' || state === 'partial' || state === 'failed'
  const showReason = state === 'partial' || state === 'failed' || state === 'skipped'
  return {
    ...(syncLabels[state] ?? syncLabels.unknown),
    completed,
    time: completed ? data?.last_sync_time_iso || data?.last_sync_time || null : null,
    source: completed && data?.data_source ? data.data_source : '--',
    count: completed && finite(data?.records_count) ? `${data.records_count} 条` : '--',
    interval: syncInterval(data?.interval_seconds),
    reason: showReason ? data?.error_message : null
  }
}
