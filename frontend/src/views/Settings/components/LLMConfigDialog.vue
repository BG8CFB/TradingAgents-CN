<template>
  <el-dialog
    :model-value="visible"
    :title="isEdit ? '编辑大模型配置' : '添加大模型配置'"
    width="640px"
    :append-to-body="true"
    @update:model-value="handleVisibleChange"
    @close="handleClose"
  >
    <el-form
      ref="formRef"
      :model="formData"
      :rules="rules"
      label-width="110px"
      class="compact-form"
    >
      <!-- 基础配置 -->
      <el-form-item label="供应商" prop="provider">
        <div class="control-row">
          <el-select
            v-model="formData.provider"
            placeholder="选择供应商"
            @change="handleProviderChange"
            :loading="providersLoading"
            class="control-main"
          >
            <el-option
              v-for="provider in availableProviders"
              :key="provider.name"
              :label="provider.display_name"
              :value="provider.name"
            />
          </el-select>
          <el-button
            :icon="Refresh"
            :loading="providersLoading"
            @click="() => loadProviders(true)"
            title="刷新供应商列表"
          />
        </div>
      </el-form-item>

      <el-form-item label="模型ID" prop="model_name">
        <div class="control-row">
          <el-select
            v-model="selectedModelKey"
            placeholder="选择模型或输入自定义模型ID"
            filterable
            clearable
            allow-create
            default-first-option
            @change="handleModelSelect"
            class="control-main"
          >
            <el-option
              v-for="model in modelOptions"
              :key="model.value"
              :label="model.label"
              :value="model.value"
            >
              <div style="display: flex; flex-direction: column;">
                <span>{{ model.label }}</span>
                <span style="font-size: 12px; color: var(--el-text-color-secondary);">代码: {{ model.value }}</span>
              </div>
            </el-option>
          </el-select>
          <el-button
            :icon="Refresh"
            :loading="fetchingModels"
            :disabled="!formData.provider"
            @click="fetchModels"
            title="从厂家API获取最新模型列表"
          >
            获取模型
          </el-button>
        </div>
        <div class="form-tip">
          可从列表选择或直接输入模型ID（如 glm-4-flash、qwen-turbo）
        </div>
      </el-form-item>

      <el-form-item label="显示名称" prop="model_display_name">
        <el-input
          v-model="formData.model_display_name"
          placeholder="模型显示名称，如：Qwen3 Flash - 快速经济"
        />
      </el-form-item>

      <el-form-item label="模型类型" prop="model_type">
        <el-radio-group v-model="formData.model_type">
          <el-radio value="chat">对话模型</el-radio>
          <el-radio value="embedding">向量模型</el-radio>
        </el-radio-group>
        <div class="form-tip">
          {{ isEmbedding
            ? '向量模型用于知识库/记忆检索（OpenAI 兼容 /v1/embeddings 协议），不参与分析与辩论'
            : '对话模型用于分析师、辩论与交易决策' }}
        </div>
      </el-form-item>

      <el-form-item v-if="!isEmbedding" label="用途" prop="suitable_roles">
        <el-checkbox-group v-model="formData.suitable_roles">
          <el-checkbox value="analyst">
            <span>快速分析</span>
            <span class="role-hint">数据收集、工具调用</span>
          </el-checkbox>
          <el-checkbox value="debate">
            <span>深度分析</span>
            <span class="role-hint">推理、决策</span>
          </el-checkbox>
        </el-checkbox-group>
        <div class="form-tip">不选则默认为"两者都适合"</div>
      </el-form-item>

      <el-form-item label="模型参数">
        <div class="param-grid">
          <div class="param-cell">
            <div class="param-label">单次输出上限(Token)</div>
            <el-input-number
              v-model="formData.max_tokens"
              :min="100"
              :max="maxTokensLimit"
              :step="100"
              class="param-input"
            />
          </div>
          <div class="param-cell">
            <div class="param-label">上下文窗口(Token)</div>
            <el-input-number
              v-model="formData.context_window"
              :min="1000"
              :max="10000000"
              :step="1000"
              :placeholder="contextWindowPlaceholder"
              class="param-input"
            />
          </div>
          <div class="param-cell">
            <div class="param-label">温度</div>
            <el-input-number
              v-model="formData.temperature"
              :min="0"
              :max="2"
              :step="0.1"
              :precision="1"
              class="param-input"
            />
          </div>
          <div class="param-cell">
            <div class="param-label">超时(秒)</div>
            <el-input-number
              v-model="formData.timeout"
              :min="10"
              :max="300"
              :step="10"
              class="param-input"
            />
          </div>
          <div class="param-cell">
            <div class="param-label">并发上限</div>
            <el-input-number
              v-model="formData.max_concurrency"
              :min="1"
              :max="50"
              :step="1"
              class="param-input"
            />
            <div class="form-tip">同时在途请求数上限（进程内灵活占位）</div>
          </div>
          <div class="param-cell" v-if="!isEmbedding">
            <div class="param-label">思考强度</div>
            <el-select
              v-model="formData.thinking_effort"
              placeholder="默认"
              class="param-input"
            >
              <el-option
                v-for="opt in THINKING_EFFORT_OPTIONS"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
            <div class="form-tip">{{ thinkingHint }}</div>
          </div>
          <div class="param-cell" v-if="isEmbedding">
            <div class="param-label">向量维度</div>
            <el-input-number
              v-model="formData.embedding_dimension"
              :min="64"
              :max="8192"
              :step="128"
              placeholder="留空用模型默认"
              class="param-input"
            />
            <div class="form-tip">留空用模型默认维度；修改后需在知识库页重建索引</div>
          </div>
        </div>
      </el-form-item>

      <el-form-item label="启用状态">
        <el-switch v-model="formData.enabled" />
      </el-form-item>

      <!-- 高级设置（折叠） -->
      <el-collapse v-model="advancedOpen" class="advanced-collapse">
        <el-collapse-item title="高级设置" name="advanced">
          <el-form-item label="API地址" prop="api_base">
            <el-input
              v-model="formData.api_base"
              placeholder="可选，留空使用厂家默认地址"
            />
          </el-form-item>

          <el-form-item label="重试次数" prop="retry_times">
            <el-input-number
              v-model="formData.retry_times"
              :min="0"
              :max="10"
            />
          </el-form-item>

          <el-form-item label="思考预算(Token)">
            <el-input-number
              v-model="formData.thinking_budget"
              :min="1024"
              :max="128000"
              :step="1024"
              placeholder="留空不开启"
            />
            <div class="form-tip">仅 Anthropic 协议生效：显式预算优先于思考强度档位换算（留空则按档位换算）；开启后过程视图可见思考内容</div>
          </el-form-item>

          <el-divider content-position="left">定价配置</el-divider>

          <el-form-item label="输入价格">
            <el-input-number
              v-model="formData.input_price_per_1k"
              :min="0"
              :step="0.0001"
              :controls="false"
              placeholder="每1000个token的价格"
            />
            <span class="ml-2 text-gray-500">{{ formData.currency || 'CNY' }}/1K tokens</span>
          </el-form-item>

          <el-form-item label="输出价格">
            <el-input-number
              v-model="formData.output_price_per_1k"
              :min="0"
              :step="0.0001"
              :controls="false"
              placeholder="每1000个token的价格"
            />
            <span class="ml-2 text-gray-500">{{ formData.currency || 'CNY' }}/1K tokens</span>
          </el-form-item>

          <el-form-item label="货币单位">
            <el-select v-model="formData.currency" placeholder="选择货币单位">
              <el-option label="人民币 (CNY)" value="CNY" />
              <el-option label="美元 (USD)" value="USD" />
              <el-option label="欧元 (EUR)" value="EUR" />
            </el-select>
          </el-form-item>

          <el-divider content-position="left">其他设置</el-divider>

          <el-form-item label="优先级">
            <el-input-number
              v-model="formData.priority"
              :min="0"
              :max="100"
            />
            <span class="ml-2 text-gray-500">数值越大优先级越高</span>
          </el-form-item>

          <el-form-item label="描述">
            <el-input
              v-model="formData.description"
              type="textarea"
              :rows="2"
              placeholder="可选"
            />
          </el-form-item>
        </el-collapse-item>
      </el-collapse>
    </el-form>

    <template #footer>
      <div class="dialog-footer">
        <el-button @click="handleClose">取消</el-button>
        <el-button type="primary" @click="handleSubmit" :loading="loading">
          {{ isEdit ? '更新' : '添加' }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { FormInstance, FormRules } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { configApi, type LLMProvider, type LLMConfig, validateLLMConfig } from '@/api/config'
import { getModelCapability } from '@/api/modelCapabilities'
import {
  DEFAULT_MAX_TOKENS,
  DEFAULT_TEMPERATURE,
  DEFAULT_TIMEOUT,
  DEFAULT_RETRY_TIMES,
  MAX_TOKENS_MAX,
  DEFAULT_CONTEXT_WINDOW,
  THINKING_EFFORT_OPTIONS,
  suggestThinkingEffort,
} from '@/constants/llmDefaults'

interface Props {
  visible: boolean
  config?: LLMConfig | null
}

const props = withDefaults(defineProps<Props>(), {
  config: null
})

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'success': []
}>()

