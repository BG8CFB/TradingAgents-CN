<template>
  <div class="verification-workflow">
    <div class="wf-picker">
      <div class="wf-picker__select">
        <WorkflowSelector :key="workflowSelectorKey" v-model="workflowSlug" />
      </div>
      <el-button link size="small" :icon="Refresh" @click="reloadWorkflowList">重载列表</el-button>
    </div>

    <el-alert v-if="loadError" :title="loadError" type="error" show-icon :closable="false">
      <template #default>
        <el-button size="small" link type="primary" @click="retryLoadSpec">重试加载工作流</el-button>
      </template>
    </el-alert>
    <el-skeleton v-else-if="loadingSpec" :rows="3" animated />
    <template v-else-if="workflowSpec">
      <div class="wf-preview">
        <div class="wf-preview__head">
          <span class="wf-section-title">运行计划预览</span>
          <el-tag
            size="small"
            :type="previewing ? 'info' : ready ? 'success' : 'warning'"
            effect="plain"
          >
            {{ previewing ? '校验中…' : ready ? '可提交' : '不可提交' }}
          </el-tag>
          <span v-if="plan" class="wf-note">计划参与 {{ participantCount }} 个节点</span>
        </div>

        <el-alert v-if="poolError" :title="poolError" type="error" show-icon :closable="false">
          <template #default>
            <el-button size="small" link type="primary" :loading="poolLoading" @click="retryPool">
              重试加载默认池
            </el-button>
          </template>
        </el-alert>
        <el-alert v-if="previewError" :title="previewError" type="error" show-icon :closable="false">
          <template #default>
            <el-button size="small" link type="primary" @click="runPreviewNow">重试校验</el-button>
          </template>
        </el-alert>
        <el-alert
          v-else-if="!previewing && errors.length"
          title="当前配置无法执行"
          type="error"
          show-icon
          :closable="false"
        >
          <template #default>
            <ul class="wf-list">
              <li v-for="(err, idx) in errors" :key="idx">{{ err }}</li>
            </ul>
            <el-button size="small" link type="primary" @click="runPreviewNow">重新校验</el-button>
          </template>
        </el-alert>
        <el-alert
          v-else-if="!previewing && plan && !ready"
          title="运行计划为空或没有可执行节点，无法提交，请启用阶段或检查工作流配置"
          type="warning"
          show-icon
          :closable="false"
        />

        <div v-if="hasBatch" class="wf-row">
          <span class="wf-label">已选分析师</span>
          <span class="wf-value">{{ selectedLabels || (poolLoading ? '加载中…' : '尚未选择') }}</span>
        </div>
        <RunPlanPreview v-if="plan" :plan="plan" :spec-stages="workflowSpec.stages" />
        <details class="wf-details">
          <summary>调整分析师和执行阶段</summary>
          <div class="wf-controls">
            <div v-if="hasPoolStage(workflowSpec)" class="wf-row">
              <span class="wf-note">切换投资期限会重选推荐分析师。可在这里增减。</span>
              <el-button type="primary" link size="small" @click="resetSelection">恢复推荐</el-button>
            </div>
            <NodeSelectGrid
              v-if="hasBatch"
              :spec="workflowSpec"
              :selected="selectedNodes"
              :agents="agents"
              :display-names="displayNames"
              @update:selected="onSelectedNodesChange"
            />
            <p v-if="workflowSpec.stages.some(stage => stage.mode === 'debate')" class="wf-note">
              默认跳过辩论。如需完整流程，请点击「全部启用」。
            </p>
            <StageSwitches
              :spec-stages="workflowSpec.stages"
              :spec-nodes="workflowSpec.nodes"
              :display-names="displayNames"
              :states="stageStates"
              @update:states="onStageStatesChange"
            />
          </div>
        </details>

        <el-alert
          v-if="warnings.length && !errors.length"
          title="输入契约提示（不阻断提交）"
          type="warning"
          show-icon
          :closable="false"
        >
          <template #default>
            <ul class="wf-list">
              <li v-for="(warn, idx) in warnings" :key="idx">{{ warn }}</li>
            </ul>
          </template>
        </el-alert>
      </div>
    </template>
    <el-empty v-else :image-size="48" description="暂无可选工作流，可点击「重载列表」重试" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Refresh } from '@element-plus/icons-vue'
