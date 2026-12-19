/**
 * 统一多市场数据管理 API
 *
 * CN / HK / US 三市场共享完全对等的后端端点：
 *   GET  /api/{market}/data/dashboard
 *   GET  /api/{market}/data/sources/health
 *   POST /api/{market}/data/sources/health/{source}/{domain}/reset
 *   GET  /api/{market}/data/source-config
 *   PUT  /api/{market}/data/config/priority/{domain}
 *   GET  /api/{market}/data/stock/{symbol}
 *   GET  /api/{market}/data/quality/overview
 *   POST /api/{market}/data/quality/check
 *   GET  /api/{market}/data/sync/status
 *   GET  /api/{market}/data/sync/events
 *   POST /api/{market}/data/sync/{domain}
 *   POST /api/{market}/data/refresh/{symbol}
 *   GET  /api/{market}/data/refresh/{symbol}/status
 */

import { ApiClient } from './request'

// ── 市场类型 ──

export type MarketCode = 'cn' | 'hk' | 'us'

const MARKET_PREFIX: Record<MarketCode, string> = {
  cn: '/api/cn/data',
  hk: '/api/hk/data',
  us: '/api/us/data',
}

function base(market: MarketCode): string {
  return MARKET_PREFIX[market]
}

// ── 通用类型 ──

export interface DomainStat {
  records: number
  last_updated: string | null
}

export interface SourceHealthItem {
  data_source: string
  domain: string
  circuit_state: string
  success_rate_1h: number | null
  avg_latency_1h: number | null
  total_calls: number
  consecutive_failures: number
  open_count?: number
}

/** 域健康状态（后端数据层判定，前端只渲染） */
export type DomainHealthStatus =
  | 'healthy'
  | 'degraded'
  | 'unhealthy'
  | 'stale'
  | 'no_data'
  | 'unknown'

export interface DomainHealth {
  domain: string
  status: DomainHealthStatus
  reason: string
  label?: string
  description?: string
  record_count: number
  coverage: number | null
  last_sync_time: string | null
  freshness: {
    expected_hours: number | null
    actual_hours: number | null
    budget_hours: number | null
  }
  sources: Array<{
    source: string
    circuit_state: string
    success_rate_1h: number | null
    avg_latency_1h: number | null
    total_calls: number
    consecutive_failures: number
  }>
}

export type MarketOverall = 'all_healthy' | 'degraded' | 'partial_outage' | 'unknown'

export interface DashboardData {
  domain_stats: Record<string, DomainStat>
  domain_health: DomainHealth[]
  source_health: SourceHealthItem[]
  summary: {
    overall: MarketOverall
    total_domains: number
    healthy_domains: number
    warning_domains: number
    problem_domains: number
    unknown_domains: number
    degraded_fields?: string[]
  }
}

export interface SyncCheckpoint {
  domain: string
  data_source: string
  last_sync_date: string
  last_sync_time: string
  status: string
  record_count: number
  /** 本批接收的逐笔笔数；仅取得并处理了明细的批次提供（CN 大宗交易），旧记录缺失 */
  trade_count?: number | null
  duration_ms: number
  /** 同步范围：single 表示单股刷新；旧记录可能缺省 */
  scope?: string | null
  symbol?: string | null
  trigger?: string | null
}

/** 同步事件（服务端白名单投影；时间为 UTC ISO 文本） */
export interface SyncEvent {
  event_id: string
  market: string
  domain: string
  event_type: string
  data_source: string | null
  source: string | null
  created_at: string | null
  updated_at: string | null
  duration_ms: number | null
  latency_ms: number | null
  record_count: number | null
  /** 本批接收的逐笔笔数；仅取得并处理了明细的批次提供（CN 大宗交易），旧记录缺失 */
  trade_count: number | null
  failed_count: number | null
  attempt: number | null
  next_attempt: string | number | null
  backoff_seconds: number | null
  task_id: string | null
  source_from: string | null
  source_to: string | null
  fallback_from: string | null
  /** 固定中文类别，不透传服务端原始错误 */
  reason: string | null
  error_message: string | null
}

