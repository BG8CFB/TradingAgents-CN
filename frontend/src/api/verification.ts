/**
 * 预测验证（历史时点分析 → 对照 → 人工审核 → 统计）API 客户端。
 * 后端契约见 app/routers/verification.py 与 app/models/verification.py。
 */
import { ApiClient, request, type ApiResponse } from './request'

export type VerificationStatus =
  | 'pending'
  | 'running'
  | 'analyzed'
  | 'scored'
  | 'reviewed'
  | 'failed'
export type VerificationVerdict = 'accurate' | 'partial' | 'inaccurate'
export type VerificationHorizon = 'short' | 'mid' | 'long'

export interface VerificationParameters {
  workflow_slug?: string | null
  selected_nodes?: string[] | null
  stage_overrides?: Record<string, Record<string, unknown>> | null
  range_mode?: 'target_based' | 'return_band'
  return_band_pct?: number
  [key: string]: unknown
}

export interface CreateVerificationRequest {
  symbol: string
  market?: 'CN' | 'HK' | 'US'
  as_of_date: string
  horizon?: VerificationHorizon
  parameters?: VerificationParameters
}

export interface VerificationDecision {
  signal?: string | null
  confidence?: number | null
  target_price?: number | null
  stop_loss?: number | null
  summary?: string | null
  key_indicators?: Record<string, unknown>
  signal_source?: string | null
  /** 结构化汇总是否处于降级状态 */
  degraded?: boolean
  /** 失败或降级的输入标签；旧任务可能缺失 */
  degraded_inputs?: string[]
  /** 汇总节点失败并返回占位摘要；旧任务可能缺失 */
  summary_fallback?: boolean
}

export interface VerificationWindowQuote {
  /** 交易日（YYYY-MM-DD） */
  trade_date: string
  open: number
  high: number
  low: number
  close: number
}

/** 公司行为分项（v1 新增字段，旧记录可能缺失） */
export interface VerificationEventComponent {
  report_period?: string | null
  distribution?: string | null
  announce_date?: string | null
  per_share?: number | null
  record_date?: string | null
  pay_date?: string | null
}

/** 公司行为事件 detail（字段按 v1 契约，旧记录可能缺失） */
export interface VerificationCorporateActionDetail {
  action_type?: string | null
  amount?: number | null
  currency?: string | null
  ratio_from?: number | null
  ratio_to?: number | null
  announce_date?: string | null
  ex_date?: string | null
  record_date?: string | null
  pay_date?: string | null
  components?: VerificationEventComponent[] | null
  rights_price?: number | null
  [key: string]: unknown
}

/** 区间事件：公司行为 / 公告 / 新闻（摘要与标题均为纯文本） */
export interface VerificationWindowEvent {
  type?: string | null
  date?: string | null
  publish_time?: string | null
  title?: string | null
  summary?: string | null
  source?: string | null
  source_domain?: string | null
  action_type?: string | null
  data_source?: string | null
  detail?: VerificationCorporateActionDetail | null
  [key: string]: unknown
}

export interface VerificationOutcome {
  settlement_status?: string | null
  entry_date?: string | null
  entry_price?: number | null
  exit_date?: string | null
  exit_price?: number | null
  return_pct?: number | null
  benchmark_symbol?: string | null
  benchmark_return_pct?: number | null
  alpha_pct?: number | null
  max_drawdown_pct?: number | null
  actual_direction?: string | null
  failure_reason?: string | null
  /** 持有期不复权日线（旧任务缺失或为空） */
  window_quotes?: VerificationWindowQuote[] | null
  events?: VerificationWindowEvent[] | null
  /** 截取前可见事件总数（v1 新增；旧记录缺失） */
  events_total?: number | null
  /** 读取失败的域名列表：corporate_actions / news（v1 新增；旧记录缺失） */
  event_errors?: string[] | null
}

export interface VerificationPrelimScore {
  direction_hit?: boolean | null
  direction_hit_vs_benchmark?: boolean | null
  range_hit?: boolean | null
  confidence_calibrated?: boolean | null
  confidence?: number | null
  range_mode?: string | null
  range_band_pct?: number | null
}

export interface VerificationReview {
  verdict?: VerificationVerdict | null
  reason?: string
  controllable_factors?: string[]
  uncontrollable_factors?: string[]
  review_status?: 'pending' | 'reviewed'
  reviewer?: string | null
  reviewed_at?: string | null
}

