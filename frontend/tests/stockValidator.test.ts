import test from 'node:test'
import assert from 'node:assert/strict'
import {
  getStockCodeFormatHelp,
  parseStockList,
  removeBatchSymbol,
  validateAStock,
  validateHKStock,
  validateStockCode,
  validateUSStock,
} from '../src/utils/stockValidator.ts'

test('A股六位数字与后缀白名单', () => {
  for (const code of ['000001', '600519', '688981', '300750', '920001', '430047', '870357', '830799']) {
    const result = validateAStock(code)
    assert.equal(result.valid, true, code)
    assert.equal(result.market, 'A股')
    assert.equal(result.normalizedCode, code)
  }

  for (const code of ['510300', '588000', '520000']) {
    const result = validateAStock(code)
    assert.equal(result.valid, false, code)
    assert.match(result.message ?? '', /ETF/)
  }

  for (const code of ['60051', '6005190', '600519abc']) {
    assert.equal(validateAStock(code).valid, false, code)
  }
})

test('A股合法交易所前后缀', () => {
  const cases: Array<[string, string]> = [
    ['SH600519', '600519'],
    ['sh600519', '600519'],
    ['SS600519', '600519'],
    ['XSHG688981', '688981'],
    ['600519.SH', '600519'],
    ['688981.xshg', '688981'],
    ['600519.SS', '600519'],
    ['SZ000001', '000001'],
    ['sz300750', '300750'],
    ['XSHE300750', '300750'],
    ['000001.SZ', '000001'],
    ['300750.xshe', '300750'],
    ['BJ430047', '430047'],
    ['bj830799', '830799'],
    ['870357.BJ', '870357'],
    ['920001.bj', '920001'],
  ]

  for (const [input, expected] of cases) {
    const result = validateAStock(input)
    assert.equal(result.valid, true, input)
    assert.equal(result.normalizedCode, expected, input)
  }
})

test('A股拒绝交易所错配、双重标识、内部空格与字符混排', () => {
  const rejected = [
    '600519.SZ',
    '000001.SH',
    'SH000001',
    'SZ600519',
    '300750.SH',
    'XSHE600519',
    '430047.SH',
    'BJ000001',
    'SH600519.SH',
    'SH600519.SH.SH',
    '600519.SH.SH',
    'SHSH600519',
    'SH600519SH',
    '600519SH',
    '600 519',
    '600519 .SH',
    'SH 600519',
    '600519\t.SH',
    '600519-SH',
    'SH600519!',
    '6O0519',
    '600519.SHX',
  ]

  for (const code of rejected) {
    assert.equal(validateAStock(code).valid, false, code)
    assert.equal(validateStockCode(code).valid, false, `auto: ${code}`)
  }
})

test('港股 1-5 位数字与可选 .HK，规范为 5 位', () => {
  const cases: Array<[string, string]> = [
    ['5', '00005'],
    ['00005', '00005'],
    ['0700', '00700'],
    ['700', '00700'],
    ['00700', '00700'],
    ['700.HK', '00700'],
    ['0700.hk', '00700'],
    ['0700.HK', '00700'],
    ['9988.HK', '09988'],
    ['1810', '01810'],
  ]

  for (const [input, expected] of cases) {
    const result = validateHKStock(input)
    assert.equal(result.valid, true, input)
    assert.equal(result.market, '港股')
    assert.equal(result.normalizedCode, expected, input)
  }

  for (const input of ['123456', '123456.HK', 'HK0700', '0700.HKX', '.HK', '0700.HK.HK', '0700 HK', '0700!', '0700.A']) {
    assert.equal(validateHKStock(input).valid, false, input)
    assert.equal(validateStockCode(input).valid, false, `auto: ${input}`)
  }
})

test('美股 1-5 字母加可选点和单字母，BRK.B 正常且不误删非法字符', () => {
  const cases: Array<[string, string]> = [
    ['AAPL', 'AAPL'],
    ['MSFT', 'MSFT'],
    ['TSLA', 'TSLA'],
    ['BRK.B', 'BRK.B'],
    ['A', 'A'],
    ['aapl', 'AAPL'],
    ['brk.b', 'BRK.B'],
  ]

  for (const [input, expected] of cases) {
    const result = validateUSStock(input)
    assert.equal(result.valid, true, input)
    assert.equal(result.market, '美股')
    assert.equal(result.normalizedCode, expected, input)
  }

  for (const input of ['ABCDEF', 'BRK.BB', 'BRK.', '.B', 'BRK..B', 'AAPL!', 'AA PL', 'A1', 'BRK-B', 'BRK.B.US', 'A.B.C']) {
    assert.equal(validateUSStock(input).valid, false, input)
    assert.equal(validateStockCode(input).valid, false, `auto: ${input}`)
  }
})

