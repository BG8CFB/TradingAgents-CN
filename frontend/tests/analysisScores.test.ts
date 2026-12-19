import test from 'node:test'
import assert from 'node:assert/strict'
import { analysisPoints, confidenceLabel, riskDisplay } from '../src/utils/analysisScores.ts'

test('摘要 1 分仍为 1 分，真实零和小数保留，交易员采用比例', () => {
  assert.equal(analysisPoints({ model_confidence: 1 }, 0.95), 1)
  assert.equal(analysisPoints({ model_confidence: '0.82' }, 90), 0.82)
  assert.equal(analysisPoints({ model_confidence: 0 }, 85), 0)
  assert.equal(analysisPoints(null, 1), 100)
  assert.equal(analysisPoints({}, 0.72), 72)
  assert.equal(analysisPoints(null, 72), 72)
  assert.equal(confidenceLabel(0), '0.0%')
  assert.equal(confidenceLabel(0.82), '0.82%')
})

test('有效摘要缺分时不借其他分，旧失败占位值不显示', () => {
  for (const value of [null, undefined, '', ' ', Number.NaN, Infinity, -3, 101, true, '0.8abc']) {
    assert.equal(analysisPoints({ final_signal: 'Hold', model_confidence: value }, 0.7), null)
    assert.equal(analysisPoints(null, value), null)
  }
  assert.equal(analysisPoints({ final_signal: 'Buy' }, 0.7), null)
  assert.equal(analysisPoints({ summary_fallback: true, model_confidence: 0 }, 0.7), null)
  assert.equal(confidenceLabel(null), '暂无')
})

test('摘要风险分独立于风险等级及交易员百分比', () => {
  assert.deepEqual(riskDisplay({ risk_assessment: { level: 'High', score: 8 } }, '低'),
    { level: '高', score: 8 })
  assert.deepEqual(riskDisplay({ risk_assessment: { score: 0 } }, '中等'),
    { level: null, score: 0 })
  assert.deepEqual(riskDisplay({ summary_fallback: true, risk_assessment: { level: 'High', score: 10 } }),
    { level: null, score: null })
  assert.deepEqual(riskDisplay({ risk_assessment: { level: 'unknown', score: 12 } }),
    { level: null, score: null })
  assert.deepEqual(riskDisplay(null, '中高'), { level: '中高', score: null })
})


test('仅有行情证据不代表运行了总结节点，仍可展示交易员真实评分', () => {
  const evidence = { data_evidence: [{ symbol: '000001' }] }
  assert.equal(analysisPoints(evidence, 0.01), 1)
  assert.equal(analysisPoints(evidence, null), null)
  assert.deepEqual(riskDisplay(evidence, '高'), { level: '高', score: null })
})
