<template>
  <div class="batch-analysis">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="title-section">
          <h1 class="page-title">
            <el-icon class="title-icon"><Files /></el-icon>
            批量分析
          </h1>
          <p class="page-description">
            AI驱动的批量股票分析，高效处理多只股票
          </p>
        </div>
      </div>

      <!-- 风险提示 -->
      <div class="risk-disclaimer">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
        >
          <template #title>
            <span style="font-size: 14px;">
              <strong>重要提示：</strong>本工具为股票分析学习研究工具，不具备证券投资咨询资质。所有分析结果由 AI 基于历史数据自动生成，仅供学习研究，不构成任何投资建议或决策依据。投资有风险，入市需谨慎。
            </span>
          </template>
        </el-alert>
      </div>
    </div>

    <!-- 股票列表输入区域 -->
    <div class="analysis-container">
      <el-row :gutter="24">
        <el-col :span="24">
          <el-card class="stock-list-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <h3>股票列表</h3>
                <el-tag :type="stockCodes.length > 0 ? 'success' : 'info'" size="small">
                  {{ stockCodes.length }} 只股票
                </el-tag>
              </div>
            </template>

            <div class="stock-input-section">
              <div class="input-area">
                <el-input
                  v-model="stockInput"
                  type="textarea"
                  :rows="8"
                  placeholder="请输入股票代码，每行一个&#10;支持格式：&#10;000001&#10;000002.SZ&#10;600036.SH&#10;AAPL&#10;TSLA"
                  @input="parseStockCodes"
                  class="stock-textarea"
                />
                <div class="input-actions">
                  <el-button type="primary" @click="parseStockCodes" size="small">
                    解析股票代码
                  </el-button>
                  <el-button @click="clearStocks" size="small">清空</el-button>
                </div>
              </div>

              <!-- 股票预览 -->
              <div v-if="stockCodes.length > 0" class="stock-preview">
                <h4>股票预览</h4>
                <div class="stock-tags">
                  <el-tag
                    v-for="(code, index) in stockCodes.slice(0, 20)"
                    :key="code"
                    closable
                    @close="removeStock(index)"
                    class="stock-tag"
                  >
                    {{ code }}
                  </el-tag>
                  <el-tag v-if="stockCodes.length > 20" type="info">
                    +{{ stockCodes.length - 20 }} 更多...
                  </el-tag>
                </div>
              </div>

              <!-- 无效代码提示 -->
              <div v-if="invalidCodes.length > 0" class="invalid-codes">
                <el-alert
                  title="以下股票代码格式可能有误，请检查："
                  type="warning"
                  :closable="false"
                >
                  <div class="invalid-list">
                    <el-tag v-for="code in invalidCodes" :key="code" type="danger" size="small">
                      {{ code }}
                    </el-tag>
                  </div>
                </el-alert>
              </div>
            </div>
          </el-card>
        </el-col>
      </el-row>

      <!-- 分析配置区域 -->
      <el-row :gutter="24" style="margin-top: 24px;">
        <!-- 左侧：分析配置 -->
        <el-col :xs="24" :sm="24" :md="24" :lg="18" :xl="18">
          <el-card class="config-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <h3>分析配置</h3>
                <el-tag type="primary" size="small">批量设置</el-tag>
              </div>
            </template>

            <el-form :model="batchForm" label-width="100px" class="batch-form">
              <!-- 基础信息 -->
              <div class="form-section">
                <h4 class="section-title">基础信息</h4>
                <el-form-item label="批次标题" required>
                  <el-input
                    v-model="batchForm.title"
                    placeholder="如：银行板块分析"
                    size="large"
                  />
                </el-form-item>

                <el-form-item label="批次描述">
                  <el-input
                    v-model="batchForm.description"
                    type="textarea"
                    :rows="2"
                    placeholder="描述本次批量分析的目的和背景（可选）"
                  />
                </el-form-item>

                <el-form-item label="工作流">
                  <WorkflowSelector v-model="workflowSlug" />
                </el-form-item>

                <el-form-item label="投资期限">
                  <el-radio-group v-model="batchForm.horizon" @change="onHorizonChange">
                    <el-radio-button
                      v-for="opt in HORIZON_OPTIONS"
                      :key="opt.value"
                      :value="opt.value"
                    >
                      {{ opt.label }}
                    </el-radio-button>
                  </el-radio-group>
                  <div class="form-tip" style="width: 100%; font-size: 12px; color: var(--el-text-color-secondary); margin-top: 4px;">
                    买卖建议、止盈止损与结算阅卷均按所选期限的交易日窗口执行
                  </div>
                </el-form-item>
              </div>

              <!-- 分析师选择 -->
              <div class="form-section">
                <h4 class="section-title">分析师团队</h4>
                <div class="analysts-selection">
                  <NodeSelectGrid
                    v-if="workflowSpec"
                    :spec="workflowSpec"
                    :selected="batchForm.analysts"
                    :agents="analysts"
                    :display-names="stageAgentNames"
                    :validation-errors="runErrors"
                    :validation-warnings="runWarnings"
                    :disabled-stage-ids="skippedStageIds"
                    @update:selected="onSelectedNodesChange"
                  />
                  <el-skeleton v-else :rows="3" animated />
                </div>
              </div>

              <!-- 后续阶段配置 -->
              <div class="form-section">
                <div class="section-header" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
                  <h4 class="section-title" style="margin: 0;">阶段开关与辩论轮次 <span class="section-hint">所有阶段均可按需开启/关闭；分析师阶段由上方勾选决定，辩论阶段可调轮次</span></h4>
                  <div class="time-estimate" style="display: flex; align-items: center; gap: 6px; font-size: 14px; background: var(--el-color-success-light-9); padding: 4px 12px; border-radius: 12px; color: var(--el-color-success);">
                    <el-icon><Timer /></el-icon>
                    <span>预计总耗时: <strong>{{ estimatedTotalTime }}</strong> 分钟</span>
                  </div>
                </div>
                
                <el-alert
                  v-if="runWarnings.length"
                  type="warning"
                  show-icon
                  :closable="false"
                  style="margin-bottom: 12px;"
                  title="输入契约提示（不影响提交，缺失报告将在下游按缺失占位降级）"
                >
                  <ul style="margin: 4px 0 0 18px; padding: 0;">
                    <li v-for="(warn, idx) in runWarnings" :key="idx">{{ warn }}</li>
                  </ul>
                </el-alert>
                <div v-if="workflowSpec" class="phases-grid">
                  <StageSwitches
                    :spec-stages="workflowSpec.stages"
                    :spec-nodes="workflowSpec.nodes"
                    :states="stageStates"
                    :display-names="stageAgentNames"
                    @update:states="onStageStatesChange"
                  />
                </div>
                <div v-if="workflowSpec" class="stage-summary-hint">
                  已启用阶段：{{ enabledStageLabels || '无' }}<span v-if="skippedStageLabels"> · 已跳过阶段：{{ skippedStageLabels }}</span>
                </div>
                <RunPlanPreview
                  v-if="workflowSpec"
                  :plan="runPlan"
                  :spec-stages="workflowSpec.stages"
                />
              </div>

              <!-- 操作按钮 -->
              <div class="form-section">
                <div class="action-buttons" style="display: flex; justify-content: center; align-items: center; width: 100%; text-align: center;">
                  <el-button
                    type="primary"
                    size="large"
                    @click="submitBatchAnalysis"
                    :loading="submitting"
                    :disabled="stockCodes.length === 0"
                    class="submit-btn large-batch-btn"
                    style="width: 320px; height: 56px; font-size: 18px; font-weight: 700; border-radius: 16px;"
                  >
                    <el-icon><TrendCharts /></el-icon>
                    开始批量分析 ({{ stockCodes.length }}只)
                  </el-button>
                </div>
              </div>
            </el-form>
          </el-card>
        </el-col>

        <!-- 右侧：高级配置 -->
        <el-col :xs="24" :sm="24" :md="24" :lg="6" :xl="6" class="config-col">
          <el-card class="advanced-config-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <h3>高级配置</h3>
              </div>
            </template>

            <div class="config-content">
              <!-- AI模型配置组件 -->
              <ModelConfig
                v-model:analyst-model="modelSettings.analystModel"
                v-model:debate-model="modelSettings.debateModel"
                :available-models="availableModels"
              />

              <!-- 分析选项 -->
              <div class="config-section">
                <h4 class="config-title">分析选项</h4>
                <div class="analysis-options">
                  <div class="option-item">
                    <el-select v-model="batchForm.language" size="small" style="width: 100%">
                      <el-option label="中文" value="zh-CN" />
                      <el-option label="English" value="en-US" />
                    </el-select>
                    <div class="option-content">
                      <div class="option-name">语言偏好</div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- MCP工具选择 (已移除，统一在设置中管理) -->
              <!-- <div class="config-section">
                <h4 class="config-title">🛠️ MCP工具</h4>
                ...
              </div> -->
            </div>
          </el-card>
        </el-col>
      </el-row>
    </div>

    <!-- 股票预览 -->
    <el-card v-if="stockCodes.length > 0" class="stock-preview-card" shadow="never">
      <template #header>
        <div class="card-header">
          <h3>股票预览 ({{ stockCodes.length }}只)</h3>
          <el-button link @click="validateStocks">
            <el-icon><Check /></el-icon>
            验证股票代码
          </el-button>
        </div>
      </template>

      <div class="stock-grid">
        <div
          v-for="(code, index) in stockCodes"
          :key="index"
          class="stock-item"
          :class="{ invalid: invalidCodes.includes(code) }"
        >
          <span class="stock-code">{{ code }}</span>
          <el-button
            link
            size="small"
            @click="removeStock(index)"
            class="remove-btn"
          >
            <el-icon><Close /></el-icon>
          </el-button>
        </div>
      </div>

      <div v-if="invalidCodes.length > 0" class="invalid-notice">
        <el-alert
          title="发现无效股票代码"
          type="warning"
          :description="`以下股票代码可能无效：${invalidCodes.join(', ')}`"
          show-icon
          :closable="false"
        />
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted, computed, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Files, TrendCharts, Check, Close, Timer } from '@element-plus/icons-vue'
import { normalizeAnalystIds } from '@/constants/analysts'
import WorkflowSelector from '@/components/Workflow/WorkflowSelector.vue'
import StageSwitches, { type StageState } from '@/components/Workflow/StageSwitches.vue'
import NodeSelectGrid from '@/components/Workflow/NodeSelectGrid.vue'
import RunPlanPreview from '@/components/Workflow/RunPlanPreview.vue'
import { workflowApi, type ValidateRunResult, type WorkflowSpecDto } from '@/api/workflows'
import { loadStageToggles, saveStageToggles } from '@/utils/stageToggleMemory'
import { stageDisplayLabelWithMode } from '@/utils/workflowStageLabels'
import { configApi } from '@/api/config'
import { mcpApi } from '@/api/mcp'
import { agentConfigApi } from '@/api/agentConfigs'
import { loadAgentDisplayNames } from '@/utils/agentDisplayNames'
import type { MCPTool } from '@/types/mcp'
import { useRouter, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import ModelConfig from '@/components/ModelConfig.vue'
import { getMarketByStockCode } from '@/utils/market'
import { validateStockCode } from '@/utils/stockValidator'

// 路由实例（必须在顶层调用）
const router = useRouter()
const route = useRoute()

// 分析师接口
interface Analyst {
  id: string
  name: string
  description: string
  icon: string
  slug: string
}

const submitting = ref(false)
const stockInput = ref('')
const stockCodes = ref<string[]>([])  // 保留用于表单绑定
const symbols = ref<string[]>([])     // 标准化后的代码列表
const invalidCodes = ref<string[]>([])

// 动态分析师列表
const analysts = ref<Analyst[]>([])
const loadingAnalysts = ref(false)

// 分析师图标映射（返回图标名，由 NodeSelectGrid 解析渲染）
const getAnalystIcon = (slug: string) => {
  const map: Record<string, string> = {
    'financial-news-analyst': 'Document',
    'china-market-analyst': 'TrendCharts',
    'market-analyst': 'Histogram',
    'social-media-analyst': 'ChatDotRound',
    'fundamentals-analyst': 'DataAnalysis',
    'short-term-capital-analyst': 'Wallet',
    'bull-researcher': 'TrendCharts',
    'bear-researcher': 'TrendCharts'
  }
  // 简单的启发式映射
  if (slug.includes('news')) return 'Document'
  if (slug.includes('market')) return 'TrendCharts'
  if (slug.includes('social')) return 'ChatDotRound'
  if (slug.includes('fund')) return 'DataAnalysis'
  if (slug.includes('capital')) return 'Wallet'
  
  return map[slug] || 'User'
}

// 阶段 2-4 报告显示名映射（后端配置统一构建，前端不写死智能体名称）
const stageAgentNames = ref<Record<string, string>>({})

// 获取分析师列表
const fetchAnalysts = async () => {
  loadingAnalysts.value = true
  try {
    // 并行拉取阶段1列表与全阶段显示名映射
    const [res, names] = await Promise.all([
      agentConfigApi.getPhase(1),
      loadAgentDisplayNames(),
    ])
    stageAgentNames.value = names
    if (res.success && res.data && res.data.customModes) {
      horizonDefaults.value = res.data.horizon_defaults || null
      analysts.value = res.data.customModes.map(mode => ({
        id: mode.slug, // 使用 slug 作为唯一标识
        name: mode.name,
        description: mode.description || mode.name,
        icon: getAnalystIcon(mode.slug),
        slug: mode.slug
      }))
      
      // 默认勾选：取配置中 default_selected 的智能体；配置未声明任何默认值时全选兜底。
      // 用户已保存的偏好（onMounted 后段回填）优先于此默认值。
      if (batchForm.analysts.length === 0) {
        const hasExplicitDefaults = res.data.customModes.some(
          (mode) => typeof mode.default_selected === 'boolean'
        )
        batchForm.analysts = hasExplicitDefaults
          ? res.data.customModes.filter((mode) => mode.default_selected).map((mode) => mode.slug)
          : analysts.value.map((a) => a.id)
      }
    } else {
      analysts.value = []
      batchForm.analysts = []
    }
  } catch (error) {
    console.error('Failed to fetch analysts:', error)
    analysts.value = []
    batchForm.analysts = []
  } finally {
    loadingAnalysts.value = false
    // 竞态兜底：工作流 spec 先于分析师列表到达时，pool 裁剪在此补跑
    if (workflowSpec.value && batchForm.analysts.length) {
      const prunable = prunableSlugs(workflowSpec.value)
      batchForm.analysts = batchForm.analysts.filter((s) => prunable.has(s))
    }
  }
}

// 模型设置（初始为空，由后端设置或第一个启用模型填充）
const modelSettings = ref({
  analystModel: '',
  debateModel: ''
})

// 可用的模型列表（从配置中获取）
const availableModels = ref<any[]>([])

// MCP工具列表
const mcpTools = ref<MCPTool[]>([])
const loadingMcpTools = ref(false)

const batchForm = reactive({
  title: '',
  description: '',
  analysts: [] as string[],  // 将在 onMounted 中加载
  horizon: 'short' as 'short' | 'mid' | 'long',  // 投资期限（short=7/mid=20/long=60 交易日）
  mcpTools: [] as string[],
  language: 'zh-CN'
})

// 投资期限选项（与后端 app/core/horizons.py 对齐）
const HORIZON_OPTIONS = [
  { value: 'short', label: '短线·7日', text: '短线' },
  { value: 'mid', label: '中线·20日', text: '中线' },
  { value: 'long', label: '长线·60日', text: '长线' },
] as const

// 各期限档位推荐分析师池（后端 agent-configs phase=1 下发；null=后端未提供，切档不联动）
const horizonDefaults = ref<Record<string, string[]> | null>(null)

// ── 工作流通用化状态（P5-e）──
// 工作流选择 + spec 驱动的阶段开关；旧 phaseN_* 字段由 stageStates 映射兼容发送
const workflowSlug = ref('')
const workflowSpec = ref<WorkflowSpecDto | null>(null)
const stageStates = ref<Record<string, StageState>>({})
const runErrors = ref<string[]>([])
const runWarnings = ref<string[]>([])
const runPlan = ref<ValidateRunResult['plan'] | undefined>(undefined)

/** 被跳过的阶段（用户显式关闭）：NodeSelectGrid 灰显其成员选择 */
const skippedStageIds = computed(() =>
  (workflowSpec.value?.stages || [])
    .filter((s) => s.mode !== 'parallel_batch' && stageStates.value[s.id]?.enabled === false)
    .map((s) => s.id),
)

const enabledStageLabels = computed(() =>
  (workflowSpec.value?.stages || [])
    .filter((s) => s.mode === 'parallel_batch' || stageStates.value[s.id]?.enabled !== false)
    .map((s) => stageDisplayLabelWithMode(s))
    .join('、'),
)
const skippedStageLabels = computed(() =>
  (workflowSpec.value?.stages || [])
    .filter((s) => s.mode !== 'parallel_batch' && stageStates.value[s.id]?.enabled === false)
    .map((s) => stageDisplayLabelWithMode(s))
    .join('、'),
)

/** 可裁剪成员 = 各 parallel_batch 阶段的成员（pool → 全体分析师；显式枚举 → refs） */
const prunableSlugs = (spec: WorkflowSpecDto): Set<string> => {
  const prunable = new Set<string>()
  for (const stage of spec.stages) {
    if (stage.mode !== 'parallel_batch') continue
    if (stage.pool) {
      for (const a of analysts.value) prunable.add(a.slug)
    } else {
      for (const ref of stage.nodes || []) prunable.add(ref.ref)
    }
  }
  return prunable
}

/** 加载工作流 spec：重置阶段开关（全部阶段取用户上次记忆，缺省启用；
 * 轮数取记忆 ?? spec 声明），并把已选分析师裁剪到新工作流的可裁剪集合 */
const applyWorkflowSpec = (spec: WorkflowSpecDto) => {
  workflowSpec.value = spec
  const remembered = loadStageToggles(spec.slug)
  const nextStates: Record<string, StageState> = {}
  for (const stage of spec.stages) {
    const memo = remembered[stage.id]
    nextStates[stage.id] = {
      enabled: stage.mode === 'parallel_batch' ? true : (memo?.enabled ?? true),
      rounds: memo?.rounds ?? stage.rounds ?? 1,
    }
  }
  stageStates.value = nextStates
  saveStageToggles(
    spec.slug,
    nextStates,
    spec.stages.map((s) => s.id),
  )

  const prunable = prunableSlugs(spec)
  batchForm.analysts = batchForm.analysts.filter((s) => prunable.has(s))
  scheduleValidateRun()
}

const fetchWorkflowSpec = async (slug: string) => {
  if (!slug) return
  try {
    const res = await workflowApi.get(slug)
    applyWorkflowSpec(res.data.workflow)
  } catch (error) {
    console.error('获取工作流详情失败', error)
    workflowSpec.value = null
    runErrors.value = ['工作流加载失败，请刷新重试']
    runWarnings.value = []
  }
}

watch(workflowSlug, (slug) => {
  runErrors.value = []
  runWarnings.value = []
  runPlan.value = undefined
  fetchWorkflowSpec(slug)
})

// 裁剪可行性校验（轻量编译 validate-run）：勾选/开关变化后防抖触发
let validateRunTimer: ReturnType<typeof setTimeout> | null = null
const scheduleValidateRun = () => {
  if (validateRunTimer) clearTimeout(validateRunTimer)
  validateRunTimer = setTimeout(validateRun, 400)
}

const validateRun = async () => {
  if (!workflowSlug.value || !workflowSpec.value) return
  try {
    const res = await workflowApi.validateRun({
      workflow_slug: workflowSlug.value,
      selected_nodes: batchForm.analysts,
      stage_overrides: buildStageOverrides(),
    })
    runErrors.value = res.data?.valid ? [] : res.data?.errors || []
    runWarnings.value = res.data?.valid ? res.data?.warnings || [] : []
    runPlan.value = res.data?.plan
  } catch (error) {
    // 校验接口异常不阻塞提交（后端提交时仍会校验）
    console.error('裁剪校验失败', error)
  }
}

const onSelectedNodesChange = (slugs: string[]) => {
  batchForm.analysts = slugs
  scheduleValidateRun()
}

/** 投资期限切档：推荐池与当前选择不一致时询问是否联动（取消则保留自选，期限本身已生效） */
const onHorizonChange = async (tier: string | number | boolean | undefined) => {
  if (typeof tier !== 'string') return
  const pool = horizonDefaults.value?.[tier]
  if (!pool || !workflowSpec.value) return
  // 只改当前工作流可裁剪的成员，非池内/不可裁剪的固定节点不动
  const prunable = prunableSlugs(workflowSpec.value)
  const next = pool.filter((slug) => prunable.has(slug))
  const current = batchForm.analysts
  if (next.length === current.length && next.every((s) => current.includes(s))) return
  const nameOf = (slug: string) => analysts.value.find((a) => a.slug === slug)?.name || slug
  const added = next.filter((s) => !current.includes(s)).map(nameOf)
  const removed = current.filter((s) => !next.includes(s)).map(nameOf)
  const diff = [
    added.length ? `新增 ${added.join('、')}` : '',
    removed.length ? `移除 ${removed.join('、')}` : '',
  ].filter(Boolean).join('，')
  try {
    await ElMessageBox.confirm(
      `是否将分析师池同步为${HORIZON_OPTIONS.find((o) => o.value === tier)?.text}期限推荐组合（${diff}）？`,
      '切换投资期限',
      { confirmButtonText: '同步推荐池', cancelButtonText: '保留自选', type: 'info' },
    )
    batchForm.analysts = next
    scheduleValidateRun()
  } catch {
    // 用户选择保留自选
  }
}

const onStageStatesChange = (states: Record<string, StageState>) => {
  stageStates.value = states
  if (workflowSpec.value) {
    saveStageToggles(
      workflowSpec.value.slug,
      states,
      workflowSpec.value.stages.map((s) => s.id),
    )
  }
  scheduleValidateRun()
}

/** 新参数 stage_overrides：各阶段开关与辩论轮次（优先于旧 phaseN_* 映射） */
const buildStageOverrides = (): Record<string, { enabled?: boolean; rounds?: number }> => {
  const overrides: Record<string, { enabled?: boolean; rounds?: number }> = {}
  for (const [stageId, state] of Object.entries(stageStates.value)) {
    const stage = workflowSpec.value?.stages.find((s) => s.id === stageId)
    // 分析师阶段由勾选列表决定，不发送 enabled，避免与 selected_nodes 冲突
    const entry: { enabled?: boolean; rounds?: number } =
      stage?.mode === 'parallel_batch' ? {} : { enabled: state.enabled !== false }
    if (stage?.mode === 'debate') entry.rounds = state.rounds
    overrides[stageId] = entry
  }
  return overrides
}

/** 旧 API 契约兼容映射：内置 stage id → phaseN_* 字段（自定义 stage 只走 stage_overrides） */
const buildPhasePayload = () => {
  const research = stageStates.value['research_debate']
  const risk = stageStates.value['risk_debate']
  return {
    phase2_enabled: research?.enabled === true,
    phase2_debate_rounds: research?.enabled ? research.rounds : 0,
    phase3_enabled: risk?.enabled === true,
    phase3_debate_rounds: risk?.enabled ? risk.rounds : 0,
    phase4_enabled: true,
    phase4_debate_rounds: 1,
  }
}

// 估算总耗时（分钟）：spec 驱动，批量总耗时 = 单只耗时 × 股票数
// 阶段摘要（模板使用）
const estimatedTotalTime = computed(() => {
  const spec = workflowSpec.value
  if (!spec) return 0
  let perStock = 5
  for (const stage of spec.stages) {
    const state = stageStates.value[stage.id]
    const enabled = stage.mode === 'parallel_batch' ? true : state?.enabled !== false
    if (!enabled) continue
    if (stage.mode === 'debate') perStock += 3 * (state?.rounds ?? stage.rounds ?? 1) + 1
    else if (stage.mode === 'single') perStock += 2
  }
  const stockCount = stockCodes.value.length || 1
  return perStock * stockCount
})

// 阶段开关已独立：Phase 2（辩论）和 Phase 3（风险辩论）可分别开关，交易员始终执行

// 使用通用校验器规范化代码，自动识别市场
const normalizeCodeSmart = (raw: string): { symbol?: string; error?: string } => {
  const code = String(raw || '').trim()
  if (!code) return { error: '空代码' }

  // 自动识别市场
  const v = validateStockCode(code)
  if (v.valid && v.normalizedCode) return { symbol: v.normalizedCode }

  return { error: v.message || '代码格式无效' }
}

const parseStockCodes = () => {
  const codes = stockInput.value
    .split('\n')
    .map(code => code.trim())
    .filter(code => code.length > 0)
    .filter((code, index, arr) => arr.indexOf(code) === index) // 去重

  const normalized: string[] = []
  const invalid: string[] = []
  for (const c of codes) {
    const { symbol } = normalizeCodeSmart(c)
    if (symbol) normalized.push(symbol)
    else invalid.push(c)
  }

  stockCodes.value = normalized
  symbols.value = [...normalized]
  invalidCodes.value = invalid
}

const clearStocks = () => {
  stockInput.value = ''
  stockCodes.value = []
  symbols.value = []
  invalidCodes.value = []
}

// 初始化模型设置
const initializeModelSettings = async () => {
  try {
    // 获取默认模型
    const defaultModels = await configApi.getDefaultModels()
    modelSettings.value.analystModel = defaultModels.analyst_model
    modelSettings.value.debateModel = defaultModels.debate_model

    // 获取所有可用的模型列表
    const llmConfigs = await configApi.getLLMConfigs()
    availableModels.value = (llmConfigs as any).filter((config: any) => config.enabled && config.model_type !== 'embedding')

    // 未设置默认模型时，回退到第一个启用的模型（不写死具体模型 ID）
    const firstModel = availableModels.value[0]?.model_name || ''
    if (!modelSettings.value.analystModel) modelSettings.value.analystModel = firstModel
    if (!modelSettings.value.debateModel) modelSettings.value.debateModel = firstModel

    console.log('✅ 加载模型配置成功:', {
      quick: modelSettings.value.analystModel,
      deep: modelSettings.value.debateModel,
      available: availableModels.value.length
    })
  } catch (error) {
    console.error('加载默认模型配置失败:', error)
    modelSettings.value.analystModel = ''
    modelSettings.value.debateModel = ''
  }
}

// 页面初始化
onMounted(async () => {
  await fetchAnalysts()
  await initializeModelSettings()

  // 加载MCP工具
  loadingMcpTools.value = true
  try {
    const res = await mcpApi.listTools()
    if (res.success && res.data) {
      mcpTools.value = res.data
    }
  } catch (error) {
    console.error('❌ 加载MCP工具失败:', error)
  } finally {
    loadingMcpTools.value = false
  }

  // 🆕 从用户偏好加载默认设置
  const authStore = useAuthStore()
  const userPrefs = authStore.user?.preferences

  if (userPrefs) {
    // 加载默认分析师（兼容旧的中文名称数据，统一转换为英文ID）
    if (userPrefs.default_analysts && userPrefs.default_analysts.length > 0) {
      batchForm.analysts = normalizeAnalystIds([...userPrefs.default_analysts])
    }

    console.log('✅ 批量分析已加载用户偏好设置:', {
      analysts: batchForm.analysts
    })
  }

  // 读取路由查询参数以便从筛选页预填充（路由参数优先级最高）
  applyRouteQuery()
})

/** 应用路由 query（筛选页批量分析入口）：预填股票代码并触发解析 */
const applyRouteQuery = () => {
  const q = route.query as any
  if (q?.stocks) {
    const parts = String(q.stocks).split(',').map((s) => s.trim()).filter(Boolean)
    stockCodes.value = parts
    stockInput.value = parts.join('\n')
    // 触发解析以更新 symbols
    parseStockCodes()
  }
}

// 同路由 query 变化（App.vue 按 route.name 复用组件实例）时重新预填
watch(() => route.query, () => {
  applyRouteQuery()
})

const removeStock = (index: number) => {
  const removedCode = stockCodes.value[index]
  stockCodes.value.splice(index, 1)
  
  // 更新输入框
  stockInput.value = stockCodes.value.join('\n')
  
  // 从无效列表中移除
  const invalidIndex = invalidCodes.value.indexOf(removedCode)
  if (invalidIndex > -1) {
    invalidCodes.value.splice(invalidIndex, 1)
  }
}

const validateStocks = async () => {
  // 按当前市场重新规范化并验证
  const invalid: string[] = []
  const valid: string[] = []
  for (const c of stockCodes.value) {
    const { symbol } = normalizeCodeSmart(c)
    if (symbol) valid.push(symbol)
    else invalid.push(c)
  }
  stockCodes.value = valid
  symbols.value = [...valid]
  invalidCodes.value = invalid

  if (invalid.length === 0) {
    ElMessage.success('所有股票代码验证通过')
  } else {
    ElMessage.warning(`发现 ${invalid.length} 个无效股票代码`)
  }
}

const submitBatchAnalysis = async () => {
  if (!batchForm.title) {
    ElMessage.warning('请输入批次标题')
    return
  }

  if (stockCodes.value.length === 0) {
    ElMessage.warning('请输入股票代码')
    return
  }

  if (stockCodes.value.length > 10) {
    ElMessage.warning('单次批量分析最多支持10只股票，请减少股票数量')
    return
  }

  if (!batchForm.analysts.length) {
    ElMessage.warning('请至少选择一个分析师')
    return
  }
  if (runErrors.value.length) {
    ElMessage.error(`当前配置无法执行：${runErrors.value[0]}`)
    return
  }

  try {
    await ElMessageBox.confirm(
      `确定要提交批量分析任务吗？\n批次：${batchForm.title}\n股票数量：${stockCodes.value.length}只`,
      '确认提交',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'info'
      }
    )

    submitting.value = true

    // 准备批量分析请求参数（真实API调用）
    const batchRequest = {
      title: batchForm.title,
      description: batchForm.description,
      symbols: symbols.value,
      stock_codes: symbols.value,  // 兼容字段
      workflow_slug: workflowSlug.value || undefined,
      parameters: {
        // 若全部代码可识别为同一市场则携带；否则省略让后端自行判断
        market_type: (() => {
          const markets = new Set(symbols.value.map(s => getMarketByStockCode(s)))
          return markets.size === 1 ? Array.from(markets)[0] : undefined
        })(),
        selected_analysts: normalizeAnalystIds(batchForm.analysts), // 确保使用英文ID
        selected_nodes: normalizeAnalystIds(batchForm.analysts),
        stage_overrides: buildStageOverrides(),
        // 投资期限（short/mid/long；后端 None/short=旧行为零漂移）
        horizon: batchForm.horizon,
        language: batchForm.language,
        analyst_model: modelSettings.value.analystModel,
        debate_model: modelSettings.value.debateModel,

        // 阶段配置（按顺序依赖，旧契约兼容）
        ...buildPhasePayload(),
        // MCP工具
        mcp_tools: batchForm.mcpTools
      }
    }

    // 调用真实的批量分析API
    const { analysisApi } = await import('@/api/analysis')
    const response = await analysisApi.startBatchAnalysis(batchRequest)

    if (!response?.success) {
      throw new Error(response?.message || '批量分析提交失败')
    }

    const { batch_id, total_tasks } = response.data

    // 显示成功提示并引导用户去批次详情页
    ElMessageBox.confirm(
      `✅ 批量分析任务已成功提交！\n\n📊 股票数量：${total_tasks}只\n📋 批次ID：${batch_id}\n\n任务正在后台执行中，最多同时执行3个任务，其他任务会自动排队等待。\n\n是否前往批次详情页查看进度？`,
      '提交成功',
      {
        confirmButtonText: '前往批次详情',
        cancelButtonText: '留在当前页面',
        type: 'success',
        distinguishCancelAndClose: true,
        closeOnClickModal: false
      }
    ).then(() => {
      // 用户点击"前往批次详情"（AnalysisBatchDetail 路由由批量详情页任务注册）
      router.push({ name: 'AnalysisBatchDetail', params: { batchId: batch_id } })
    }).catch((action) => {
      // 用户点击"留在当前页面"或关闭对话框
      if (action === 'cancel') {
        ElMessage.info('任务正在后台执行，您可以随时前往任务中心查看批次进度')
      }
    })

  } catch (error: any) {
    // 处理错误
    if (error !== 'cancel') {
      ElMessage.error(error.message || '批量分析提交失败')
    }
  } finally {
    submitting.value = false
  }
}

