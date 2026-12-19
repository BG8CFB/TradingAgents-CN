import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import type { WorkflowSpecDto } from '../src/api/workflows.ts'
import { isFutureDate, isValidScreeningDate } from '../src/constants/screening.ts'
import {
  buildServiceRunPayload,
  evaluateVerificationTask,
  extractServiceNodeSlugs,
  findIdentityFields,
  resolveWorkflowModes,
  type ServiceRunState,
} from '../src/components/Workflow/serviceRunParams.ts'

type Task = NonNullable<ServiceRunState['task']>

const validators = { isValidScreeningDate }

const seeds: WorkflowSpecDto[] = JSON.parse(
  readFileSync(new URL('../../config/seeds/workflows.json', import.meta.url), 'utf8'),
).workflows

function cloneFlow(slug: string) {
  const spec = seeds.find((flow) => flow.slug === slug)
  assert.ok(spec)
  return structuredClone(spec)
}

function makeState(overrides: Partial<ServiceRunState> = {}): ServiceRunState {
  return {
    specHash: 'spec-hash-v1',
    nodes: ['screening-run'],
    screening: {
      strategy_id: '',
      conditionsText: '',
      universeText: '',
      orderByText: '',
      date: '',
      market: 'CN',
      limit: 50,
      offset: 0,
      exclude_st: true,
      exclude_suspended: true,
      exclude_new_days: 60,
      score_style: '',
      use_database_optimization: true,
    },
    verification: {
      task_id: '',
      verdict: 'accurate',
      reason: '',
      controllable_factors: [],
      uncontrollable_factors: [],
    },
    reviewCreate: {
      mode: 'verification',
      verification_id: '',
      task_id: '',
      symbol: '',
      market: 'CN',
      as_of_date: '',
      horizon: '',
      verdict: 'partial',
      why_right: '',
      why_wrong: '',
      controllable_factors: [],
      uncontrollable_factors: [],
      summary: '',
    },
    promote: {
      record_id: '',
      lesson: '',
      category: '',
      sub_category: '',
      detail: '',
      tags: [],
      valid_from: '',
      valid_until: '',
      confidence: null,
    },
    genericText: '',
    task: null,
    taskLoading: false,
    taskError: '',
    ...overrides,
  }
}

function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    task_id: 'task-1',
    symbol: '600519',
    market: 'CN',
    as_of_date: '2024-01-02',
    horizon: 'short',
    status: 'scored',
    outcome: { settlement_status: 'settled', return_pct: 1.2, alpha_pct: 0.3 },
    prelim_score: { direction_hit: true, range_hit: false, confidence_calibrated: true },
    updated_at: '2024-02-01T10:00:00+08:00',
    ...overrides,
  } as Task
}

test('预览请求顶层携带 expected_spec_hash，筛选参数与日期校验使用真实 screening 规则', () => {
  const state = makeState({
    specHash: 'hash-abc',
    screening: {
      ...makeState().screening,
      strategy_id: 'stg-1',
      date: '2024-02-29',
      market: 'CN',
      limit: 20,
      offset: 10,
      exclude_new_days: 30,
      score_style: 'balanced',
      conditionsText: '{"logic":"AND","children":[]}',
      universeText: '{"industries":["银行"]}',
      orderByText: '[{"field":"pe_ttm","direction":"asc"}]',
    },
  })
  const result = buildServiceRunPayload(state, validators)
  assert.deepEqual(result.errors, [])
  assert.ok(result.payload)
  assert.equal(result.payload.expected_spec_hash, 'hash-abc')
  assert.equal('expected_spec_hash' in result.payload.service_params, false)
  assert.equal(result.payload.trade_date, '2024-02-29')
  assert.deepEqual(result.payload.service_params, {
    strategy_id: 'stg-1',
    date: '2024-02-29',
    market: 'CN',
    limit: 20,
    offset: 10,
    exclude_new_days: 30,
    exclude_st: true,
    exclude_suspended: true,
    adj: 'none',
    score_style: 'balanced',
    use_database_optimization: true,
    conditions: { logic: 'AND', children: [] },
    universe: { industries: ['银行'] },
    order_by: [{ field: 'pe_ttm', direction: 'asc' }],
  })
  assert.deepEqual(findIdentityFields(result.payload.service_params), [])
})

