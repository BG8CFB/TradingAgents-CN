<template>
  <div class="single-analysis">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="title-section">
          <h1 class="page-title">
            <el-icon class="title-icon"><Document /></el-icon>
            单股分析
          </h1>
          <p class="page-description">
            AI驱动的智能股票分析，多维度评估投资价值与风险
          </p>
        </div>
      </div>
    </div>

    <!-- 进行中任务提示（点击跳转详情页） -->
    <el-alert
      v-if="runningTaskId"
      type="info"
      show-icon
      class="running-task-banner"
      @close="runningTaskId = ''"
    >
      <template #title>
        有进行中的分析任务，
        <el-link type="primary" :underline="false" @click="goToRunningTask">点击查看</el-link>
      </template>
    </el-alert>

    <!-- 主要分析表单 -->
    <div class="analysis-container">
      <el-row :gutter="24">
        <!-- 左侧：基础配置 -->
        <el-col :xs="24" :sm="24" :md="24" :lg="18" :xl="18">
          <el-card class="main-form-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <h3>分析配置</h3>
                <el-tag type="info" size="small">必填信息</el-tag>
              </div>
            </template>

            <el-steps :active="currentStep" finish-status="success" align-center class="wizard-steps">
              <el-step title="选股与分析配置" description="代码/期限/工作流、勾选分析师、开关阶段与辩论轮次" />
              <el-step title="确认启动" description="检查运行计划并开始分析" />
            </el-steps>

            <el-form :model="analysisForm" label-width="100px" class="analysis-form">
              <!-- 股票信息 -->
              <div v-show="currentStep === 0" class="form-section">
                <h4 class="section-title"><el-icon><TrendCharts /></el-icon> 股票信息</h4>
                <el-row :gutter="16">
                  <el-col :span="12">
                    <el-form-item label="股票代码" required>
                      <el-input
                        v-model="analysisForm.stockCode"
                        placeholder="如：000001、AAPL、700、1810"
                        clearable
                        size="large"
                        class="stock-input"
                        :class="{ 'is-error': stockCodeError }"
                        @blur="validateStockCodeInput"
                        @input="onStockCodeInput"
                      >
                        <template #prefix>
                          <el-icon><TrendCharts /></el-icon>
                        </template>
                      </el-input>
                      <div v-if="stockCodeError" class="error-message">
                        <el-icon><WarningFilled /></el-icon>
                        {{ stockCodeError }}
                      </div>
                      <div v-else-if="stockCodeHelp" class="help-message">
                        <el-icon><InfoFilled /></el-icon>
                        {{ stockCodeHelp }}
                      </div>
                    </el-form-item>
                  </el-col>
                  <el-col :span="12">
                    <el-form-item label="市场类型">
                      <el-select
                        v-model="analysisForm.market"
                        placeholder="选择市场"
                        size="large"
                        style="width: 100%"
                        @change="onMarketChange"
                      >
                        <el-option label="🇨🇳 A股市场" value="A股">
                          <span>🇨🇳 A股市场</span>
                          <span style="color: var(--el-text-color-secondary); font-size: 12px; margin-left: 8px;">（6位数字）</span>
                        </el-option>
                        <el-option label="🇺🇸 美股市场" value="美股">
                          <span>🇺🇸 美股市场</span>
                          <span style="color: var(--el-text-color-secondary); font-size: 12px; margin-left: 8px;">（1-5个字母）</span>
                        </el-option>
                        <el-option label="🇭🇰 港股市场" value="港股">
                          <span>🇭🇰 港股市场</span>
                          <span style="color: var(--el-text-color-secondary); font-size: 12px; margin-left: 8px;">（1-5位数字）</span>
                        </el-option>
                      </el-select>
                    </el-form-item>
                  </el-col>
                </el-row>

                <el-form-item label="分析日期">
                  <el-date-picker
                    v-model="analysisForm.analysisDate"
                    type="date"
                    placeholder="选择分析基准日期"
                    size="large"
                    style="width: 100%"
                    :disabled-date="disabledDate"
                  />
                </el-form-item>
                <el-form-item label="投资期限">
                  <el-radio-group v-model="analysisForm.horizon" @change="onHorizonChange">
                    <el-radio-button
                      v-for="opt in HORIZON_OPTIONS"
                      :key="opt.value"
                      :value="opt.value"
                    >
                      {{ opt.label }}
                    </el-radio-button>
                  </el-radio-group>
                  <div class="help-message">
                    <el-icon><InfoFilled /></el-icon>
                    买卖建议、止盈止损与结算阅卷均按所选期限的交易日窗口执行
                  </div>
                </el-form-item>
                <el-form-item label="工作流">
                  <WorkflowSelector v-model="workflowSlug" :preferred-slug="routeWorkflowSlug" />
                </el-form-item>
              </div>

              <!-- 智能体选择（工作流感知的裁剪区） -->
              <div v-show="currentStep === 0" class="form-section">
                <h4 class="section-title"><el-icon><User /></el-icon> 智能体选择 <span class="section-hint">点击卡片勾选参与本次分析的分析师，至少保留 1 位</span></h4>
                <el-alert
                  v-if="analystLoadError"
                  :title="analystLoadError"
                  type="error"
                  show-icon
                  :closable="false"
                  style="margin-bottom: 12px"
                >
                  <template #default>
                    <el-button size="small" link type="primary" @click="fetchAnalysts">重试</el-button>
                  </template>
                </el-alert>
                <NodeSelectGrid
                  v-if="workflowSpec"
                  :spec="workflowSpec"
                  :selected="analysisForm.selectedAnalysts"
                  :agents="analysts"
                  :display-names="stageAgentNames"
                  :validation-errors="runErrors"
                  :validation-warnings="runWarnings"
                  :disabled-stage-ids="skippedStageIds"
                  @update:selected="onSelectedNodesChange"
                />
                <el-skeleton v-else :rows="3" animated />
              </div>

              <!-- 后续阶段配置 -->
              <div v-show="currentStep === 0" class="form-section">
                <div class="section-header">
                  <h4 class="section-title"><el-icon><DataAnalysis /></el-icon> 阶段开关与辩论轮次 <span class="section-hint">按需开启或关闭各阶段，辩论阶段可调轮次</span></h4>
                  <div class="time-estimate" style="display: flex; align-items: center; gap: 6px; font-size: 14px; background: var(--el-color-success-light-9); padding: 4px 12px; border-radius: 12px; color: var(--el-color-success);">
                    <el-icon><Timer /></el-icon>
                    <span>预计总耗时: <strong>{{ estimatedTotalTime }}</strong> 分钟</span>
                  </div>
                </div>
                
                <!-- 数据预拉取开关 -->
                <div style="display: flex; justify-content: space-between; align-items: center; padding: 10px 14px; margin-bottom: 12px; border: 1px solid var(--el-border-color-lighter); border-radius: 10px;">
                  <div style="display: flex; align-items: center; gap: 6px;">
                    <span style="font-size: 14px; font-weight: 600;"><el-icon style="vertical-align: -2px; margin-right: 4px;"><TrendCharts /></el-icon>分析前获取最新数据</span>
                    <el-tooltip content="开启后，分析开始前会先从数据源拉取该股票的最新数据（日线、财务、新闻等）到标准库；关闭则直接使用库内已有数据，速度更快" placement="top">
                      <el-icon style="color: var(--el-text-color-secondary); cursor: help;"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </div>
                  <el-switch v-model="analysisForm.prefetchData" />
                </div>

                <div v-if="workflowSpec" class="phases-grid">
                  <StageSwitches
                    :spec-stages="workflowSpec.stages"
                    :spec-nodes="workflowSpec.nodes"
                    :states="stageStates"
                    :display-names="stageAgentNames"
                    @update:states="onStageStatesChange"
                  />
                </div>
                <el-skeleton v-else :rows="3" animated />
              </div>

              <!-- 确认启动 -->
              <div v-show="currentStep === 1" class="form-section">
                <h4 class="section-title"><el-icon><CircleCheck /></el-icon> 确认分析配置</h4>
                <el-descriptions :column="2" border size="small" class="wizard-summary">
                  <el-descriptions-item label="股票代码">{{ analysisForm.stockCode || '未填写' }}</el-descriptions-item>
                  <el-descriptions-item label="市场">{{ analysisForm.market }}</el-descriptions-item>
                  <el-descriptions-item label="分析日期">{{ formatLocalDate(analysisForm.analysisDate) }}</el-descriptions-item>
                  <el-descriptions-item label="投资期限">{{ horizonLabel }}</el-descriptions-item>
                  <el-descriptions-item label="工作流">{{ workflowSlug || '默认工作流' }}</el-descriptions-item>
                  <el-descriptions-item label="分析师数量">{{ analysisForm.selectedAnalysts.length }} 个</el-descriptions-item>
                  <el-descriptions-item label="分析前获取最新数据">{{ analysisForm.prefetchData ? '开启' : '关闭（使用库内现有数据）' }}</el-descriptions-item>
                  <el-descriptions-item label="已启用阶段">{{ enabledStageLabels || '无' }}</el-descriptions-item>
                  <el-descriptions-item label="已跳过阶段">{{ skippedStageLabels || '无' }}</el-descriptions-item>
                  <el-descriptions-item label="预计耗时" :span="2">{{ estimatedTotalTime }} 分钟</el-descriptions-item>
                </el-descriptions>
                <el-alert
                  v-if="warningSummary"
                  type="warning"
                  show-icon
                  :closable="false"
                  style="margin: 12px 0;"
                  title="提示：部分步骤所需的报告未覆盖（可继续提交，缺失部分按占位降级）"
                >
                  <div style="font-size: 12px; line-height: 1.8;">{{ warningSummary }}</div>
                </el-alert>
                <el-alert
                  v-if="runErrors.length"
                  type="warning"
                  show-icon
                  :closable="false"
                  style="margin: 12px 0;"
                  title="当前配置存在问题，请返回上一步检查"
                >
                  <ul style="margin: 4px 0 0 18px; padding: 0;">
                    <li v-for="(err, idx) in runErrors" :key="idx">{{ err }}</li>
                  </ul>
                </el-alert>
                <h5 class="section-title" style="margin-top: 16px;">运行计划预览</h5>
                <RunPlanPreview
                  v-if="workflowSpec"
                  :plan="runPlan"
                  :spec-stages="workflowSpec.stages"
                />
                <el-empty v-else description="工作流定义加载中或不可用" :image-size="48" />
              </div>

              <!-- 操作按钮 -->
              <div v-show="currentStep === 1" class="form-section">
                <div class="action-buttons" style="display: flex; justify-content: center; align-items: center; width: 100%; text-align: center;">
                  <el-button
                    type="primary"
                    size="large"
                    @click="submitAnalysis"
                    :loading="submitting"
                    :disabled="!analysisForm.stockCode.trim()"
                    class="submit-btn large-analysis-btn"
                    style="width: 280px; height: 56px; font-size: 18px; font-weight: 700; border-radius: 16px;"
                  >
                    <el-icon><TrendCharts /></el-icon>
                    开始智能分析
                  </el-button>
                </div>
              </div>

              <!-- 向导导航 -->
              <div class="wizard-nav">
                <el-button v-if="currentStep === 1" size="large" @click="currentStep = 0">上一步</el-button>
                <el-button v-if="currentStep === 0" type="primary" size="large" @click="goNextStep">下一步</el-button>
              </div>

            </el-form>
          </el-card>
        </el-col>

        <!-- 右侧：高级配置 -->
        <el-col :xs="24" :sm="24" :md="24" :lg="6" :xl="6" class="config-col">
          <el-card class="config-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <h3>高级配置</h3>
                <el-tag type="warning" size="small">可选设置</el-tag>
              </div>
            </template>

            <div class="config-content">
              <!-- AI模型配置 -->
              <div class="config-section">
                <h4 class="config-title"><el-icon><Cpu /></el-icon> AI 模型配置</h4>
                <el-alert
                  v-if="modelLoadError"
                  :title="modelLoadError"
                  type="warning"
                  show-icon
                  :closable="false"
                  class="model-load-alert"
                >
                  <template #default>
                    <el-button size="small" link type="primary" @click="initializeModelSettings">重试</el-button>
                  </template>
                </el-alert>
                <div class="model-config">
                  <div class="model-item">
                    <div class="model-label">
                      <span>分析师模型（一阶段）</span>
                      <el-tooltip content="用于一阶段分析师（市场分析、新闻分析、基本面分析等），推荐选择低幻觉、数字敏感的模型" placement="top">
                        <el-icon class="help-icon"><InfoFilled /></el-icon>
                      </el-tooltip>
                    </div>
                    <el-select v-model="modelSettings.analystModel" size="small" style="width: 100%" filterable :loading="modelsLoading" placeholder="请选择分析师模型">
                      <el-option
                        v-for="model in availableModels"
                        :key="`quick-${model.provider}/${model.model_name}`"
                        :label="model.model_display_name || model.model_name"
                        :value="model.model_name"
                      >
                        <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
                          <span style="flex: 1;">{{ model.model_display_name || model.model_name }}</span>
                          <div style="display: flex; align-items: center; gap: 4px;">
                            <!-- 能力等级徽章 -->
                            <el-tag
                              v-if="model.capability_level"
                              :type="getCapabilityTagType(model.capability_level)"
                              size="small"
                              effect="plain"
                            >
                              {{ getCapabilityText(model.capability_level) }}
                            </el-tag>
                            <!-- 角色标签 -->
                            <el-tag
                              v-if="isAnalystRole(model.suitable_roles)"
                              type="success"
                              size="small"
                              effect="plain"
                            >
                              ⚡分析师
                            </el-tag>
                            <span style="font-size: 12px; color: var(--el-text-color-secondary);">{{ model.provider }}</span>
                          </div>
                        </div>
                      </el-option>
                    </el-select>
                  </div>

                  <div class="model-item">
                    <div class="model-label">
                      <span>辩论推理模型（二至四阶段）</span>
                      <el-tooltip content="用于二至四阶段（辩论、风控、交易决策），推荐选择强逻辑推理能力的模型" placement="top">
                        <el-icon class="help-icon"><InfoFilled /></el-icon>
                      </el-tooltip>
                    </div>
                    <DeepModelSelector v-model="modelSettings.debateModel" :available-models="availableModels" type="debate" size="small" width="100%" :loading="modelsLoading" placeholder="请选择辩论推理模型" />
                  </div>
                </div>
              </div>

              <!-- 分析选项 -->
              <div class="config-section">
                <h4 class="config-title"><el-icon><Setting /></el-icon> 分析选项</h4>
                <div class="option-list">
                  <div class="option-item">
                    <div class="option-info">
                      <span class="option-name">语言偏好</span>
                    </div>
                    <el-select v-model="analysisForm.language" size="small" style="width: 100px">
                      <el-option label="中文" value="zh-CN" />
                      <el-option label="English" value="en-US" />
                    </el-select>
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
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted, computed, watch, toRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  Document,
  TrendCharts,
  InfoFilled,
  WarningFilled,
  Timer,
  QuestionFilled,
  User,
  Setting,
  DataAnalysis,
  CircleCheck,
  Cpu,
} from '@element-plus/icons-vue'
import { analysisApi, type SingleAnalysisRequest } from '@/api/analysis'
import { stocksApi } from '@/api/stocks'
import { useAppStore } from '@/stores/app'
import { useAuthStore } from '@/stores/auth'
import { configApi } from '@/api/config'
import { mcpApi } from '@/api/mcp'
import type { MCPTool } from '@/types/mcp'
import DeepModelSelector from '@/components/DeepModelSelector.vue'
import WorkflowSelector from '@/components/Workflow/WorkflowSelector.vue'
import NodeSelectGrid from '@/components/Workflow/NodeSelectGrid.vue'
import StageSwitches from '@/components/Workflow/StageSwitches.vue'
import RunPlanPreview from '@/components/Workflow/RunPlanPreview.vue'
import { useAnalysisWorkflow, HORIZON_OPTIONS } from '@/composables/useAnalysisWorkflow'
import { formatLocalDate } from '@/utils/datetime'
import { normalizeAnalystIds } from '@/constants/analysts'
import { validateStockCode, getStockCodeFormatHelp } from '@/utils/stockValidator'
import { normalizeMarketForAnalysis, getMarketByStockCode } from '@/utils/market'