const formRef = ref<FormInstance>()
const loading = ref(false)
const providersLoading = ref(false)
const fetchingModels = ref(false)
const availableProviders = ref<LLMProvider[]>([])
const advancedOpen = ref<string[]>([])
const autoFilledFields = ref<string[]>([])
const router = useRouter()

const isEdit = computed(() => !!props.config)

const defaultFormData = {
  provider: '',
  model_name: '',
  model_display_name: '',
  api_base: '',
  max_tokens: DEFAULT_MAX_TOKENS,
  context_window: undefined as number | undefined,
  temperature: DEFAULT_TEMPERATURE,
  thinking_budget: undefined as number | undefined,
  thinking_effort: '' as string,
  timeout: DEFAULT_TIMEOUT,
  retry_times: DEFAULT_RETRY_TIMES,
  max_concurrency: 5,
  enabled: true,
  enable_memory: false,
  enable_debug: false,
  priority: 0,
  model_category: '',
  description: '',
  input_price_per_1k: 0,
  output_price_per_1k: 0,
  currency: 'CNY',
  suitable_roles: [] as string[],
  model_type: 'chat' as 'chat' | 'embedding',
  embedding_dimension: undefined as number | undefined,
}

// 向量模型分支：隐藏对话角色与思考档位，只关心 /v1/embeddings 参数
const isEmbedding = computed(() => formData.value.model_type === 'embedding')

