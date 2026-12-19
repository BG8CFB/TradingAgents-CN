/**
 * 股票代码格式验证工具
 * 支持 A股、美股、港股的代码格式验证
 */

export interface StockValidationResult {
  valid: boolean
  market?: 'A股' | '美股' | '港股'
  message?: string
  normalizedCode?: string
}

/**
 * A股代码的 2 位前缀白名单：覆盖全部A股板块（920xxx 北交所新段含于 '92'）。
 * 与后端 app/utils/stock_validator.py 的 A_SHARE_PREFIXES 是同一份口径，增删时两边同步。
 */
const A_SHARE_PREFIXES = ['60', '68', '00', '30', '43', '83', '87', '92']

type CnExchange = 'SH' | 'SZ' | 'BJ'

/** 交易所标识别名（大小写不敏感）到所属市场的映射 */
const CN_EXCHANGE_ALIASES: Record<string, CnExchange> = {
  SH: 'SH',
  SS: 'SH',
  XSHG: 'SH',
  SZ: 'SZ',
  XSHE: 'SZ',
  BJ: 'BJ',
}

/** A股代码 2 位前缀到所属交易所的映射 */
const CN_PREFIX_EXCHANGE: Record<string, CnExchange> = {
  '60': 'SH',
  '68': 'SH',
  '00': 'SZ',
  '30': 'SZ',
  '43': 'BJ',
  '83': 'BJ',
  '87': 'BJ',
  '92': 'BJ',
}

const CN_PREFIX_RE = /^([A-Z]+)(\d+)$/i
const CN_SUFFIX_RE = /^(\d+)\.([A-Z]+)$/i
const HK_CODE_RE = /^(\d{1,5})(?:\.HK)?$/i
const US_CODE_RE = /^([A-Za-z]{1,5})(?:\.[A-Za-z])?$/

interface ParsedCnCode {
  digits: string
  exchange?: CnExchange
}

/**
 * 解析 A股代码的裸数字与可选交易所标识。
 * 仅接受裸 6 位数字、无分隔前缀（如 SH600519）或带点后缀（如 600519.SH）；
 * 双重标识、内部空白与任意字符混排都返回 null 交给调用方拒绝。
 */
function parseCnCode(code: string): ParsedCnCode | null {
  const prefixMatch = CN_PREFIX_RE.exec(code)
  if (prefixMatch) {
    const exchange = CN_EXCHANGE_ALIASES[prefixMatch[1].toUpperCase()]
    return exchange ? { digits: prefixMatch[2], exchange } : null
  }

  const suffixMatch = CN_SUFFIX_RE.exec(code)
  if (suffixMatch) {
    const exchange = CN_EXCHANGE_ALIASES[suffixMatch[2].toUpperCase()]
    return exchange ? { digits: suffixMatch[1], exchange } : null
  }

  if (/^\d+$/.test(code)) {
    return { digits: code }
  }

  return null
}

/**
 * A股代码格式验证
 * 格式：6位数字，可选合法交易所标识（前缀 SH/SS/XSHG/SZ/XSHE/BJ，或后缀 .SH/.SS/.XSHG/.SZ/.XSHE/.BJ）
 * - 60xxxx: 上海主板（SH/SS/XSHG）
 * - 68xxxx: 科创板（SH/SS/XSHG）
 * - 00xxxx: 深圳主板（SZ/XSHE）
 * - 30xxxx: 创业板（SZ/XSHE）
 * - 43xxxx/83xxxx/87xxxx/920xxx: 北交所（BJ）
 * 交易所标识与代码前缀必须一致；注意：暂不支持 ETF/基金（5 开头，如 510300）的分析
 */
export function validateAStock(code: string): StockValidationResult {
  const trimmedCode = code.trim()
  const parsed = parseCnCode(trimmedCode)

  if (!parsed || !/^\d{6}$/.test(parsed.digits)) {
    return {
      valid: false,
      message: 'A股代码必须是6位数字'
    }
  }

  const prefix2 = parsed.digits.substring(0, 2)

  if (!A_SHARE_PREFIXES.includes(prefix2)) {
    return {
      valid: false,
      message: `A股代码前缀不正确（支持：${A_SHARE_PREFIXES.join('/')}开头；暂不支持ETF/基金等5开头代码）`
    }
  }

  const expectedExchange = CN_PREFIX_EXCHANGE[prefix2]
  if (parsed.exchange && expectedExchange && parsed.exchange !== expectedExchange) {
    return {
      valid: false,
      message: `交易所标识与代码前缀不匹配（${prefix2}开头属于${expectedExchange}）`
    }
  }

  return {
    valid: true,
    market: 'A股',
    normalizedCode: parsed.digits
  }
}

/**
 * 美股代码格式验证
 * 格式：1-5个大写字母，可选点号加单个字母
 * 示例：AAPL, MSFT, GOOGL, TSLA, BRK.B
 * 不做字符清洗，含非法字符的输入直接拒绝
 */
export function validateUSStock(code: string): StockValidationResult {
  const trimmedCode = code.trim()

  if (!US_CODE_RE.test(trimmedCode)) {
    return {
      valid: false,
      message: '美股代码格式不正确（1-5个字母，如：AAPL、BRK.B）'
    }
  }

  return {
    valid: true,
    market: '美股',
    normalizedCode: trimmedCode.toUpperCase()
  }
}