// 市场类型定义
type MarketType = 'A股' | '美股' | '港股'

// 表单类型定义
interface AnalysisForm {
  stockCode: string
  symbol: string
  market: MarketType
  analysisDate: Date
  selectedAnalysts: string[]
  horizon: 'short' | 'mid' | 'long'
  mcpTools: string[]
  language: 'zh-CN' | 'en-US'
  prefetchData: boolean
}

// 使用store
const route = useRoute()
const router = useRouter()

const submitting = ref(false)
const currentStep = ref(0)
const horizonLabel = computed(() => HORIZON_OPTIONS.find((o) => o.value === analysisForm.horizon)?.text || HORIZON_OPTIONS.find((o) => o.value === analysisForm.horizon)?.label || analysisForm.horizon)

// 进行中任务提示（onMounted 轻量检查缓存发现 running 任务时展示，点击跳转详情页）
const runningTaskId = ref('')
const goNextStep = async () => {
  const code = analysisForm.stockCode.trim()
  if (!code) {
    ElMessage.warning('请先填写股票代码')
    return
  }
  validateStockCodeInput()
  if (stockCodeError.value) {
    return
  }
  if (!analysisForm.selectedAnalysts.length) {
    ElMessage.warning('请至少选择一个分析师维度')
    return
  }
  if (!enabledStageLabels.value) {
    ElMessage.warning('请至少启用一个阶段')
    return
  }
  currentStep.value = 1
}

