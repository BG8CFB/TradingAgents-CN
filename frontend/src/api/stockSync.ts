/**
 * 股票数据同步 API（兼容层）
 *
 * 原 stock-sync 后端端点已废弃，现在转发到新版数据层 API。
 * 新代码请直接使用 @/api/cnData 中的 refreshStock / triggerSync。
 */

import { ApiClient } from './request'
import type { ApiResponse } from './request'

export interface SingleStockSyncRequest {
  symbol: string
  sync_realtime?: boolean
  sync_historical: boolean
  sync_financial: boolean
  sync_basic?: boolean
  /** 兼容字段：按需刷新走多源优先级回退，不支持指定单一数据源，传了也忽略 */
  data_source?: 'tushare' | 'akshare'
  days: number
}

export interface BatchStockSyncRequest {
  symbols: string[]
  sync_historical: boolean
  sync_financial: boolean
  sync_basic?: boolean
  /** 兼容字段：按需刷新走多源优先级回退，不支持指定单一数据源，传了也忽略 */
  data_source?: 'tushare' | 'akshare'
  days: number
}

export interface SyncResult {
  success: boolean
  status?: string
  records?: number
  message?: string
  error?: string
}

export interface SingleStockSyncResponse {
  symbol: string
  realtime_sync: SyncResult | null
  historical_sync: SyncResult | null
  financial_sync: SyncResult | null
  basic_sync: SyncResult | null
}

export interface BatchStockSyncResponse {
  total: number
  symbols: string[]
  historical_sync: {
    success_count: number
    error_count: number
    total_records: number
    message: string
  } | null
  financial_sync: {
    success_count: number
    error_count: number
    total_symbols: number
    message: string
  } | null
  basic_sync: {
    success_count: number
    error_count: number
    total_symbols: number
    message: string
  } | null
}

export interface StockSyncStatus {
  symbol: string
  /** 各数据域新鲜度状态（fresh / stale / unknown），来自后端 /refresh/{symbol}/status */
  domains: Record<string, string>
}

/**
 * 将旧版单股同步请求转换为新版 refreshStock API 的域列表。
 * 每个勾选项都必须映射到后端支持的域：空 domains 会被后端判为 FAILED。
 */
function buildRefreshDomains(req: SingleStockSyncRequest): string[] {
  const domains: string[] = []
  if (req.sync_realtime) domains.push('market_quotes')
  if (req.sync_basic) domains.push('basic_info')
  if (req.sync_historical) {
    domains.push('daily_quotes')
    domains.push('daily_indicators')
  }
  if (req.sync_financial) domains.push('financial_data')
  return domains
}

export const stockSyncApi = {
  /**
   * 同步单个股票数据 — 转发到新版 /api/cn/data/refresh/{symbol}
   */
  async syncSingle(request: SingleStockSyncRequest): Promise<ApiResponse<SingleStockSyncResponse>> {
    const domains = buildRefreshDomains(request)
    try {
      const res = await ApiClient.post(`/api/cn/data/refresh/${request.symbol}`, {
        domains,
        force: true,
        // 后端语义：库内历史不足 N 天时把起点拉到 N 天前补齐，已有足够历史则纯增量
        history_days: request.days,
      }, { timeout: 120000 })

      if (!res.success || !res.data) {
        return {
          success: false,
          data: {
            symbol: request.symbol,
            realtime_sync: null,
            historical_sync: null,
            financial_sync: null,
            basic_sync: null,
          },
          message: res.message || '同步失败',
        }
      }

      const rd = res.data as any
      const result: SingleStockSyncResponse = {
        symbol: request.symbol,
        realtime_sync: null,
        historical_sync: null,
        financial_sync: null,
        basic_sync: null,
      }

      // no_data = 源正常但该标的在此域无记录（稀疏域常态），不算失败
      const _isSuccess = (s: string | undefined) =>
        s === 'refreshed' || s === 'fresh' || s === 'no_data'

      const _map = (d: any) => ({
        success: _isSuccess(d?.status),
        status: d?.status,
        records: d?.records || 0,
        error: d?.error || undefined,
      })

      if (rd.domains) {
        if (rd.domains.market_quotes) {
          result.realtime_sync = _map(rd.domains.market_quotes)
        }
        if (rd.domains.daily_quotes) {
          result.historical_sync = _map(rd.domains.daily_quotes)
        }
        if (rd.domains.financial_data) {
          result.financial_sync = _map(rd.domains.financial_data)
        }
        if (rd.domains.basic_info) {
          result.basic_sync = _map(rd.domains.basic_info)
        }
      }

      // 整体成败看后端 data.status（failed / timeout 时外层 success 必须为 false，
      // 否则 domains 为空的 FAILED 也会被提示成「同步完成」）
      const overall = rd.status as string | undefined
      const overallOk = !overall || !['failed', 'timeout'].includes(overall)

      return { success: overallOk, data: result, message: overallOk ? 'ok' : (rd.error || '同步失败') }
    } catch (err: any) {
      return {
        success: false,
        data: {
          symbol: request.symbol,
          realtime_sync: null,
          historical_sync: null,
          financial_sync: null,
          basic_sync: null,
        },
        message: err.message || '同步失败',
      }
    }
  },

  /**
   * 批量同步股票数据 — 逐个调用新版 refreshStock
   */
  async syncBatch(request: BatchStockSyncRequest): Promise<ApiResponse<BatchStockSyncResponse>> {
    const domains: string[] = []
    if (request.sync_basic) domains.push('basic_info')
    if (request.sync_historical) {
      domains.push('daily_quotes')
      domains.push('daily_indicators')
    }
    if (request.sync_financial) domains.push('financial_data')

    let successCount = 0
    let errorCount = 0
    let totalRecords = 0

    for (const symbol of request.symbols) {
      try {
        const res = await ApiClient.post(`/api/cn/data/refresh/${symbol}`, {
          domains,
          force: true,
          history_days: request.days,
        }, { timeout: 300000 })

        // 与 syncSingle 同口径：HTTP 成功且后端整体 status 不是 failed/timeout
        // 才计成功——只看 res.success 会把后端 status=failed 也计成成功，
        // 自选页弹「批量同步完成 N/N 成功」的假成功
        const rd = res.data as any
        const overall = rd?.status as string | undefined
        const overallOk = !overall || !['failed', 'timeout'].includes(overall)

        if (res.success && overallOk) {
          successCount++
          if (rd?.domains) {
            for (const d of Object.values(rd.domains) as any[]) {
              totalRecords += d?.records || 0
            }
          }
        } else {
          errorCount++
        }
      } catch {
        errorCount++
      }
    }

    return {
      success: errorCount === 0,
      data: {
        total: request.symbols.length,
        symbols: request.symbols,
        historical_sync: {
          success_count: successCount,
          error_count: errorCount,
          total_records: totalRecords,
          message: `完成 ${successCount}/${request.symbols.length}`,
        },
        financial_sync: null,
        basic_sync: null,
      },
      message: 'ok',
    }
  },

  /**
   * 获取股票同步状态（兼容接口）
   */
  async getStatus(symbol: string): Promise<ApiResponse<StockSyncStatus>> {
    // 真实透传后端各域新鲜度，不再硬编码全 0 假数据
    const res = await ApiClient.get<StockSyncStatus>(`/api/cn/data/refresh/${symbol}/status`)
    return {
      success: res.success,
      data: { symbol, domains: res.data?.domains || {} },
      message: res.message,
    }
  }
}
