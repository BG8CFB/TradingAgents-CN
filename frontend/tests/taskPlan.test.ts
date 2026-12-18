import test from 'node:test'
import assert from 'node:assert/strict'
import {
  buildPlanRows,
  normalizeAnalystId,
  resolveSelectedNodes,
  resolveStageOverrides,
  type PlanSpecLike,
} from '../src/utils/taskPlan.ts'

const POOL = [
  'financial-news-analyst',
  'china-market-analyst',
  'market-analyst',
  'social-media-analyst',
  'fundamentals-analyst',
  'short-term-capital-analyst',
]

const SPEC: PlanSpecLike = {
  stages: [
    { id: 'analysts', mode: 'parallel_batch', pool: 'phase1_analysts', nodes: [] },
    { id: 'research_debate', mode: 'debate' },
    { id: 'trader', mode: 'single' },
    { id: 'risk_debate', mode: 'debate' },
  ],
}

test('5 位短 ID 命中 6 人池中的 5 位', () => {
  const selected = ['market', 'financial_news', 'china_market', 'fundamentals', 'short_term_capital']
  const rows = buildPlanRows(SPEC, selected, {}, POOL)
  assert.equal(rows[0].chosen, 5)
  assert.equal(rows[0].total, 6)
  assert.equal(rows[0].batchInfo, '5 / 6 个分析师')
  assert.equal(rows[0].skipped, false)
})

test('完整 slug 与短 ID 归一化一致', () => {
  assert.equal(normalizeAnalystId('market-analyst'), 'market')
  assert.equal(normalizeAnalystId('market'), 'market')
  assert.equal(normalizeAnalystId('financial_news'), 'financial_news')
  assert.equal(normalizeAnalystId('Financial-News-Analyst'), 'financial_news')
  assert.equal(normalizeAnalystId('short-term-capital'), 'short_term_capital')
})

test('快照参数优先于任务参数与旧字段', () => {
  const taskParams = {
    selected_nodes: ['social_media'],
    selected_analysts: ['market'],
    stage_overrides: { research_debate: { enabled: true }, trader: { enabled: false } },
  }
  const snapshotParams = {
    selected_nodes: ['financial-news-analyst', 'fundamentals-analyst'],
    stage_overrides: { research_debate: { enabled: false }, trader: { enabled: true } },
  }
  assert.deepEqual(resolveSelectedNodes(taskParams, snapshotParams), [
    'financial-news-analyst',
    'fundamentals-analyst',
  ])
  const overrides = resolveStageOverrides(taskParams, snapshotParams)
  assert.equal(overrides.research_debate?.enabled, false)
  assert.equal(overrides.trader?.enabled, true)
  const rows = buildPlanRows(SPEC, resolveSelectedNodes(taskParams, snapshotParams), overrides, POOL)
  assert.equal(rows[0].chosen, 2)
  assert.equal(rows[0].total, 6)
  assert.equal(rows[1].skipped, true)
  assert.equal(rows[2].skipped, false)
})

test('快照 selected_nodes 为空数组时仍以快照为准', () => {
  const taskParams = { selected_nodes: ['market'] }
  const snapshotParams = { selected_nodes: [], stage_overrides: {} }
  assert.deepEqual(resolveSelectedNodes(taskParams, snapshotParams), [])
})

test('旧任务回退 selected_nodes 再 selected_analysts，并映射 phaseN 启停', () => {
  const params = {
    selected_analysts: ['financial_news', 'social_media'],
    phase2_enabled: false,
    phase3_enabled: true,
  }
  assert.deepEqual(resolveSelectedNodes(params), ['financial_news', 'social_media'])
  assert.deepEqual(
    resolveSelectedNodes({ ...params, selected_nodes: ['market'] }),
    ['market'],
  )
  const overrides = resolveStageOverrides(params)
  const rows = buildPlanRows(SPEC, resolveSelectedNodes(params), overrides, POOL)
  assert.equal(rows[0].chosen, 2)
  assert.equal(rows[1].skipped, true)
  assert.equal(rows[3].skipped, false)
})

test('池变动时不在当前池的历史已选 ID 不造成少选误报', () => {
  const shrunkPool = POOL.filter((slug) => slug !== 'social-media-analyst')
  const selected = ['market', 'financial_news', 'china_market', 'fundamentals', 'social_media']
  const rows = buildPlanRows(SPEC, selected, {}, shrunkPool)
  assert.equal(rows[0].chosen, 5)
  assert.equal(rows[0].batchInfo, '已选 5 个分析师')
})

test('池不可用时仅显示去重后的选择数，跳过阶段不标人数', () => {
  const ids = ['market-analyst', 'market']
  assert.equal(buildPlanRows(SPEC, ids, {}, [])[0].batchInfo, '已选 1 个分析师')
  assert.equal(buildPlanRows(SPEC, ids, { analysts: { enabled: false } }, POOL)[0].batchInfo, undefined)
})

test('显式批排除 disabled，未选择时全选，全部 disabled 时跳过', () => {
  const spec: PlanSpecLike = {
    stages: [
      {
        id: 'analysts',
        mode: 'parallel_batch',
        pool: null,
        nodes: [
          { ref: 'market-analyst' },
          { ref: 'short-term-capital-analyst' },
          { ref: 'social-media-analyst', disabled: true },
        ],
      },
    ],
  }
  const all = buildPlanRows(spec, [], {}, [])
  assert.equal(all[0].chosen, 2)
  assert.equal(all[0].total, 2)
  assert.equal(all[0].batchInfo, '2 / 2 个分析师')

  const subset = buildPlanRows(spec, ['market'], {}, [])
  assert.equal(subset[0].chosen, 1)
  assert.equal(subset[0].total, 2)
  assert.equal(subset[0].batchInfo, '1 / 2 个分析师')

  const disabledOnly: PlanSpecLike = {
    stages: [
      {
        id: 'analysts',
        mode: 'parallel_batch',
        pool: null,
        nodes: [{ ref: 'market-analyst', disabled: true }],
      },
    ],
  }
  const none = buildPlanRows(disabledOnly, [], {}, [])
  assert.equal(none[0].skipped, true)
  assert.equal(none[0].batchInfo, undefined)
})