export interface PaginatedResult<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

/** 调度监控的运行中任务快照（内存态，进程重启后为空） */
export interface RunningSyncTask {
  task_id: string
  market?: string
  domain?: string
  started_at?: string
  elapsed_ms?: number
  is_timeout?: boolean
}

/** POST /sync/{domain} 响应：后台执行立即返回的触发标识 */
export interface SyncTriggerResult {
  market: string
  domain: string
  task_id: string
  job_id?: string
  mode: string
  status: 'triggered' | 'already_running' | 'failed'
  triggered: boolean
}

/** GET /sync/status 响应：分页检查点 + 运行中任务快照 */
export interface SyncStatusResult extends PaginatedResult<SyncCheckpoint> {
  running: RunningSyncTask[]
}

export interface CapabilityMatrix {
  [domain: string]: {
    [source: string]: string
  }
}

export interface DataSourceStatus {
  name: string
  priority: number
  available: boolean
  description: string
  token_source?: 'database' | 'env'
}

// ── 域名映射 ──

export const DOMAIN_LABELS: Record<string, string> = {
  basic_info: '基础信息',
  daily_quotes: '日K线',
  daily_indicators: '每日指标',
  adj_factors: '复权因子',
  financial_data: '财务数据',
  market_quotes: '实时行情',
  news: '新闻',
  trade_calendar: '交易日历',
  corporate_actions: '公司行为',
  intraday_quotes: '分时行情',
  money_flow: '资金流向',
  margin_trading: '融资融券',
  dragon_tiger: '龙虎榜',
  block_trade: '大宗交易',
  connect_status: '互联互通',
  southbound_holding: '南向持股',
  pre_post_market: '盘前盘后',
  index_quotes: '指数行情',
  sector_quotes: '板块行情',
  dividend: '分红送转',
  shareholder: '股东股本',
  research_reports: '研报评级',
  announcements: '公司公告',
  macro: '宏观指标',
  concepts: '概念题材',
  trading_suspensions: '停复牌',
  earnings_forecast: '业绩预告',
  factor_scores: '因子得分',
}

// ── Dashboard ──

export function getDashboard(market: MarketCode) {
  return ApiClient.get<DashboardData>(`${base(market)}/dashboard`)
}

// ── Source Health ──

export function getSourcesHealth(market: MarketCode) {
  return ApiClient.get<SourceHealthItem[]>(`${base(market)}/sources/health`)
}

export function resetCircuitBreaker(market: MarketCode, source: string, domain: string) {
  return ApiClient.post(`${base(market)}/sources/health/${source}/${domain}/reset`)
}

// ── Source Config ──

export function getSourceConfig(market: MarketCode) {
  return ApiClient.get<{
    capability_matrix: CapabilityMatrix
    priorities: Record<string, string[]>
    syncable_domains?: string[]
    domain_meta?: Record<string, { label: string; description: string }>
  }>(`${base(market)}/source-config`)
}

export function updateSourcePriority(market: MarketCode, domain: string, priority: string[]) {
  return ApiClient.put(`${base(market)}/config/priority/${domain}`, { priority })
}

// ── Sync ──

export function triggerSync(market: MarketCode, domain: string, mode = 'incremental') {
  return ApiClient.post<SyncTriggerResult>(`${base(market)}/sync/${domain}`, { domain, mode })
}

export function getSyncStatus(market: MarketCode, params: { page?: number; page_size?: number; domain?: string; trigger?: string }) {
  return ApiClient.get<SyncStatusResult>(`${base(market)}/sync/status`, params)
}

export function getSyncEvents(market: MarketCode, params: { page?: number; page_size?: number; domain?: string; event_type?: string }) {
  return ApiClient.get<PaginatedResult<SyncEvent>>(`${base(market)}/sync/events`, params)
}

// ── Stock Data ──

