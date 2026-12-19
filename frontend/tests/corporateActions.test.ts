import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MAX_DECIMAL_EXPONENT,
  corporateActionSummary,
  decimalCompare,
  decimalDiff,
  formatComponentPerShare,
  formatDecimal,
  parseDecimal,
  perShareNewShares,
} from '../src/utils/corporateActions.ts'

test('现金：仅 CN 且 CNY 展示税前人民币，其余显示原始字段', () => {
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: 0.5, currency: 'CNY' }, 'CN'),
    '每股税前 0.5 元（人民币）',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: 0.5, currency: 'cny' }, 'CN'),
    '每股税前 0.5 元（人民币）',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: 0.5, currency: 'USD' }, 'CN'),
    '金额 0.5 USD',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: 0.5 }, 'CN'),
    '金额 0.5（单位未标注）',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: 0.5, currency: 'CNY' }, 'HK'),
    '金额 0.5 CNY',
  )
  assert.equal(
    formatComponentPerShare(0.5, { action_type: 'cash_dividend', currency: 'CNY' }, 'CN'),
    '每股税前 0.5 元（人民币）',
  )
  assert.equal(
    formatComponentPerShare(0.5, { action_type: 'cash_dividend', currency: 'USD' }, 'HK'),
    '每股分量 0.5 USD',
  )
})

test('送转：CN、类型明确、from=1、to>1 时换算每股新增股数', () => {
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1.5 }, 'CN'),
    '0.5',
  )
  assert.equal(
    corporateActionSummary(
      { action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1.5 },
      'CN',
    ),
    '每股送红股 0.5 股',
  )
  assert.equal(
    corporateActionSummary(
      { action_type: 'capital_transfer', ratio_from: 1, ratio_to: 1.25 },
      'CN',
    ),
    '每股转增 0.25 股',
  )
  assert.equal(
    formatComponentPerShare(
      0.5,
      { action_type: 'bonus_issue', currency: null },
      'CN',
    ),
    '每股送红股 0.5 股',
  )
  assert.equal(
    formatComponentPerShare(
      0.25,
      { action_type: 'capital_transfer', currency: null },
      'CN',
    ),
    '每股转增 0.25 股',
  )
})

test('送转条件不符：非 CN、类型不明、from≠1、to≤1、缺字段或非法输入不换算', () => {
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1.5 }, 'HK'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1.5 }, null),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'cash_dividend', ratio_from: 1, ratio_to: 1.5 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'unknown', ratio_from: 1, ratio_to: 1.5 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1.1, ratio_to: 1.5 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_to: 1.5 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 0.5 }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 'abc' }, 'CN'),
    null,
  )
  assert.equal(
    corporateActionSummary({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: 1.5 }, 'HK'),
    '比例 1 → 1.5',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'bonus_issue', ratio_from: 1.1, ratio_to: 1.5 }, 'CN'),
    '比例 1.1 → 1.5',
  )
  assert.equal(
    corporateActionSummary({ action_type: 'bonus_issue' }, 'CN'),
    '未提供',
  )
  assert.equal(
    formatComponentPerShare(0.5, { action_type: 'bonus_issue', currency: null }, 'HK'),
    '每股分量 0.5（单位未标注）',
  )
  assert.equal(
    formatComponentPerShare(0.5, { action_type: 'unknown', currency: 'CNY' }, 'CN'),
    '每股分量 0.5 CNY',
  )
})

test('大小数：精确十进制运算无浮点残差、不截断 8 位', () => {
  assert.equal(decimalDiff(1.3, 1), '0.3')
  assert.equal(decimalDiff(1.2, 1), '0.2')
  assert.equal(decimalDiff('100000000000000000001', '1'), '100000000000000000000')
  assert.equal(decimalDiff('1.000000000000000001', '1'), '0.000000000000000001')
  assert.equal(
    perShareNewShares(
      { action_type: 'bonus_issue', ratio_from: '1', ratio_to: '1.000000000000000001' },
      'CN',
    ),
    '0.000000000000000001',
  )
  assert.equal(formatDecimal('9007199254740993'), '9007199254740993')
  assert.equal(formatDecimal('0.000000001'), '0.000000001')
  assert.equal(
    formatComponentPerShare('1.000000000000000001', { action_type: 'bonus_issue' }, 'CN'),
    '每股送红股 1.000000000000000001 股',
  )
})

test('科学计数法：支持合法指数并精确换算', () => {
  assert.equal(decimalDiff('1.5e2', '1e2'), '50')
  assert.equal(decimalDiff('1e-7', 0), '0.0000001')
  assert.equal(formatDecimal('1.23e-5'), '0.0000123')
  assert.equal(formatDecimal(1e21), '1000000000000000000000')
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: '1e0', ratio_to: '1.5e0' }, 'CN'),
    '0.5',
  )
  assert.equal(decimalCompare('1.5e1', '15'), 0)
})

test('非有限、非法与超大指数输入被拒绝', () => {
  for (const bad of [Infinity, -Infinity, NaN, null, undefined, '', 'abc', '1e', '1.2.3', '1e101', '1e-101', '1e1000000000']) {
    assert.equal(parseDecimal(bad), null, String(bad))
    assert.equal(decimalDiff(bad, 1), null, String(bad))
  }
  assert.equal(parseDecimal(`1e${MAX_DECIMAL_EXPONENT}`) !== null, true)
  assert.equal(parseDecimal(`1e${MAX_DECIMAL_EXPONENT + 1}`), null)
  assert.equal(formatDecimal(Infinity), '—')
  assert.equal(formatDecimal(NaN, '未提供'), '未提供')
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: Infinity }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: NaN }, 'CN'),
    null,
  )
  assert.equal(
    perShareNewShares({ action_type: 'bonus_issue', ratio_from: 1, ratio_to: '1e100000' }, 'CN'),
    null,
  )
  assert.equal(formatComponentPerShare(NaN, { action_type: 'cash_dividend', currency: 'CNY' }, 'CN'), '未提供')
  assert.equal(formatComponentPerShare(-1, { action_type: 'bonus_issue' }, 'CN'), '未提供')
  assert.equal(
    corporateActionSummary({ action_type: 'cash_dividend', amount: Infinity, currency: 'CNY' }, 'CN'),
    '每股税前 未提供 元（人民币）',
  )
})
