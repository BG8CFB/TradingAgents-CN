/**
 * 业务工作流执行对话框的纯参数校验与请求体构造。
 *
 * 不依赖 Vue 或浏览器运行时，可由 node --test 直接加载 TypeScript；
 * 日期校验由调用方传入 constants/screening.ts 的真实实现。
 * 请求体不含任何身份字段，操作身份由服务端登录上下文派生。
 */
import type { ServiceRunPayload } from '@/api/workflows'
import type { VerificationTask, VerificationVerdict } from '@/api/verification'

export type WorkflowMode = 'screening' | 'verification' | 'review' | 'generic'

export interface ServiceRunRequest extends ServiceRunPayload {
  /** 打开对话框时工作流详情返回的 spec_hash，用于服务端检测版本变化 */
  expected_spec_hash: string
}

export interface ScreeningRunForm {
  strategy_id: string
  conditionsText: string
  universeText: string
  orderByText: string
  date: string
  market: string
  limit: number
  offset: number
  exclude_st: boolean
  exclude_suspended: boolean
  exclude_new_days: number
  score_style: string
  use_database_optimization: boolean
}

export interface VerificationRunForm {
  task_id: string
  verdict: VerificationVerdict
  reason: string
  controllable_factors: string[]
  uncontrollable_factors: string[]
}

export interface ReviewCreateForm {
  mode: 'verification' | 'manual'
  verification_id: string
  task_id: string
  symbol: string
  market: string
  as_of_date: string
  horizon: string
  verdict: VerificationVerdict
  why_right: string
  why_wrong: string
  controllable_factors: string[]
  uncontrollable_factors: string[]
  summary: string
}

export interface ReviewPromoteForm {
  record_id: string
  lesson: string
  category: string
  sub_category: string
  detail: string
  tags: string[]
  valid_from: string
  valid_until: string
  confidence: number | null
}

export interface ServiceRunState {
  specHash: string
  nodes: readonly string[]
  screening: ScreeningRunForm
  verification: VerificationRunForm
  reviewCreate: ReviewCreateForm
  promote: ReviewPromoteForm
  genericText: string
  task: VerificationTask | null
  taskLoading: boolean
  taskError: string
}

/** 传入 constants/screening.ts 的真实日期校验函数（Node 测试不依赖路径别名）。 */
export interface ScreeningDateValidators {
  isValidScreeningDate: (value: string | null) => boolean
}

export interface BuildResult {
  payload: ServiceRunRequest | null
  errors: string[]
  warnings: string[]
}

export interface VerificationTaskCheck {
  ok: boolean
  message: string
}

export const SERVICE_NODE_LABELS: Record<string, string> = {
  'screening-run': '筛选执行',
  'verification-score': '验证评分',
  'verification-review': '人工复核',
  'review-create': '复盘创建',
  'review-promote': '知识晋升',
  screening_result: '筛选摘要',
  verification_score_result: '评分摘要',
  verification_review_result: '复核摘要',
  review_create_result: '复盘摘要',
  review_promote_result: '晋升摘要',
}

export const TASK_STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  running: '分析中',
  analyzed: '已分析（待评分）',
  scored: '已评分（待复核）',
  reviewed: '已审核（已确认）',
  failed: '失败',
}

export const VERDICT_LABELS: Record<string, string> = {
  accurate: '准确',
  partial: '部分准确',
  inaccurate: '不准确',
}

export const REVIEW_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  submitted: '已提交',
  pending: '待复核',
  reviewed: '已确认',
  pending_review: '待审核',
  approved: '已通过',
  rejected: '已退回',
  expired: '已失效',
}

export const SCORE_REASON_LABELS: Record<string, string> = {
  not_due: '未到期（不结算）',
  already_reviewed: '已有人工判定，沿用已存结果',
  previewed_score: '沿用预览时的评分',
  no_signal: '无有效方向信号（不评分）',
  concurrent_update: '并发更新（返回最新已存结果）',
}