test('工作流按筛选接口限制返回数量和新股天数，拒绝当前未支持的市场', () => {
  for (const patch of [{ limit: 501 }, { exclude_new_days: 1001 }, { market: 'HK' }]) {
    const state = makeState()
    Object.assign(state.screening, patch)
    const bad = buildServiceRunPayload(state, validators)
    assert.equal(bad.payload, null)
    assert.ok(bad.errors.length > 0)
  }
})

test('spec_hash 缺失时禁止生成执行请求', () => {
  const result = buildServiceRunPayload(makeState({ specHash: '   ' }), validators)
  assert.equal(result.payload, null)
  assert.ok(result.errors.some((err) => err.includes('spec_hash')))
})

test('筛选与复盘日期拒绝非法日历、错误格式和未来日期', () => {
  assert.equal(isValidScreeningDate('2024-02-30'), false)
  assert.equal(isFutureDate(new Date(9999, 0, 1)), true)
  for (const bad of ['2024-02-30', '2024-04-31', '2024-2-1', '9999-12-31']) {
    const state = makeState()
    state.screening.date = bad
    const result = buildServiceRunPayload(state, validators)
    assert.equal(result.payload, null, bad)
    assert.ok(result.errors.some((err) => err.includes('截止日')), bad)
  }
  const reviewState = makeState({
    nodes: ['review-create'],
    reviewCreate: {
      ...makeState().reviewCreate,
      mode: 'manual',
      symbol: '600519',
      as_of_date: '2024-02-30',
    },
  })
  const reviewResult = buildServiceRunPayload(reviewState, validators)
  assert.equal(reviewResult.payload, null)
  assert.ok(reviewResult.errors.some((err) => err.includes('as_of_date')))
})

test('复核前校验当前 scored、outcome、prelim_score 与 updated_at，并拒绝已确认 reviewed', () => {
  const base = {
    taskId: 'task-1',
    task: makeTask(),
    loading: false,
    error: '',
    hasReview: true,
  }
  assert.equal(evaluateVerificationTask(base).ok, true)
  assert.equal(evaluateVerificationTask({ ...base, task: makeTask({ status: 'reviewed' }) }).ok, false)
  assert.equal(
    evaluateVerificationTask({
      ...base,
      task: makeTask({ review: { verdict: 'partial', review_status: 'reviewed' } }),
    }).ok,
    false,
  )
  assert.equal(
    evaluateVerificationTask({ ...base, task: makeTask({ status: 'pending' }) }).ok,
    false,
  )
  assert.equal(
    evaluateVerificationTask({ ...base, task: makeTask({ outcome: null }) }).ok,
    false,
  )
  assert.equal(
    evaluateVerificationTask({ ...base, task: makeTask({ prelim_score: null }) }).ok,
    false,
  )
  for (const updated_at of [null, '', 'not-a-date']) {
    const task = makeTask({ updated_at: updated_at as Task['updated_at'] })
    assert.equal(evaluateVerificationTask({ ...base, task }).ok, false, String(updated_at))
  }
})

test('复核请求只保存 pending，绑定原始 updated_at 且不提交身份字段或重评分提示', () => {
  const task = makeTask()
  const state = makeState({
    nodes: ['verification-score', 'verification-review'],
    verification: {
      ...makeState().verification,
      task_id: ' task-1 ',
      verdict: 'partial',
      reason: '对照证据与区间一致',
      controllable_factors: ['data'],
      uncontrollable_factors: [' 突发政策 ', ''],
    },
    task,
  })
  const result = buildServiceRunPayload(state, validators)
  assert.deepEqual(result.errors, [])
  assert.ok(result.payload)
  assert.equal(result.payload.ticker, '600519')
  assert.equal(result.payload.trade_date, '2024-01-02')
  assert.equal(result.payload.service_params.expected_task_updated_at, task.updated_at)
  assert.equal(result.payload.service_params.review_status, 'pending')
  assert.equal(result.payload.service_params.verdict, 'partial')
  assert.deepEqual(result.payload.service_params.uncontrollable_factors, ['突发政策'])
  assert.deepEqual(findIdentityFields(result.payload.service_params), [])
  assert.equal(result.warnings.some((warn) => /重新评分|重评分/.test(warn)), false)
  assert.ok(result.warnings.some((warn) => warn.includes('pending')))

  const blocked = buildServiceRunPayload(
    makeState({
      nodes: ['verification-review'],
      verification: { ...state.verification, task_id: 'task-1' },
      task: makeTask({ status: 'reviewed' }),
    }),
    validators,
  )
  assert.equal(blocked.payload, null)
  assert.ok(blocked.errors.some((err) => err.includes('reviewed')))
})