import WorkflowSelector from '@/components/Workflow/WorkflowSelector.vue'
import NodeSelectGrid from '@/components/Workflow/NodeSelectGrid.vue'
import StageSwitches, { type StageState } from '@/components/Workflow/StageSwitches.vue'
import RunPlanPreview from '@/components/Workflow/RunPlanPreview.vue'
import { agentConfigApi } from '@/api/agentConfigs'
import {
  workflowApi,
  type StageSpecDto,
  type ValidateRunPayload,
  type ValidateRunResult,
  type WorkflowSpecDto,
} from '@/api/workflows'

type StageOverride = { enabled?: boolean; rounds?: number }
interface VerificationWorkflowValue {
  workflow_slug: string
  stage_overrides: Record<string, Record<string, unknown>>
  selected_nodes?: string[]
}

const props = defineProps<{ horizon: 'short' | 'mid' | 'long' }>()
const emit = defineEmits<{ (e: 'change', value: VerificationWorkflowValue | null): void }>()

const PREVIEW_DEBOUNCE_MS = 200
const workflowSelectorKey = ref(0)
const workflowSlug = ref('')
const workflowSpec = ref<WorkflowSpecDto | null>(null)
const stageStates = ref<Record<string, StageState>>({})
const plan = ref<ValidateRunResult['plan'] | undefined>(undefined)
const errors = ref<string[]>([])
const warnings = ref<string[]>([])
const loadingSpec = ref(false)
const previewing = ref(false)
const loadError = ref('')
const previewError = ref('')
const poolError = ref('')
const poolLoading = ref(false)
const poolDefaults = ref<Record<string, string[]> | null>(null)
const ready = ref(false)

let specSeq = 0
let previewSeq = 0
let previewTimer: ReturnType<typeof setTimeout> | null = null
let poolPromise: Promise<boolean> | null = null
let disposed = false

const errorText = (e: unknown, fallback: string) => (e as Error)?.message || fallback

const emitChange = (value: VerificationWorkflowValue | null) => {
  if (disposed) return
  ready.value = value !== null
  emit('change', value)
}

/** 验证任务沿用 AnalysisParameters 的默认：辩论阶段默认关闭，其余阶段默认启用。 */
const defaultStageEnabled = (stage: StageSpecDto) => stage.mode !== 'debate'

const isStageEnabled = (stage: StageSpecDto) =>
  stage.mode === 'parallel_batch'
    ? true
    : (stageStates.value[stage.id]?.enabled ?? defaultStageEnabled(stage))

const hasBatch = computed(() => workflowSpec.value?.stages.some(stage => stage.mode === 'parallel_batch'))
const agents = ref<{ slug: string; name: string; description: string; icon: string }[]>([])
const selection = ref<string[] | null>(null)
const displayNames = computed(() => Object.fromEntries([
  ...(workflowSpec.value?.nodes || []).map(node => [node.slug, node.node_name || node.slug]),
  ...agents.value.map(agent => [agent.slug, agent.name]),
]))

const hasPoolStage = (spec: WorkflowSpecDto) =>
  spec.stages.some((stage) => stage.mode === 'parallel_batch' && !!stage.pool)

const currentPool = computed(() => {
  const pool = poolDefaults.value?.[props.horizon]
  return Array.isArray(pool) && pool.length ? pool : null
})

const participantCount = computed(() =>
  new Set(plan.value?.stages.flatMap(stage => stage.nodes) || []).size,
)

/**
 * 统一生成预览与提交共用的 selected_nodes。
 * 有 pool 阶段时必须显式传服务端期限默认池；显式批阶段取其启用 refs；
 * 混合工作流只有一个 selected_nodes，按池在前、显式 refs 在后去重合并。
 */
const buildSelectedNodes = (spec: WorkflowSpecDto, pool: string[] | null): string[] => {
  const nodes: string[] = []
  const add = (slug: string) => {
    if (slug && !nodes.includes(slug)) nodes.push(slug)
  }
  const batches = spec.stages.filter((stage) => stage.mode === 'parallel_batch')
  if (batches.some((stage) => !!stage.pool)) {
    for (const slug of pool || []) add(slug)
  }
  for (const stage of batches) {
    if (stage.pool) continue
    for (const node of stage.nodes || []) {
      if (!node.disabled) add(node.ref)
    }
  }
  return nodes
}

const selectedNodes = computed(() =>
  selection.value ?? (workflowSpec.value ? buildSelectedNodes(workflowSpec.value, currentPool.value) : []),
)
const selectedLabels = computed(() =>
  selectedNodes.value.map(slug => displayNames.value[slug] || slug).join('、'),
)

