import test from 'node:test'
import assert from 'node:assert/strict'
import {
  buildScreeningCsv,
  buildScreeningExportPayload,
  isFutureDate,
  isValidScreeningDate,
} from '../src/constants/screening.ts'

test('筛选日期只接受已经发生的有效日期或最新截面', () => {
  assert.equal(isValidScreeningDate(null), true)
  assert.equal(isValidScreeningDate('2024-02-29'), true)
  for (const day of ['', '2024-2-1', '20240229', '2023-02-29', '2024-04-31', '0000-02-01', '9999-12-31']) {
    assert.equal(isValidScreeningDate(day), false, day)
  }
  assert.equal(isFutureDate(new Date(9999, 11, 31)), true)
  assert.equal(isFutureDate(new Date(2020, 0, 1)), false)
})

test('本地导出保留请求日与实际因子日，空结果和同名字段不改变列顺序', () => {
  const meta = {
    date: '2024-02-25', as_of: '2024-02-23', adj: 'none',
    score_style: 'short_term', market: 'CN', total: 1,
  }
  const items = [{ symbol: '000001', date: '2024-02-22' }]
  const exported = buildScreeningExportPayload(meta, items)
  for (const [key, value] of Object.entries(meta)) assert.equal(exported[key], value)
  for (const rows of [items, []]) {
    const [header, single] = buildScreeningCsv(meta, rows).split('\n')
    assert.equal(header, 'run_id,created_at,conditions_summary,strategy_id,total,date,as_of' + (rows.length ? ',symbol' : ''))
    assert.deepEqual(single.split(',').slice(5, 7), [meta.date, meta.as_of])
  }
})