export const HORIZON_LABELS: Record<string, string> = {
  short: '短线',
  mid: '中线',
  long: '长线',
}

export const IDENTITY_FIELDS = [
  'user_id',
  'actor',
  'owner_id',
  'reviewer',
  'created_by',
  'reviewed_by',
] as const

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isValidTimestamp(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '' && Number.isFinite(Date.parse(value))
}

function isCalendarYmd(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false
  const parsed = new Date(`${value}T00:00:00Z`)
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value
}

export function findIdentityFields(record: Record<string, unknown>): string[] {
  return IDENTITY_FIELDS.filter((key) => Object.prototype.hasOwnProperty.call(record, key))
}

export function resolveWorkflowMode(nodes: readonly string[]): WorkflowMode {
  if (nodes.includes('screening-run')) return 'screening'
  if (nodes.includes('verification-score') || nodes.includes('verification-review')) return 'verification'
  if (nodes.includes('review-create') || nodes.includes('review-promote')) return 'review'
  return 'generic'
}

export function extractServiceNodeSlugs(
  nodes: readonly { slug: string; type?: string }[],
): string[] {
  return nodes.filter((node) => !node.type || node.type === 'service').map((node) => node.slug)
}

/**
 * 校验验证任务是否可执行当前流程。
 * 含 verification-review 时必须是 scored、已有 outcome / prelim_score 与有效 updated_at；
 * 已确认 reviewed 的任务不在此处覆盖，需到验证页显式编辑。
 */
export function evaluateVerificationTask(input: {
  taskId: string
  task: VerificationTask | null
  loading: boolean
  error: string
  hasReview: boolean
}): VerificationTaskCheck {
  const taskId = input.taskId.trim()
  if (!taskId) return { ok: false, message: '请填写验证任务 task_id 并点击「查询任务」' }
  if (input.loading) return { ok: false, message: '正在查询验证任务…' }
  if (!input.task || input.task.task_id !== taskId) {
    return { ok: false, message: input.error || '请先查询验证任务并确认已有评分结果' }
  }
  const task = input.task
  if (input.hasReview) {
    if (task.status === 'reviewed' || task.review?.review_status === 'reviewed') {
      return {
        ok: false,
        message: '该任务已确认复核（reviewed），不能由本次业务执行覆盖；如需修改请到验证页显式编辑。',
      }
    }
    if (task.status !== 'scored') {
      return {
        ok: false,
        message: `任务状态为「${TASK_STATUS_LABELS[task.status] || task.status}」，需先完成初步评分（scored）后才能复核`,
      }
    }
    if (!isObject(task.outcome)) {
      return { ok: false, message: '任务缺少对照结果 outcome，不能复核' }
    }
    if (!isObject(task.prelim_score)) {
      return { ok: false, message: '任务缺少初步评分 prelim_score，不能复核' }
    }
    if (!isValidTimestamp(task.updated_at)) {
      return { ok: false, message: '任务缺少有效的版本时间 updated_at，请重新查询任务后再复核' }
    }
    return { ok: true, message: '' }
  }
  if (!['analyzed', 'scored', 'reviewed'].includes(task.status)) {
    return {
      ok: false,
      message: `任务状态为「${TASK_STATUS_LABELS[task.status] || task.status}」，当前不能执行评分`,
    }
  }
  return { ok: true, message: '' }
}

function checkScreeningDate(
  value: string,
  label: string,
  errors: string[],
  validators: ScreeningDateValidators,
): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    errors.push(`${label} 格式须为 YYYY-MM-DD`)
    return false
  }
  if (!validators.isValidScreeningDate(value)) {
    errors.push(`${label} 须为真实日历日期且不得晚于今天`)
    return false
  }
  return true
}

