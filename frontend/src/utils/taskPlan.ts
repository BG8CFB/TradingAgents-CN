/**
 * 任务详情侧栏「执行计划」推导纯函数。
 *
 * 规则对齐 app/engine/orchestrator/workflow/compiler.py：
 * - 参数优先取任务冻结的 workflow_snapshot.params，旧任务回退任务 parameters；
 * - 分析师 ID 统一归一化为 internal_key（兼容完整 slug 与短 ID）；
 * - stage_overrides 显式字段优先，旧任务由 phaseN_enabled 映射阶段启停；
 * - pool 批按 selected_nodes 取子集；显式 nodes 批排除 disabled，未选择时全选。
 *
 * 本文件不依赖任何运行时模块或路径别名，可由 node --test 直接加载 TypeScript。
 */

export interface PlanStageNode {
  ref: string
  disabled?: boolean
}

export interface PlanStageSpec {
  id: string
  mode: string
  pool?: string | null
  nodes?: PlanStageNode[]
}

export interface PlanSpecLike {
  stages: PlanStageSpec[]
}

export interface StageOverrideEntry {
  enabled?: boolean
  rounds?: number
  concurrency?: number
}

export type StageOverrides = Record<string, StageOverrideEntry>

export interface PlanRowData {
  id: string
  mode: string
  skipped: boolean
  chosen: number
  total: number
  batchInfo?: string
}

/** 分析师标识归一化：完整 slug（market-analyst）与短 ID（market / financial_news）得到同一键。 */
export function normalizeAnalystId(input: unknown): string {
  if (typeof input !== 'string') return ''
  let id = input.trim().toLowerCase()
  if (!id) return ''
  if (id.endsWith('-analyst')) id = id.slice(0, -'-analyst'.length)
  return id.replace(/-/g, '_')
}

function toStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string' && item.trim() !== '')
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/** 选定节点列表：snapshot.params.selected_nodes > 任务 selected_nodes > 任务 selected_analysts。 */
export function resolveSelectedNodes(
  taskParams: Record<string, unknown> | null | undefined,
  snapshotParams?: Record<string, unknown> | null,
): string[] {
  if (snapshotParams && Array.isArray(snapshotParams.selected_nodes)) {
    return toStringList(snapshotParams.selected_nodes)
  }
  const params = taskParams ?? {}
  if (Array.isArray(params.selected_nodes)) return toStringList(params.selected_nodes)
  if (Array.isArray(params.selected_analysts)) return toStringList(params.selected_analysts)
  return []
}

function mergeOverrideEntries(
  base: StageOverrideEntry | undefined,
  raw: Record<string, unknown>,
): StageOverrideEntry {
  const merged: Record<string, unknown> = { ...(base ?? {}) }
  for (const [key, value] of Object.entries(raw)) {
    if (value !== null && value !== undefined) merged[key] = value
  }
  return merged as StageOverrideEntry
}

/**
 * 生效的阶段覆盖：snapshot.params.stage_overrides 优先；
 * 否则按 compiler.params_from_legacy_config 先映射 phase2/3，再字段级合并显式 stage_overrides。
 */
export function resolveStageOverrides(
  taskParams: Record<string, unknown> | null | undefined,
  snapshotParams?: Record<string, unknown> | null,
): StageOverrides {
  if (snapshotParams && isRecord(snapshotParams.stage_overrides)) {
    const out: StageOverrides = {}
    for (const [stageId, raw] of Object.entries(snapshotParams.stage_overrides)) {
      if (isRecord(raw)) out[stageId] = mergeOverrideEntries(undefined, raw)
    }
    return out
  }
  const params = taskParams ?? {}
  const overrides: StageOverrides = {
    research_debate: { enabled: params.phase2_enabled === true },
    risk_debate: { enabled: params.phase3_enabled === true },
  }
  if (isRecord(params.stage_overrides)) {
    for (const [stageId, raw] of Object.entries(params.stage_overrides)) {
      if (!isRecord(raw)) continue
      overrides[stageId] = mergeOverrideEntries(overrides[stageId], raw)
    }
  }
  return overrides
}

/**
 * 按 spec 与任务参数推导执行计划行。
 * - 阶段启停：显式 enabled=false 才跳过；显式 nodes 批全部 disabled 时整体跳过；
 * - pool 批：当前池缺失历史成员时，仅展示已选人数，不虚构历史池大小；
 * - 显式 nodes 批：分母排除 disabled；未选择任何节点时视为全选。
 */
export function buildPlanRows(
  spec: PlanSpecLike,
  selectedRaw: readonly string[],
  overrides: StageOverrides | null | undefined,
  poolSlugs: readonly string[],
): PlanRowData[] {
  const selectedSet = new Set(
    selectedRaw.map(normalizeAnalystId).filter((id) => id !== ''),
  )
  const poolSet = new Set(poolSlugs.map(normalizeAnalystId).filter(Boolean))

  return spec.stages.map((stage) => {
    const override = overrides?.[stage.id]
    let skipped = override?.enabled === false
    let chosen = 0
    let total = 0

    if (stage.mode === 'parallel_batch') {
      if (stage.pool) {
        chosen = selectedSet.size
        if ([...selectedSet].every((id) => poolSet.has(id))) total = poolSet.size
      } else {
        const eligible = (stage.nodes ?? []).filter(
          (node) => node && !node.disabled && typeof node.ref === 'string' && node.ref.trim() !== '',
        )
        total = eligible.length
        if (total === 0) {
          skipped = true
        } else if (selectedSet.size > 0) {
          chosen = eligible.filter((node) => selectedSet.has(normalizeAnalystId(node.ref))).length
        } else {
          chosen = total
        }
      }
    }

    const row: PlanRowData = { id: stage.id, mode: stage.mode, skipped, chosen, total }
    if (!skipped && stage.mode === 'parallel_batch') {
      if (total > 0) row.batchInfo = `${chosen} / ${total} 个分析师`
      else if (chosen > 0) row.batchInfo = `已选 ${chosen} 个分析师`
    }
    return row
  })
}
