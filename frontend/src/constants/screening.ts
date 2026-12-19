import type {
  DataStatusEntry,
  FieldInfo,
  ScreeningConditionNode,
  ScreeningExclusions,
  ScreeningGroupCondition,
  ScreeningHit,
  ScreeningLeafCondition,
  ScreeningLogic,
  StrategyFilter
} from '@/api/screening'

function localDay(day: Date): string {
  return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-')
}

/** 两种筛选入口都禁止选择本地日历的未来日期。服务器按项目时区再次校验。 */
export function isFutureDate(value: Date): boolean {
  return localDay(value) > localDay(new Date())
}

/** null 代表最新截面。严格检查实际日历，拒绝自动进位的 2 月 30 日等日期。 */
export function isValidScreeningDate(value: string | null): boolean {
  if (value === null) return true
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false
  const parsed = new Date(value + 'T00:00:00Z')
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value &&
    value <= localDay(new Date())
}

// 策略选股/每日推荐共享的因子与信号中文映射。
// FACTOR_LABELS 键集与后端 app/data/schema/domains/factor_scores.py 的
// FACTOR_FIELDS 对齐（19 因子），后端增删因子时需同步此表。

export const FACTOR_LABELS: Record<string, string> = {
  // 动量
  ret_5d: '5日涨幅%',
  ret_20d: '20日涨幅%',
  ret_60d: '60日涨幅%',
  dist_to_60d_high: '距60日高点%',
  // 趋势
  bias_ma20: 'MA20乖离率%',
  ma20_slope: 'MA20斜率%',
  macd_golden_days: 'MACD金叉天数',
  // 量能
  turnover_amp: '量能放大倍数',
  consecutive_vol_up_days: '连续放量天数',
  volume_ratio: '量比',
  // 资金
  main_inflow_5d: '5日主力净流入(元)',
  main_inflow_5d_pct: '5日主力净流入占比%',
  // 估值
  pe_ttm_percentile: 'PE历史分位',
  pb_percentile: 'PB历史分位',
  dividend_yield: '股息率%',
  // 质量
  roe: 'ROE%',
  gross_margin: '毛利率%',
  net_profit_yoy: '净利同比%',
  debt_ratio: '资产负债率%'
}

export const OP_LABELS: Record<string, string> = {
  '>': '高于',
  '<': '低于',
  '>=': '不低于',
  '<=': '不高于',
  between: '介于',
  '==': '等于',
  '!=': '不等于'
}

/** 结构化入选信号（后端 strategy/daily 响应的 signal_items） */
export interface SignalItem {
  field: string
  op: string
  value: number | [number, number]
}

const factorLabel = (field: string): string => FACTOR_LABELS[field] || field
const opLabel = (op: string): string => OP_LABELS[op] || op

const formatValue = (value: number | [number, number]): string =>
  Array.isArray(value) ? `${value[0]} ~ ${value[1]}` : String(value)

/** 单条结构化信号 → 中文，如「ROE% 高于 15」「PE历史分位 介于 0 ~ 30」 */
const formatItem = (item: SignalItem): string =>
  `${factorLabel(item.field)} ${opLabel(item.op)} ${formatValue(item.value)}`

/** 英文串 value 段解析：number 或 [a, b]；不匹配返回 null */
const parseRawValue = (s: string): number | [number, number] | null => {
  const range = s.match(/^\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]$/)
  if (range) return [Number(range[1]), Number(range[2])]
  const n = Number(s)
  return Number.isFinite(n) ? n : null
}

/**
 * 单条英文信号串（`field op value`）→ 中文；解析失败原样返回。
 * 兼容旧版后端只返回 signals 英文数组、无 signal_items 的过渡期。
 */