const buildStageOverrides = (spec: WorkflowSpecDto): Record<string, StageOverride> => {
  const overrides: Record<string, StageOverride> = {}
  for (const stage of spec.stages) {
    const entry: StageOverride =
      stage.mode === 'parallel_batch' ? { enabled: true } : { enabled: isStageEnabled(stage) }
    if (stage.mode === 'debate') {
      entry.rounds = stageStates.value[stage.id]?.rounds ?? stage.rounds ?? 1
    }
    overrides[stage.id] = entry
  }
  return overrides
}

const cancelPreviewTimer = () => {
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = null
}

const resetPreviewOutput = () => {
  plan.value = undefined
  errors.value = []
  warnings.value = []
  previewError.value = ''
}

/** 拉取 phase=1 的服务端默认分析师池；失败或当前期限缺池时阻断预览并暴露重试。 */
const ensurePool = async (): Promise<boolean> => {
  if (currentPool.value) {
    poolError.value = ''
    return true
  }
  if (!poolPromise) {
    poolLoading.value = true
    poolError.value = ''
    poolPromise = (async () => {
      try {
        const res = await agentConfigApi.getPhase(1)
        if (disposed) return false
        const defaults = res?.data?.horizon_defaults
        if (!res?.success || !defaults) {
          throw new Error(res?.message || '服务端未返回期限默认分析师池')
        }
        agents.value = (res.data.customModes || []).map(mode => ({
          slug: mode.slug, name: mode.name, description: mode.description || mode.name, icon: 'DataAnalysis',
        }))
        poolDefaults.value = defaults
        return true
      } catch (e: unknown) {
        if (disposed) return false
        poolDefaults.value = null
        poolError.value = `默认分析师池加载失败：${errorText(e, '请重试')}`
        return false
      } finally {
        poolLoading.value = false
        poolPromise = null
      }
    })()
  }
  const ok = await poolPromise
  if (disposed || !ok) return false
  if (!currentPool.value) {
    poolDefaults.value = null
    poolError.value = `服务端未提供「${props.horizon}」期限的默认分析师池`
    return false
  }
  poolError.value = ''
  return true
}

const applyWorkflowSpec = (spec: WorkflowSpecDto) => {
  workflowSpec.value = spec
  stageStates.value = Object.fromEntries(
    spec.stages.map((stage) => [
      stage.id,
      { enabled: defaultStageEnabled(stage), rounds: stage.rounds ?? 1 },
    ]),
  )
  schedulePreview()
}

const loadSpec = async (slug: string) => {
  const seq = ++specSeq
  loadingSpec.value = true
  loadError.value = ''
  try {
    const res = await workflowApi.get(slug)
    if (disposed || seq !== specSeq) return
    const spec = res.data?.workflow
    if (!spec || !Array.isArray(spec.stages)) throw new Error('工作流定义为空')
    applyWorkflowSpec(spec)
  } catch (e: unknown) {
    if (disposed || seq !== specSeq) return
    workflowSpec.value = null
    stageStates.value = {}
    loadError.value = `工作流加载失败：${errorText(e, '请检查网络或后端服务')}`
    emitChange(null)
  } finally {
    if (!disposed && seq === specSeq) loadingSpec.value = false
  }
}

const retryLoadSpec = () => {
  if (!workflowSlug.value) return
  workflowSpec.value = null
  stageStates.value = {}
  resetPreviewOutput()
  emitChange(null)
  void loadSpec(workflowSlug.value)
}

const reloadWorkflowList = () => {
  workflowSelectorKey.value += 1
  workflowSlug.value = ''
}

