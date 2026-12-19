/** 验证审核与复盘共同使用的判定、来源及冲突展示规则。 */
import type { ReviewRecord } from '../api/review'
import type { VerificationTask, VerificationVerdict } from '../api/verification'

type VerificationInput = Pick<VerificationTask, 'task_id' | 'status' | 'prelim_score' | 'review'>
type SourceInput = Pick<ReviewRecord, 'verification_id' | 'source_review_version' | 'source_reviewed_at'>

/** 未评、旧值或非法输入均保留空选项，不能从机器评分推断人工意见。 */
export function reviewVerdict(value: unknown): VerificationVerdict | '' {
  return value === 'accurate' || value === 'partial' || value === 'inaccurate' ? value : ''
}

/** 使用已保存审核控制生成和锁定，当前表单的判定与修改状态只决定能否保存、确认。 */
export function verificationReviewState(
  task: VerificationInput | null,
  form: { verdict: unknown; dirty: boolean; reEditing: boolean; busy: boolean }
) {
  const allowed = !!task?.prelim_score && (task.status === 'scored' || task.status === 'reviewed')
  const stored = reviewVerdict(task?.review?.verdict)
  const selected = reviewVerdict(form.verdict)
  // 旧任务已确认后外层状态可能仍为 scored；反过来外层 reviewed 不能代替人工确认。
  const confirmed = allowed && !!stored && task.review?.review_status === 'reviewed'
  const pending = allowed && !!stored && task.status === 'scored' && task.review?.review_status === 'pending'
  const locked = confirmed && !form.reEditing
  const canSave = allowed && !locked && !form.busy && !!selected
  return {
    allowed,
    confirmed,
    pending,
    locked,
    canSave,
    canConfirm: canSave && pending && !form.dirty && selected === stored,
    canGenerate: locked && !form.busy && !!task?.task_id?.trim()
  }
}

/** 非验证来源返回 null；来源存在而版本为空则只能按旧记录查看、编辑。 */
export function reviewSourceInfo(record?: SourceInput | null) {
  const id = record?.verification_id?.trim()
  if (!id) return null
  const version = record?.source_review_version
  const reviewedAt = record?.source_reviewed_at
  return {
    id,
    version: typeof version === 'string' && /^[0-9a-f]{64}$/.test(version) ? version.slice(0, 12) : '',
    reviewedAt: typeof reviewedAt === 'string' ? reviewedAt.trim() : ''
  }
}

/** 状态操作校验完整来源版本，显示用的短前缀不参与判等。旧记录的空字段与缺失字段等价。 */
export function sameReviewSource(current: ReviewRecord, next: ReviewRecord): boolean {
  return current.record_id === next.record_id &&
    (current.verification_id ?? null) === (next.verification_id ?? null) &&
    (current.source_review_version ?? null) === (next.source_review_version ?? null)
}

/** 保留接口给出的冲突原因，在当前对话框提供恢复办法，避免通用 HTTP 提示掩盖来源变化。 */
export function reviewErrorMessage(error: unknown, fallback: string): string {
  const failure = error as { response?: { status?: number; data?: { detail?: unknown; message?: unknown } } }
  const { status, data } = failure?.response ?? {}
  const reason = [data?.detail, data?.message].find(
    (value): value is string => typeof value === 'string' && !!value.trim()
  )
  if (status === 409) {
    return (reason || '记录状态或来源已变更') + '。请刷新后核对。若验证审核已变更，请确认复核后重新生成。'
  }
  if (status === 404) return (reason || '未找到记录') + '。请核对编号或刷新列表。'
  return reason || (error instanceof Error && error.message) || fallback
}