const parseRawSignal = (raw: string): string => {
  // 长操作符在前，避免 `>=` 被 `>` 抢先匹配
  const m = raw.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|between|==|!=|>|<)\s*(.+?)\s*$/)
  if (!m) return raw
  const value = parseRawValue(m[3])
  if (value === null) return raw
  return `${factorLabel(m[1])} ${opLabel(m[2])} ${formatValue(value)}`
}

/**
 * 入选信号中文化：优先消费结构化 signal_items；无 items 时回退
 * 正则解析英文 signals 数组。多条以「；」分隔，均缺失返回空串。
 */
export function formatSignal(items?: SignalItem[] | null, raws?: string[] | null): string {
  if (items && items.length) return items.map(formatItem).join('；')
  if (raws && raws.length) return raws.map(parseRawSignal).join('；')
  return ''
}

/** 组件侧便捷入口，等价 formatSignal（表格/展开行直接调用） */
export function formatSignals(items?: SignalItem[] | null, raws?: string[] | null): string {
  return formatSignal(items, raws)
}

// ─────────────────────────────────────────────────────────────
// 方向七筛选增强：条件构造器、字段元数据、结果解释、导出工具
// ─────────────────────────────────────────────────────────────


export const LOGIC_LABELS: Record<string, string> = {
  AND: '全部满足（且）',
  OR: '任一满足（或）',
  NOT: '全不满足（非）'
}

export const LOGIC_HINTS: Record<string, string> = {
  AND: '组内所有条件都要满足',
  OR: '组内任意一个条件满足即可',
  NOT: '组内条件全部不满足时命中'
}

export const CATEGORY_LABELS: Record<string, string> = {
  basic: '基础信息',
  market_value: '市值',
  financial: '财务指标',
  trading: '交易指标',
  price: '行情价格',
  technical: '技术指标',
  factor: '因子指标',
  other: '其他'
}

export const DATA_DOMAIN_LABELS: Record<string, string> = {
  basic_info: '基础信息',
  daily_indicators: '每日指标',
  market_quotes: '实时行情',
  daily_quotes: '日线行情',
  financial_data: '财务数据',
  factor_scores: '因子评分',
  money_flow: '资金流向'
}

export const FULL_OPERATOR_LABELS: Record<string, string> = {
  ...OP_LABELS,
  in: '属于',
  not_in: '不属于',
  contains: '包含',
  cross_up: '向上穿越',
  cross_down: '向下穿越'
}

export const COMPARE_OPERATORS = ['>', '>=', '<', '<=', '==', '!=']
export const CROSS_OPERATORS = ['cross_up', 'cross_down']
export const ALL_OPERATORS = [
  '>', '>=', '<', '<=', '==', '!=', 'between', 'in', 'not_in', 'contains',
  'cross_up', 'cross_down'
]

export const MAX_CONDITION_DEPTH = 5
export const MAX_CONDITION_LEAVES = 100

// ── 字段与标签 ──────────────────────────────────────────────

export const strategyFieldLabel = (field: string): string => FACTOR_LABELS[field] || field

/** 字段中文名：优先接口元数据，其次因子表，最后原字段名 */
export function fieldLabel(field: string, fields?: Record<string, FieldInfo> | null): string {
  const info = fields?.[field]
  const label = info?.label || info?.display_name
  if (label) return label
  return FACTOR_LABELS[field] || field
}

export function fieldOptionLabel(field: string, fields?: Record<string, FieldInfo> | null): string {
  const info = fields?.[field]
  if (!info) return field
  const label = info.label || info.display_name || field
  const unit = info.unit ? `（${info.unit}）` : ''
  return `${label}${unit} · ${field}`
}

export const operatorLabel = (op: string): string =>
  FULL_OPERATOR_LABELS[op] || OP_LABELS[op] || op

export const domainLabel = (domain: string): string =>
  DATA_DOMAIN_LABELS[domain] || domain

export const styleLabel = (style?: string | null): string => {
  if (style === 'short_term') return '短线'
  if (style === 'balanced') return '均衡'
  if (style === 'value') return '价值'
  return style || '-'
}