const goToRunningTask = () => {
  if (runningTaskId.value) {
    router.push({ name: 'AnalysisTaskDetail', params: { taskId: runningTaskId.value } })
  }
}

// 模型设置（初始为空，由后端设置或第一个启用模型填充）
const modelsLoading = ref(false)
const modelLoadError = ref('')
const modelSettings = ref({
  analystModel: '',
  debateModel: ''
})

// 可用的模型列表（从配置中获取）
const availableModels = ref<{ model_name: string; model_display_name?: string; capability_level?: number; suitable_roles?: string[]; provider?: string }[]>([])

// MCP工具列表
const mcpTools = ref<MCPTool[]>([])
const loadingMcpTools = ref(false)

// 分析表单
const analysisForm = reactive<AnalysisForm>({
  stockCode: '',  // 保留用于表单绑定
  symbol: '',     // 标准化后的代码
  market: 'A股',
  analysisDate: new Date(),
  selectedAnalysts: [], // 将在 onMounted 中加载默认值
  horizon: 'short',     // 投资期限（short=7/mid=20/long=60 交易日）
  mcpTools: [],
  language: 'zh-CN',
  prefetchData: true // 分析前先从数据源拉取最新数据到标准库
})

const routeWorkflowSlug = computed(() =>
  typeof route.query.workflow_slug === 'string' ? route.query.workflow_slug.trim() : '',
)

