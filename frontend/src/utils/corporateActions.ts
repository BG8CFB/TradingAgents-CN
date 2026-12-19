/**
 * A 股公司行动展示共用工具。
 *
 * 公司行动抽样页与验证复盘页共用同一套十进制计算与单位展示规则：
 * 只用十进制字符串做精确运算，避免浮点残差与 8 位硬截断；
 * 送转新增股数仅在已知 CN、类型明确、ratio_from=1 且 ratio_to>1 时换算；
 * 现金仅在 CN 且币种为 CNY 时展示税前人民币，其余保留原始字段。
 */

export interface ParsedDecimal {
  digits: bigint
  scale: number
}

export interface CorporateActionFields {
  action_type?: unknown
  amount?: unknown
  currency?: unknown
  ratio_from?: unknown
  ratio_to?: unknown
}

export interface ComponentActionContext {
  action_type?: unknown
  currency?: unknown
}

export type ShareActionType = 'bonus_issue' | 'capital_transfer'

/** 指数绝对值上限：拒绝会让 BigInt 幂运算失控的超大指数输入 */
export const MAX_DECIMAL_EXPONENT = 100

export const SHARE_ACTION_LABELS: Record<ShareActionType, string> = {
  bonus_issue: '送红股',
  capital_transfer: '转增',
}

const DECIMAL_PATTERN = /^([+-]?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/

/** 解析合法十进制数（含 number 与科学计数法字符串）；非法、非有限或指数超界返回 null */
export function parseDecimal(value: unknown): ParsedDecimal | null {
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return null
  } else if (typeof value !== 'string') {
    return null
  }
  const raw = (typeof value === 'string' ? value : String(value)).trim()
  if (!raw) return null
  const match = DECIMAL_PATTERN.exec(raw)
  if (!match) return null
  const exponent = match[4] === undefined ? 0 : Number(match[4])
  if (!Number.isSafeInteger(exponent) || Math.abs(exponent) > MAX_DECIMAL_EXPONENT) return null
  const fraction = match[3] ?? ''
  let scale = fraction.length - exponent
  let digits = BigInt(match[2] + fraction)
  if (match[1] === '-') digits = -digits
  if (scale < 0) {
    digits *= BigInt(10) ** BigInt(-scale)
    scale = 0
  }
  return { digits, scale }
}

function formatScaled(digits: bigint, scale: number): string {
  if (scale === 0) return digits.toString()
  const negative = digits < BigInt(0)
  const abs = (negative ? -digits : digits).toString().padStart(scale + 1, '0')
  const integer = abs.slice(0, -scale).replace(/^0+(?=\d)/, '')
  const fraction = abs.slice(-scale).replace(/0+$/, '')
  return `${negative ? '-' : ''}${integer}${fraction ? `.${fraction}` : ''}`
}

/** 按十进制精确格式化，去掉多余的尾随零；非法输入返回 fallback */
export function formatDecimal(value: unknown, fallback = '—'): string {
  const parsed = parseDecimal(value)
  if (!parsed) return fallback
  return formatScaled(parsed.digits, parsed.scale)
}

function subtractDecimal(left: ParsedDecimal, right: ParsedDecimal): { digits: bigint; scale: number } {
  const scale = Math.max(left.scale, right.scale)
  const digits = left.digits * BigInt(10) ** BigInt(scale - left.scale)
    - right.digits * BigInt(10) ** BigInt(scale - right.scale)
  return { digits, scale }
}

/** 精确计算 to - from；任一输入非法返回 null */
export function decimalDiff(to: unknown, from: unknown): string | null {
  const a = parseDecimal(to)
  const b = parseDecimal(from)
  if (!a || !b) return null
  const diff = subtractDecimal(a, b)
  return formatScaled(diff.digits, diff.scale)
}

/** 十进制比较：left < right 返回 -1，相等返回 0，大于返回 1；输入非法返回 null */
export function decimalCompare(left: unknown, right: unknown): number | null {
  const a = parseDecimal(left)
  const b = parseDecimal(right)
  if (!a || !b) return null
  const diff = subtractDecimal(a, b).digits
  if (diff < BigInt(0)) return -1
  if (diff > BigInt(0)) return 1
  return 0
}