export interface FieldOptionGroup {
  key: string
  label: string
  fields: FieldInfo[]
}

/** 按后端 categories 把字段分组（去重、跳过已废弃 code、未归类字段放「其他」） */
export function groupFieldOptions(
  fields: Record<string, FieldInfo> | null | undefined,
  categories: Record<string, string[]> | null | undefined
): FieldOptionGroup[] {
  if (!fields) return []
  const used = new Set<string>()
  const result: FieldOptionGroup[] = []
  for (const [key, names] of Object.entries(categories || {})) {
    const list: FieldInfo[] = []
    for (const name of names || []) {
      if (used.has(name) || name === 'code') continue
      const info = fields[name]
      if (!info) continue
      used.add(name)
      list.push(info)
    }
    if (list.length) {
      result.push({ key, label: CATEGORY_LABELS[key] || key, fields: list })
    }
  }
  const leftover = Object.keys(fields)
    .filter(k => !used.has(k) && k !== 'code')
    .map(k => fields[k])
  if (leftover.length) {
    result.push({ key: 'other', label: CATEGORY_LABELS.other, fields: leftover })
  }
  return result
}

// ── 条件构造器（UI 树）与后端 DSL 互转 ───────────────────────

export interface BuilderLeaf {
  kind: 'leaf'
  field: string
  operator: string
  compare: boolean
  value: unknown
  target_field: string
}

export interface BuilderGroup {
  kind: 'group'
  logic: ScreeningLogic
  children: BuilderNode[]
}

export type BuilderNode = BuilderLeaf | BuilderGroup

export function isBuilderGroup(node: BuilderNode): node is BuilderGroup {
  return node.kind === 'group'
}

export function createBuilderGroup(logic: ScreeningLogic = 'AND'): BuilderGroup {
  return { kind: 'group', logic, children: [] }
}

/** 新建叶子：默认取 close（或首个可用数值字段），后续由字段下拉调整 */
export function createBuilderLeaf(fields?: Record<string, FieldInfo> | null): BuilderLeaf {
  let field = ''
  const keys = fields ? Object.keys(fields).filter(k => k !== 'code') : []
  if (keys.length) {
    field = keys.includes('close') ? 'close' : keys[0]
  }
  const info = field && fields ? fields[field] : null
  const ops = info?.supported_operators?.length ? info.supported_operators : ALL_OPERATORS
  const operator = ops.includes('>') ? '>' : (ops[0] || '>')
  return { kind: 'leaf', field, operator, compare: false, value: null, target_field: '' }
}

export function countBuilderLeaves(node: BuilderNode): number {
  if (!isBuilderGroup(node)) return 1
  return node.children.reduce((sum, c) => sum + countBuilderLeaves(c), 0)
}

/** 校验构造器树；返回首条错误文案，全部合法返回 null（根组为空表示无条件下） */
export function validateBuilder(
  root: BuilderGroup,
  fields?: Record<string, FieldInfo> | null
): string | null {
  let leafCount = 0
  const walk = (node: BuilderNode, groupDepth: number, isRoot: boolean): string | null => {
    if (isBuilderGroup(node)) {
      if (groupDepth > MAX_CONDITION_DEPTH) {
        return `条件组合最多嵌套 ${MAX_CONDITION_DEPTH} 层`
      }
      if (node.children.length === 0) {
        return isRoot ? null : '存在空的组合条件组，请添加子条件或删除该组'
      }
      for (const child of node.children) {
        const err = walk(child, groupDepth + 1, false)
        if (err) return err
      }
      return null
    }
    leafCount += 1
    if (leafCount > MAX_CONDITION_LEAVES) {
      return `条件数量超过上限 ${MAX_CONDITION_LEAVES} 个`
    }
    return validateLeaf(node, fields)
  }
  return walk(root, 1, true)
}

