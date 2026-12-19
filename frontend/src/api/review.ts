/**
 * 复盘记录与改进动作 API 客户端（方向五）。
 * 后端契约见 app/routers/review.py（prefix /api/review）与 app/models/review.py。
 */
import { ApiClient, type ApiResponse } from './request'
import type { KnowledgeEntry } from './knowledgeEntries'

export interface ReviewRecord {
  record_id: string
  verification_id?: string | null
  /** 验证任务中已确认的人工判定及审核内容的稳定摘要，旧记录可能没有版本。 */
  source_review_version?: string | null
  /** 本次来源确认时间，带 UTC 偏移的 ISO 时间。 */
  source_reviewed_at?: string | null
  task_id?: string | null
  symbol?: string | null
  market?: string | null
  as_of_date?: string | null
  horizon?: string | null
  verdict?: 'accurate' | 'partial' | 'inaccurate'
  why_right?: string
  why_wrong?: string
  controllable_factors?: string[]
  uncontrollable_factors?: string[]
  summary?: string
  knowledge_entry_ids?: string[]
  improvement_action_ids?: string[]
  status?: 'draft' | 'submitted' | 'approved'
  created_by?: string | null
  created_at?: string | null
  updated_at?: string | null
  actions?: ImprovementAction[]
  [k: string]: unknown
}

export interface ImprovementAction {
  action_id: string
  review_record_id?: string
  type?: string
  target?: string | null
  description?: string
  acceptance?: string | null
  status?: 'open' | 'in_progress' | 'done' | 'rejected'
  linked_commit?: string | null
  linked_file?: string | null
  verified_at?: string | null
  [k: string]: unknown
}

export interface ReviewRecordPage {
  items: ReviewRecord[]
  total: number
  page: number
  page_size: number
}

export function createReviewFromVerification(
  verificationId: string
): Promise<ApiResponse<ReviewRecord>> {
  return ApiClient.post<ReviewRecord>(`/api/review/records/from-verification/${encodeURIComponent(verificationId)}`, {})
}

export function listReviewRecords(
  params?: Record<string, unknown>
): Promise<ApiResponse<ReviewRecordPage>> {
  return ApiClient.get<ReviewRecordPage>('/api/review/records', params)
}

export function getReviewRecord(recordId: string): Promise<ApiResponse<ReviewRecord>> {
  return ApiClient.get<ReviewRecord>(`/api/review/records/${recordId}`)
}

export function updateReviewRecord(
  recordId: string,
  payload: Record<string, unknown>
): Promise<ApiResponse<ReviewRecord>> {
  return ApiClient.put<ReviewRecord>(`/api/review/records/${recordId}`, payload)
}

export function submitReviewRecord(recordId: string): Promise<ApiResponse<ReviewRecord>> {
  return ApiClient.post<ReviewRecord>(`/api/review/records/${recordId}/submit`, {})
}

export function approveReviewRecord(recordId: string): Promise<ApiResponse<ReviewRecord>> {
  return ApiClient.post<ReviewRecord>(`/api/review/records/${recordId}/approve`, {})
}

/** 同一份复盘内容重复晋升会返回原条目及当前关联关系。 */
export interface ReviewPromotion {
  entry: KnowledgeEntry
  review_record: ReviewRecord
}

export function promoteReviewRecord(
  recordId: string,
  payload?: Record<string, unknown>
): Promise<ApiResponse<ReviewPromotion>> {
  return ApiClient.post<ReviewPromotion>(
    `/api/review/records/${recordId}/promote`,
    payload || {}
  )
}

export function createImprovementAction(
  recordId: string,
  payload: Record<string, unknown>
): Promise<ApiResponse<ImprovementAction>> {
  return ApiClient.post<ImprovementAction>(`/api/review/records/${recordId}/actions`, payload)
}

export function updateImprovementAction(
  actionId: string,
  payload: Record<string, unknown>
): Promise<ApiResponse<ImprovementAction>> {
  return ApiClient.put<ImprovementAction>(`/api/review/actions/${actionId}`, payload)
}