// 工作流配置（加载/阶段开关记忆/选择裁剪/预览校验/旧参数映射）与单股页共用
const {
  workflowSlug,
  workflowSpec,
  stageStates,
  runErrors,
  runWarnings,
  warningSummary,
  runPlan,
  skippedStageIds,
  enabledStageLabels,
  skippedStageLabels,
  estimatedTotalTime,
  analysts,
  analystLoadError,
  stageAgentNames,
  fetchAnalysts,
  buildStageOverrides,
  buildPhasePayload,
  applyPreferenceAnalysts,
  onSelectedNodesChange,
  onStageStatesChange,
  onHorizonChange,
  ensureWorkflowReady,
} = useAnalysisWorkflow({
  selectedAnalysts: toRef(analysisForm, 'selectedAnalysts'),
})

// 股票代码验证相关
const stockCodeError = ref<string>('')
const stockCodeHelp = ref<string>('')

// 禁用日期
const disabledDate = (time: Date) => {
  return time.getTime() > Date.now()
}

// 股票代码输入时的处理
const onStockCodeInput = () => {
  // 清除错误信息
  stockCodeError.value = ''
  // 显示格式提示
  stockCodeHelp.value = getStockCodeFormatHelp(analysisForm.market)
}

// 市场类型变更时的处理
const onMarketChange = () => {
  // 重新验证股票代码
  if (analysisForm.stockCode.trim()) {
    validateStockCodeInput()
  } else {
    // 显示新市场的格式提示
    stockCodeHelp.value = getStockCodeFormatHelp(analysisForm.market)
  }
}