export function isCnMarket(value: unknown): boolean {
  return typeof value === 'string' && value.trim().toUpperCase() === 'CN'
}

export function isCnyCurrency(value: unknown): boolean {
  return typeof value === 'string' && value.trim().toUpperCase() === 'CNY'
}

export function isShareActionType(value: unknown): value is ShareActionType {
  return value === 'bonus_issue' || value === 'capital_transfer'
}

function hasRawValue(value: unknown): boolean {
  if (value === null || value === undefined) return false
  if (typeof value === 'string') return value.trim() !== ''
  return true
}

function rawAmountText(amount: unknown, currency: unknown): string {
  if (!hasRawValue(amount)) return ''
  const currencyText = typeof currency === 'string' ? currency.trim() : ''
  return `金额 ${formatDecimal(amount, '未提供')}${currencyText ? ` ${currencyText}` : '（单位未标注）'}`
}

function rawRatioText(fields: CorporateActionFields): string {
  const hasFrom = hasRawValue(fields.ratio_from)
  const hasTo = hasRawValue(fields.ratio_to)
  if (!hasFrom && !hasTo) return ''
  const fromText = hasFrom ? formatDecimal(fields.ratio_from, '未提供') : '未提供'
  const toText = hasTo ? formatDecimal(fields.ratio_to, '未提供') : '未提供'
  return `比例 ${fromText} → ${toText}`
}

/** 计算送转每股新增股数；条件不符（非 CN、类型不明、from≠1、to≤1 或输入非法）返回 null */
export function perShareNewShares(fields: CorporateActionFields, market: unknown): string | null {
  if (!isCnMarket(market) || !isShareActionType(fields.action_type)) return null
  if (decimalCompare(fields.ratio_from, 1) !== 0) return null
  if (decimalCompare(fields.ratio_to, 1) !== 1) return null
  return decimalDiff(fields.ratio_to, fields.ratio_from)
}

/** 公司行动主文案：CN 现金展示税前人民币，CN 送转展示每股新增股数，其余保留原始字段 */
export function corporateActionSummary(fields: CorporateActionFields, market: unknown): string {
  const actionType = typeof fields.action_type === 'string' ? fields.action_type.trim() : ''
  if (actionType === 'cash_dividend' && isCnMarket(market) && isCnyCurrency(fields.currency)) {
    return `每股税前 ${formatDecimal(fields.amount, '未提供')} 元（人民币）`
  }
  if (isShareActionType(actionType)) {
    const shares = perShareNewShares({ ...fields, action_type: actionType }, market)
    if (shares !== null) return `每股${SHARE_ACTION_LABELS[actionType]} ${shares} 股`
    return rawRatioText(fields) || rawAmountText(fields.amount, fields.currency) || '未提供'
  }
  if (actionType === 'cash_dividend') {
    return rawAmountText(fields.amount, fields.currency) || '未提供'
  }
  const parts = [rawAmountText(fields.amount, fields.currency), rawRatioText(fields)].filter(Boolean)
  return parts.join('；') || '未提供'
}

/** 分项每股分量文案，与主文案使用同一套市场、币种与送转单位判定 */
export function formatComponentPerShare(
  perShare: unknown,
  action: ComponentActionContext,
  market: unknown,
): string {
  const parsed = parseDecimal(perShare)
  if (!parsed || parsed.digits < BigInt(0)) return '未提供'
  const value = formatScaled(parsed.digits, parsed.scale)
  const actionType = typeof action.action_type === 'string' ? action.action_type.trim() : ''
  const currencyText = typeof action.currency === 'string' ? action.currency.trim() : ''
  if (actionType === 'cash_dividend' && isCnMarket(market) && isCnyCurrency(action.currency)) {
    return `每股税前 ${value} 元（人民币）`
  }
  if (isShareActionType(actionType) && isCnMarket(market)) {
    return `每股${SHARE_ACTION_LABELS[actionType]} ${value} 股`
  }
  return `每股分量 ${value}${currencyText ? ` ${currencyText}` : '（单位未标注）'}`
}