test('组合复盘创建走 payload、晋升走 promotion，互不混用且不传 record_id', () => {
  const state = makeState({
    nodes: ['review-create', 'review-promote'],
    reviewCreate: {
      ...makeState().reviewCreate,
      mode: 'verification',
      verification_id: ' ver-1 ',
    },
    promote: {
      record_id: 'rr-should-not-send',
      lesson: ' 保留可验证证据 ',
      category: 'data',
      sub_category: 'missing',
      detail: ' 详情 ',
      tags: [' 复盘 ', ''],
      valid_from: '2024-01-01',
      valid_until: '2024-01-31',
      confidence: 0.7,
    },
  })
  const result = buildServiceRunPayload(state, validators)
  assert.deepEqual(result.errors, [])
  assert.ok(result.payload)
  assert.deepEqual(result.payload.service_params.payload, { verification_id: 'ver-1' })
  assert.deepEqual(result.payload.service_params.promotion, {
    lesson: '保留可验证证据',
    category: 'data',
    tags: ['复盘'],
    sub_category: 'missing',
    detail: '详情',
    valid_from: '2024-01-01',
    valid_until: '2024-01-31',
    confidence: 0.7,
  })
  assert.equal('record_id' in result.payload.service_params, false)
  assert.equal('lesson' in result.payload.service_params, false)
  assert.equal('category' in result.payload.service_params, false)
  assert.equal('tags' in result.payload.service_params, false)
  assert.deepEqual(findIdentityFields(result.payload.service_params), [])
  assert.ok(result.warnings.some((warn) => warn.includes('不覆盖他人已有记录')))
  assert.ok(result.warnings.some((warn) => warn.includes('pending_review')))
})

test('单独晋升保留顶层 record_id，手动复盘创建只放 payload', () => {
  const promoteOnly = buildServiceRunPayload(
    makeState({
      nodes: ['review-promote'],
      promote: {
        ...makeState().promote,
        record_id: 'rr-1',
        lesson: '经验正文',
      },
    }),
    validators,
  )
  assert.deepEqual(promoteOnly.errors, [])
  assert.ok(promoteOnly.payload)
  assert.equal(promoteOnly.payload.service_params.record_id, 'rr-1')
  assert.deepEqual(promoteOnly.payload.service_params.promotion, { lesson: '经验正文' })
  assert.equal('payload' in promoteOnly.payload.service_params, false)
  assert.deepEqual(findIdentityFields(promoteOnly.payload.service_params), [])

  const createOnly = buildServiceRunPayload(
    makeState({
      nodes: ['review-create'],
      reviewCreate: {
        ...makeState().reviewCreate,
        mode: 'manual',
        symbol: '000001',
        as_of_date: '2024-01-05',
        verdict: 'inaccurate',
        why_right: ' 控制风险 ',
        summary: ' 复盘摘要 ',
      },
    }),
    validators,
  )
  assert.deepEqual(createOnly.errors, [])
  assert.ok(createOnly.payload)
  assert.equal('record_id' in createOnly.payload.service_params, false)
  assert.equal('promotion' in createOnly.payload.service_params, false)
  assert.deepEqual(createOnly.payload.service_params.payload, {
    symbol: '000001',
    market: 'CN',
    as_of_date: '2024-01-05',
    verdict: 'inaccurate',
    why_right: '控制风险',
    why_wrong: '',
    summary: '复盘摘要',
  })
  assert.deepEqual(findIdentityFields(createOnly.payload.service_params), [])
})

test('克隆复盘流后删除或禁用创建阶段，保留节点库也只要求已有复盘编号', () => {
  const { nodes, stages: [create, promote] } = cloneFlow('flow-review-learning')
  for (const stages of [[promote], [{ ...create, disabled: true }, promote]]) {
    const active = extractServiceNodeSlugs(nodes, stages)
    assert.deepEqual(active, ['review-promote'])
    const state = makeState({ nodes: active })
    assert.match(buildServiceRunPayload(state, validators).errors.join(), /record_id/)
    state.promote.record_id = ' rr-2 '
    assert.deepEqual(buildServiceRunPayload(state, validators).payload?.service_params, { record_id: 'rr-2' })
  }
})