function validateLeaf(leaf: BuilderLeaf, fields?: Record<string, FieldInfo> | null): string | null {
  const name = leaf.field ? fieldLabel(leaf.field, fields) : '条件'
  if (!leaf.field) return '请选择条件字段'
  if (!leaf.operator) return `「${name}」缺少操作符`
  if (leaf.compare || CROSS_OPERATORS.includes(leaf.operator)) {
    if (!COMPARE_OPERATORS.includes(leaf.operator) && !CROSS_OPERATORS.includes(leaf.operator)) {
      return `「${name}」的字段比较仅支持 ${COMPARE_OPERATORS.concat(CROSS_OPERATORS).join(' / ')}`
    }
    if (!leaf.target_field) return `「${name}」的字段比较需要选择目标字段`
    if (leaf.target_field === leaf.field) return `「${name}」的目标字段不能与左侧字段相同`
    return null
  }
  const value = leaf.value
  if (leaf.operator === 'between') {
    if (!Array.isArray(value) || value.length !== 2
      || typeof value[0] !== 'number' || typeof value[1] !== 'number'
      || !Number.isFinite(value[0]) || !Number.isFinite(value[1])) {
      return `「${name}」的 between 需要填写上下限两个数值`
    }
    if (value[0] > value[1]) return `「${name}」的区间下限不能大于上限`
    return null
  }
  if (leaf.operator === 'in' || leaf.operator === 'not_in') {
    if (!Array.isArray(value) || value.length === 0) {
      return `「${name}」需要至少填写一个可选值`
    }
    return null
  }
  if (value === null || value === undefined || value === '') {
    return `「${name}」缺少比较值`
  }
  if (typeof value === 'object') return `「${name}」的比较值格式不正确`
  return null
}

/** 构造器树 → 后端条件 DSL（根组为空返回 null，表示无附加条件） */
export function builderToConditionTree(node: BuilderNode): ScreeningConditionNode | null {
  if (!isBuilderGroup(node)) {
    if (!node.field || !node.operator) return null
    if (node.compare || CROSS_OPERATORS.includes(node.operator)) {
      const leaf: ScreeningLeafCondition = {
        field: node.field,
        operator: node.operator,
        target_field: node.target_field
      }
      return leaf
    }
    const leaf: ScreeningLeafCondition = {
      field: node.field,
      operator: node.operator,
      value: node.value
    }
    return leaf
  }
  const children: ScreeningConditionNode[] = []
  for (const child of node.children) {
    const serialized = builderToConditionTree(child)
    if (serialized) children.push(serialized)
  }
  if (!children.length) return null
  const group: ScreeningGroupCondition = { logic: node.logic, children }
  return group
}

/** 后端条件 DSL / 旧 filters 列表 → 构造器树（供编辑自定义策略回填） */
export function conditionToBuilder(raw: unknown): BuilderGroup {
  const root = convertNode(raw)
  if (root && isBuilderGroup(root)) return root
  const group = createBuilderGroup('AND')
  if (root) group.children.push(root)
  return group
}

function convertNode(raw: unknown): BuilderNode | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const isGroup = obj.type === 'group' || Array.isArray(obj.children)
    || ('logic' in obj && !('field' in obj))
  if (isGroup) {
    const logicRaw = String(obj.logic ?? 'AND').toUpperCase()
    const logic: ScreeningLogic = logicRaw === 'OR' || logicRaw === 'NOT' ? logicRaw : 'AND'
    const group: BuilderGroup = { kind: 'group', logic, children: [] }
    for (const child of (Array.isArray(obj.children) ? obj.children : [])) {
      const converted = convertNode(child)
      if (converted) group.children.push(converted)
    }
    return group
  }
  if (typeof obj.field !== 'string' || !obj.field) return null
  const operator = String(obj.operator ?? obj.op ?? '>')
  const target = String(obj.target_field ?? obj.right_field ?? '')
  const compare = !!target || CROSS_OPERATORS.includes(operator)
  let value = obj.value
  if (operator === 'between' && Array.isArray(value)) {
    value = [value[0], value[1]]
  } else if ((operator === 'in' || operator === 'not_in') && Array.isArray(value)) {
    value = [...value]
  }
  return {
    kind: 'leaf',
    field: obj.field,
    operator,
    compare,
    value: compare ? null : (value ?? null),
    target_field: target
  }
}

