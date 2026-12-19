import { ApiClient, request } from './request'
import type { RequestConfig } from './request'

export type ScreeningStyle = 'short_term' | 'balanced' | 'value'
export type ScreeningLogic = 'AND' | 'OR' | 'NOT'
export type ScreeningOperator =
  | '>' | '>=' | '<' | '<=' | '==' | '!='
  | 'in' | 'not_in' | 'contains' | 'between' | 'cross_up' | 'cross_down'

export interface ScreeningOrderBy { field: string; direction: 'asc' | 'desc' }

/** 条件叶子：值比较（value）或字段比较（target_field），二选一 */
export interface ScreeningLeafCondition {
  field: string
  operator: string
  value?: unknown
  target_field?: string
}

/** 组合节点：AND 全部满足 / OR 任一满足 / NOT 子节点全不满足 */
export interface ScreeningGroupCondition {
  logic: ScreeningLogic
  children: ScreeningConditionNode[]
}

export type ScreeningConditionNode = ScreeningLeafCondition | ScreeningGroupCondition

export interface ScreeningUniverse {
  symbols?: string[]
  industries?: string[]
  market?: string | string[]
}

export interface ScreeningRunReq {
  market?: string
  date?: string | null
  adj?: 'qfq' | 'hfq' | 'none'
  strategy_id?: string
  conditions?: ScreeningConditionNode | Record<string, unknown> | null
  order_by?: ScreeningOrderBy[]
  sort?: ScreeningOrderBy[]
  offset?: number
  limit?: number
  universe?: ScreeningUniverse
  exclude_st?: boolean
  exclude_suspended?: boolean
  exclude_new_days?: number
  score_style?: ScreeningStyle
}

/** 单条条件的命中解释 */
export interface ScreeningHit {
  field: string
  operator: string
  value?: unknown
  actual?: unknown
  target_field?: string
  actual_target?: unknown
}

export interface ScreeningExclusions {
  st: number
  suspended: number
  new: number
  missing: number
}

export type DataStatus = 'available' | 'undated' | 'empty' | 'error'

export interface DataStatusEntry {
  domain: string
  freshness: string
  latest_date: string | null
  /** 旧运行记录可能没有该字段 */
  status?: DataStatus
  /** 该域库内最新一条真实记录的 data_source，非每只股票时点/实际命中股票来源 */
  data_source?: string | null
}

export interface ScreeningRunItem {
  symbol?: string
  code?: string
  name?: string | null
  industry?: string | null
  hits: ScreeningHit[]
  missing_fields: string[]
  /** 多因子打分时命中的因子截面日期（未打分/无因子行时为 null） */
  factor_date?: string | null
  /** 结果对应的行情交易日（历史截止日下不晚于截止日） */
  trade_date?: string | null
  [key: string]: unknown
}

export interface ScreeningRunResp {
  total: number
  /** 本次请求的截止日；未指定时为 null（最新） */
  date?: string | null
  items: ScreeningRunItem[]
  took_ms?: number | null
  optimization_used?: string | null
  source?: string | null
  exclusions?: ScreeningExclusions | null
  data_status?: DataStatusEntry[]
  run_id?: string | null
  limit?: number
  offset?: number
}

// ── L0 策略选股（/run?strategy_id 路径 + /strategies + /daily）──

export interface StrategyDataDomain {
  domain: string
  freshness: string
}

export interface StrategyFilter {
  field: string
  op?: string
  operator?: string
  value?: unknown
  target_field?: string
}

export interface StrategyInfo {
  id: string
  slug?: string
  name: string
  description: string
  style: ScreeningStyle
  top_n: number
  is_default: boolean
  is_custom?: boolean
  filters: StrategyFilter[]
  conditions?: ScreeningConditionNode | null
  risks?: string
  applicable_scene?: string
  data_domains?: StrategyDataDomain[] | null
  score_style?: ScreeningStyle | null
  created_at?: string
  updated_at?: string
}