// 获取股票信息
const fetchStockInfo = async () => {
  const code = analysisForm.stockCode.trim()
  if (!code) return

  try {
    const res = await stocksApi.getQuote(code)
    if (!res.success || !res.data) {
      if (import.meta.env.DEV) console.warn('股票信息获取失败:', res.message)
    }
  } catch (error) {
    console.error('获取股票信息失败:', (error as any)?.message || error)
  }
}

// 验证股票代码输入
const validateStockCodeInput = () => {
  const code = analysisForm.stockCode.trim()

  if (!code) {
    stockCodeError.value = ''
    stockCodeHelp.value = ''
    return
  }

  // 验证股票代码格式
  const validation = validateStockCode(code, analysisForm.market)

  if (!validation.valid) {
    stockCodeError.value = validation.message || '股票代码格式不正确'
    stockCodeHelp.value = ''
  } else {
    stockCodeError.value = ''
    stockCodeHelp.value = `✓ ${validation.market}代码格式正确`

    // 自动更新市场类型（如果识别出的市场与当前选择不同）
    if (validation.market && validation.market !== analysisForm.market) {
      analysisForm.market = validation.market
      ElMessage.success(`已自动识别为${validation.market}`)
    }

    // 标准化代码
    if (validation.normalizedCode) {
      analysisForm.stockCode = validation.normalizedCode
    }
  }

  // 获取股票信息
  fetchStockInfo()
}

/** 应用路由 query（筛选页/仪表盘跳转入口）；路由参数优先级最高。
 * 返回是否携带了新的股票代码（true 时调用方跳过进行中任务的缓存检查） */
const applyRouteQuery = () => {
  const q = route.query as any
  const hasNewStock = !!q?.stock
  if (hasNewStock) {
    analysisForm.stockCode = String(q.stock)
    // 🔥 关键修复：如果有新的股票代码，清除旧任务缓存
    clearTaskCache()

    // 🆕 自动识别市场类型（如果URL中没有明确指定market参数）
    if (!q?.market) {
      const detectedMarket = getMarketByStockCode(analysisForm.stockCode)
      analysisForm.market = detectedMarket as MarketType
    }
  }
  if (q?.market) analysisForm.market = normalizeMarketForAnalysis(q.market) as MarketType
  return hasNewStock
}