const runPreview = async (seq: number) => {
  const slug = workflowSlug.value
  const spec = workflowSpec.value
  if (!slug || !spec) {
    emitChange(null)
    return
  }
  const horizon = props.horizon
  previewing.value = true
  previewError.value = ''
  try {
    if (hasBatch.value) {
      const ok = await ensurePool()
      if (disposed || seq !== previewSeq || props.horizon !== horizon) return
      // 显式列出成员的工作流可独立于期限推荐运行。
      if (!hasPoolStage(spec)) poolError.value = ''
      if (!ok && hasPoolStage(spec)) {
        resetPreviewOutput()
        emitChange(null)
        return
      }
    }
    const nodes = [...selectedNodes.value]
    if (hasBatch.value && !nodes.length) {
      errors.value = ['请展开下方设置，至少选择一名分析师。']
      emitChange(null)
      return
    }
    const overrides = buildStageOverrides(spec)
    const payload: ValidateRunPayload = {
      workflow_slug: slug,
      selected_nodes: nodes,
      stage_overrides: overrides,
    }
    const res = await workflowApi.validateRun(payload)
    if (disposed || seq !== previewSeq || props.horizon !== horizon) return
    const data = res.data
    if (!data) throw new Error('校验结果为空')
    const valid = data.valid === true
    errors.value = valid ? [] : data.errors || ['工作流配置校验未通过']
    warnings.value = valid ? data.warnings || [] : []
    plan.value = data.plan
    if (!valid || !data.plan || data.plan.stages.length === 0 || data.plan.total_units <= 0) {
      emitChange(null)
      return
    }
    const stageOverrides: Record<string, Record<string, unknown>> = {}
    for (const [stageId, entry] of Object.entries(overrides)) {
      stageOverrides[stageId] = { ...entry }
    }
    emitChange({ workflow_slug: slug, selected_nodes: nodes, stage_overrides: stageOverrides })
  } catch (e: unknown) {
    if (disposed || seq !== previewSeq || props.horizon !== horizon) return
    resetPreviewOutput()
    previewError.value = `运行计划校验失败：${errorText(e, '请重试')}`
    emitChange(null)
  } finally {
    if (!disposed && seq === previewSeq) previewing.value = false
  }
}

/** 作废在途校验并通知父组件置空，旧响应因序号不匹配被丢弃。 */
const invalidatePreview = () => {
  cancelPreviewTimer()
  previewSeq += 1
  previewing.value = false
  resetPreviewOutput()
  emitChange(null)
}

const schedulePreview = () => {
  invalidatePreview()
  previewing.value = true
  const seq = previewSeq
  previewTimer = setTimeout(() => {
    previewTimer = null
    void runPreview(seq)
  }, PREVIEW_DEBOUNCE_MS)
}

const runPreviewNow = () => {
  invalidatePreview()
  void runPreview(previewSeq)
}

const retryPool = () => {
  if (poolPromise) return
  poolDefaults.value = null
  poolError.value = ''
  runPreviewNow()
}

const onSelectedNodesChange = (nodes: string[]) => {
  selection.value = [...new Set(nodes)]
  schedulePreview()
}

const resetSelection = () => {
  selection.value = null
  schedulePreview()
}

const onStageStatesChange = (states: Record<string, StageState>) => {
  stageStates.value = { ...states }
  schedulePreview()
}

watch(workflowSlug, (slug) => {
  selection.value = null
  specSeq += 1
  invalidatePreview()
  loadingSpec.value = false
  workflowSpec.value = null
  stageStates.value = {}
  loadError.value = ''
  poolError.value = ''
  if (slug) void loadSpec(slug)
})

watch(
  () => props.horizon,
  () => {
    poolError.value = ''
    if (workflowSpec.value) resetSelection()
    else emitChange(null)
  },
)

onMounted(() => emitChange(null))

onBeforeUnmount(() => {
  disposed = true
  cancelPreviewTimer()
  specSeq += 1
  previewSeq += 1
})
</script>

<style scoped>
.verification-workflow { display: flex; flex-direction: column; gap: 12px; width: 100%; min-width: 0; }
.wf-picker { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.wf-picker__select { flex: 1 1 220px; min-width: 0; }
.wf-section-title { font-size: 14px; font-weight: 600; }
.wf-details { min-width: 0; border-top: 1px solid var(--el-border-color-lighter); }
.wf-details summary { padding: 9px 0; cursor: pointer; color: var(--el-color-primary); font-weight: 500; }
.wf-controls { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
.wf-controls p { margin: 0; }
.wf-row { display: flex; flex-wrap: wrap; gap: 6px; min-width: 0; }
.wf-label { flex-shrink: 0; color: var(--el-text-color-secondary); }
.wf-value { min-width: 0; color: var(--el-text-color-regular); overflow-wrap: anywhere; }
.wf-preview { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.wf-preview__head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.wf-note { min-width: 0; font-size: 12px; line-height: 1.6; color: var(--el-text-color-secondary); overflow-wrap: anywhere; }
.wf-list { margin: 4px 0; padding-left: 18px; overflow-wrap: anywhere; }
</style>
