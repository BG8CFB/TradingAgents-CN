/**
 * 使用统计 API
 */
import { ApiClient } from './request'
import type { ApiResponse, RequestConfig } from './request'

export interface UsageRecord {
  id?: string
  timestamp: string
  provider: string
  model_name: string
  input_tokens: number
  output_tokens: number
  cost: number
  currency?: string
  session_id: string
  analysis_type: string
  stock_code?: string | null
  task_id?: string
  user_id?: string
  agent_key?: string
  phase?: string
  cache_creation_input_tokens?: number
  cache_read_input_tokens?: number
}

/** 各维度的分组使用相同计数，费用需按币种分别使用。 */
export interface UsageGroup {
  requests: number
  input_tokens: number
  output_tokens: number
  cost_by_currency: Record<string, number>
}

export interface UsageStatistics {
  total_requests: number
  total_input_tokens: number
  total_output_tokens: number
  total_cache_read_tokens?: number
  total_cache_creation_tokens?: number
  total_cache_inconsistent_requests?: number
  /** @deprecated 历史字段可能合并不同币种，显示费用用 cost_by_currency。 */
  total_cost: number
  cost_by_currency: Record<string, number>
  by_provider: Record<string, UsageGroup>
  by_model: Record<string, UsageGroup>
  by_date: Record<string, UsageGroup>
  by_task?: Record<string, UsageGroup>
  by_agent?: Record<string, UsageGroup>
}

/**
 * 获取筛选范围内最新的记录，最多 1000 条。total 仅表示本次返回条数。
 */
export function getUsageRecords(params?: {
  provider?: string
  model_name?: string
  start_date?: string
  end_date?: string
  task_id?: string
  limit?: number
}, config?: RequestConfig): Promise<ApiResponse<{ records: UsageRecord[]; total: number }>> {
  return ApiClient.get<{ records: UsageRecord[]; total: number }>(
    '/api/usage-statistics/records',
    params,
    config
  )
}

/**
 * 获取滚动时间范围内的汇总及所有分组，所有分组均应用相同的供应商与模型条件。
 */
export function getUsageStatistics(params?: {
  days?: number
  end_date?: string
  provider?: string
  model_name?: string
}, config?: RequestConfig): Promise<ApiResponse<UsageStatistics>> {
  return ApiClient.get<UsageStatistics>(
    '/api/usage-statistics/statistics',
    params,
    config
  )
}

/**
 * 管理员按保留天数清理全站旧记录，禁止在响应不确定时自动重试。
 */
export function deleteOldRecords(days: number = 90) {
  return ApiClient.delete<{ deleted_count: number }>('/api/usage-statistics/records/old', {
    params: { days }, retryCount: 0
  })
}
