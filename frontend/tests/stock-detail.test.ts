import assert from 'node:assert/strict'
import test from 'node:test'
import {
  compactTradeValue, marketSyncDetails, quoteDetails, stockValue, valuationDetails
} from '../src/utils/stockDetail.ts'

test('价格和换手率可以来自不同数据域及供应商，零值保留', () => {
  const quote = quoteDetails({
    symbol: '000001', price: 10, trade_date: '2024-01-04', price_source: 'daily_quotes',
    data_source: 'baostock', turnover_rate: 0, turnover_rate_source: 'daily_indicators',
    turnover_rate_data_source: 'tushare', updated_at: '2024-01-05T03:20:00Z'
  })
  assert.equal(quote.priceSource, '日线 · baostock')
  assert.equal(quote.turnoverSource, '日指标 · tushare')
  assert.equal(quote.tradeDate, '2024-01-04')
  assert.equal(quote.quoteTime, null)
  assert.equal(quote.storedAt, '2024-01-05T03:20:00Z')
  assert.equal(stockValue(0, '%'), '0.00%')
  assert.equal(compactTradeValue(0, '股'), '0股')
  assert.equal(compactTradeValue(120000000, '元'), '1.20亿元')
})

test('无交易日的快照不从其他时间推算日期，缺失字段不显示成零', () => {
  const quote = quoteDetails({
    symbol: '000001', price: 0, price_source: 'market_quotes', data_source: 'akshare',
    last_updated: '2024-01-04T15:00:00+08:00', updated_at: '2024-01-04T15:01:00+08:00'
  })
  assert.equal(quote.priceSource, '行情快照 · akshare')
  assert.equal(quote.tradeDate, '--')
  assert.equal(quote.quoteTime, '2024-01-04T15:00:00+08:00')
  assert.equal(quote.turnoverSource, '--')
  const missingPrice = quoteDetails({ symbol: '000001', data_source: 'basic_only', updated_at: '2024-01-05' })
  assert.equal(missingPrice.priceSource, '--')
  assert.equal(missingPrice.storedAt, null)
  for (const value of [null, undefined, Infinity, NaN]) {
    assert.equal(stockValue(value), '--')
    assert.equal(compactTradeValue(value, '元'), '--')
  }
})

test('交易日仅保留有效日期，时刻和入库时间不互相代填', () => {
  const quote = quoteDetails({
    symbol: '000001', price: 11, trade_date: '20240104', last_updated: '2024-01-04T07:00:00+00:00'
  })
  assert.equal(quote.tradeDate, '2024-01-04')
  assert.equal(quote.quoteTime, '2024-01-04T07:00:00+00:00')
  assert.equal(quote.storedAt, null)
  assert.equal(quoteDetails({ symbol: '000001', trade_date: '2024-02-31' }).tradeDate, '--')
  assert.equal(marketSyncDetails().label, '结果未知')
})

test('日指标使用指标自身的交易日和来源，市值已是亿元，不重复换算', () => {
  const daily = valuationDetails({
    symbol: '000001', pe_source: 'daily_indicators', indicator_trade_date: '2024-01-03',
    indicator_data_source: 'akshare', data_source: 'baostock', updated_at: '2024-01-10',
    pe_ttm: 0, pe: 5, ps: 1.1, total_mv: 123.46, circ_mv: 0
  })
  assert.equal(daily.tradeDate, '2024-01-03')
  assert.equal(daily.source, '日指标 · akshare')
  assert.equal(daily.total, '123.46亿元')
  assert.equal(daily.circulating, '0.00亿元')
  assert.equal(daily.pe, '0.00')
  assert.equal(daily.peLabel, 'PE (TTM)')
  assert.equal(daily.psLabel, 'PS')
  const basic = valuationDetails({
    symbol: '000001', pe_source: 'basic_info', data_source: 'legacy', updated_at: '2024-01-05',
    pe_updated_at: '2024-01-04', pe: 9, total_mv: null
  })
  assert.equal(basic.source, '基础资料 · legacy')
  assert.equal(basic.tradeDate, '--')
  assert.equal(basic.total, '--')
  assert.equal(basic.peLabel, 'PE')
  assert.equal(valuationDetails({ symbol: '000001', pe_source: 'daily_indicators', data_source: 'basic' }).source, '日指标 · --')
})

test('运行中、跳过、未知、无记录均不能借用上一次全市场同步的来源、时间或数量', () => {
  for (const [status, label] of [
    ['running', '同步中'], ['skipped', '已跳过'], ['never', '暂无记录'], ['unknown', '结果未知']
  ] as const) {
    const state = marketSyncDetails({
      status, last_sync_time: '2024-01-05 15:00:00', data_source: 'akshare', records_count: 12,
      interval_seconds: null
    })
    assert.equal(state.label, label)
    assert.equal(state.completed, false)
    assert.equal(state.time, null)
    assert.equal(state.source, '--')
    assert.equal(state.count, '--')
    assert.equal(state.interval, null)
  }
})

test('全市场结果区分成功、部分成功和失败，保留零写入，精确呈现已启用的间隔', () => {
  const state = marketSyncDetails({
    status: 'partial', records_count: 0, data_source: 'tushare', interval_seconds: 90,
    last_sync_time_iso: '2024-01-05T15:00:00+08:00', error_message: '行情仅部分同步'
  })
  assert.equal(state.label, '部分成功')
  assert.equal(state.count, '0 条')
  assert.equal(state.source, 'tushare')
  assert.equal(state.time, '2024-01-05T15:00:00+08:00')
  assert.equal(state.interval, '90 秒')
  assert.equal(state.reason, '行情仅部分同步')
  assert.equal(marketSyncDetails({ status: 'failed', interval_seconds: 0 }).interval, null)
  assert.equal(marketSyncDetails({ status: 'failed' }).label, '同步失败')
  assert.equal(marketSyncDetails({ status: 'success' }).label, '同步成功')
  assert.equal(marketSyncDetails({ status: 'running', interval_seconds: 120 }).interval, '2 分钟')
})
