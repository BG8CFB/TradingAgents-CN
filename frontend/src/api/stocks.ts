import { ApiClient } from './request'

/** 报价与换手率按交易日关联，各自保留所属数据域及供应商。 */
export interface QuoteResponse {
  symbol: string  // 主字段：6位股票代码
  code?: string   // 兼容字段（已废弃）
  full_symbol?: string  // 完整代码（如 000001.SZ）
  name?: string
  market?: string
  price?: number | null
  close?: number | null
  change_percent?: number | null
  open?: number | null
  high?: number | null
  low?: number | null
  amount?: number | null
  volume?: number | null
  prev_close?: number | null
  turnover_rate?: number | null
  turnover_rate_source?: 'market_quotes' | 'daily_quotes' | 'daily_indicators' | null
  turnover_rate_data_source?: string | null
  amplitude?: number | null
  price_source?: 'market_quotes' | 'daily_quotes' | null
  data_source?: string | null
  trade_date?: string | null
  last_updated?: string | null
  updated_at?: string | null
}

/** 市值以亿元返回。指标交易日与基础资料的更新时间分别展示。 */
export interface FundamentalsResponse {
  symbol: string  // 主字段：6位股票代码
  code?: string   // 兼容字段（已废弃）
  full_symbol?: string  // 完整代码（如 000001.SZ）
  name?: string
  industry?: string
  market?: string
  sector?: string  // 板块
  pe?: number | null
  pb?: number | null
  ps?: number | null
  pe_ttm?: number | null
  pb_mrq?: number | null
  ps_ttm?: number | null
  roe?: number | null
  debt_ratio?: number | null
  total_mv?: number | null
  circ_mv?: number | null
  turnover_rate?: number | null
  volume_ratio?: number | null
  pe_source?: 'daily_indicators' | 'basic_info' | null
  pe_updated_at?: string | null
  indicator_trade_date?: string | null
  indicator_data_source?: string | null
  data_source?: string | null
  updated_at?: string | null
}

/** A 股全市场行情任务的事件投影，不能替代个股的行情或来源。 */
export interface QuotesSyncStatus {
  status: 'never' | 'unknown' | 'running' | 'skipped' | 'success' | 'partial' | 'failed'
  last_sync_time?: string | null
  last_sync_time_iso?: string | null
  interval_seconds?: number | null
  data_source?: string | null
  records_count?: number | null
  error_message?: string | null
}

export interface KlineBar {
  time: string
  trade_time?: string
  trade_date?: string
  open?: number
  high?: number
  low?: number
  close?: number
  volume?: number
  amount?: number
}

export interface KlineResponse {
  symbol: string  // 主字段：6位股票代码
  code?: string   // 兼容字段（已废弃）
  period: 'day'|'week'|'month'|'5m'|'15m'|'30m'|'60m'
  limit: number
  adj: 'none'|'qfq'|'hfq'
  freshness?: string  // 数据新鲜度（历史版本被错标为 source）
  source?: string     // A 股为 K 线读取路径，部分旧响应可能传入新鲜度
  items: KlineBar[]
}

/** 详情接口的 time 为北京时间字符串，只有公告日期时保留日精度。 */
export interface NewsItem {
  title: string
  summary?: string
  publish_time?: string
  data_source?: string
  source: string
  time: string
  url: string
  type: 'news' | 'announcement'
}

export interface NewsResponse {
  symbol: string  // 主字段：6位股票代码
  code?: string   // 兼容字段（已废弃）
  days: number
  limit: number
  include_announcements: boolean
  source?: 'database' | 'realtime' | null
  status?: 'database' | 'refreshed' | 'no_data' | 'already_running' | 'partial'
  supported?: boolean
  items: NewsItem[]
}

export const stocksApi = {
  /**
   * 获取股票行情
   * @param symbol 6位股票代码
   */
  async getQuote(symbol: string) {
    return ApiClient.get<QuoteResponse>(`/api/stocks/${symbol}/quote`)
  },

  /**
   * 获取股票基本面数据
   * @param symbol 6位股票代码
   */
  async getFundamentals(symbol: string) {
    return ApiClient.get<FundamentalsResponse>(`/api/stocks/${symbol}/fundamentals`)
  },

  /**
   * 获取K线数据
   * @param symbol 6位股票代码
   * @param period K线周期
   * @param limit 数据条数
   * @param adj 复权方式
   */
  async getKline(symbol: string, period: KlineResponse['period'] = 'day', limit = 120, adj: KlineResponse['adj'] = 'none') {
    return ApiClient.get<KlineResponse>(`/api/stocks/${symbol}/kline`, { period, limit, adj })
  },

  /**
   * 获取股票新闻
   * @param symbol 6位股票代码
   * @param days 天数
   * @param limit 数量限制
   * @param includeAnnouncements 是否包含公告
   */
  async getNews(symbol: string, days = 30, limit = 50, includeAnnouncements = true) {
    return ApiClient.get<NewsResponse>(`/api/stocks/${symbol}/news`, { days, limit, include_announcements: includeAnnouncements })
  },

  async getBasicInfo(symbol: string) {
    return ApiClient.get(`/api/stocks/${symbol}/basic-info`)
  },

  /** 只读取行情调度状态，不发起同步。 */
  async getSyncStatus() {
    return ApiClient.get<QuotesSyncStatus>('/api/stocks/sync-status/quotes')
  }
}