test('按阶段顺序保留重复节点，仅在首次晋升前已创建时沿用新记录', () => {
  const { nodes, stages: [create, promote] } = cloneFlow('flow-review-learning')
  const active = extractServiceNodeSlugs(nodes.reverse(), [create, promote, { ...promote, id: 'second' }])
  assert.deepEqual(active, ['review-create', 'review-promote', 'review-promote'])
  const state = makeState({ nodes: active })
  state.reviewCreate.verification_id = 'v1'
  state.promote.record_id = 'rr-1'
  assert.deepEqual(buildServiceRunPayload(state, validators).payload?.service_params, {
    payload: { verification_id: 'v1' },
  })
  state.nodes = extractServiceNodeSlugs(nodes, [promote, create])
  assert.deepEqual(state.nodes, ['review-promote', 'review-create'])
  assert.deepEqual(buildServiceRunPayload(state, validators).payload?.service_params, {
    record_id: 'rr-1', payload: { verification_id: 'v1' }, promotion: {},
  })
  state.nodes = extractServiceNodeSlugs(nodes, [promote, create, { ...promote, id: 'second' }])
  state.reviewCreate.mode = 'manual'
  state.reviewCreate.symbol = '600519'
  assert.match(buildServiceRunPayload(state, validators).errors.join(), /晋升知识条目需要经验正文/)
  state.reviewCreate.summary = '新复盘摘要'
  const repeated = buildServiceRunPayload(state, validators)
  assert.equal(repeated.payload?.service_params.record_id, 'rr-1')
  assert.ok(repeated.warnings.some((warning) => warning.includes('首次晋升')))
})

test('仅评分或仅复核的流程只收集所需参数，未引用的筛选节点不改变表单', () => {
  const { nodes, stages: [score, review] } = cloneFlow('flow-verification')
  nodes.push(...cloneFlow('flow-screening').nodes)
  const state = makeState({ nodes: extractServiceNodeSlugs(nodes, [score]), task: makeTask({ status: 'analyzed', decision: null }) })
  state.verification.task_id = 'task-1'
  for (const decision of [null, { signal: null }]) {
    state.task = makeTask({ status: 'analyzed', decision })
    const blocked = buildServiceRunPayload(state, validators)
    assert.equal(blocked.payload, null)
    assert.match(blocked.errors.join(), /无有效交易信号/)
  }
  state.task = makeTask({ status: 'analyzed', decision: { signal: 'Hold' } })
  assert.deepEqual(state.nodes, ['verification-score'])
  assert.deepEqual(buildServiceRunPayload(state, validators).payload?.service_params, { task_id: 'task-1' })
  const unqueried = buildServiceRunPayload({ ...state, task: null }, validators)
  assert.equal(unqueried.payload, null)
  assert.ok(!unqueried.errors.join().includes('已有评分'))
  state.nodes = extractServiceNodeSlugs(nodes, [review])
  assert.deepEqual(state.nodes, ['verification-review'])
  state.verification.reason = '已有结算证据'
  assert.equal(buildServiceRunPayload(state, validators).payload, null)
  state.task = makeTask()
  const result = buildServiceRunPayload(state, validators)
  assert.equal(result.payload?.service_params.review_status, 'pending')
  assert.equal(result.payload?.service_params.expected_task_updated_at, state.task.updated_at)
  assert.ok(!result.warnings.some((warning) => warning.includes('组合流程')))
})

test('筛选、复核和复盘组合保留各自参数与校验，单独筛选不读取闲置定义', () => {
  const screening = cloneFlow('flow-screening')
  const verify = cloneFlow('flow-verification')
  const review = cloneFlow('flow-review-learning')
  const nodes = [...verify.nodes, ...review.nodes, ...screening.nodes]
  assert.deepEqual(extractServiceNodeSlugs(nodes, screening.stages), ['screening-run'])
  const state = makeState({
    nodes: extractServiceNodeSlugs(nodes, [...screening.stages, ...verify.stages, ...review.stages]),
  })
  state.screening.date = '2024-01-03'
  assert.equal(buildServiceRunPayload(state, validators).payload, null)
  state.task = makeTask()
  state.verification.task_id = 'task-1'
  state.verification.reason = '覆盖证据'
  state.reviewCreate.verification_id = 'v1'
  state.promote.lesson = '证据需复核'
  const params = buildServiceRunPayload(state, validators).payload?.service_params
  assert.equal(params?.market, 'CN')
  assert.equal(params?.date, '2024-01-03')
  assert.equal(params?.task_id, 'task-1')
  assert.equal(params?.expected_task_updated_at, state.task.updated_at)
  assert.equal(params?.review_status, 'pending')
  assert.deepEqual(params?.payload, { verification_id: 'v1' })
  assert.deepEqual(params?.promotion, { lesson: '证据需复核' })

  state.nodes = [...state.nodes, 'custom-node']
  for (const key of ['payload', 'review', 'order_by', 'record_id', 'expected_task_updated_at']) {
    state.genericText = JSON.stringify({ [key]: {} })
    const blocked = buildServiceRunPayload(state, validators)
    assert.equal(blocked.payload, null)
    assert.ok(blocked.errors.some((error) => error.includes(key)))
  }
  state.genericText = '{"flag":true}'
  assert.deepEqual(buildServiceRunPayload(state, validators).payload?.service_params, { ...params, flag: true })
})

