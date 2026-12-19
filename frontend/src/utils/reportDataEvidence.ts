/**
 * 分析报告中本地数据证据快照的解析、合并与展示纯函数。
 *
 * 契约对齐 app/engine/orchestrator/data_evidence.py 与服务端附加字段：
 * `structured_summary.data_evidence` 为数组，每项含 ref / tool_id / label / symbol /
 * as_of / sha256 / excerpt，以及服务端附加的 report_key 与 cited。
 * - 只有 ref 形如 D + 8 位小写十六进制且 sha256 为 64 位小写十六进制的条目才保留；
 * - 同一 ref 与同一完整 sha256 合并为一条，使用情况按 report_key 保留（同报告多次出现
 *   时 cited 取或）；ref 相同但 sha256 不同视为不同快照，不合并；
 * - 非数组、非对象与畸形项安全忽略，excerpt 超过 1000 字截断。
 *
 * 本文件不依赖任何运行时模块或路径别名，可由 node --test 直接加载 TypeScript。
 */

export const MAX_EXCERPT_CHARS = 1000

const REF_RE = /^D[0-9a-f]{8}$/
const SHA256_RE = /^[0-9a-f]{64}$/

export interface ReportDataEvidenceUse {
  report_key: string
  cited: boolean
}

export interface ReportDataEvidenceItem {
  ref: string
  tool_id: string
  label: string
  symbol: string
  as_of: string
  sha256: string
  excerpt: string
  uses: ReportDataEvidenceUse[]
}

export interface ReportDataEvidenceUsage {
  cited: boolean
  text: string
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function toText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

/** 解析并合并 data_evidence；非数组或畸形条目忽略。 */
export function parseReportDataEvidence(raw: unknown): ReportDataEvidenceItem[] {
  if (!Array.isArray(raw)) return []
  const items: ReportDataEvidenceItem[] = []
  const bySnapshot = new Map<string, ReportDataEvidenceItem>()

  for (const entry of raw) {
    const obj = asRecord(entry)
    if (!obj) continue
    const ref = toText(obj.ref)
    const sha256 = toText(obj.sha256)
    if (!REF_RE.test(ref) || !SHA256_RE.test(sha256)) continue

    const toolId = toText(obj.tool_id)
    const label = toText(obj.label)
    const symbol = toText(obj.symbol)
    const asOf = toText(obj.as_of)
    const excerpt =
      typeof obj.excerpt === 'string' ? obj.excerpt.slice(0, MAX_EXCERPT_CHARS) : ''
    const reportKey = toText(obj.report_key)
    const cited = obj.cited === true

    const snapshotKey = `${ref}\u0000${sha256}`
    let item = bySnapshot.get(snapshotKey)
    if (!item) {
      item = {
        ref,
        tool_id: toolId,
        label,
        symbol,
        as_of: asOf,
        sha256,
        excerpt,
        uses: [],
      }
      bySnapshot.set(snapshotKey, item)
      items.push(item)
    } else {
      // 合并时只补全先出现条目缺失的描述字段，不覆盖已有值与指纹。
      if (!item.tool_id) item.tool_id = toolId
      if (!item.label) item.label = label
      if (!item.symbol) item.symbol = symbol
      if (!item.as_of) item.as_of = asOf
      if (!item.excerpt) item.excerpt = excerpt
    }

    if (reportKey) {
      const existing = item.uses.find((use) => use.report_key === reportKey)
      if (existing) {
        existing.cited = existing.cited || cited
      } else {
        item.uses.push({ report_key: reportKey, cited })
      }
    }
  }
  return items
}

/** 从 structured_summary 解析本地数据证据；老报告无该字段时返回空数组。 */
export function resolveReportDataEvidence(structuredSummary: unknown): ReportDataEvidenceItem[] {
  const summary = asRecord(structuredSummary)
  if (!summary) return []
  return parseReportDataEvidence(summary.data_evidence)
}

/** 报告键对应的展示名称；无映射时退回原始键。 */
export function labelForReportKey(
  reportKey: string,
  reportTitles?: Record<string, string>,
): string {
  const title = reportTitles?.[reportKey]
  return typeof title === 'string' && title.trim() ? title.trim() : reportKey
}

/**
 * 计算证据的引用状态文案：正文中有引用时列出具体报告名称，
 * 仅提供给报告而正文未引用时统一标为「仅提供未引用」。
 */
export function formatEvidenceUsage(
  item: ReportDataEvidenceItem,
  reportTitles?: Record<string, string>,
): ReportDataEvidenceUsage {
  const citedKeys: string[] = []
  for (const use of item.uses) {
    if (use.cited && !citedKeys.includes(use.report_key)) citedKeys.push(use.report_key)
  }
  if (citedKeys.length) {
    return {
      cited: true,
      text: `正文引用：${citedKeys.map((key) => labelForReportKey(key, reportTitles)).join('、')}`,
    }
  }
  return { cited: false, text: '仅提供未引用' }
}

/** 判断证据文本行是否为 Markdown 表格行（需要保持等宽与独立横向滚动）。 */
export function isTableExcerptLine(line: string): boolean {
  return line.trim().startsWith('|')
}
