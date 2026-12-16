/**
 * 经验知识条目 API 客户端（方向五）。
 * 后端契约见 app/routers/knowledge.py /entries* 与 app/models/knowledge_entry.py。
 */
import { ApiClient, type ApiResponse } from './request'

export type KnowledgeReviewStatus =
  | 'draft'
  | 'pending_review'
  | 'approved'
  | 'rejected'
  | 'expired'
  | 'merged'

export interface KnowledgeEntry {
  entry_id: string
  source: Record<string, unknown>
  scene: Record<string, unknown>
  attribution: { category?: string; sub_category?: string; detail?: string; [k: string]: unknown }
  lesson: string
  applicability: Record<string, unknown>
  valid_from?: string | null
  valid_until?: string | null
  confidence: number
  tags: string[]
  version: number
  review_status: KnowledgeReviewStatus
  superseded_by?: string | null
  conflict_with?: string[]
  origin?: string
  citation_count?: number
  created_at?: string
  updated_at?: string
  reviewed_by?: string | null
  reviewed_at?: string | null
  [k: string]: unknown
}

export interface KnowledgeEntryPage {
  items: KnowledgeEntry[]
  total: number
  page: number
  page_size: number
}

export interface KnowledgeEntryListParams {
  status?: string
  symbol?: string
  market?: string
  industry?: string
  horizon?: string
  attribution_category?: string
  tag?: string
  source_type?: string
  verification_id?: string
  task_id?: string
  date_from?: string
  date_to?: string
  page?: number
  page_size?: number
  search?: string
  as_of?: string
  top_k?: number
  max_chars?: number
  min_score?: number
  [k: string]: unknown
}

export interface KnowledgeEntryPayload {
  source?: Record<string, unknown>
  scene?: Record<string, unknown>
  attribution?: { category?: string; sub_category?: string; detail?: string }
  lesson?: string
  applicability?: Record<string, unknown>
  valid_from?: string | null
  valid_until?: string | null
  confidence?: number
  tags?: string[]
  origin?: string
  review_status?: string
}

export interface KnowledgeSearchResult {
  entries: Array<Record<string, unknown>>
  count: number
  semantic: boolean
  injected_text?: string
  injected_chars?: number
}

export interface KnowledgeEvalResult {
  [k: string]: unknown
}

export function listKnowledgeEntries(
  params?: KnowledgeEntryListParams
): Promise<ApiResponse<KnowledgeEntryPage>> {
  return ApiClient.get<KnowledgeEntryPage>('/api/knowledge/entries', params)
}

export function getKnowledgeEntry(entryId: string): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.get<KnowledgeEntry>(`/api/knowledge/entries/${entryId}`)
}

export function createKnowledgeEntry(
  payload: KnowledgeEntryPayload
): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.post<KnowledgeEntry>('/api/knowledge/entries', payload)
}

export function updateKnowledgeEntry(
  entryId: string,
  payload: KnowledgeEntryPayload
): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.put<KnowledgeEntry>(`/api/knowledge/entries/${entryId}`, payload)
}

export function reviewKnowledgeEntry(
  entryId: string,
  action: 'submit' | 'approve' | 'reject' | 'reopen',
  comment?: string
): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.post<KnowledgeEntry>(`/api/knowledge/entries/${entryId}/review`, {
    action,
    comment
  })
}

export function expireKnowledgeEntry(
  entryId: string,
  reason?: string
): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.post<KnowledgeEntry>(`/api/knowledge/entries/${entryId}/expire`, { reason })
}

export function mergeKnowledgeEntry(
  entryId: string,
  targetEntryId: string
): Promise<ApiResponse<Record<string, unknown>>> {
  return ApiClient.post<Record<string, unknown>>(`/api/knowledge/entries/${entryId}/merge`, {
    target_entry_id: targetEntryId
  })
}

export function markKnowledgeEntryConflict(
  entryId: string,
  otherEntryId: string
): Promise<ApiResponse<KnowledgeEntry>> {
  return ApiClient.post<KnowledgeEntry>(`/api/knowledge/entries/${entryId}/conflict`, {
    other_entry_id: otherEntryId
  })
}

export function getKnowledgeEntryRevisions(
  entryId: string
): Promise<ApiResponse<Record<string, unknown>[]>> {
  return ApiClient.get<Record<string, unknown>[]>(`/api/knowledge/entries/${entryId}/revisions`)
}

export function searchKnowledgeEntries(
  payload: Record<string, unknown>
): Promise<ApiResponse<KnowledgeSearchResult>> {
  return ApiClient.post<KnowledgeSearchResult>('/api/knowledge/entries/search', payload)
}

export function getKnowledgeEval(
  params?: Record<string, unknown>
): Promise<ApiResponse<KnowledgeEvalResult>> {
  return ApiClient.get<KnowledgeEvalResult>('/api/knowledge/eval', params)
}