// ── 结果解释与条件摘要 ──────────────────────────────────────

const formatScalar = (value: unknown): string => {
  if (value === null || value === undefined) return '-'
  if (Array.isArray(value)) {
    return value.map(v => (v === null || v === undefined ? '-' : String(v))).join(', ')
  }
  if (typeof value === 'object') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)))
  }
  return String(value)
}

/** 单条命中解释 → 中文，如「收盘价 高于 10（实际 12.5）」 */
export function formatHitText(
  hit: ScreeningHit,
  fields?: Record<string, FieldInfo> | null
): string {
  const left = `${fieldLabel(hit.field, fields)} ${operatorLabel(hit.operator)}`
  if (hit.target_field) {
    const right = fieldLabel(hit.target_field, fields)
    return `${left} ${right}（实际 ${formatScalar(hit.actual)} vs ${formatScalar(hit.actual_target)}）`
  }
  return `${left} ${formatScalar(hit.value)}（实际 ${formatScalar(hit.actual)}）`
}

export function formatHits(
  hits: ScreeningHit[] | null | undefined,
  fields?: Record<string, FieldInfo> | null
): string[] {
  return (hits || []).map(h => formatHitText(h, fields))
}

/** 条件叶子（后端 DSL 节点或策略 filters）→ 中文简写 */
export function describeConditionNode(
  node: unknown,
  fields?: Record<string, FieldInfo> | null
): string {
  if (!node || typeof node !== 'object') return ''
  const obj = node as Record<string, unknown>
  const isGroup = obj.type === 'group' || Array.isArray(obj.children)
    || ('logic' in obj && !('field' in obj))
  if (isGroup) {
    const logic = String(obj.logic ?? 'AND').toUpperCase()
    const parts = (Array.isArray(obj.children) ? obj.children : [])
      .map(c => describeConditionNode(c, fields))
      .filter(Boolean)
    if (!parts.length) return ''
    if (logic === 'OR') return `(${parts.join(' 或 ')})`
    if (logic === 'NOT') return `非(${parts.join(' 且 ')})`
    return `(${parts.join(' 且 ')})`
  }
  const field = String(obj.field ?? '')
  if (!field) return ''
  const operator = String(obj.operator ?? obj.op ?? '')
  const label = fieldLabel(field, fields)
  const target = obj.target_field ?? obj.right_field
  if (target) {
    return `${label} ${operatorLabel(operator)} ${fieldLabel(String(target), fields)}`
  }
  return `${label} ${operatorLabel(operator)} ${formatScalar(obj.value)}`
}

export function formatStrategyFilters(
  filters: StrategyFilter[] | null | undefined,
  fields?: Record<string, FieldInfo> | null
): string {
  return (filters || [])
    .map(f => {
      const label = fieldLabel(f.field, fields)
      if (f.target_field) {
        return `${label} ${operatorLabel(f.op || f.operator || '')} ${fieldLabel(f.target_field, fields)}`
      }
      return `${label} ${operatorLabel(f.op || f.operator || '')} ${formatScalar(f.value)}`
    })
    .join('；')
}

// ── 下载与导出（CSV 带 BOM 防 Excel 乱码）──────────────────

export function formatDateTime(value?: string | null): string {
  if (!value) return '-'
  return String(value).replace('T', ' ').slice(0, 19)
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(url)
}

export function ensureCsvBom(text: string): string {
  return text.startsWith('\uFEFF') ? text : `\uFEFF${text}`
}