const formData = ref({ ...defaultFormData })
const selectedModelKey = ref<string>('')

const rules: FormRules = {
  provider: [{ required: true, message: '请选择供应商', trigger: 'change' }],
  model_name: [{ required: true, message: '请输入或选择模型', trigger: 'blur' }],
}

// 模型选项相关
interface ModelInfo {
  name: string
  display_name: string
  input_price_per_1k?: number | null
  output_price_per_1k?: number | null
  context_length?: number | null
  max_tokens?: number | null
  currency?: string
}

const modelOptions = ref<Array<{ label: string; value: string }>>([])
const modelCatalog = ref<Record<string, Array<ModelInfo>>>({})
const DEFAULT_MAX_TOKENS_LIMIT = MAX_TOKENS_MAX

// 单次输出上限的校验上界：用模型目录的 max_tokens（输出能力），
// 不得把 context_length（输入窗口）误当输出上限
const maxTokensLimit = computed(() => {
  const models = modelCatalog.value[formData.value.provider]
  if (!models) return DEFAULT_MAX_TOKENS_LIMIT
  const info = models.find(m => m.name === formData.value.model_name)
  if (info?.max_tokens && info.max_tokens > 0) return info.max_tokens
  return DEFAULT_MAX_TOKENS_LIMIT
})

// 上下文窗口输入占位：显示目录 context_length（留空 = 自动继承）
const contextWindowPlaceholder = computed(() => {
  const models = modelCatalog.value[formData.value.provider]
  const info = models?.find(m => m.name === formData.value.model_name)
  return info?.context_length && info.context_length > 0
    ? String(info.context_length)
    : String(DEFAULT_CONTEXT_WINDOW)
})