</script>

<style lang="scss" scoped>
.batch-analysis {
  min-height: 100vh;
  background: var(--el-bg-color-page);
  padding: 24px;

  .page-header {
    margin-bottom: 32px;

    .header-content {
      background: var(--el-bg-color);
      padding: 32px;
      border-radius: 16px;
      box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);
    }

    .title-section {
      .page-title {
        display: flex;
        align-items: center;
        font-size: 32px;
        font-weight: 700;
        color: var(--el-text-color-primary);
        margin: 0 0 8px 0;

        .title-icon {
          margin-right: 12px;
          color: var(--el-color-primary);
        }
      }

      .page-description {
        font-size: 16px;
        color: var(--el-text-color-secondary);
        margin: 0;
      }
    }
  }

  .analysis-container {
    .stock-list-card, .config-card {
      border-radius: 16px;
      border: none;
      box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);

      :deep(.el-card__header) {
        background: var(--app-card-header-bg, linear-gradient(135deg, #9e7e3e 0%, #6f5524 100%));
        color: var(--app-card-header-color, #fff8e7);
        border-radius: 16px 16px 0 0;
        padding: 18px 24px;
        border-bottom: 1px solid var(--el-border-color-lighter);

        .card-header {
          display: flex;
          justify-content: space-between;
          align-items: center;

          h3 {
            margin: 0;
            font-size: 18px;
            font-weight: 600;
            color: inherit;
          }
        }
      }

      :deep(.el-card__body) {
        padding: 24px;
      }
    }

    // 右侧高级配置卡片样式
    .advanced-config-card {
      border-radius: 16px;
      border: none;
      box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);

      :deep(.el-card__header) {
        background: var(--app-card-header-bg, linear-gradient(135deg, #9e7e3e 0%, #6f5524 100%));
        color: var(--app-card-header-color, #fff8e7);
        border-radius: 16px 16px 0 0;
        padding: 18px 24px;
        border-bottom: 1px solid var(--el-border-color-lighter);

        .card-header {
          display: flex;
          justify-content: space-between;
          align-items: center;

          h3 {
            margin: 0;
            font-size: 18px;
            font-weight: 600;
            color: inherit;
          }
        }
      }

      :deep(.el-card__body) {
        padding: 24px;
      }

      .config-content {
        .config-section {
          margin-bottom: 24px;

          &:last-child {
            margin-bottom: 0;
          }

          .config-title {
            font-size: 14px;
            font-weight: 600;
            color: var(--el-text-color-primary);
            margin: 0 0 12px 0;
          }

          .analysis-options {
            .option-item {
              display: flex;
              align-items: flex-start;
              gap: 12px;
              padding: 12px 0;
              border-bottom: 1px solid var(--el-border-color-lighter);

              &:last-child {
                border-bottom: none;
                padding-bottom: 0;
              }

              .option-content {
                flex: 1;

                .option-name {
                  font-size: 14px;
                  font-weight: 500;
                  color: var(--el-text-color-regular);
                  margin-bottom: 2px;
                }

                .option-desc {
                  font-size: 12px;
                  color: var(--el-text-color-secondary);
                }
              }
            }
          }
        }
      }
    }

    .stock-input-section {
      .input-area {
        margin-bottom: 24px;

        .stock-textarea {
          :deep(.el-textarea__inner) {
            border-radius: 12px;
            border: 2px solid var(--el-border-color);
            font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', monospace;
            font-size: 14px;
            line-height: 1.6;

            &:focus {
              border-color: var(--el-color-primary);
              box-shadow: 0 0 0 3px rgba(197, 165, 90, 0.1);
            }
          }
        }

        .input-actions {
          margin-top: 12px;
          display: flex;
          gap: 12px;
        }
      }

      .stock-preview {
        h4 {
          font-size: 16px;
          font-weight: 600;
          color: var(--el-text-color-primary);
          margin: 0 0 12px 0;
        }

        .stock-tags {
          display: flex;
          flex-wrap: wrap;
          gap: 8px;

          .stock-tag {
            font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', monospace;
            font-weight: 600;
          }
        }
      }

      .invalid-codes {
        margin-top: 16px;

        .invalid-list {
          margin-top: 8px;
          display: flex;
          flex-wrap: wrap;
          gap: 6px;
        }
      }
    }

    .batch-form {
      .form-section {
        margin-bottom: 32px;

        .section-title {
          font-size: 16px;
          font-weight: 600;
          color: var(--el-text-color-primary);
          margin: 0 0 16px 0;
          padding-bottom: 8px;
          border-bottom: 1px solid var(--el-border-color);
        }
      }

      .analysts-selection {
        .analysts-group {
          display: flex;
          flex-direction: column;
          gap: 12px;

          .analyst-option {
            .analyst-checkbox {
              width: 100%;

              :deep(.el-checkbox__label) {
                width: 100%;
              }

              :deep(.el-checkbox__input.is-checked .el-checkbox__inner) {
                background-color: var(--el-color-primary);
                border-color: var(--el-color-primary);
              }

              :deep(.el-checkbox__input.is-checked + .el-checkbox__label) {
                color: var(--el-color-primary);
              }

              .analyst-info {
                display: flex;
                flex-direction: column;
                gap: 4px;

                .analyst-name {
                  font-weight: 500;
                  color: var(--el-text-color-regular);
                }

                .analyst-desc {
                  font-size: 12px;
                  color: var(--el-text-color-secondary);
                }
              }
            }
          }
        }
      }
    }

    .action-section {
      margin-top: 24px !important;
      display: flex !important;
      justify-content: center !important;
      align-items: center !important;
      width: 100% !important;
      text-align: center !important;

      .submit-btn.el-button {
        width: 320px !important;
        height: 56px !important;
        font-size: 18px !important;
        font-weight: 700 !important;
        background: var(--app-primary-button-bg, linear-gradient(135deg, #c5a55a 0%, #9e7e3e 100%)) !important;
        color: var(--app-on-gold, #1a1714) !important;
        border: none !important;
        border-radius: 16px !important;
        transition: all 0.3s ease !important;
        box-shadow: 0 4px 15px rgba(197, 165, 90, 0.2) !important;
        min-width: 320px !important;
        max-width: 320px !important;

        &:hover {
          transform: translateY(-3px) !important;
          box-shadow: 0 12px 30px rgba(197, 165, 90, 0.4) !important;
          background: var(--app-primary-button-bg, linear-gradient(135deg, #c5a55a 0%, #9e7e3e 100%)) !important;
        }

        &:disabled {
          opacity: 0.6 !important;
          transform: none !important;
          box-shadow: 0 4px 15px rgba(197, 165, 90, 0.1) !important;
        }

        .el-icon {
          margin-right: 8px !important;
          font-size: 20px !important;
          color: inherit !important;
        }

        span {
          font-size: 18px !important;
          font-weight: 700 !important;
          color: inherit !important;
        }
      }
    }
  }
  .phases-grid {
    display: block;
    margin-bottom: 12px;
  }
}

@media (max-width: 1199px) {
  .config-col {
    margin-top: 16px;
  }
}

@media (max-width: 768px) {
  .batch-analysis {
    padding: 12px;

    .page-header .header-content {
      padding: 20px;
    }
  }
}
</style>

<style>
/* 全局样式确保按钮样式生效 */
.action-section {
  display: flex !important;
  justify-content: center !important;
  align-items: center !important;
  width: 100% !important;
  text-align: center !important;
}

.large-batch-btn.el-button {
  width: 320px !important;
  height: 56px !important;
  font-size: 18px !important;
  font-weight: 700 !important;
  background: var(--app-primary-button-bg, linear-gradient(135deg, #c5a55a 0%, #9e7e3e 100%)) !important;
  color: var(--app-on-gold, #1a1714) !important;
  border: none !important;
  border-radius: 16px !important;
  transition: all 0.3s ease !important;
  box-shadow: 0 4px 15px rgba(197, 165, 90, 0.2) !important;
  min-width: 320px !important;
  max-width: 320px !important;
}

.large-batch-btn.el-button:hover,
.large-batch-btn.el-button:focus {
  color: var(--app-on-gold, #1a1714) !important;
  transform: translateY(-3px) !important;
  box-shadow: 0 12px 30px rgba(197, 165, 90, 0.4) !important;
  background: var(--app-primary-button-bg, linear-gradient(135deg, #c5a55a 0%, #9e7e3e 100%)) !important;
}

.large-batch-btn.el-button:disabled {
  opacity: 0.6 !important;
  transform: none !important;
  box-shadow: 0 4px 15px rgba(197, 165, 90, 0.1) !important;
}

.large-batch-btn.el-button .el-icon {
  margin-right: 8px !important;
  font-size: 20px !important;
  color: inherit !important;
}

.large-batch-btn.el-button span {
  font-size: 18px !important;
  font-weight: 700 !important;
  color: inherit !important;
}
</style>