/**
 * 港股代码格式验证
 * 格式：1-5位数字，可选 .HK 后缀（大小写不敏感）
 * 示例：00700（腾讯）、09988（阿里巴巴）、01810（小米）
 * 也支持不带前导0的格式：700、9988、1810；规范化为 5 位补齐前导 0
 */
export function validateHKStock(code: string): StockValidationResult {
  const trimmedCode = code.trim()
  const match = HK_CODE_RE.exec(trimmedCode)

  if (!match) {
    return {
      valid: false,
      message: '港股代码必须是1-5位数字'
    }
  }

  return {
    valid: true,
    market: '港股',
    normalizedCode: match[1].padStart(5, '0')
  }
}

/**
 * 自动识别股票代码格式并验证
 * @param code 股票代码
 * @param marketHint 市场提示（可选），如果提供则优先验证该市场
 */
export function validateStockCode(
  code: string,
  marketHint?: 'A股' | '美股' | '港股'
): StockValidationResult {
  if (!code || !code.trim()) {
    return {
      valid: false,
      message: '请输入股票代码'
    }
  }

  const trimmedCode = code.trim()

  // 如果提供了市场提示，优先验证该市场
  if (marketHint) {
    switch (marketHint) {
      case 'A股':
        return validateAStock(trimmedCode)
      case '美股':
        return validateUSStock(trimmedCode)
      case '港股':
        return validateHKStock(trimmedCode)
    }
  }

  // 先区分港股后缀，其他数字和字母混排仅接受已登记的 A 股交易所标识。
  if (/^\d+\.HK$/i.test(trimmedCode)) return validateHKStock(trimmedCode)
  if (CN_PREFIX_RE.test(trimmedCode) || CN_SUFFIX_RE.test(trimmedCode)) {
    return validateAStock(trimmedCode)
  }

  // 纯数字：6位 -> A股，1-5位 -> 港股
  if (/^\d+$/.test(trimmedCode)) {
    if (trimmedCode.length === 6) {
      return validateAStock(trimmedCode)
    }

    if (trimmedCode.length >= 1 && trimmedCode.length <= 5) {
      return validateHKStock(trimmedCode)
    }

    return {
      valid: false,
      message: '数字代码长度不正确（A股6位，港股1-5位）'
    }
  }

  // 包含字母 -> 美股
  if (/[A-Za-z]/.test(trimmedCode)) {
    return validateUSStock(trimmedCode)
  }

  return {
    valid: false,
    message: '无法识别的股票代码格式'
  }
}

/**
 * 获取股票代码格式说明
 */
export function getStockCodeFormatHelp(market: 'A股' | '美股' | '港股'): string {
  switch (market) {
    case 'A股':
      return '6位数字，如：000001（平安银行）、600519（贵州茅台）'
    case '美股':
      return '1-5个字母，如：AAPL（苹果）、TSLA（特斯拉）'
    case '港股':
      return '1-5位数字，如：700（腾讯）、9988（阿里巴巴）'
    default:
      return ''
  }
}

/**
 * 格式化股票代码显示
 * @param code 原始代码
 * @param market 市场类型
 */
export function formatStockCode(code: string, market: 'A股' | '美股' | '港股'): string {
  const validation = validateStockCode(code, market)
  return validation.normalizedCode || code
}

/** 按换行拆分批量文本，兼容 CRLF / LF / CR */
function splitLines(input: string): string[] {
  return input.split(/\r\n|\n|\r/)
}

/** 校验并返回规范代码；无效返回 null */
function normalizeCode(code: string): string | null {
  const validation = validateStockCode(code)
  return validation.valid && validation.normalizedCode ? validation.normalizedCode : null
}

/**
 * 解析批量股票代码文本。
 * 按换行拆分并过滤空行；有效行规范后按首次出现去重，
 * 无效行保留 trim 后原文并按首次出现去重。
 */
export function parseStockList(input: string): { symbols: string[]; invalid: string[] } {
  const symbols: string[] = []
  const invalid: string[] = []
  const seenSymbols = new Set<string>()
  const seenInvalid = new Set<string>()

  for (const rawLine of splitLines(input)) {
    const line = rawLine.trim()
    if (!line) continue

    const normalized = normalizeCode(line)
    if (normalized) {
      if (!seenSymbols.has(normalized)) {
        seenSymbols.add(normalized)
        symbols.push(normalized)
      }
    } else if (!seenInvalid.has(line)) {
      seenInvalid.add(line)
      invalid.push(line)
    }
  }

  return { symbols, invalid }
}

/**
 * 从批量文本中删除规范结果等于 symbol 的所有行。
 * 其余行原样保留，首尾多余空行会被移除。
 */
export function removeBatchSymbol(input: string, symbol: string): string {
  const target = normalizeCode(symbol.trim())
  const lines = splitLines(input)
  const kept = target ? lines.filter((line) => normalizeCode(line) !== target) : lines

  let start = 0
  let end = kept.length
  while (start < end && !kept[start].trim()) start++
  while (end > start && !kept[end - 1].trim()) end--

  return kept.slice(start, end).join('\n')
}