// 思考强度档位的厂家映射提示（口径与后端 thinking.py 一致；仅作展示，实际注入由后端判定）。
// 框架方言（vllm/llamacpp/ollama）按 provider 名判；云端方言按模型名判。
const thinkingHint = computed(() => {
  const effort = formData.value.thinking_effort
  if (!effort) return '留空不注入思考参数，保持模型默认行为'
  const provider = (formData.value.provider || '').toLowerCase()
  const name = (formData.value.model_name || '').split('/').pop()?.trim() || ''
  if (provider === 'vllm') {
    return 'vLLM：模板档位 + 可关思考（预算走 thinking_token_budget 硬上限）'
  }
  if (provider === 'llamacpp') {
    return 'llama.cpp：模板档位 + 可关思考（预算须服务端 --reasoning-budget 配置）'
  }
  if (provider === 'ollama') {
    return effort === 'off'
      ? 'Ollama /v1 不支持关闭思考，将不注入参数'
      : 'Ollama /v1：映射 reasoning_effort（低/中/高三档）'
  }
  if (!name) return '选择模型后按厂家方言自动映射'
  if (/^(o[134](-mini|-preview)?\b|gpt-5)/i.test(name)) {
    return effort === 'off' && !/^gpt-5/i.test(name)
      ? 'o 系不支持关闭，将不注入参数'
      : '映射 OpenAI reasoning_effort'
  }
  if (/deepseek-(v4|v3\.[12]|r1|reasoner)/i.test(name)) {
    return effort === 'off'
      ? 'DeepSeek 思考模型不可关闭，将不注入参数'
      : '映射 DeepSeek reasoning_effort（medium→high）'
  }
  if (/^(claude|anthropic)/i.test(name)) return '按档位换算思考预算 budget_tokens'
  return '未识别思考模型，将不注入参数'
})

const loadModelCatalog = async () => {
  try {
    const catalog = await configApi.getModelCatalog()
    const catalogMap: Record<string, ModelInfo[]> = {}
    ;(catalog as any).forEach((item: any) => {
      catalogMap[item.provider] = item.models
    })
    modelCatalog.value = catalogMap
  } catch {
    modelCatalog.value = {}
  }
}

const getModelOptions = (provider: string) => {
  const models = modelCatalog.value[provider]
  if (models && models.length > 0) {
    return models.map(m => ({
      label: m.display_name,
      value: m.name
    }))
  }
  return []
}

const getModelInfo = (provider: string, modelName: string): ModelInfo | null => {
  const models = modelCatalog.value[provider]
  if (!models) return null
  return models.find(m => m.name === modelName) || null
}

// 自动填充能力数据（从后端 DEFAULT_MODEL_CAPABILITIES）
const autoFillCapabilities = async (modelName: string) => {
  try {
    const resp = await getModelCapability(modelName) as any
    const data = resp?.data || resp
    if (data) {
      if (data.description && !formData.value.description) {
        formData.value.description = data.description
      }
    }
  } catch {
    autoFilledFields.value = []
  }
}

// 从厂家 API 获取最新模型列表
const fetchModels = async () => {
  if (!formData.value.provider) return
  const provider = availableProviders.value.find(p => p.name === formData.value.provider)
  if (!provider?.id) {
    ElMessage.warning('未找到该厂家的配置信息')
    return
  }

  fetchingModels.value = true
  try {
    const result = await configApi.fetchProviderModels(provider.id) as any
    if (result.success && result.models?.length > 0) {
      // 更新本地 modelCatalog 和下拉选项
      const models = result.models.map((m: any) => ({
        name: m.id || m.name,
        display_name: m.name || m.id,
        input_price_per_1k: m.input_price_per_1k ?? null,
        output_price_per_1k: m.output_price_per_1k ?? null,
        context_length: m.context_length ?? null,
        max_tokens: m.max_tokens ?? null,
        currency: m.currency || undefined,
      }))
      modelCatalog.value[formData.value.provider] = models
      modelOptions.value = models.map((m: any) => ({
        label: m.display_name,
        value: m.name,
      }))
      ElMessage.success(`获取到 ${models.length} 个模型`)
    } else {
      ElMessage.warning(result.message || '未获取到模型，请检查厂家 API 地址和密钥')
    }
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '获取模型列表失败')
  } finally {
    fetchingModels.value = false
  }
}

// 处理供应商变更
const handleProviderChange = async (provider: string) => {
  modelOptions.value = getModelOptions(provider)

  if (modelOptions.value.length === 0) {
    await loadModelCatalog()
    modelOptions.value = getModelOptions(provider)

    if (modelOptions.value.length > 0) {
      ElMessage.success(`已加载 ${modelOptions.value.length} 个可用模型`)
    }
  }

  formData.value.model_name = ''
  formData.value.input_price_per_1k = 0
  formData.value.output_price_per_1k = 0
  formData.value.currency = 'CNY'
  autoFilledFields.value = []
}