export function downloadCsvText(text: string, filename: string): void {
  const blob = new Blob([ensureCsvBom(text)], { type: 'text/csv;charset=utf-8' })
  triggerBlobDownload(blob, filename)
}

/** 后端 CSV 文件流补 BOM 后触发下载 */
export async function downloadCsvBlob(blob: Blob, filename: string): Promise<void> {
  const text = await blob.text()
  downloadCsvText(text, filename)
}

export function downloadJsonFile(data: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(data, null, 2)], {
    type: 'application/json;charset=utf-8'
  })
  triggerBlobDownload(blob, filename)
}

const EXPORT_META_COLUMNS = ['run_id', 'created_at', 'conditions_summary', 'strategy_id', 'total', 'date', 'as_of']
const EXPORT_PREFERRED_COLUMNS = [
  'symbol', 'code', 'name', 'industry', 'score', 'close', 'pct_chg',
  'amount', 'total_mv', 'pe', 'pb', 'pe_ttm', 'roe', 'hits', 'missing_fields'
]

function csvCell(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function csvEscape(cell: string): string {
  if (/[",\n\r]/.test(cell)) return `"${cell.replace(/"/g, '""')}"`
  return cell
}

/** 前端回退生成 CSV（与后端导出列口径一致：元信息列 + 结果明细列并集） */
export function buildScreeningCsv(
  meta: Record<string, unknown>,
  items: Array<Record<string, unknown>>
): string {
  const itemKeys: string[] = []
  for (const item of items) {
    for (const key of Object.keys(item)) {
      if (!EXPORT_META_COLUMNS.includes(key) && !itemKeys.includes(key)) itemKeys.push(key)
    }
  }
  const orderedKeys = EXPORT_PREFERRED_COLUMNS.filter(k => itemKeys.includes(k))
    .concat(itemKeys.filter(k => !EXPORT_PREFERRED_COLUMNS.includes(k)))
  const columns = EXPORT_META_COLUMNS.concat(orderedKeys)
  const lines = [columns.map(csvEscape).join(',')]
  const metaRow = EXPORT_META_COLUMNS.map(c => csvCell(meta[c]))
  if (!items.length) {
    lines.push(metaRow.map(csvEscape).join(','))
  } else {
    for (const item of items) {
      const row = metaRow.concat(orderedKeys.map(k => csvCell(item[k])))
      lines.push(row.map(csvEscape).join(','))
    }
  }
  return lines.join('\n') + '\n'
}

export interface ResultExportMeta {
  date?: string | null
  market?: string | null
  adj?: string | null
  score_style?: string | null
  run_id?: string | null
  kind?: string
  strategy_id?: string | null
  strategy_name?: string | null
  created_at?: string
  conditions?: unknown
  conditions_summary?: string
  order_by?: unknown
  universe?: unknown
  rule_flags?: unknown
  exclusions?: ScreeningExclusions | null
  data_status?: DataStatusEntry[]
  total?: number
  as_of?: string | null
}

export function buildScreeningExportPayload(
  meta: ResultExportMeta,
  items: Array<Record<string, unknown>>
): Record<string, unknown> {
  return {
    run_id: meta.run_id ?? null,
    kind: meta.kind ?? 'screen',
    strategy_id: meta.strategy_id ?? null,
    strategy_name: meta.strategy_name ?? null,
    created_at: meta.created_at ?? new Date().toISOString(),
    conditions: meta.conditions ?? null,
    conditions_summary: meta.conditions_summary ?? '',
    order_by: meta.order_by ?? [],
    universe: meta.universe ?? null,
    rule_flags: meta.rule_flags ?? {},
    exclusions: meta.exclusions ?? null,
    data_status: meta.data_status ?? [],
    total: meta.total ?? items.length,
    as_of: meta.as_of ?? null,
    date: meta.date ?? null,
    market: meta.market ?? null,
    adj: meta.adj ?? null,
    score_style: meta.score_style ?? null,
    items
  }
}