// 页面初始化
onMounted(async () => {
  // 挂载请求治理：分析师列表 / 模型配置（默认模型+可用列表）/ MCP 工具三个独立请求
  // 并行发起（此前 getDefaultModels+getLLMConfigs 被 onMounted 内联块与
  // initializeModelSettings 重复请求两次），错误处理在各函数内部
  const loadMcpTools = async () => {
    loadingMcpTools.value = true
    try {
      const res = await mcpApi.listTools()
      if (res.success && res.data) {
        mcpTools.value = res.data
      }
    } catch (error) {
      console.error('加载MCP工具失败:', error)
    } finally {
      loadingMcpTools.value = false
    }
  }
  // 在任何异步等待前应用一次默认值，路由的股票与市场优先，后续手工输入始终保留。
  const prefs = useAuthStore().user?.preferences
  const market = prefs?.default_market || useAppStore().preferences.defaultMarket
  if (market) analysisForm.market = market as MarketType
  if (prefs?.default_analysts?.length) {
    applyPreferenceAnalysts(normalizeAnalystIds([...prefs.default_analysts]))
  }
  const hasNewStock = applyRouteQuery()
  await Promise.all([fetchAnalysts(), initializeModelSettings(), loadMcpTools()])

  // 轻量检查：缓存中有进行中任务时仅显示提示条（不再原地恢复）
  if (!hasNewStock && !analysisForm.stockCode.trim()) {
    await checkRunningTaskFromCache()
  }
})

// 同路由 query 变化（App.vue 按 route.name 复用组件实例）时重新应用股票/市场
watch(() => route.query, () => {
  applyRouteQuery()
})

// 提交分析
const submitAnalysis = async () => {
  const stockCode = analysisForm.stockCode.trim()
  if (!stockCode) {
    ElMessage.warning('请输入股票代码')
    return
  }

  // 验证股票代码格式
  const validation = validateStockCode(stockCode, analysisForm.market)
  if (!validation.valid) {
    ElMessage.error(validation.message || '股票代码格式不正确')
    stockCodeError.value = validation.message || '股票代码格式不正确'
    return
  }

  // 使用标准化后的代码
  analysisForm.symbol = validation.normalizedCode || stockCode.toUpperCase()

  if (analysisForm.selectedAnalysts.length === 0) {
    ElMessage.warning('请至少选择一个分析师')
    return
  }

  if (runErrors.value.length) {
    ElMessage.error(`当前配置无法执行：${runErrors.value[0]}`)
    return
  }
  if (!ensureWorkflowReady()) return

  submitting.value = true

  try {
    // 确保 analysisDate 是 Date 对象
    const analysisDate = analysisForm.analysisDate instanceof Date
      ? analysisForm.analysisDate
      : new Date(analysisForm.analysisDate)

    const request: SingleAnalysisRequest = {
      symbol: analysisForm.symbol,
      stock_code: analysisForm.symbol,  // 兼容字段
      workflow_slug: workflowSlug.value || undefined,
      parameters: {
        market_type: analysisForm.market,
        analysis_date: formatLocalDate(analysisDate),
        selected_analysts: normalizeAnalystIds(analysisForm.selectedAnalysts), // 旧字段兼容
        // 工作流通用化新参数：selected_nodes 优先于 selected_analysts
        selected_nodes: normalizeAnalystIds(analysisForm.selectedAnalysts),
        // 各阶段开关/轮次（优先于下方 phaseN_* 旧映射）
        stage_overrides: buildStageOverrides(),
        // 投资期限（short/mid/long；后端 None/short=旧行为零漂移）
        horizon: analysisForm.horizon,
        language: analysisForm.language,
        analyst_model: modelSettings.value.analystModel,
        debate_model: modelSettings.value.debateModel,
        // 旧阶段字段兼容映射（内置 stage id → phaseN_*）
        ...buildPhasePayload(),
        // MCP工具
        mcp_tools: analysisForm.mcpTools,
        // 数据预拉取
        prefetch_data: analysisForm.prefetchData
      }
    }

    const response = await analysisApi.startSingleAnalysis(request)

    ElMessage.success('分析任务已提交，正在处理中...')

    // 响应拦截器已返回 response.data，所以直接访问 response.data.task_id
    const taskId = response.data.task_id

    if (!taskId) {
      console.error('[Analysis] startAnalysis: 任务ID为空')
      ElMessage.error('任务ID获取失败，请重试')
      return
    }

    // 保存任务状态到缓存
    saveTaskToCache(taskId, {
      parameters: { ...analysisForm },
      submitTime: new Date().toISOString()
    })

    // 提交成功即跳转详情页（进度/结果/下载均在详情页展示）
    router.push({ name: 'AnalysisTaskDetail', params: { taskId } })

  } catch (error: any) {
    ElMessage.error(error.message || '提交分析失败')
  } finally {
    submitting.value = false
  }
}




// 初始化模型设置
const initializeModelSettings = async () => {
  modelsLoading.value = true
  modelLoadError.value = ''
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
    if (availableModels.value.length === 0) {
      modelLoadError.value = '未获取到可用模型，请先在「系统设置 → 模型配置」中启用模型'
    }
  } catch (error) {
    console.error('加载默认模型配置失败:', (error as any)?.message || error)
    modelSettings.value.analystModel = ''
    modelSettings.value.debateModel = ''
    modelLoadError.value = '模型配置加载失败，请检查后端服务后重试'
  } finally {
    modelsLoading.value = false
  }
}