function parseJsonText(
  text: string,
  label: string,
  errors: string[],
  expectArray = false,
): unknown {
  const raw = text.trim()
  if (!raw) return undefined
  try {
    const parsed: unknown = JSON.parse(raw)
    if (expectArray) {
      if (!Array.isArray(parsed)) {
        errors.push(`${label}须为 JSON 数组`)
        return undefined
      }
    } else if (!isObject(parsed)) {
      errors.push(`${label}须为 JSON 对象`)
      return undefined
    }
    return parsed
  } catch {
    errors.push(`${label}不是合法 JSON`)
    return undefined
  }
}

export function buildServiceRunPayload(
  state: ServiceRunState,
  validators: ScreeningDateValidators,
): BuildResult {
  const errors: string[] = []
  const warnings: string[] = []
  const serviceParams: Record<string, unknown> = {}
  const mode = resolveWorkflowMode(state.nodes)
  const hasScore = state.nodes.includes('verification-score')
  const hasReview = state.nodes.includes('verification-review')
  const hasCreate = state.nodes.includes('review-create')
  const hasPromote = state.nodes.includes('review-promote')
  let ticker = ''
  let tradeDate = ''

  const expectedSpecHash = state.specHash.trim()
  if (!expectedSpecHash) {
    errors.push('缺少工作流版本标识 spec_hash，已禁止执行；请关闭后重新打开流程')
  }

  if (mode === 'screening') {
    const strategyId = state.screening.strategy_id.trim()
    if (strategyId) serviceParams.strategy_id = strategyId

    const date = state.screening.date?.trim() ?? ''
    if (date) {
      if (checkScreeningDate(date, '截止日', errors, validators)) {
        serviceParams.date = date
        tradeDate = date
      }
    }

    const market = state.screening.market || 'CN'
    if (market !== 'CN') errors.push('筛选业务流程目前仅支持 A 股')
    serviceParams.market = market

    const limit = Number(state.screening.limit)
    if (!Number.isInteger(limit) || limit < 1 || limit > 500) errors.push('返回数量应为 1 至 500 之间的整数')
    else serviceParams.limit = limit
    const offset = Number(state.screening.offset)
    if (!Number.isInteger(offset) || offset < 0) errors.push('偏移 offset 须为非负整数')
    else serviceParams.offset = offset
    const excludeNewDays = Number(state.screening.exclude_new_days)
    if (!Number.isInteger(excludeNewDays) || excludeNewDays < 0 || excludeNewDays > 1000) {
      errors.push('排除新股天数应为 0 至 1000 之间的整数')
    } else {
      serviceParams.exclude_new_days = excludeNewDays
    }

    serviceParams.exclude_st = state.screening.exclude_st
    serviceParams.exclude_suspended = state.screening.exclude_suspended
    serviceParams.adj = date ? 'none' : 'qfq'
    if (state.screening.score_style) serviceParams.score_style = state.screening.score_style
    serviceParams.use_database_optimization = state.screening.use_database_optimization

    const conditions = parseJsonText(state.screening.conditionsText, '条件 DSL（conditions）', errors)
    if (conditions !== undefined) serviceParams.conditions = conditions
    const universe = parseJsonText(state.screening.universeText, 'universe', errors)
    if (universe !== undefined) serviceParams.universe = universe
    const orderBy = parseJsonText(state.screening.orderByText, 'order_by', errors, true)
    if (orderBy !== undefined) serviceParams.order_by = orderBy

    if (!strategyId && conditions === undefined && !errors.length) {
      warnings.push('未选择策略模板且未填写条件 DSL，将按无条件筛选执行，可能返回大量标的。')
    }
  } else if (mode === 'verification') {
    const taskId = state.verification.task_id.trim()
    if (taskId) serviceParams.task_id = taskId
    const precheck = evaluateVerificationTask({
      taskId,
      task: state.task,
      loading: state.taskLoading,
      error: state.taskError,
      hasReview,
    })
    if (!taskId) errors.push('请填写验证任务 task_id')
    else if (!precheck.ok) errors.push(precheck.message)

    const matchingTask = state.task && state.task.task_id === taskId ? state.task : null
    if (hasReview) {
      const reason = state.verification.reason.trim()
      if (!state.verification.verdict) errors.push('请选择审核判定 verdict')
      if (!reason) errors.push('请填写审核理由 reason')
      if (reason.length > 4000) errors.push('审核理由 reason 不能超过 4000 字符')
      const uncontrollable = state.verification.uncontrollable_factors
        .map((item) => item.trim())
        .filter((item) => item)
      if (uncontrollable.length > 20) errors.push('不可控因素最多 20 条')
      if (uncontrollable.some((item) => item.length > 100)) {
        errors.push('不可控因素单条不能超过 100 字符')
      }
      serviceParams.verdict = state.verification.verdict
      serviceParams.reason = reason
      serviceParams.controllable_factors = [...state.verification.controllable_factors]
      serviceParams.uncontrollable_factors = uncontrollable
      // 只保存待复核判定，确认复核必须由审核人在验证页本人完成。
      serviceParams.review_status = 'pending'
      if (matchingTask && typeof matchingTask.updated_at === 'string' && matchingTask.updated_at.trim()) {
        serviceParams.expected_task_updated_at = matchingTask.updated_at
      }

      warnings.push(
        '本次只保存待复核判定（review_status=pending），不会自动确认审核（不提交 reviewed）；确认复核须由审核人在验证页本人完成。',
      )
      if (matchingTask?.review?.verdict && matchingTask.review.review_status !== 'reviewed') {
        warnings.push('该任务已有待复核判定，本次提交将替换待复核内容并保持 pending，不会自动确认审核。')
      }
      if (hasScore) {
        warnings.push('组合流程复用当前已展示的评分结果。')
      }
    }
    if (matchingTask) {
      ticker = matchingTask.symbol || ''
      tradeDate = matchingTask.as_of_date || ''
    }
  } else if (mode === 'review') {
    if (hasCreate) {
      const create = state.reviewCreate
      const createPayload: Record<string, unknown> = {}
      if (create.mode === 'verification') {
        const verificationId = create.verification_id.trim()
        if (!verificationId) errors.push('请填写验证任务编号 verification_id')
        else createPayload.verification_id = verificationId
        warnings.push('已有复盘记录时按幂等规则返回既有记录，不覆盖他人记录。')
        if (hasPromote) {
          warnings.push('若该验证任务生成的复盘记录正文为空且未填写 lesson，晋升节点会失败，请补充 lesson。')
        }
      } else {
        const symbol = create.symbol.trim()
        if (!symbol) errors.push('手动创建复盘请填写标的代码 symbol')
        else createPayload.symbol = symbol
        const taskId = create.task_id.trim()
        if (taskId) createPayload.task_id = taskId
        const market = create.market || 'CN'
        if (!['CN', 'HK', 'US'].includes(market)) errors.push('市场须为 CN / HK / US')
        else createPayload.market = market
        const asOfDate = create.as_of_date.trim()
        if (asOfDate) {
          if (checkScreeningDate(asOfDate, 'as_of_date', errors, validators)) {
            createPayload.as_of_date = asOfDate
          }
        }
        if (create.horizon) createPayload.horizon = create.horizon
        if (!create.verdict) errors.push('请选择复盘判定 verdict')
        createPayload.verdict = create.verdict
        const whyRight = create.why_right.trim()
        const whyWrong = create.why_wrong.trim()
        const summary = create.summary.trim()
        if (whyRight.length > 8000) errors.push('why_right 不能超过 8000 字符')
        if (whyWrong.length > 8000) errors.push('why_wrong 不能超过 8000 字符')
        if (summary.length > 8000) errors.push('summary 不能超过 8000 字符')
        createPayload.why_right = whyRight
        createPayload.why_wrong = whyWrong
        createPayload.summary = summary
        if (create.controllable_factors.length) {
          createPayload.controllable_factors = [...create.controllable_factors]
        }
        if (create.uncontrollable_factors.length) {
          createPayload.uncontrollable_factors = [...create.uncontrollable_factors]
        }
        if (
          hasPromote &&
          !state.promote.lesson.trim() &&
          !whyRight &&
          !whyWrong &&
          !summary
        ) {
          errors.push('晋升知识条目需要经验正文：请填写 lesson，或填写复盘 summary / why_right / why_wrong')
        }
      }
      if (Object.keys(createPayload).length) serviceParams.payload = createPayload
    }

    if (hasPromote) {
      const promote = state.promote
      if (!hasCreate) {
        const recordId = promote.record_id.trim()
        if (!recordId) errors.push('当前流程仅含晋升节点，请填写复盘记录 record_id')
        else serviceParams.record_id = recordId
      }
      const promotion: Record<string, unknown> = {}
      const lesson = promote.lesson.trim()
      if (lesson.length > 20000) errors.push('经验正文 lesson 不能超过 20000 字符')
      if (lesson) promotion.lesson = lesson
      const category = promote.category.trim()
      if (category) promotion.category = category
      const tags = promote.tags.map((tag) => tag.trim()).filter((tag) => tag)
      if (tags.length) promotion.tags = tags
      const subCategory = promote.sub_category.trim()
      if (subCategory) promotion.sub_category = subCategory
      const detail = promote.detail.trim()
      if (detail) promotion.detail = detail

      const validFrom = promote.valid_from.trim()
      const validUntil = promote.valid_until.trim()
      if (validFrom) {
        if (!isCalendarYmd(validFrom)) errors.push('valid_from 格式须为有效的 YYYY-MM-DD')
        else promotion.valid_from = validFrom
      }
      if (validUntil) {
        if (!isCalendarYmd(validUntil)) errors.push('valid_until 格式须为有效的 YYYY-MM-DD')
        else promotion.valid_until = validUntil
      }
      if (isCalendarYmd(validFrom) && isCalendarYmd(validUntil) && validFrom > validUntil) {
        errors.push('valid_from 不得晚于 valid_until')
      }
      if (promote.confidence !== null) {
        const confidence = Number(promote.confidence)
        if (!Number.isFinite(confidence) || confidence < 0 || confidence > 1) {
          errors.push('置信度 confidence 须在 0 到 1 之间')
        } else {
          promotion.confidence = confidence
        }
      }
      if (Object.keys(promotion).length) serviceParams.promotion = promotion

      if (hasCreate) {
        warnings.push('组合流程不提交 record_id，晋升优先使用上一步生成的记录号；创建参数在 payload，晋升参数在 promotion。')
      }
    }

    if (hasCreate) {
      warnings.push('将生成复盘记录草稿（status=draft），不改变验证任务的审核结论，不覆盖他人已有记录。')
    }
    if (hasPromote) {
      warnings.push('晋升仅创建待审核（pending_review）知识条目，不会自动批准；可凭 record_id / entry_id 追溯。')
    }
  } else {
    const raw = state.genericText.trim()
    if (!raw) {
      errors.push('请填写 service_params JSON 对象')
    } else {
      const parsed = parseJsonText(raw, 'service_params', errors)
      if (isObject(parsed)) {
        const blocked = findIdentityFields(parsed)
        if (blocked.length) {
          errors.push(`service_params 不得包含身份字段：${blocked.join('、')}`)
        } else {
          Object.assign(serviceParams, parsed)
        }
      }
    }
    warnings.push('自定义业务节点参数按原样提交；操作身份由服务端注入，请勿在 JSON 中填写身份字段。')
  }

  const blockedParams = findIdentityFields(serviceParams)
  if (blockedParams.length) {
    errors.push(`service_params 不得包含身份字段：${blockedParams.join('、')}`)
  }

  if (errors.length) return { payload: null, errors, warnings }
  const payload: ServiceRunRequest = {
    expected_spec_hash: expectedSpecHash,
    service_params: serviceParams,
  }
  if (ticker) payload.ticker = ticker
  if (tradeDate) payload.trade_date = tradeDate
  return { payload, errors, warnings }
}
