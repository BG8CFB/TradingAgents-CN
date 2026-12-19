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
            每行输入一个股票代码，系统会合并重复代码。单次最多分析 10 只。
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
                  class="stock-textarea"
                />
                <div class="input-actions">
                  <el-button type="primary" @click="validateStocks" size="small">
                    校验股票代码
                  </el-button>
                  <el-button @click="clearStocks" size="small">清空</el-button>
                </div>
              </div>

              <!-- 股票预览 -->
              <div v-if="stockCodes.length > 0" class="stock-preview">
                <h4>股票预览（已合并重复代码）</h4>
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
                  title="请先修改或删除无效代码"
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
                  <h4 class="section-title" style="margin: 0;">阶段开关与辩论轮次 <span class="section-hint">按需开启或关闭各阶段，辩论阶段可调轮次</span></h4>
                  <div class="time-estimate" style="display: flex; align-items: center; gap: 6px; font-size: 14px; background: var(--el-color-success-light-9); padding: 4px 12px; border-radius: 12px; color: var(--el-color-success);">
                    <el-icon><Timer /></el-icon>
                    <span>预计总耗时: <strong>{{ estimatedTotalTime }}</strong> 分钟</span>
                  </div>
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
                <div class="action-section">
                  <el-button
                    type="primary"
                    size="large"
                    @click="submitBatchAnalysis"
                    :loading="submitting"
                    :disabled="!stockCodes.length || invalidCodes.length > 0 || stockCodes.length > 10"
                    class="submit-btn large-batch-btn"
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

  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted, watch, toRef, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Files, TrendCharts, Timer } from '@element-plus/icons-vue'
import { normalizeAnalystIds } from '@/constants/analysts'
import WorkflowSelector from '@/components/Workflow/WorkflowSelector.vue'
import StageSwitches from '@/components/Workflow/StageSwitches.vue'
import NodeSelectGrid from '@/components/Workflow/NodeSelectGrid.vue'
import RunPlanPreview from '@/components/Workflow/RunPlanPreview.vue'
import { useAnalysisWorkflow, HORIZON_OPTIONS } from '@/composables/useAnalysisWorkflow'
import { configApi } from '@/api/config'
import { mcpApi } from '@/api/mcp'
import type { MCPTool } from '@/types/mcp'
import { useRouter, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import ModelConfig from '@/components/ModelConfig.vue'
import { getMarketByStockCode } from '@/utils/market'
import { parseStockList, removeBatchSymbol } from '@/utils/stockValidator'

// 路由实例（必须在顶层调用）
const router = useRouter()
const route = useRoute()

const submitting = ref(false)
const stockInput = ref('')
// 预览、校验和请求都从当前文本获取规范代码，删除标签不能留下另一份待提交名单。
const parsedInput = computed(() => parseStockList(stockInput.value))
const stockCodes = computed(() => parsedInput.value.symbols)
const invalidCodes = computed(() => parsedInput.value.invalid)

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

// 工作流配置（加载/阶段开关记忆/选择裁剪/预览校验/旧参数映射）与单股页共用
const {
  workflowSlug,
  workflowSpec,
  stageStates,
  runErrors,
  runWarnings,
  runPlan,
  skippedStageIds,
  enabledStageLabels,
  skippedStageLabels,
  estimatedTotalTime,
  analysts,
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
  selectedAnalysts: toRef(batchForm, 'analysts'),
  stockCount: () => stockCodes.value.length || 1,
})

