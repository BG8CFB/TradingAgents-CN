import assert from 'node:assert/strict'
import test from 'node:test'
import { effectDifference, effectMetrics, futureEffectDay } from '../src/utils/knowledgeEffect.ts'

test('观望样本仍可有收益，但方向没有分母时不显示 0% 命中率', () => {
  // 对应 tests/services/test_knowledge_eval_cutoff.py 的 2024-01-03 截面。
  const injected = { n: 1, hit_n: 0, hit_denominator: 0, hit_rate: null, return_n: 1, avg_return_pct: 2 }
  const notInjected = { ...injected, avg_return_pct: -1 }
  assert.deepEqual(effectMetrics(injected), {
    rate: '—', hits: '无方向样本', mean: '2.00%', returns: '收益样本 1'
  })
  assert.deepEqual(effectDifference({
    injected, not_injected: notInjected, lift: { hit_rate_diff: null, avg_return_diff: 3 }
  }), { rate: '—', mean: '+3.00' })
})

test('命中率用比例，收益用百分数，组间差值均以百分点展示', () => {
  const injected = { n: 3, hit_n: 1, hit_denominator: 2, hit_rate: 0.5, return_n: 3, avg_return_pct: 0.0907 }
  const other = { n: 4, hit_n: 3, hit_denominator: 4, hit_rate: 0.75, return_n: 4, avg_return_pct: 1.78 }
  assert.deepEqual(effectMetrics(injected), {
    rate: '50.00%', hits: '命中 1 / 2', mean: '0.0907%', returns: '收益样本 3'
  })
  assert.deepEqual(effectDifference({
    injected, not_injected: other, lift: { hit_rate_diff: -0.25, avg_return_diff: -1.6893 }
  }), { rate: '-25.00', mean: '-1.6893' })
})

test('零命中、零收益与零差值属于有效观测，缺分母则隐藏数值', () => {
  const zero = { n: 1, hit_n: 0, hit_denominator: 1, hit_rate: 0, return_n: 1, avg_return_pct: 0 }
  const lift = { hit_rate_diff: 0, avg_return_diff: 0 }
  assert.deepEqual(effectMetrics(zero), {
    rate: '0.00%', hits: '命中 0 / 1', mean: '0.00%', returns: '收益样本 1'
  })
  assert.deepEqual(effectDifference({ injected: zero, not_injected: zero, lift }), { rate: '0.00', mean: '0.00' })
  const missing = { ...zero, hit_denominator: 0, return_n: 0 }
  assert.deepEqual(effectDifference({ injected: zero, not_injected: missing, lift }), { rate: '—', mean: '—' })
  assert.equal(effectMetrics(missing).rate, '—')
  assert.equal(effectMetrics(missing).mean, '—')
})

test('旧版条目缺分母时仍展示可知数值，不借用已结算总数', () => {
  const old = { task_n: 9, hit_n: 1, hit_rate: 0.25, avg_return_pct: null }
  assert.deepEqual(effectMetrics(old), {
    rate: '25.00%', hits: '方向样本数未知', mean: '—', returns: '收益样本数未知'
  })
})

test('截止日以上海午夜为界，不受浏览器时区影响', () => {
  const day = new Date(2026, 11, 20)
  assert.equal(futureEffectDay(day, new Date('2026-12-19T15:59:59Z')), true)
  assert.equal(futureEffectDay(day, new Date('2026-12-19T16:00:00Z')), false)
  assert.equal(futureEffectDay(day, new Date('2026-12-20T00:00:00Z')), false)
})
