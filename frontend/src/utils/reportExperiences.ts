/**
 * 分析报告中历史经验引用的解析与去重纯函数。
 *
 * 规则对齐 app/services/analysis/reports.py::_backfill_experience_refs：
 * - `injected_experiences`：服务端注入台账快照，形状 [{entry_id, summary, version}]，
 *   缺摘要表示当时注入无历史证据（保留占位并标 missingEvidence）。
 * - `experience_refs`：模型自填引用（字符串或对象数组，兼容 lesson/title/summary/rule），
 *   匿名引用按摘要核对，有编号的引用按编号和摘要共同核对。
 *
 * 本文件不依赖任何运行时模块或路径别名，可由 node --test 直接加载 TypeScript。
 */
import type { ReportExperienceItem } from '../types/analysis'

function toText(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function toOptionalId(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : ''
}

function toVersion(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1 ? value : null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

/**
 * 解析实际注入（台账快照）。按 entry_id 去重（重复时优先保留带摘要/版本的记录）；
 * 无 entry_id 的条目按去空白后的摘要去重。非法结构与空条目跳过。
 */
export function parseInjectedExperiences(raw: unknown): ReportExperienceItem[] {
  if (!Array.isArray(raw)) return []
  const items: ReportExperienceItem[] = []
  const byId = new Map<string, number>()
  const anonymousTexts = new Set<string>()

  for (const entry of raw) {
    const obj = asRecord(entry)
    if (!obj) continue
    const id = toOptionalId(obj.entry_id)
    const text = toText(obj.summary)
    const version = toVersion(obj.version)
    if (!id && !text.trim()) continue

    if (id) {
      const existingIndex = byId.get(id)
      if (existingIndex !== undefined) {
        const existing = items[existingIndex]
        if (existing.missingEvidence && text.trim()) {
          items[existingIndex] = {
            entry_id: id,
            text,
            version: version ?? existing.version,
            source: 'injected',
            missingEvidence: false,
          }
        }
        continue
      }
      byId.set(id, items.length)
    } else {
      const key = text.trim()
      if (anonymousTexts.has(key)) continue
      anonymousTexts.add(key)
    }

    items.push({
      entry_id: id,
      text,
      version,
      source: 'injected',
      missingEvidence: !text.trim(),
    })
  }
  return items
}

function extractModelText(obj: Record<string, unknown>): string {
  const candidate = obj.lesson ?? obj.title ?? obj.summary ?? obj.rule ?? ''
  if (candidate && typeof candidate === 'object') {
    return JSON.stringify(candidate)
  }
  return toText(candidate)
}

/**
 * 解析模型自述的 experience_refs，过滤服务端按台账回填的重复行。
 * 兼容字符串数组与对象数组；去重键为「entry_id + 声明版本 + 摘要」或匿名摘要，
 * 因此摘要相同但 entry_id 不同的条目都会保留。
 */
export function parseModelExperienceRefs(
  raw: unknown,
  injected: ReportExperienceItem[],
): ReportExperienceItem[] {
  if (!Array.isArray(raw)) return []
  const injectedTexts = new Set(
    injected.filter((item) => item.text.trim()).map((item) => item.text.trim()),
  )
  const items: ReportExperienceItem[] = []
  // 空摘要也可能由服务端回填，不能把它列为模型额外引用。
  const injectedById = new Map<string, ReportExperienceItem>()
  for (const item of injected) {
    if (item.entry_id) injectedById.set(item.entry_id, item)
  }
  const seen = new Set<string>()

  for (const entry of raw) {
    if (typeof entry === 'string') {
      const text = entry.trim()
      if (!text || injectedTexts.has(text)) continue
      const key = `text:${text}`
      if (seen.has(key)) continue
      seen.add(key)
      items.push({ entry_id: '', text: entry, version: null, source: 'model' })
      continue
    }
    const obj = asRecord(entry)
    if (!obj) continue
    const id = toOptionalId(obj.entry_id)
    const text = extractModelText(obj)
    const trimmed = text.trim()
    if (!id && !trimmed) continue
    const version = toVersion(obj.version)
    if (id) {
      const injectedItem = injectedById.get(id)
      if (injectedItem) {
        // 同编号的空表述只是重复占位，不再单独展示。
        if (!trimmed) continue
        // 同文且版本可核对（未声明或与台账一致）视为已核对引用；
        // 声明了无法核对的版本时保留，由 resolve 分流到未核实组。
        const versionConflict =
          version !== null &&
          (injectedItem.version === null || injectedItem.version !== version)
        if (!versionConflict && trimmed === injectedItem.text.trim()) continue
      }
    } else if (injectedTexts.has(trimmed)) continue
    const key = id ? `id:${id}\u0000${version ?? ''}\u0000${trimmed}` : `text:${trimmed}`
    if (seen.has(key)) continue
    seen.add(key)
    items.push({ entry_id: id, text, version, source: 'model' })
  }
  return items
}

/** 从结构化摘要中同时解析实际注入与模型自述两组历史经验。 */
export function resolveReportExperiences(structuredSummary: unknown): {
  injected: ReportExperienceItem[]
  model: ReportExperienceItem[]
} {
  const summary = asRecord(structuredSummary)
  if (!summary) return { injected: [], model: [] }
  const injected = parseInjectedExperiences(summary.injected_experiences)
  const modelRaw = parseModelExperienceRefs(summary.experience_refs, injected)
  const injectedById = new Map<string, ReportExperienceItem>()
  for (const item of injected) {
    if (item.entry_id) injectedById.set(item.entry_id, item)
  }

  const model: ReportExperienceItem[] = []
  for (const item of modelRaw) {
    const target = item.entry_id ? injectedById.get(item.entry_id) : undefined
    // 只能将改写附在有有效版本和原文的快照下，避免给旧引用补上未经证实的来源。
    if (!target || target.version === null || target.missingEvidence ||
        (item.version !== null && item.version !== target.version)) {
      model.push(item)
      continue
    }
    const statements = target.modelStatements ??= []
    if (!statements.some((text) => text.trim() === item.text.trim())) statements.push(item.text)
  }
  return { injected, model }
}