export interface CustomStrategyPayload {
  slug?: string
  name?: string
  description?: string
  style?: ScreeningStyle
  risks?: string
  applicable_scene?: string
  data_domains?: StrategyDataDomain[] | null
  conditions?: ScreeningConditionNode | null
  filters?: StrategyFilter[]
  score_style?: ScreeningStyle | null
  top_n?: number
}

export interface StrategySignalItem {
  field: string
  op: string
  value: number | [number, number] | string
}

export interface StrategyRunItem {
  symbol: string
  code: string
  name?: string | null
  industry?: string | null
  score?: number | null
  score_short_term?: number | null
  score_balanced?: number | null
  score_value?: number | null
  factors: Record<string, number>
  signals: string[]
  /** 结构化入选信号（新后端返回；用于中文化渲染，缺省时回退 signals 英文串） */
  signal_items?: StrategySignalItem[]
  insight?: string | null
  hits?: ScreeningHit[]
  missing_fields?: string[]
  /** 因子截面日期（策略打分所用 factor_scores.trade_date） */
  factor_date?: string | null
  /** 行情交易日（不晚于请求截止日） */
  trade_date?: string | null
}

export interface StrategyRunResp {
  total: number
  items: StrategyRunItem[]
  /** 策略实际使用的因子截面日期（不晚于请求截止日；无因子数据时为 null） */
  as_of: string | null
  /** 本次请求的截止日；未指定时为 null（最新） */
  date?: string | null
  strategy: string
  strategy_name?: string | null
  style: ScreeningStyle
  score_style?: ScreeningStyle
  exclusions?: ScreeningExclusions | null
  data_status?: DataStatusEntry[]
  run_id?: string | null
  optimization_used?: string
  source?: string
  limit?: number
  offset?: number
}

export interface DailyStrategyEntry {
  strategy_id: string
  strategy_name?: string | null
  style?: ScreeningStyle | null
  total?: number
  items: StrategyRunItem[]
  insight_status?: string | null
  generated_at?: string | null
}

export interface DailyResp {
  trade_date: string | null
  strategies: DailyStrategyEntry[]
}

export interface DailyExportResp {
  trade_date: string | null
  conditions_summary: string
  strategies: DailyStrategyEntry[]
}

// ── 运行历史 ──

export interface ScreeningRunSummary {
  run_id: string
  kind: string
  strategy_id?: string | null
  strategy_name?: string | null
  score_style?: string | null
  market?: string
  date?: string | null
  conditions_summary?: string
  order_by?: ScreeningOrderBy[]
  universe?: ScreeningUniverse | null
  rule_flags?: {
    exclude_st?: boolean
    exclude_suspended?: boolean
    exclude_new_days?: number
  }
  total?: number
  item_count?: number
  exclusions?: ScreeningExclusions
  data_status?: DataStatusEntry[]
  took_ms?: number | null
  optimization_used?: string | null
  source?: string | null
  as_of?: string | null
  created_at?: string
}

export interface ScreeningRunDetail extends ScreeningRunSummary {
  conditions?: ScreeningConditionNode | Record<string, unknown> | null
  items: ScreeningRunItem[]
}

export interface ScreeningRunsResp {
  total: number
  items: ScreeningRunSummary[]
}

export interface ScreeningRunExport {
  date?: string | null
  market?: string | null
  adj?: string | null
  score_style?: string | null
  run_id?: string | null
  kind?: string
  strategy_id?: string | null
  strategy_name?: string | null
  created_at?: string
  conditions?: ScreeningConditionNode | Record<string, unknown> | null
  conditions_summary?: string
  order_by?: ScreeningOrderBy[]
  universe?: ScreeningUniverse | null
  rule_flags?: Record<string, unknown>
  exclusions?: ScreeningExclusions
  data_status?: DataStatusEntry[]
  total?: number
  as_of?: string | null
  items: ScreeningRunItem[]
}

// ── L1 快速研判 ──

export interface InsightResp {
  insights: Record<string, string>
  trade_date: string | null
  quota_remaining: number
}

export interface InsightQuotaResp { quota_remaining: number }