export function getStockData(market: MarketCode, symbol: string, params?: { domain?: string; start_date?: string; end_date?: string; page?: number; page_size?: number; as_of?: string }) {
  return ApiClient.get(`${base(market)}/stock/${symbol}`, params)
}

// ── A 股公司行为抽样与补采 ──

/** 抽样数据新鲜度（后端数据层判定） */
export type SampleFreshness = 'fresh' | 'stale' | 'unknown'

/** 公司行为分项（可选字段，旧记录可能缺失） */
export interface CorporateActionComponent {
  report_period?: string | null
  distribution?: string | null
  announce_date?: string | null
  per_share?: number | null
  record_date?: string | null
  pay_date?: string | null
}

/** 单条已实施公司行为（兼容 HK/US 旧记录字段） */
export interface CorporateActionItem {
  symbol?: string
  ex_date: string
  action_type: string
  announce_date?: string | null
  record_date?: string | null
  pay_date?: string | null
  amount?: number | null
  currency?: string | null
  ratio_from?: number | null
  ratio_to?: number | null
  components?: CorporateActionComponent[] | null
  data_source?: string | null
  updated_at?: string | null
}

/** GET /stock/{symbol} 响应中 data.corporate_actions 的结构 */
export interface CorporateActionsSample {
  total: number
  items: CorporateActionItem[]
  error?: string | null
  as_of?: string | null
  data_cutoff?: string | null
  freshness?: SampleFreshness | string | null
}

/** 查询 A 股公司行为样本（只读标准库；出错时由调用方展示 error） */
export function getCorporateActionsSample(
  symbol: string,
  params: { start_date?: string; end_date?: string; as_of?: string; page?: number; page_size?: number },
) {
  return ApiClient.get<Record<string, CorporateActionsSample>>(
    `${base('cn')}/stock/${encodeURIComponent(symbol)}`,
    { domain: 'corporate_actions', ...params },
    { skipErrorHandler: true },
  )
}

export interface StockRefreshPayload {
  domains: string[]
  force?: boolean
  history_days?: number
  as_of?: string
}

export interface StockRefreshDomainResult {
  status?: string | null
  data_source?: string | null
  records?: number | null
  error?: string | null
}

export interface StockRefreshResult {
  symbol?: string
  domains?: Record<string, StockRefreshDomainResult>
}

/** 单股补采单次请求超时：需覆盖服务端受控重试 */
export const STOCK_REFRESH_TIMEOUT_MS = 100_000

/** 单股补采（管理员；单独配置 100 秒单次超时，沿用 ApiClient） */
export function refreshStockData(market: MarketCode, symbol: string, payload: StockRefreshPayload) {
  return ApiClient.post<StockRefreshResult>(
    `${base(market)}/refresh/${encodeURIComponent(symbol)}`,
    payload,
    { timeout: STOCK_REFRESH_TIMEOUT_MS, skipErrorHandler: true },
  )
}

// ── Data Quality ──

export function getQualityOverview(market: MarketCode) {
  return ApiClient.get(`${base(market)}/quality/overview`)
}

// ── 日线区间缺口 ──

export type DailyGapsStatus =
  | 'complete'
  | 'gaps'
  | 'calendar_incomplete'
  | 'partial'
  | 'no_data'
  | 'failed'
  | 'timeout'
  | 'busy'

export interface DailyGapsPayload {
  start_date: string
  end_date: string
  repair: boolean
}

export interface DailyGapsResult {
  symbol: string
  start_date: string
  end_date: string
  status: DailyGapsStatus
  open_days: number
  missing_dates: string[]
  unknown_dates: string[]
  inserted: number
  data_source: string | null
}

/** 检查或补采 A 股单股日线区间缺口（管理员） */
export function checkDailyGaps(symbol: string, payload: DailyGapsPayload) {
  return ApiClient.post<DailyGapsResult>(
    `${base('cn')}/daily-gaps/${encodeURIComponent(symbol)}`,
    payload,
    { skipErrorHandler: true },
  )
}
