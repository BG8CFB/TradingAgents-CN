<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="680px"
    :close-on-click-modal="false"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div class="dry-run-dialog">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="试运行只做加载、校验与编译计划预览，不调用 LLM、不创建分析任务；针对已保存的工作流版本生效"
      />

      <div v-loading="loadingSpec" class="form-area">
        <el-form label-width="96px" label-position="left" size="small">
          <el-form-item label="分析师">
            <el-select
              v-model="selectedNodes"
              multiple
              filterable
              clearable
              placeholder="留空 = 使用默认分析师集合"
              style="width: 100%"
            >
              <el-option
                v-for="opt in analystOptions"
                :key="opt.slug"
                :value="opt.slug"
                :label="`${opt.name}（${opt.slug}）`"
              />
            </el-select>
            <div class="form-hint">可选：裁剪本次将执行的分析师节点，留空使用工作流默认配置</div>
          </el-form-item>
          <el-form-item v-if="optionalStages.length" label="可选阶段">
            <div class="stage-switches">
              <div v-for="stage in optionalStages" :key="stage.id" class="stage-switch-item">
                <el-switch v-model="stageEnabled[stage.id]" size="small" />
                <span class="stage-switch-label">{{ stage.id }}</span>
                <el-tag size="small" effect="plain">{{ MODE_LABEL[stage.mode] || stage.mode }}</el-tag>
              </div>
            </div>
            <div class="form-hint">关闭的可选阶段会在编译计划中跳过</div>
          </el-form-item>
        </el-form>
      </div>

      <div class="result-area">
        <el-empty
          v-if="!result && !running"
          description="点击「开始试运行」查看校验结果与编译计划摘要"
          :image-size="64"
        />
        <template v-else-if="result">
          <el-alert
            :type="result.valid ? 'success' : 'error'"
            :closable="false"
            show-icon
            :title="result.valid ? '试运行通过' : `试运行未通过（${result.errors.length} 条错误）`"
          >
            <div v-for="err in result.errors" :key="err" class="err-line">{{ err }}</div>
          </el-alert>

          <template v-if="result.plan">
            <el-descriptions :column="2" border size="small" class="plan-meta">
              <el-descriptions-item label="工作流">{{ result.plan.workflow_slug }}</el-descriptions-item>
              <el-descriptions-item label="修订号">
                {{ result.plan.revision ? `#${result.plan.revision}` : '—' }}
              </el-descriptions-item>
              <el-descriptions-item label="阶段数">{{ result.plan.stages.length }}</el-descriptions-item>
              <el-descriptions-item label="执行单元">{{ result.plan.total_units }}</el-descriptions-item>
              <el-descriptions-item label="spec_hash" :span="2">
                <span class="hash-text">{{ result.plan.spec_hash || '—' }}</span>
              </el-descriptions-item>
            </el-descriptions>

            <el-table :data="result.plan.stages" size="small" border style="width: 100%">
              <el-table-column type="index" label="#" width="46" />
              <el-table-column prop="stage_id" label="阶段" min-width="130" />
              <el-table-column prop="kind" label="类型" width="80" />
              <el-table-column label="节点" min-width="180">
                <template #default="{ row }">
                  <span class="nodes-text">{{ (row.nodes || []).join('、') || '—' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="参数" width="96">
                <template #default="{ row }">
                  <span v-if="row.kind === 'batch' && row.concurrency !== undefined">并发 {{ row.concurrency }}</span>
                  <span v-else-if="row.kind === 'debate' && row.rounds !== undefined">轮数 {{ row.rounds }}</span>
                  <span v-else>—</span>
                </template>
              </el-table-column>
            </el-table>
          </template>
        </template>
      </div>
    </div>

    <template #footer>
      <el-button :disabled="running" @click="emit('update:modelValue', false)">关闭</el-button>
      <el-button type="primary" :loading="running" @click="runDryRun">开始试运行</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  agentApi,
  workflowApi,
  type DryRunPayload,
  type DryRunResult,
  type NodeSpecDto,
  type StageSpecDto,
} from '@/api/workflows'
import { extractApiError } from './workflowFeedback'

const MODE_LABEL: Record<string, string> = {
  parallel_batch: '并行批',
  debate: '辩论',
  single: '单智能体',
}

interface AnalystOption {
  slug: string
  name: string
}

const props = defineProps<{
  modelValue: boolean
  slug: string
  workflowName?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
}>()

const dialogTitle = computed(() => `试运行 · ${props.workflowName || props.slug}`)

const loadingSpec = ref(false)
const running = ref(false)
const nodes = ref<NodeSpecDto[]>([])
const stages = ref<StageSpecDto[]>([])
const libraryAnalysts = ref<AnalystOption[]>([])
const selectedNodes = ref<string[]>([])
const stageEnabled = reactive<Record<string, boolean>>({})
const result = ref<DryRunResult | null>(null)

const optionalStages = computed(() => stages.value.filter((s) => s.optional === true))

const analystOptions = computed<AnalystOption[]>(() => {
  const map = new Map<string, AnalystOption>()
  for (const a of libraryAnalysts.value) map.set(a.slug, a)
  for (const n of nodes.value) {
    if (n.type === 'analyst' && !map.has(n.slug)) map.set(n.slug, { slug: n.slug, name: n.node_name || n.slug })
  }
  return [...map.values()]
})

const init = async () => {
  selectedNodes.value = []
  result.value = null
  stages.value = []
  nodes.value = []
  for (const key of Object.keys(stageEnabled)) delete stageEnabled[key]
  if (!props.slug) return
  loadingSpec.value = true
  try {
    const [detailRes, agentsRes] = await Promise.allSettled([
      workflowApi.get(props.slug),
      agentApi.list(1),
    ])
    if (detailRes.status === 'fulfilled') {
      const workflow = detailRes.value.data?.workflow
      nodes.value = workflow?.nodes || []
      stages.value = workflow?.stages || []
      for (const stage of optionalStages.value) stageEnabled[stage.id] = true
    } else {
      throw detailRes.reason
    }
    if (agentsRes.status === 'fulfilled') {
      const list = agentsRes.value.data?.agents || []
      libraryAnalysts.value = list
        .filter((a) => a.kind === 'analyst' || (!a.kind && a.phase === 1))
        .map((a) => ({ slug: a.slug, name: a.spec?.name || a.slug }))
    } else {
      libraryAnalysts.value = []
    }
  } catch (error) {
    console.error('加载试运行配置失败', error)
    ElMessage.error(extractApiError(error, '加载试运行配置失败'))
  } finally {
    loadingSpec.value = false
  }
}

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) init()
  },
)