// 筛选字段配置
export interface FieldInfo {
  name: string
  display_name: string
  label?: string | null
  field_type: string
  data_type: string
  description: string
  unit?: string | null
  data_domain?: string | null
  freshness?: string | null
  available_values?: string[] | null
  supported_operators: string[]
}

export interface FieldConfigResponse {
  fields: Record<string, FieldInfo>
  categories: Record<string, string[]>
}

// 行业列表响应
export interface IndustryOption {
  value: string
  label: string
  count: number
}

export interface IndustriesResponse {
  industries: IndustryOption[]
  total: number
}

// ── 统一错误提取与响应解包 ──

/** 从 axios / 业务错误中提取可读文案（兼容 FastAPI detail 字符串或校验数组） */
export function extractApiErrorMessage(error: unknown): string {
  const e = error as { response?: { data?: unknown }; message?: string }
  const data = e?.response?.data
  if (typeof data === 'string' && data.trim()) return data
  if (data && typeof data === 'object') {
    const detail = (data as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail) return detail
    if (Array.isArray(detail)) {
      const parts = detail.map(d => {
        if (d && typeof d === 'object' && 'msg' in d) return String((d as { msg: unknown }).msg)
        return String(d)
      })
      if (parts.length) return parts.join('；')
    }
    const msg = (data as { message?: unknown }).message
    if (typeof msg === 'string' && msg) return msg
  }
  if (e?.message === 'Network Error') return '无法连接到服务器，请检查网络连接后重试'
  return e?.message || '请求失败'
}

/** 解包 {success, data, message} 信封；已解包的对象原样返回 */
export function unwrapScreeningData<T>(res: unknown): T {
  if (res && typeof res === 'object' && 'success' in res && 'data' in res) {
    return (res as { data: T }).data
  }
  return res as T
}

/** blob 下载失败时解析错误体（后端 detail 在 Blob 中） */
async function toBlobError(error: unknown): Promise<Error> {
  const resp = (error as { response?: { data?: unknown } })?.response
  if (resp?.data instanceof Blob) {
    try {
      const text = await resp.data.text()
      if (text) {
        try {
          const parsed = JSON.parse(text) as { detail?: unknown; message?: unknown }
          const detail = parsed.detail ?? parsed.message
          if (typeof detail === 'string' && detail) return new Error(detail)
        } catch {
          // 非 JSON 错误体，取前 200 字
        }
        return new Error(text.slice(0, 200))
      }
    } catch {
      // 读取失败时回退通用提取
    }
  }
  return new Error(extractApiErrorMessage(error))
}

async function fetchBlob(url: string, params?: Record<string, unknown>): Promise<Blob> {
  const config: RequestConfig = {
    params,
    responseType: 'blob',
    skipErrorHandler: true
  }
  try {
    return await request.get(url, config) as unknown as Blob
  } catch (err) {
    throw await toBlobError(err)
  }
}

export interface StrategyRunOptions {
  /** 历史截止日 YYYY-MM-DD；null/缺省为最新 */
  date?: string | null
  limit?: number
  offset?: number
  conditions?: ScreeningConditionNode | Record<string, unknown> | null
  score_style?: ScreeningStyle
  order_by?: ScreeningOrderBy[]
  exclude_st?: boolean
  exclude_suspended?: boolean
  exclude_new_days?: number
}

export interface ScreeningKnowledgeEntry {
  entry_id: string
  lesson?: string
  summary?: string
  category?: string
  tags?: string[]
  score?: number
  source?: Record<string, unknown>
}

export interface ScreeningKnowledgeResp {
  entries: ScreeningKnowledgeEntry[]
  count: number
  query: string
  semantic: boolean
  fallback: boolean
  injected_text?: string
}

