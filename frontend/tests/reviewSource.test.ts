import assert from 'node:assert/strict'
import test from 'node:test'
import {
  reviewErrorMessage,
  reviewSourceInfo,
  reviewVerdict,
  sameReviewSource,
  verificationReviewState,
} from '../src/utils/reviewSource.ts'

const task = {
  task_id: 'bb080bcf-d503-4a0c-ae73-9f209f0b45b8',
  status: 'scored',
  prelim_score: { direction_hit: true },
} as const
const pending = { ...task, review: { verdict: 'partial', review_status: 'pending' } } as const
const confirmed = { ...task, review: { verdict: 'partial', review_status: 'reviewed' } } as const
const saved = { verdict: 'partial', dirty: false, reEditing: false, busy: false }

test('机器评分不替代人工判定，首次填写、缺失或非法判定均不可直接保存或确认', () => {
  for (const verdict of [null, undefined, '', 'unknown', 'toString', false, 1]) {
    assert.equal(reviewVerdict(verdict), '')
    const state = verificationReviewState(task, { ...saved, verdict })
    assert.equal(state.canSave || state.canConfirm || state.canGenerate, false)
  }
  for (const verdict of ['accurate', 'partial', 'inaccurate']) {
    assert.equal(reviewVerdict(verdict), verdict)
    const state = verificationReviewState(task, { ...saved, verdict, dirty: true })
    assert.equal(state.canSave, true)
    assert.equal(state.canConfirm || state.canGenerate, false)
  }
})

test('已保存判定回显，编辑未保存、切换判定、正在提交均不允许确认', () => {
  const state = verificationReviewState(pending, saved)
  assert.ok(state.pending && state.canConfirm && !state.canGenerate)
  assert.equal(verificationReviewState(pending, { ...saved, dirty: true }).canConfirm, false)
  assert.equal(verificationReviewState(pending, { ...saved, verdict: 'accurate' }).canConfirm, false)
  const sending = verificationReviewState(pending, { ...saved, busy: true })
  assert.equal(sending.canSave || sending.canConfirm || sending.canGenerate, false)
})

test('生成仅依据有效的内层确认，外层 scored 兼容，撤回、重新编辑或缺少判定时禁用', () => {
  for (const status of ['scored', 'reviewed'] as const) {
    const state = verificationReviewState({ ...confirmed, status }, saved)
    assert.ok(state.canGenerate && state.locked && !state.canSave && !state.canConfirm)
  }
  for (const invalid of [
    { ...confirmed, prelim_score: null },
    { ...confirmed, task_id: '  ' },
    { ...confirmed, status: 'analyzed' as const },
    { ...confirmed, review: { review_status: 'reviewed' as const } },
    { ...pending, status: 'reviewed' as const },
    { ...task, status: 'reviewed' as const },
    null,
  ]) {
    assert.equal(verificationReviewState(invalid, saved).canGenerate, false)
  }
  const editing = verificationReviewState(confirmed, { ...saved, reEditing: true })
  assert.ok(editing.canSave && !editing.canGenerate && !editing.canConfirm)
  assert.equal(verificationReviewState(confirmed, { ...saved, busy: true }).canGenerate, false)
})

test('仅验证来源需要确认版本，兼容无确认时间；缺少或畸形版本不允许继续流转', () => {
  const record = { verification_id: task.task_id, source_review_version: '0123456789abcdef'.repeat(4) }
  const source = reviewSourceInfo(record)
  assert.equal(source?.version, '0123456789ab')
  assert.equal(source?.reviewedAt, '')
  const date = '2026-12-19T09:42:11.756000+08:00'
  assert.equal(reviewSourceInfo({ ...record, source_reviewed_at: date })?.reviewedAt, date)
  for (const version of [null, undefined, '', 'bad', 'A'.repeat(64)]) {
    assert.equal(reviewSourceInfo({ ...record, source_review_version: version })?.version, '')
  }
  assert.equal(reviewSourceInfo({}), null)
  assert.equal(reviewSourceInfo({ verification_id: null }), null)
})

test('允许修改草稿内容，但不得把新版本、其他任务或记录的回执当成本次操作成功', () => {
  const record = { record_id: 'review-A', verification_id: task.task_id, source_review_version: 'a'.repeat(64) }
  assert.ok(sameReviewSource(record, { ...record, status: 'approved', summary: '保留原稿' }))
  assert.ok(sameReviewSource({ record_id: 'old' }, { record_id: 'old', source_review_version: null }))
  assert.equal(sameReviewSource(record, { ...record, source_review_version: 'a'.repeat(63) + 'b' }), false)
  assert.equal(sameReviewSource(record, { ...record, verification_id: 'other' }), false)
  assert.equal(sameReviewSource(record, { ...record, record_id: 'review-B' }), false)
})

test('生成或操作冲突保留后端原因与可执行的恢复步骤', () => {
  const detail = '验证任务的人工审核已撤回'
  const conflict = reviewErrorMessage({ response: { status: 409, data: { detail } } }, '生成失败')
  assert.ok(conflict.includes(detail))
  assert.match(conflict, /重新生成/)
  assert.match(reviewErrorMessage({ response: { status: 404 } }, '加载失败'), /核对/)
  assert.equal(reviewErrorMessage(null, '加载失败'), '加载失败')
})