// 任务状态缓存管理（按用户隔离：未登录不读写缓存）
const TASK_CACHE_DURATION = 30 * 60 * 1000 // 30分钟

const taskCacheKey = () => {
  const userId = useAuthStore().user?.id
  return userId ? `trading_analysis_task:${userId}` : null
}

// 保存任务状态到缓存
const saveTaskToCache = (taskId: string, taskData: any) => {
  const key = taskCacheKey()
  if (!key) return
  const cacheData = {
    taskId,
    taskData,
    timestamp: Date.now()
  }
  localStorage.setItem(key, JSON.stringify(cacheData))
}

// 从缓存获取任务状态
const getTaskFromCache = () => {
  const key = taskCacheKey()
  if (!key) return null
  try {
    const cached = localStorage.getItem(key)
    if (!cached) return null

    const cacheData = JSON.parse(cached)
    const now = Date.now()

    // 检查是否过期（30分钟）
    if (now - cacheData.timestamp > TASK_CACHE_DURATION) {
      localStorage.removeItem(key)
      return null
    }

    return cacheData
  } catch (error) {
    console.error('❌ 读取缓存失败:', error)
    localStorage.removeItem(key)
    return null
  }
}

// 清除任务缓存
const clearTaskCache = () => {
  const key = taskCacheKey()
  if (key) localStorage.removeItem(key)
}

// 轻量检查缓存中的任务：仍在运行则显示提示条（跳转详情页），终态则清理缓存
const checkRunningTaskFromCache = async () => {
  const cached = getTaskFromCache()
  if (!cached) return

  try {
    const response = await analysisApi.getTaskStatus(cached.taskId)
    const status = response.data // 响应拦截器已返回 response.data
    if (['running', 'pending', 'processing'].includes(status?.status)) {
      runningTaskId.value = cached.taskId
    } else {
      // 终态任务在详情页/任务中心查看，此处不再恢复
      clearTaskCache()
    }
  } catch (error) {
    // 查询失败（任务可能已不存在），清理缓存
    clearTaskCache()
  }
}

// 🆕 模型能力相关辅助函数

/**
 * 获取能力等级文本
 */
const getCapabilityText = (level: number): string => {
  const texts: Record<number, string> = {
    1: '⚡基础',
    2: '📊标准',
    3: '🎯高级',
    4: '🔥专业',
    5: '👑旗舰'
  }
  return texts[level] || '📊标准'
}

/**
 * 获取能力等级标签类型
 */
const getCapabilityTagType = (level: number): 'success' | 'info' | 'warning' | 'danger' => {
  if (level >= 4) return 'danger'
  if (level >= 3) return 'warning'
  if (level >= 2) return 'success'
  return 'info'
}

/**
 * 判断是否适合快速分析
 */
const isAnalystRole = (roles: string[] | undefined): boolean => {
  if (!roles || !Array.isArray(roles)) return false
  return roles.includes('analyst') || roles.includes('both')
}

// 阶段开关已 spec 驱动（StageSwitches）；可选阶段由工作流声明

// 监听模型选择变化
watch([() => modelSettings.value.analystModel, () => modelSettings.value.debateModel], () => {
  // checkModelSuitability() // Removed
})
</script>

