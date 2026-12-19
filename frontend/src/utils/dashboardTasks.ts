import type { AnalysisTask, AnalysisTaskStats } from '@/api/analysis'

/** 将项目 formatDate 输出的上海日期转为查询区间，并计算下个上海零点。 */
export function dashboardDay(formatted: string) {
  const day = formatted.split('/').join('-')
  return { start_date: day, end_date: day, nextMidnight: Date.parse(day + 'T00:00:00+08:00') + 86400000 }
}

type Counts = Pick<AnalysisTaskStats, 'total_analyses' | 'successful_analyses' | 'failed_analyses'>

/** 执行成功率只计已完成与失败。无结论留空，计数不完整或矛盾时返回 null。 */
export function executionStats(data?: Counts) {
  if (!data) return null
  const { total_analyses: total, successful_analyses: completed, failed_analyses: failed } = data
  const finished = completed + failed
  if (![total, completed, failed].every(n => Number.isSafeInteger(n) && n >= 0) || finished > total) return null
  const rate = finished ? (completed / finished).toLocaleString('zh-CN', { style: 'percent', maximumFractionDigits: 1 }) : '—'
  return { total, rate }
}

const statuses = {
  pending: ['等待中', 'info'], queued: ['排队中', 'info'],
  processing: ['分析中', 'warning'], running: ['分析中', 'warning'], saving: ['保存中', 'warning'],
  completed: ['已完成', 'success'], failed: ['失败', 'danger'], cancelled: ['已取消', 'info']
} as const

/** 仅完成任务进入报告，其余状态进入任务过程页以查看实时进度或历史回放。 */
export function recentTask(task: AnalysisTask) {
  const raw = task.status?.trim().toLowerCase()
  const status = raw === 'canceled' ? 'cancelled' : raw
  const saving = ['running', 'processing'].includes(status) && task.current_step === 'saving'
  const state = saving ? 'saving' : status
  const [text, type] = Object.prototype.hasOwnProperty.call(statuses, state)
    ? statuses[state as keyof typeof statuses]
    : [task.status || '未知', 'info'] as const
  const id = task.task_id?.trim()
  const to = !id ? null : status === 'completed'
    ? { name: 'ReportDetail', params: { id } }
    : { name: 'AnalysisTaskDetail', params: { taskId: id } }
  return { ...task, text, type, to }
}