const runDryRun = async () => {
  if (!props.slug) return
  const payload: DryRunPayload = {}
  if (selectedNodes.value.length) payload.selected_nodes = [...selectedNodes.value]
  const overrides: NonNullable<DryRunPayload['stage_overrides']> = {}
  for (const stage of optionalStages.value) {
    if (stageEnabled[stage.id] === false) overrides[stage.id] = { enabled: false }
  }
  if (Object.keys(overrides).length) payload.stage_overrides = overrides

  running.value = true
  try {
    const res = await workflowApi.dryRun(props.slug, payload)
    result.value = res.data || { valid: false, errors: ['后端未返回试运行结果'] }
    if (result.value.valid) {
      ElMessage.success('试运行通过')
    } else {
      ElMessage.warning(`试运行未通过：${result.value.errors.length} 条错误`)
    }
  } catch (error) {
    console.error('试运行失败', error)
    ElMessage.error(extractApiError(error, '试运行失败'))
  } finally {
    running.value = false
  }
}
</script>

<style lang="scss" scoped>
.dry-run-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.form-area {
  min-height: 72px;
}

.form-hint {
  width: 100%;
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.stage-switches {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
}

.stage-switch-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.stage-switch-label {
  font-size: 12px;
}

.result-area {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 80px;
}

.err-line {
  font-size: 12px;
  line-height: 1.8;
  word-break: break-word;
}

.plan-meta {
  margin-top: 2px;
}

.hash-text {
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  word-break: break-all;
}

.nodes-text {
  font-size: 12px;
  word-break: break-word;
}
</style>