export interface VerificationTask {
  task_id: string
  user_id?: string
  symbol: string
  market: 'CN' | 'HK' | 'US'
  as_of_date: string
  horizon: VerificationHorizon
  horizon_days?: number
  status: VerificationStatus
  analysis_task_id?: string | null
  report_id?: string | null
  decision?: VerificationDecision | null
  data_cutoff?: string | null
  outcome?: VerificationOutcome | null
  prelim_score?: VerificationPrelimScore | null
  review?: VerificationReview
  error?: string | null
  created_at?: string | null
  updated_at?: string | null
  [key: string]: unknown
}

export interface VerificationTaskList {
  items: VerificationTask[]
  total: number
  page: number
  page_size: number
}

export interface ReviewRequestPayload {
  verdict: VerificationVerdict
  reason: string
  controllable_factors?: string[]
  uncontrollable_factors?: string[]
  review_status?: 'pending' | 'reviewed'
}

export interface CalibrationBucket {
  bucket: string
  count: number
  avg_confidence?: number | null
  hit_rate?: number | null
  avg_probability?: number | null
}

export interface VerificationStatistics {
  total: number
  settled_count: number
  /** 新版仅含已产生方向且尚未评分的样本，旧版同时包含无信号报告。 */
  not_due_count: number
  no_signal_count?: number
  pending_count: number
  unfillable_count: number
  failed_count: number
  hold_count: number
  reviewed_count: number
  hit_n: number
  hit_rate: number | null
  hit_ci?: { low: number; high: number } | null
  benchmark_hit_n: number
  benchmark_hit_rate: number | null
  range_n: number
  range_hit_rate: number | null
  avg_return_pct: number | null
  median_return_pct: number | null
  avg_alpha_pct: number | null
  alpha_n: number
  calibration: CalibrationBucket[]
  brier_score: number | null
  ece: number | null
  by_horizon: Record<string, unknown>[]
  by_market: Record<string, unknown>[]
  by_verdict: Record<string, unknown>[]
  [key: string]: unknown
}

export interface VerificationListParams {
  status?: string
  symbol?: string
  market?: string
  horizon?: string
  start_date?: string
  end_date?: string
  page?: number
  page_size?: number
  [key: string]: unknown
}

export const VERIFIABLE_STATUSES: VerificationStatus[] = ['analyzed', 'scored', 'reviewed']

/** 可控因素枚举（与后端 CONTROLLABLE_FACTOR_LABELS 对齐） */
export const CONTROLLABLE_FACTOR_OPTIONS: { value: string; label: string }[] = [
  { value: 'data_missing', label: '数据缺失' },
  { value: 'info_lag', label: '信息滞后' },
  { value: 'reasoning_bias', label: '推理偏差' },
  { value: 'rule_defect', label: '规则缺陷' },
  { value: 'external_event', label: '外部事件' },
  { value: 'model_limit', label: '模型局限' },
  { value: 'other', label: '其他' }
]

export function createVerificationTask(
  payload: CreateVerificationRequest
): Promise<ApiResponse<VerificationTask>> {
  return ApiClient.post<VerificationTask>('/api/verification/tasks', payload)
}

export function listVerificationTasks(
  params?: VerificationListParams
): Promise<ApiResponse<VerificationTaskList>> {
  return ApiClient.get<VerificationTaskList>('/api/verification/tasks', params)
}

export function getVerificationTask(taskId: string): Promise<ApiResponse<VerificationTask>> {
  return ApiClient.get<VerificationTask>(`/api/verification/tasks/${taskId}`)
}

export function scoreVerificationTask(
  taskId: string
): Promise<ApiResponse<Record<string, unknown>>> {
  return ApiClient.post<Record<string, unknown>>(`/api/verification/tasks/${taskId}/score`, {})
}

export function reviewVerificationTask(
  taskId: string,
  payload: ReviewRequestPayload
): Promise<ApiResponse<VerificationTask>> {
  return ApiClient.post<VerificationTask>(`/api/verification/tasks/${taskId}/review`, payload)
}

export function confirmVerificationReview(
  taskId: string
): Promise<ApiResponse<VerificationTask>> {
  return ApiClient.post<VerificationTask>(
    `/api/verification/tasks/${taskId}/review/confirm`,
    {}
  )
}

export function getVerificationStatistics(
  params?: Record<string, unknown>
): Promise<ApiResponse<VerificationStatistics>> {
  return ApiClient.get<VerificationStatistics>('/api/verification/statistics', params)
}

/** 导出验证报告/对照数据（blob 下载，返回原始响应供页面触发下载） */
export function exportVerificationTask(taskId: string, format: 'md' | 'csv' | 'json' = 'md') {
  return request.get(`/api/verification/tasks/${taskId}/export`, {
    params: { format },
    responseType: 'blob'
  })
}