const clearStocks = () => {
  stockInput.value = ''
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

onMounted(async () => {
  const preferred = useAuthStore().user?.preferences?.default_analysts
  if (preferred?.length) applyPreferenceAnalysts(normalizeAnalystIds([...preferred]))
  await Promise.all([fetchAnalysts(), initializeModelSettings(), loadMcpTools()])
})

const loadMcpTools = async () => {
  loadingMcpTools.value = true
  try {
    const res = await mcpApi.listTools()
    if (res.success && res.data) mcpTools.value = res.data
  } catch (error) {
    console.error('加载 MCP 工具失败', error)
  } finally {
    loadingMcpTools.value = false
  }
}

// 同路由复用时只处理股票参数的变化，异步加载完毕不再覆盖用户输入。
watch(() => route.query.stocks, (stocks) => {
  if (stocks) stockInput.value = String(stocks).split(',').join('\n')
}, { immediate: true })

const removeStock = (index: number) => {
  const symbol = stockCodes.value[index]
  if (symbol) stockInput.value = removeBatchSymbol(stockInput.value, symbol)
}

const validateStocks = () => {
  if (invalidCodes.value.length) ElMessage.warning(`请修正 ${invalidCodes.value.length} 个无效代码`)
  else if (!stockCodes.value.length) ElMessage.warning('请输入股票代码')
  else if (stockCodes.value.length > 10) ElMessage.warning('单次批量分析最多支持 10 只股票')
  else ElMessage.success(`已识别 ${stockCodes.value.length} 只股票，重复代码已合并`)
}

const submitBatchAnalysis = async () => {
  if (submitting.value) return
  if (!batchForm.title) {
    ElMessage.warning('请输入批次标题')
    return
  }

  if (!stockCodes.value.length || invalidCodes.value.length || stockCodes.value.length > 10) {
    validateStocks()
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
  if (!ensureWorkflowReady()) return

  try {
    const submittedSymbols = [...stockCodes.value]
    await ElMessageBox.confirm(
      `确定要提交批量分析任务吗？\n批次：${batchForm.title}\n股票数量：${stockCodes.value.length}只`,
      '确认提交',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'info'
      }
    )
    if (!ensureWorkflowReady()) return
    if (invalidCodes.value.length || stockCodes.value.join(',') !== submittedSymbols.join(',')) {
      ElMessage.warning('股票名单已变化，请核对后重新提交')
      return
    }
    submitting.value = true

    // 准备批量分析请求参数（真实API调用）
    const batchRequest = {
      title: batchForm.title,
      description: batchForm.description,
      symbols: submittedSymbols,
      stock_codes: submittedSymbols,  // 兼容字段
      workflow_slug: workflowSlug.value || undefined,
      parameters: {
        // 若全部代码可识别为同一市场则携带；否则省略让后端自行判断
        market_type: (() => {
          const markets = new Set(submittedSymbols.map(s => getMarketByStockCode(s)))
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
    const totalTasks = Number.isFinite(Number(total_tasks)) ? Number(total_tasks) : submittedSymbols.length

    // 显示成功提示并引导用户去批次详情页
    let goDetail = false
    try {
      await ElMessageBox.confirm(
        `批量分析已提交。\n\n股票数量：${totalTasks} 只\n批次号：${batch_id}\n\n任务将在后台执行，同时处理数量取决于服务并发配置，其余任务自动排队等待。\n\n是否前往批次详情页查看进度？`,
        '提交成功',
        {
          confirmButtonText: '前往批次详情',
          cancelButtonText: '留在当前页面',
          type: 'success',
          distinguishCancelAndClose: true,
          closeOnClickModal: false
        }
      )
      goDetail = true
    } catch (action) {
      // 用户点击"留在当前页面"或关闭对话框
      if (action === 'cancel') {
        ElMessage.info('任务正在后台执行，您可以随时前往任务中心查看批次进度')
      }
    }
    if (goDetail) {
      await router.push({ name: 'AnalysisBatchDetail', params: { batchId: batch_id } })
    }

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
      display: flex;
      justify-content: center;
      margin-top: 24px;

      .submit-btn.el-button {
        width: min(100%, 320px);
        min-width: 0;
        height: 52px;
        font-size: 17px;
        font-weight: 600;
        border-radius: 14px;
        white-space: normal;

        .el-icon { margin-right: 8px; }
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
.stage-summary-hint {
  margin: 10px 0 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

</style>