export const screeningApi = {
  run: (payload: ScreeningRunReq, options?: { timeout?: number }) =>
    ApiClient.post<ScreeningRunResp>('/api/screening/run', payload, { timeout: options?.timeout ?? 120000 }),
  getFields: () => ApiClient.get<FieldConfigResponse>('/api/screening/fields'),
  getIndustries: () => ApiClient.get<IndustriesResponse>('/api/screening/industries'),
  // L0 策略选股
  getStrategies: () =>
    ApiClient.get<{ strategies: StrategyInfo[] }>('/api/screening/strategies'),
  getCustomStrategies: () =>
    ApiClient.get<{ strategies: StrategyInfo[] }>('/api/screening/strategies/custom'),
  createCustomStrategy: (payload: CustomStrategyPayload) =>
    ApiClient.post<StrategyInfo>('/api/screening/strategies/custom', payload),
  updateCustomStrategy: (idOrSlug: string, payload: CustomStrategyPayload) =>
    ApiClient.put<StrategyInfo>(
      `/api/screening/strategies/custom/${encodeURIComponent(idOrSlug)}`, payload),
  deleteCustomStrategy: (idOrSlug: string) =>
    ApiClient.delete<{ deleted: boolean; id: string }>(
      `/api/screening/strategies/custom/${encodeURIComponent(idOrSlug)}`),
  runStrategy: (strategyId: string, options?: StrategyRunOptions) =>
    ApiClient.post<StrategyRunResp>('/api/screening/run', {
      strategy_id: strategyId,
      conditions: options?.conditions ?? {},
      ...(options?.date !== undefined ? { date: options.date } : {}),
      ...(options?.date ? { adj: 'none' } : {}),
      limit: options?.limit ?? 30,
      offset: options?.offset ?? 0,
      ...(options?.score_style ? { score_style: options.score_style } : {}),
      ...(options?.order_by ? { order_by: options.order_by } : {}),
      ...(options?.exclude_st !== undefined ? { exclude_st: options.exclude_st } : {}),
      ...(options?.exclude_suspended !== undefined ? { exclude_suspended: options.exclude_suspended } : {}),
      ...(options?.exclude_new_days !== undefined ? { exclude_new_days: options.exclude_new_days } : {})
    }, { timeout: 120000 }),
  getDaily: (strategyId?: string) =>
    ApiClient.get<DailyResp>('/api/screening/daily',
      strategyId ? { strategy_id: strategyId } : undefined),
  // 运行历史
  listRuns: (offset = 0, limit = 20) =>
    ApiClient.get<ScreeningRunsResp>('/api/screening/runs', { offset, limit }),
  getRun: (runId: string) =>
    ApiClient.get<ScreeningRunDetail>(`/api/screening/runs/${encodeURIComponent(runId)}`),
  exportRunCsv: (runId: string) =>
    fetchBlob(`/api/screening/runs/${encodeURIComponent(runId)}/export`, { format: 'csv' }),
  exportRunJson: async (runId: string) => {
    const res = await ApiClient.get<ScreeningRunExport>(
      `/api/screening/runs/${encodeURIComponent(runId)}/export`, { format: 'json' })
    return unwrapScreeningData<ScreeningRunExport>(res)
  },
  exportDailyCsv: (strategyId?: string) =>
    fetchBlob('/api/screening/daily/export', {
      format: 'csv',
      ...(strategyId ? { strategy_id: strategyId } : {})
    }),
  exportDailyJson: async (strategyId?: string) => {
    const res = await ApiClient.get<DailyExportResp>('/api/screening/daily/export', {
      format: 'json',
      ...(strategyId ? { strategy_id: strategyId } : {})
    })
    return unwrapScreeningData<DailyExportResp>(res)
  },
  // L1 快速研判（消耗 token，用户显式触发）
  postInsights: (symbols: string[], strategyId?: string, conditionsDigest?: string, factorDate?: string | null) =>
    ApiClient.post<InsightResp>('/api/screening/insights', {
      symbols,
      strategy_id: strategyId ?? null,
      conditions_digest: conditionsDigest ?? null,
      factor_date: factorDate ?? null
    }),
  getInsightQuota: () =>
    ApiClient.get<InsightQuotaResp>('/api/screening/insights/quota'),
  // 知识库→筛选：检索与策略相关的已审核复盘经验；as_of 限定历史截止日防前视
  getKnowledge: (params: { strategy_id?: string; q?: string; market?: string; limit?: number; as_of?: string }) =>
    ApiClient.get<ScreeningKnowledgeResp>('/api/screening/knowledge', params)
}