test('三位纯数字自动识别为港股，明确选择美股时拒绝', () => {
  assert.equal(validateUSStock('123').valid, false)
  assert.equal(validateStockCode('123', '美股').valid, false)
  assert.deepEqual(validateStockCode('123'), { valid: true, market: '港股', normalizedCode: '00123' })
})

test('marketHint 与交易所标识不混用', () => {
  assert.deepEqual(validateStockCode('600519', 'A股'), {
    valid: true,
    market: 'A股',
    normalizedCode: '600519',
  })
  assert.equal(validateStockCode('600519.SH', 'A股').valid, true)
  assert.equal(validateStockCode('600519', '港股').valid, false)
  assert.equal(validateStockCode('600519.HK', '港股').valid, false)
  assert.equal(validateStockCode('0700', '港股').valid, true)
  assert.equal(validateStockCode('0700.HK', '港股').normalizedCode, '00700')
  assert.equal(validateStockCode('AAPL', '美股').valid, true)
  assert.equal(validateStockCode('BRK.B', '美股').normalizedCode, 'BRK.B')
  assert.equal(validateStockCode('BRK.B', 'A股').valid, false)
  assert.equal(validateStockCode('600519', '美股').valid, false)
  assert.equal(validateStockCode('AAPL', 'A股').valid, false)
  assert.equal(validateStockCode('0700', 'A股').valid, false)
  assert.equal(validateStockCode('SH600519', '美股').valid, false)
  assert.equal(validateStockCode('0700.HK', 'A股').valid, false)
  assert.equal(validateStockCode('600519.SZ', 'A股').valid, false)
})

test('validateStockCode 自动识别与空输入', () => {
  assert.equal(validateStockCode('600519.SH').normalizedCode, '600519')
  assert.equal(validateStockCode('SZ000001').normalizedCode, '000001')
  assert.equal(validateStockCode('BRK.B').normalizedCode, 'BRK.B')
  assert.equal(validateStockCode('0700.hk').normalizedCode, '00700')

  assert.equal(validateStockCode('').valid, false)
  assert.equal(validateStockCode('   ').valid, false)
  assert.equal(validateStockCode('600519').valid, true)
  assert.equal(validateStockCode('12345678').valid, false)
  assert.equal(validateStockCode('---').valid, false)
})

test('parseStockList 换行拆分、规范化去重、无效行原文保留', () => {
  const input = [
    '',
    '  600519  ',
    '600519.SH',
    'sh600519',
    '600519.SZ',
    '0700.HK',
    '700',
    'aapl',
    'AAPL',
    'BRK.B',
    '  bad input  ',
    'bad input',
    '   ',
    '600 519',
  ].join('\r\n')

  assert.deepEqual(parseStockList(input), {
    symbols: ['600519', '00700', 'AAPL', 'BRK.B'],
    invalid: ['600519.SZ', 'bad input', '600 519'],
  })

  assert.deepEqual(parseStockList(' \n\t\r\n'), { symbols: [], invalid: [] })
  assert.deepEqual(parseStockList('AAPL!\nBRK.B\n600519abc'), {
    symbols: ['BRK.B'],
    invalid: ['AAPL!', '600519abc'],
  })
})

test('removeBatchSymbol 删除所有规范结果相同的行，保留其他行与非法字符', () => {
  const input = '\n600519\n  SH600519  \n000001\n600519.SZ\n600519!\n700.HK\n0700\r\n00700\n\n'

  assert.equal(
    removeBatchSymbol(input, '600519.SH'),
    '000001\n600519.SZ\n600519!\n700.HK\n0700\n00700',
  )

  assert.equal(
    removeBatchSymbol('000001\n\n600519\n300750', '600519'),
    '000001\n\n300750',
  )

  assert.equal(
    removeBatchSymbol('700.HK\n0700\n00700\n600519', '0700'),
    '600519',
  )

  assert.equal(removeBatchSymbol('\n600519.SH\nSH600519\n\n', '600519'), '')
  assert.equal(removeBatchSymbol('600519\n000001', 'not-a-code'), '600519\n000001')
  assert.equal(removeBatchSymbol(' 000001 \n600519', '600519'), ' 000001 ')
  assert.equal(removeBatchSymbol('', '600519'), '')
})

test('既有帮助 API 保持可用', () => {
  assert.match(getStockCodeFormatHelp('A股'), /000001/)
  assert.match(getStockCodeFormatHelp('港股'), /700/)
})
