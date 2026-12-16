/**
 * 市场枚举统一映射（方向二 bug #12）：中文名、英文代码、交易所别名 → 规范市场代码/展示名。
 * 展示统一用 A股/港股/美股；接口层按各自契约传 CN/HK/US 或中文名（经 toAnalysisMarket 转换）。
 */
export type MarketCode = 'CN' | 'HK' | 'US'

export const MARKET_LABELS: Record<MarketCode, string> = {
  CN: 'A股',
  HK: '港股',
  US: '美股'
}

const ALIASES: Record<string, MarketCode> = {
  CN: 'CN',
  A股: 'CN',
  中国: 'CN',
  沪深: 'CN',
  沪市: 'CN',
  深市: 'CN',
  上海: 'CN',
  深圳: 'CN',
  上交所: 'CN',
  深交所: 'CN',
  北交所: 'CN',
  主板: 'CN',
  创业板: 'CN',
  科创板: 'CN',
  中小板: 'CN',
  SH: 'CN',
  SZ: 'CN',
  BJ: 'CN',
  SSE: 'CN',
  SZSE: 'CN',
  BSE: 'CN',
  HK: 'HK',
  港股: 'HK',
  香港: 'HK',
  港交所: 'HK',
  HKEX: 'HK',
  US: 'US',
  美股: 'US',
  美国: 'US',
  纳斯达克: 'US',
  纽交所: 'US',
  NASDAQ: 'US',
  NYSE: 'US',
  AMEX: 'US',
  // 数据层小写市场码
  cn: 'CN',
  hk: 'HK',
  us: 'US'
}

/** 任意市场写法 → 规范代码；无法识别返回 null */
export function normalizeMarketCode(input: unknown): MarketCode | null {
  const raw = String(input ?? '').trim()
  if (!raw) return null
  return ALIASES[raw] ?? ALIASES[raw.toUpperCase()] ?? null
}

/** 任意市场写法 → 中文展示名（A股/港股/美股）；无法识别原样返回 */
export function marketLabel(input: unknown): string {
  const code = normalizeMarketCode(input)
  if (code) return MARKET_LABELS[code]
  const raw = String(input ?? '').trim()
  return raw || '—'
}

/** 规范代码 → 分析模块/收藏模块使用的中文市场名 */
export function marketToChinese(input: unknown): string {
  const code = normalizeMarketCode(input)
  return code ? MARKET_LABELS[code] : String(input ?? '')
}