test('无有效阶段时禁止生成请求，不支持的组合必须明确提示', () => {
  const { nodes, stages } = cloneFlow('flow-verification')
  const disabled = stages.map((s) => ({ ...s, disabled: true }))
  const batch = { id: 'team', mode: 'parallel_batch' as const, nodes: nodes.map((n) => ({ ref: n.slug })) }
  const inactiveBatch = { ...batch, nodes: batch.nodes.map((n) => ({ ...n, disabled: true })) }
  assert.deepEqual(extractServiceNodeSlugs(nodes, [...disabled, inactiveBatch]), [])
  const empty = makeState({ nodes: extractServiceNodeSlugs(nodes, []), genericText: '{}' })
  assert.equal(buildServiceRunPayload(empty, validators).payload, null)
  assert.throws(() => extractServiceNodeSlugs(nodes, [batch]), /并行/)
  assert.throws(() => extractServiceNodeSlugs(nodes, [{ id: 'debate', mode: 'debate' }]), /辩论/)
  const [score, review] = stages
  assert.throws(() => extractServiceNodeSlugs(nodes, [review, score]), /评分放在复核之前/)
  const spaced = { ...score, node: ' verification-score ' }
  const legacy = nodes.map(n => n.slug === score.node ? { ...n, slug: spaced.node } : n)
  assert.deepEqual(extractServiceNodeSlugs(legacy, [spaced]), ['verification-score'])
  assert.throws(() => extractServiceNodeSlugs(legacy, [review, spaced]), /评分放在复核之前/)
  assert.throws(() => extractServiceNodeSlugs(nodes, [review, { ...review, id: 'again' }]), /一次复核/)
  assert.throws(() => extractServiceNodeSlugs(nodes, [{ ...score, node: 'unknown' }]), /有效的业务节点/)
})

test('通用节点 JSON 拒绝身份字段，并正确识别节点模式', () => {
  const blocked = buildServiceRunPayload(
    makeState({
      nodes: ['custom-node'],
      genericText: '{"task_id":"x","user_id":"u1","actor":"a1"}',
    }),
    validators,
  )
  assert.equal(blocked.payload, null)
  assert.ok(blocked.errors.some((err) => err.includes('user_id') && err.includes('actor')))

  const ok = buildServiceRunPayload(
    makeState({ nodes: ['custom-node'], genericText: '{"task_id":"x","flag":true}' }),
    validators,
  )
  assert.deepEqual(ok.errors, [])
  assert.ok(ok.payload)
  assert.equal(ok.payload.expected_spec_hash, 'spec-hash-v1')
  assert.deepEqual(ok.payload.service_params, { task_id: 'x', flag: true })
  assert.deepEqual(findIdentityFields(ok.payload.service_params), [])

  assert.deepEqual(
    extractServiceNodeSlugs([
      { slug: 'a', type: 'service' },
      { slug: 'b', type: 'analyst' },
      { slug: 'c' },
    ], [
      { id: 'one', mode: 'single', node: 'a' },
      { id: 'two', mode: 'single', node: 'c' },
    ]),
    ['a', 'c'],
  )
  assert.deepEqual([...resolveWorkflowModes(['screening-run'])], ['screening'])
  assert.deepEqual([...resolveWorkflowModes(['verification-score'])], ['verification'])
  assert.deepEqual([...resolveWorkflowModes(['review-create'])], ['review'])
  assert.deepEqual([...resolveWorkflowModes(['custom-node'])], ['generic'])
})