// 处理模型选择
const handleModelSelect = async (modelCode: string) => {
  if (!modelCode) {
    selectedModelKey.value = ''
    formData.value.model_name = ''
    return
  }

  // 无论列表选择还是自定义输入，都同步到 formData
  formData.value.model_name = modelCode

  // 新增模式：按模型名智能预填思考强度（思考模型给推荐档，非思考模型回到不干预；
  // 编辑模式不覆盖已保存配置）；向量模型不走思考档位
  if (!isEdit.value && !isEmbedding.value) {
    formData.value.thinking_effort = suggestThinkingEffort(modelCode)
  }

  const selectedModel = modelOptions.value.find(m => m.value === modelCode)
  if (selectedModel) {
    // 列表中存在的模型：自动填充显示名称、价格等
    formData.value.model_display_name = selectedModel.label

    const modelInfo = getModelInfo(formData.value.provider, modelCode)
    if (modelInfo) {
      if (modelInfo.input_price_per_1k !== undefined && modelInfo.input_price_per_1k !== null) {
        formData.value.input_price_per_1k = modelInfo.input_price_per_1k
      }
      if (modelInfo.output_price_per_1k !== undefined && modelInfo.output_price_per_1k !== null) {
        formData.value.output_price_per_1k = modelInfo.output_price_per_1k
      }
      if (modelInfo.currency) {
        formData.value.currency = modelInfo.currency
      }
    }

    await autoFillCapabilities(modelCode)
  } else {
    formData.value.model_display_name = modelCode
  }
}

// 监听配置变化
watch(
  () => props.config,
  (config) => {
    if (config) {
      formData.value = {
        ...defaultFormData,
        ...config,
        input_price_per_1k: config.input_price_per_1k ?? defaultFormData.input_price_per_1k,
        output_price_per_1k: config.output_price_per_1k ?? defaultFormData.output_price_per_1k,
        currency: config.currency || defaultFormData.currency,
        model_display_name: config.model_display_name || '',
        suitable_roles: config.suitable_roles || [],
        context_window: config.context_window ?? undefined,
        thinking_budget: config.thinking_budget ?? undefined,
        thinking_effort: config.thinking_effort || '',
        max_concurrency: config.max_concurrency ?? 5,
        model_type: config.model_type || 'chat',
        embedding_dimension: config.embedding_dimension ?? undefined,
      }
      modelOptions.value = getModelOptions(config.provider)
      if (config.model_name) {
        selectedModelKey.value = config.model_name
      }
      autoFilledFields.value = []
    } else {
      formData.value = { ...defaultFormData, suitable_roles: [] }
      modelOptions.value = []
      selectedModelKey.value = ''
      autoFilledFields.value = []
    }
  },
  { immediate: true }
)

watch(
  () => props.visible,
  async (visible) => {
    if (visible) {
      await Promise.all([loadProviders(), loadModelCatalog()])

      if (props.config) {
        formData.value = {
          ...defaultFormData,
          ...props.config,
          input_price_per_1k: props.config.input_price_per_1k ?? defaultFormData.input_price_per_1k,
          output_price_per_1k: props.config.output_price_per_1k ?? defaultFormData.output_price_per_1k,
          currency: props.config.currency || defaultFormData.currency,
          model_display_name: props.config.model_display_name || '',
          suitable_roles: props.config.suitable_roles || [],
          context_window: props.config.context_window ?? undefined,
          thinking_budget: props.config.thinking_budget ?? undefined,
          thinking_effort: props.config.thinking_effort || '',
          max_concurrency: props.config.max_concurrency ?? 5,
          model_type: props.config.model_type || 'chat',
          embedding_dimension: props.config.embedding_dimension ?? undefined,
        }
        modelOptions.value = getModelOptions(props.config.provider)
        if (props.config.model_name) {
          selectedModelKey.value = props.config.model_name
        }
      } else {
        formData.value = { ...defaultFormData, suitable_roles: [] }
        if (formData.value.provider) {
          modelOptions.value = getModelOptions(formData.value.provider)
        } else {
          modelOptions.value = []
        }
        selectedModelKey.value = ''
      }
      autoFilledFields.value = []
    }
  }
)

const handleVisibleChange = (value: boolean) => {
  emit('update:visible', value)
}

const handleClose = () => {
  emit('update:visible', false)
  formRef.value?.resetFields()
  advancedOpen.value = []
  autoFilledFields.value = []
}

