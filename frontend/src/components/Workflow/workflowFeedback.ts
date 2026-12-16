/** 工作流管理/编辑页共用的展示与错误提取工具。 */

interface ApiErrorLike {
  response?: { data?: { detail?: unknown; message?: unknown } }
  message?: string
}

/** 从请求异常中提取可读错误信息（兼容 FastAPI detail 字符串 / {errors: string[]}）。 */
export function extractApiError(error: unknown, fallback: string): string {
  const err = error as ApiErrorLike | null | undefined
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object') {
    const rawErrors = (detail as { errors?: unknown }).errors
    if (Array.isArray(rawErrors)) {
      const messages = rawErrors.filter((e): e is string => typeof e === 'string' && e.trim() !== '')
      if (messages.length) return messages.slice(0, 3).join('；')
    }
  }
  const dataMessage = err?.response?.data?.message
  if (typeof dataMessage === 'string' && dataMessage.trim()) return dataMessage
  if (err?.message) return err.message
  return fallback
}

export function formatTime(t?: string | null): string {
  if (!t) return '—'
  const d = new Date(t)
  return Number.isNaN(d.getTime()) ? t : d.toLocaleString('zh-CN', { hour12: false })
}

/** 毫秒耗时 → 人类可读（1.2s / 1m 5s / 2h 3m）。 */
export function formatDuration(ms?: number | null): string {
  if (ms === null || ms === undefined || Number.isNaN(ms) || ms < 0) return '—'
  if (ms < 1000) return `${ms}ms`
  const seconds = ms / 1000
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  const totalSec = Math.round(seconds)
  if (totalSec < 3600) return `${Math.floor(totalSec / 60)}m ${totalSec % 60}s`
  return `${Math.floor(totalSec / 3600)}h ${Math.floor((totalSec % 3600) / 60)}m`
}

const RUN_STATUS_LABEL: Record<string, string> = {
  completed: '已完成',
  failed: '失败',
  running: '运行中',
  pending: '排队中',
  queued: '排队中',
  processing: '处理中',
  cancelled: '已取消',
  canceled: '已取消',
}

export function runStatusLabel(status?: string | null): string {
  if (!status) return '—'
  return RUN_STATUS_LABEL[status] || status
}

export type TagType = 'primary' | 'success' | 'info' | 'warning' | 'danger'

export function runStatusTagType(status?: string | null): TagType {
  switch (status) {
    case 'completed':
      return 'success'
    case 'failed':
      return 'danger'
    case 'cancelled':
    case 'canceled':
      return 'warning'
    case 'running':
    case 'processing':
      return 'primary'
    case 'pending':
    case 'queued':
      return 'info'
    default:
      return 'info'
  }
}