<style lang="scss" scoped>
.single-analysis {
  min-height: 100vh;
  background: var(--el-bg-color-page);
  padding: 24px;

  .running-task-banner {
    margin-bottom: 16px;
  }

  .page-header {
    margin-bottom: 24px;

    .header-content {
      background: var(--el-bg-color);
      padding: 28px 32px;
      border-radius: 16px;
      border: 1px solid var(--el-border-color-lighter);
      box-shadow: 0 4px 20px rgba(0, 0, 0, 0.08);
    }

    .title-section {
      .page-title {
        display: flex;
        align-items: center;
        font-size: 30px;
        font-weight: 700;
        color: var(--el-text-color-primary);
        margin: 0 0 8px 0;

        .title-icon {
          margin-right: 12px;
          color: var(--el-color-primary);
        }
      }

      .page-description {
        font-size: 15px;
        color: var(--el-text-color-secondary);
        margin: 0;
      }
    }
  }

  .analysis-container {
    .main-form-card, .config-card {
      border-radius: 16px;
      border: 1px solid var(--el-border-color-lighter);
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
          gap: 12px;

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

    .analysis-form {
      .form-section {
        margin-bottom: 28px;
        width: 100%;
        display: flex;
        flex-direction: column;
      }

      .section-title {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        font-size: 16px;
        font-weight: 600;
        color: var(--el-text-color-primary);
        margin: 0 0 14px 0;
        padding-bottom: 8px;
        border-bottom: 1px solid var(--el-border-color);
      }

      .section-hint {
        font-size: 12px;
        font-weight: 400;
        color: var(--el-text-color-secondary);
      }

      .section-header {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        flex-wrap: wrap;
        gap: 10px;
        margin-bottom: 14px;

        .section-title {
          margin-bottom: 0;
          flex: 1;
          min-width: 260px;
        }
      }

      .stock-input {
        :deep(.el-input__inner) {
          font-weight: 600;
          text-transform: uppercase;
        }

        &.is-error {
          :deep(.el-input__inner) {
            border-color: var(--el-color-danger);
          }
        }
      }

      .error-message {
        display: flex;
        align-items: center;
        gap: 4px;
        margin-top: 8px;
        font-size: 12px;
        color: var(--el-color-danger);

        .el-icon {
          font-size: 14px;
        }
      }

      .help-message {
        display: flex;
        align-items: center;
        gap: 4px;
        margin-top: 8px;
        font-size: 12px;
        color: var(--el-color-success);

        .el-icon {
          font-size: 14px;
        }
      }
    }

    .config-card {
      .config-content {
        .config-section {
          margin-bottom: 24px;

          .config-title {
            font-size: 14px;
            font-weight: 600;
            color: var(--el-text-color-primary);
            margin: 0 0 12px 0;
            display: flex;
            align-items: center;
            gap: 8px;
          }

          .model-load-alert {
            margin-bottom: 12px;
          }

          .model-config {
            .model-item {
              margin-bottom: 16px;

              .model-label {
                display: flex;
                align-items: center;
                justify-content: space-between;
                margin-bottom: 8px;
                font-size: 13px;
                color: var(--el-text-color-regular);

                .help-icon {
                  color: var(--el-text-color-secondary);
                  cursor: help;
                }
              }
            }
          }

          .option-list {
            .option-item {
              display: flex;
              align-items: center;
              justify-content: space-between;
              padding: 12px 0;
              border-bottom: 1px solid var(--el-border-color-lighter);

              &:last-child {
                border-bottom: none;
              }

              .option-info {
                .option-name {
                  font-size: 14px;
                  font-weight: 500;
                  color: var(--el-text-color-regular);
                  display: block;
                }
              }
            }
          }
        }
      }
    }
  }
}

.time-estimate {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  background: var(--el-color-success-light-9);
  border: 1px solid var(--el-color-success-light-5);
  padding: 4px 12px;
  border-radius: 12px;
  color: var(--el-color-success);
  white-space: nowrap;
}

.phases-grid {
  display: block;
  margin-bottom: 8px;
}

@media (max-width: 1199px) {
  .config-col {
    margin-top: 16px;
  }
}

@media (max-width: 768px) {
  .single-analysis {
    padding: 12px;

    .page-header .header-content {
      padding: 20px;
    }

    .page-header .title-section .page-title {
      font-size: 24px;
    }
  }
}
</style>

<style>
/* 全局样式确保提交按钮在任意主题下对比度达标 */
.action-buttons {
  display: flex !important;
  justify-content: center !important;
  align-items: center !important;
  width: 100% !important;
  text-align: center !important;
}

.large-analysis-btn.el-button {
  width: 280px !important;
  height: 56px !important;
  font-size: 18px !important;
  font-weight: 700 !important;
  background: var(--app-primary-button-bg, linear-gradient(135deg, #c5a55a 0%, #9e7e3e 100%)) !important;
  color: var(--app-on-gold, #1a1714) !important;
  border: none !important;
  border-radius: 16px !important;
  transition: all 0.3s ease !important;
  box-shadow: 0 4px 15px rgba(197, 165, 90, 0.2) !important;
  min-width: 280px !important;
  max-width: 280px !important;
}

.large-analysis-btn.el-button:hover,
.large-analysis-btn.el-button:focus {
  transform: translateY(-2px) !important;
  box-shadow: 0 10px 24px rgba(197, 165, 90, 0.35) !important;
  color: var(--app-on-gold, #1a1714) !important;
}

.large-analysis-btn.el-button:disabled {
  opacity: 0.6 !important;
  transform: none !important;
  box-shadow: none !important;
}

.large-analysis-btn.el-button .el-icon {
  margin-right: 8px !important;
  font-size: 20px !important;
  color: inherit !important;
}

.large-analysis-btn.el-button span {
  font-size: 18px !important;
  font-weight: 700 !important;
  color: inherit !important;
}

.wizard-steps {
  margin: 0 0 22px;
}

.wizard-summary {
  margin-bottom: 12px;
}

.wizard-nav {
  display: flex;
  justify-content: center;
  gap: 12px;
  padding: 8px 0 4px;
}
</style>