const handleSubmit = async () => {
  if (!formRef.value) return

  try {
    await formRef.value.validate()

    const errors = validateLLMConfig(formData.value)
    if (errors.length > 0) {
      ElMessage.error(`配置验证失败: ${errors.join(', ')}`)
      return
    }

    loading.value = true

    // 处理 suitable_roles：如果两个都选了或都没选，设为 both
    if (formData.value.suitable_roles.includes('analyst') && formData.value.suitable_roles.includes('debate')) {
      formData.value.suitable_roles = ['both']
    } else if (formData.value.suitable_roles.length === 0) {
      formData.value.suitable_roles = ['both']
    }

    const submitData = { ...formData.value } as any

    // 思考档位空串 → null（未设置语义；后端校验同样容忍空串，此处保证库内不留空串）
    submitData.thinking_effort = submitData.thinking_effort || null

    // 向量模型：维度留空 → null（模型默认）；思考参数不适用，清空
    if (submitData.model_type === 'embedding') {
      submitData.embedding_dimension = submitData.embedding_dimension || null
      submitData.thinking_effort = null
      submitData.thinking_budget = null
    }

    if ('api_key' in submitData) {
      delete submitData.api_key
    }

    await configApi.updateLLMConfig(submitData)

    ElMessage.success(isEdit.value ? '模型配置更新成功' : '模型配置添加成功')
    emit('success')
    handleClose()

    // 向量模型配置变更后旧索引不兼容，引导去知识库页重建
    if (submitData.model_type === 'embedding' && submitData.enabled) {
      try {
        await ElMessageBox.confirm(
          '向量模型配置已保存。旧索引与新的模型/维度不兼容，需重建知识库索引后生效。',
          '需要重建知识库索引',
          { confirmButtonText: '前往重建', cancelButtonText: '稍后再说', type: 'warning' },
        )
        router.push('/knowledge?tab=index')
      } catch {
        // 用户选择稍后处理
      }
    }
  } catch (error) {
    ElMessage.error(isEdit.value ? '模型配置更新失败' : '模型配置添加失败')
  } finally {
    loading.value = false
  }
}

const loadProviders = async (showSuccessMessage = false) => {
  providersLoading.value = true
  try {
    const providers = await configApi.getLLMProviders()
    availableProviders.value = (providers as any).filter((p: any) => p.is_active)

    if (showSuccessMessage) {
      ElMessage.success(`已刷新供应商列表，共 ${availableProviders.value.length} 个`)
    }

    if (!isEdit.value && !formData.value.provider && availableProviders.value.length > 0) {
      formData.value.provider = availableProviders.value[0].name
      await handleProviderChange(formData.value.provider)
    }
  } catch {
    ElMessage.error('加载厂家列表失败')
  } finally {
    providersLoading.value = false
  }
}

onMounted(() => {
  loadProviders()
  loadModelCatalog()
})
</script>

<style lang="scss" scoped>
// 单屏适配：收紧弹窗 body 与表单项间距，默认态（高级设置折叠）1080p 无滚动
:deep(.el-dialog__body) {
  padding: 12px 20px;
}

.compact-form {
  :deep(.el-form-item) {
    margin-bottom: 14px;
  }
}

// 输入控件 + 按钮并排行（右缘对齐，控件吃满剩余宽度）
.control-row {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  width: 100%;

  .control-main {
    flex: 1;
    min-width: 0;
  }
}

// 参数区：3 列 grid 两行（含并发上限），小屏降级 2 列
.param-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px 16px;
  width: 100%;
}

.param-input {
  width: 100%;
}

@media (max-width: 700px) {
  .param-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}

.dialog-footer {
  text-align: right;
}

.ml-2 {
  margin-left: 8px;
}

.text-gray-500 {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.form-tip {
  font-size: 12px;
  color: var(--el-text-color-placeholder);
  margin-top: 4px;
}

.role-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-left: 4px;
}

.param-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-bottom: 4px;
}

.auto-fill-notice {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: var(--el-color-success-light-9);
  border-radius: 4px;
  margin-bottom: 16px;

  .auto-fill-text {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}

.advanced-collapse {
  margin-top: 16px;
  border: none;

  :deep(.el-collapse-item__header) {
    background: var(--el-fill-color-lighter);
    padding: 0 12px;
    border-radius: 4px;
    border: none;
    font-weight: 500;
    color: var(--el-text-color-secondary);
  }

  :deep(.el-collapse-item__wrap) {
    border: none;
  }

  :deep(.el-collapse-item__content) {
    padding-top: 16px;
  }
}

:deep(.el-select-dropdown__item) {
  height: auto;
  line-height: 1.5;
  padding: 8px 20px;

  span {
    display: inline-block;
  }
}
</style>
