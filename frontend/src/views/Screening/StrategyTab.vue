<template>
  <div class="strategy-tab">
    <!-- 内置策略模板 -->
    <el-card shadow="never" class="strategy-panel">
      <template #header>
        <div class="card-header">
          <span>内置策略模板（{{ strategies.length }} 个）</span>
          <div class="date-control">
            <span class="date-label">截止日期</span>
            <el-date-picker
              v-model="asOfDate"
              type="date"
              size="small"
              placeholder="最新（默认）"
              value-format="YYYY-MM-DD"
              format="YYYY-MM-DD"
              clearable
              :editable="false"
              :disabled-date="isFutureDate"
              class="as-of-picker"
              @change="onDateChange"
            />
            <span v-if="asOf" class="as-of">因子截至 {{ asOf }}</span>
            <span v-if="resultDate" class="as-of">· 历史截止 {{ resultDate }}</span>
          </div>
        </div>
      </template>

      <div v-loading="strategiesLoading">
        <el-alert
          v-if="strategiesError"
          type="error"
          :closable="false"
          show-icon
          :title="`加载策略模板失败：${strategiesError}`"
          class="block-gap"
        >
          <el-button size="small" @click="loadStrategies">重试</el-button>
        </el-alert>
        <div v-if="strategies.length === 0 && !strategiesLoading && !strategiesError" class="empty-hint">
          暂无策略模板
        </div>
        <div class="strategy-cards">
          <el-card
            v-for="s in strategies"
            :key="s.id"
            shadow="hover"
            class="strategy-card"
            :class="{ active: selectedStrategyId === strategyKey(s) }"
            @click="selectStrategy(s)"
          >
            <div class="strategy-card-title">
              <span>{{ s.name }}</span>
              <el-tag v-if="s.is_default" type="primary" size="small">默认</el-tag>
              <el-tag :type="styleTagType(s.style)" size="small" effect="plain">
                {{ styleLabel(s.style) }}
              </el-tag>
              <el-tag type="info" size="small" effect="plain">Top {{ s.top_n }}</el-tag>
            </div>
            <p class="strategy-card-desc">{{ s.description || '暂无描述' }}</p>
            <div v-if="s.applicable_scene" class="strategy-card-line">
              <span class="line-label">适用场景</span>{{ s.applicable_scene }}
            </div>
            <div v-if="s.risks" class="strategy-card-line risk">
              <span class="line-label">风险提示</span>{{ s.risks }}
            </div>
            <div v-if="s.data_domains && s.data_domains.length" class="strategy-card-line">
              <span class="line-label">数据依赖</span>
              <span class="domain-tags">
                <el-tooltip
                  v-for="d in s.data_domains"
                  :key="d.domain"
                  placement="top"
                  :content="d.freshness || d.domain"
                >
                  <el-tag size="small" type="info" effect="plain">{{ domainLabel(d.domain) }}</el-tag>
                </el-tooltip>
              </span>
            </div>
            <div v-if="strategyConditionText(s)" class="strategy-card-line">
              <span class="line-label">筛选条件</span>{{ strategyConditionText(s) }}
            </div>
          </el-card>
        </div>
      </div>
    </el-card>

    <!-- 自定义策略模板 -->
    <el-card shadow="never" class="strategy-panel">
      <template #header>
        <div class="card-header">
          <span>自定义策略模板（{{ customStrategies.length }} 个）</span>
          <el-button type="primary" size="small" @click="openCreate">
            <el-icon><Plus /></el-icon>
            新建自定义策略
          </el-button>
        </div>
      </template>

      <div v-loading="customLoading">
        <el-alert
          v-if="customError"
          type="error"
          :closable="false"
          show-icon
          :title="`加载自定义策略失败：${customError}`"
          class="block-gap"
        >
          <el-button size="small" @click="loadCustomStrategies">重试</el-button>
        </el-alert>
        <div v-if="customStrategies.length === 0 && !customLoading && !customError" class="empty-hint">
          暂无自定义策略，点击右上角「新建自定义策略」创建自己的条件模板
        </div>
        <div class="strategy-cards">
          <el-card
            v-for="s in customStrategies"
            :key="s.id"
            shadow="hover"
            class="strategy-card"
            :class="{ active: selectedStrategyId === strategyKey(s) }"
            @click="selectStrategy(s)"
          >
            <div class="strategy-card-title">
              <span>{{ s.name }}</span>
              <el-tag type="success" size="small" effect="plain">自定义</el-tag>
              <el-tag :type="styleTagType(s.style)" size="small" effect="plain">
                {{ styleLabel(s.style) }}
              </el-tag>
              <el-tag type="info" size="small" effect="plain">Top {{ s.top_n }}</el-tag>
            </div>
            <p class="strategy-card-desc">{{ s.description || '暂无描述' }}</p>
            <div v-if="s.applicable_scene" class="strategy-card-line">
              <span class="line-label">适用场景</span>{{ s.applicable_scene }}
            </div>
            <div v-if="s.risks" class="strategy-card-line risk">
              <span class="line-label">风险提示</span>{{ s.risks }}
            </div>
            <div v-if="strategyConditionText(s)" class="strategy-card-line">
              <span class="line-label">筛选条件</span>{{ strategyConditionText(s) }}
            </div>
            <div class="custom-actions">
              <el-button size="small" type="primary" link @click.stop="selectStrategy(s)">运行</el-button>
              <el-button size="small" link @click.stop="openEdit(s)">编辑</el-button>
              <el-button
                size="small"
                type="danger"
                link
                :loading="deletingKey === (s.id || s.slug)"
                @click.stop="removeCustom(s)"
              >
                删除
              </el-button>
            </div>
          </el-card>
        </div>
      </div>
    </el-card>

    <!-- 策略结果 -->
    <el-card shadow="never" class="results-panel">
      <template #header>
        <div class="card-header">
          <span>
            策略结果（共 {{ total }} 只，当前显示 {{ items.length }} 只）
            <template v-if="currentStrategy"> · {{ currentStrategy.name }}</template>
            <template v-if="resultDate"> · 历史截止 {{ resultDate }}</template>
            <template v-else> · 最新数据</template>
          </span>
          <div class="header-actions">
            <el-button type="primary" :loading="runLoading" @click="runSelected">
              <el-icon><Search /></el-icon>
              重新运行
            </el-button>
            <el-button
              :disabled="items.length === 0"
              :loading="exporting === 'csv'"
              @click="exportResult('csv')"
            >
              <el-icon><Download /></el-icon>
              导出 CSV
            </el-button>
            <el-button
              :disabled="items.length === 0"
              :loading="exporting === 'json'"
              @click="exportResult('json')"
            >
              导出 JSON
            </el-button>
            <el-button
              type="warning"
              :disabled="selectedRows.length === 0 || insightLoading"
              :loading="insightLoading"
              @click="confirmInsight"
            >
              <el-icon><MagicStick /></el-icon>
              AI 快速研判{{ quotaRemaining !== null ? `（今日剩余 ${quotaRemaining} 次）` : '' }}
            </el-button>
          </div>
        </div>
      </template>

      <el-alert
        v-if="quotaRemaining !== null && quotaRemaining <= 0"
        type="warning"
        :closable="false"
        show-icon
        title="今日 AI 研判配额已用完，明日恢复或联系管理员调整配额"
        class="quota-alert"
      />

      <el-alert
        v-if="runError"
        type="error"
        :closable="false"
        show-icon
        :title="`策略运行失败：${runError}`"
        class="block-gap"
      >
        <el-button size="small" @click="retryRun">重试</el-button>
      </el-alert>

      <ScreeningResultMeta
        v-if="hasRun && !runError"
        :historical-date="resultDate"
        :exclusions="exclusions"
        :data-status="dataStatus"
      />

      <!-- 知识库→筛选：展示与本策略相关的已审核复盘经验与规则 -->
      <el-card v-if="hasRun" shadow="never" class="knowledge-panel">
        <template #header>
          <div class="card-header">
            <span>
              相关复盘经验与规则（{{ knowledgeEntries.length }}）
              <el-tag v-if="knowledgeFallback" size="small" type="info" effect="plain">同市场已审核经验</el-tag>
            </span>
            <el-button link type="primary" size="small" @click="goKnowledge">前往知识库</el-button>
          </div>
        </template>
        <div v-loading="knowledgeLoading">
          <el-alert
            v-if="knowledgeError"
            type="warning"
            :closable="false"
            show-icon
            :title="`相关经验加载失败：${knowledgeError}`"
          >
            <el-button size="small" @click="retryKnowledge">重试</el-button>
          </el-alert>
          <div v-else-if="knowledgeEntries.length === 0 && !knowledgeLoading" class="knowledge-empty">
            知识库暂无已审核的复盘经验；在验证任务完成人工复盘并沉淀知识条目后，这里会自动展示相关教训。
          </div>
          <ul v-else class="knowledge-list">
            <li v-for="k in knowledgeEntries" :key="k.entry_id" class="knowledge-item">
              <div class="knowledge-meta">
                <el-tag v-if="k.category" size="small" effect="plain">{{ k.category }}</el-tag>
                <span v-for="t in (k.tags || []).slice(0, 3)" :key="t" class="knowledge-tag">#{{ t }}</span>
              </div>
              <div class="knowledge-text">{{ k.lesson || k.summary || '（无正文）' }}</div>
            </li>
          </ul>
        </div>
      </el-card>

      <!-- 运行后空结果：展示策略自身的数据依赖说明，并引导去数据中心补数 -->
      <el-empty
        v-if="hasRun && !runLoading && !runError && items.length === 0"
        :image-size="160"
      >
        <template #description>
          <p class="empty-title">{{ resultDate ? `该策略在 ${resultDate} 无入选股票（因子数据可能尚未批算）` : '该策略今日无入选股票（因子数据可能尚未批算）' }}</p>
          <p v-if="currentStrategy?.description" class="empty-desc">
            策略依赖：{{ currentStrategy.description }}
          </p>
        </template>
        <el-button type="primary" @click="goDataCenter">前往数据中心</el-button>
      </el-empty>

      <el-table
        v-else
        :data="items"
        v-loading="runLoading"
        stripe
        @selection-change="onSelectionChange"
      >
        <el-table-column type="selection" width="55" />
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="expand-content">
              <div class="expand-factors">
                <el-tag
                  v-for="(v, k) in row.factors"
                  :key="k"
                  type="info"
                  effect="plain"
                  class="factor-tag"
                >
                  {{ factorLabel(String(k)) }}: {{ formatFactor(v) }}
                </el-tag>
              </div>
              <div v-if="row.signals.length || row.signal_items?.length" class="expand-signals">
                入选信号：{{ formatSignals(row.signal_items, row.signals) }}
              </div>
              <div v-if="row.factor_date || row.trade_date" class="expand-signals">
                <span class="expand-label">截面日期：</span>
                <el-tag v-if="row.factor_date" size="small" type="info" effect="plain" class="factor-tag">
                  因子 {{ row.factor_date }}
                </el-tag>
                <el-tag v-if="row.trade_date" size="small" type="info" effect="plain" class="factor-tag">
                  行情 {{ row.trade_date }}
                </el-tag>
              </div>
              <div v-if="row.hits && row.hits.length" class="expand-signals">
                <span class="expand-label">命中解释：</span>
                <el-tag
                  v-for="(h, i) in formatHits(row.hits, fields)"
                  :key="i"
                  size="small"
                  type="success"
                  effect="plain"
                  class="factor-tag"
                >
                  {{ h }}
                </el-tag>
              </div>
              <div v-if="row.missing_fields && row.missing_fields.length" class="expand-signals">
                <span class="expand-label">缺失字段：</span>
                <el-tag
                  v-for="f in row.missing_fields"
                  :key="f"
                  size="small"
                  type="warning"
                  effect="plain"
                  class="factor-tag"
                >
                  {{ fieldLabel(f, fields) }}
                </el-tag>
              </div>
              <div v-if="insights[row.symbol]" class="expand-insight">
                <el-icon><MagicStick /></el-icon>
                {{ insights[row.symbol] }}
              </div>
            </div>
          </template>
        </el-table-column>

        <el-table-column prop="symbol" label="代码" width="100">
          <template #default="{ row }">
            <el-link type="primary" @click="viewDetail(row)">{{ row.symbol }}</el-link>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" width="110" />
        <el-table-column prop="industry" label="行业" width="120">
          <template #default="{ row }">{{ row.industry || '-' }}</template>
        </el-table-column>
        <el-table-column prop="score" label="策略得分" width="110" align="right">
          <template #default="{ row }">
            <span v-if="row.score !== null && row.score !== undefined" class="score-value">
              {{ row.score.toFixed(1) }}
            </span>
            <span v-else class="text-gray-400">-</span>
          </template>
        </el-table-column>
        <el-table-column label="命中/缺失" width="120">
          <template #default="{ row }">
            <el-tag size="small" type="success" effect="plain" class="factor-tag">
              {{ row.hits?.length || 0 }} 条命中
            </el-tag>
            <el-tag
              v-if="row.missing_fields?.length"
              size="small"
              type="warning"
              effect="plain"
              class="factor-tag"
            >
              缺失 {{ row.missing_fields.length }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="AI 研判" min-width="200">
          <template #default="{ row }">
            <span v-if="insights[row.symbol]" class="insight-cell">{{ insights[row.symbol] }}</span>
            <span v-else class="text-gray-400">未生成</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="140" fixed="right">
          <template #default="{ row }">
            <el-button link size="small" type="primary" @click="analyze(row)">分析</el-button>
            <el-button link size="small" @click="viewDetail(row)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 新建/编辑自定义策略对话框 -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'create' ? '新建自定义策略' : '编辑自定义策略'"
      width="820px"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <el-form label-width="110px" class="custom-form">
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="slug" required>
              <el-input
                v-model="form.slug"
                placeholder="1-64 位字母、数字、下划线或连字符"
                maxlength="64"
              />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="名称" required>
              <el-input v-model="form.name" placeholder="策略名称" maxlength="60" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="风格" required>
              <el-select v-model="form.style" style="width: 100%">
                <el-option label="短线" value="short_term" />
                <el-option label="均衡" value="balanced" />
                <el-option label="价值" value="value" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="评分风格">
              <el-select v-model="form.score_style" placeholder="默认与策略风格一致" clearable style="width: 100%">
                <el-option label="短线" value="short_term" />
                <el-option label="均衡" value="balanced" />
                <el-option label="价值" value="value" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="Top N" required>
              <el-input-number v-model="form.top_n" :min="1" :max="500" style="width: 100%" />
            </el-form-item>
          </el-col>
          <el-col :span="24">
            <el-form-item label="描述">
              <el-input v-model="form.description" placeholder="策略一句话说明" />
            </el-form-item>
          </el-col>
          <el-col :span="24">
            <el-form-item label="适用场景">
              <el-input v-model="form.applicable_scene" placeholder="适合什么样的市场环境" />
            </el-form-item>
          </el-col>
          <el-col :span="24">
            <el-form-item label="风险提示">
              <el-input v-model="form.risks" placeholder="使用该策略需要注意的风险" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="筛选条件">
          <div class="builder-wrap">
            <p class="builder-tip">
              可用字段：因子字段（factor_scores）与行业；不设置条件时按评分排序取 Top N。
            </p>
            <ConditionBuilder
              v-if="dialogVisible"
              v-model="builder"
              :fields="strategyFields"
              :categories="strategyCategories"
              :disabled="saving"
            />
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveCustom">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
// 策略选股 Tab：L0 因子策略（内置 + 自定义模板）+ L1 手动 AI 研判入口
// （研判消耗 token，须用户确认后调用，剩余额度实时展示）
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, MagicStick, Plus, Download } from '@element-plus/icons-vue'
import {
  extractApiErrorMessage,
  screeningApi,
  unwrapScreeningData,
  type FieldConfigResponse,
  type FieldInfo,
  type ScreeningExclusions,
  type DataStatusEntry,
  type ScreeningStyle,
  type ScreeningKnowledgeEntry,
  type ScreeningKnowledgeResp,
  type StrategyInfo,
  type StrategyRunItem
} from '@/api/screening'
import { normalizeMarketForAnalysis } from '@/utils/market'
import {
  FACTOR_LABELS,
  buildScreeningCsv,
  buildScreeningExportPayload,
  isFutureDate,
  isValidScreeningDate,
  builderToConditionTree,
  conditionToBuilder,
  createBuilderGroup,
  describeConditionNode,
  domainLabel,
  downloadCsvBlob,
  downloadCsvText,
  downloadJsonFile,
  fieldLabel,
  formatHits,
  formatSignals,
  formatStrategyFilters,
  styleLabel,
  validateBuilder,
  type BuilderGroup
} from '@/constants/screening'
import ConditionBuilder from '@/components/Screening/ConditionBuilder.vue'
import ScreeningResultMeta from '@/components/Screening/ScreeningResultMeta.vue'

defineOptions({ name: 'ScreeningStrategyTab' })

const router = useRouter()

const strategies = ref<StrategyInfo[]>([])
const customStrategies = ref<StrategyInfo[]>([])
const strategiesLoading = ref(false)
const strategiesError = ref('')
const customLoading = ref(false)
const customError = ref('')
const selectedStrategyId = ref<string>('')
const items = ref<StrategyRunItem[]>([])
const total = ref(0)
const asOf = ref<string | null>(null)
const resultScoreStyle = ref<string | null>(null)
const runId = ref<string>('')
const exclusions = ref<ScreeningExclusions | null>(null)
const dataStatus = ref<DataStatusEntry[]>([])
const runLoading = ref(false)
const runError = ref('')
// 历史筛选：编辑框截止日（null=最新）、最近一次成功结果对应的请求截止日（响应 date）、最近一次请求的截止日（供重试）
const asOfDate = ref('')
const resultDate = ref<string | null>(null)
const lastRequestDate = ref<string | null>(null)
const selectedRows = ref<StrategyRunItem[]>([])
// 是否已完成过一次运行（区分「未运行」与「运行后空结果」两种空表展示）
const hasRun = ref(false)
const exporting = ref<'' | 'csv' | 'json'>('')
// 知识库→筛选：当前策略相关的已审核复盘经验
const knowledgeEntries = ref<ScreeningKnowledgeEntry[]>([])
const knowledgeLoading = ref(false)
const knowledgeError = ref('')
const knowledgeFallback = ref(false)

// 字段元数据（用于中文标签/命中解释/自定义策略字段下拉）
const fieldConfig = ref<FieldConfigResponse | null>(null)
const fields = ref<Record<string, FieldInfo>>({})

// 自定义策略对话框
const dialogVisible = ref(false)
const dialogMode = ref<'create' | 'edit'>('create')
const editingKey = ref('')
const editingOldSlug = ref('')
const saving = ref(false)
const deletingKey = ref('')
const builder = ref<BuilderGroup>(createBuilderGroup('AND'))
const form = reactive({
  slug: '',
  name: '',
  description: '',
  style: 'balanced' as ScreeningStyle,
  risks: '',
  applicable_scene: '',
  score_style: '' as '' | ScreeningStyle,
  top_n: 30
})

// L1 研判
const quotaRemaining = ref<number | null>(null)
const insightLoading = ref(false)
const insights = ref<Record<string, string>>({})

const strategyKey = (s: StrategyInfo): string => (s.is_custom ? (s.slug || s.id) : s.id)

// 当前选中策略（空结果时展示其 description 中的数据依赖说明）
const currentStrategy = computed<StrategyInfo | null>(() => {
  return [...strategies.value, ...customStrategies.value]
    .find(s => strategyKey(s) === selectedStrategyId.value) || null
})

// 自定义策略仅允许因子字段 + 行业（与后端 _STRATEGY_ALLOWED_FIELDS 对齐）
const strategyFields = computed<Record<string, FieldInfo>>(() => {
  const all = fieldConfig.value?.fields || {}
  const factorNames = fieldConfig.value?.categories?.factor || []
  const allowed = new Set<string>([...factorNames, 'industry'])
  const out: Record<string, FieldInfo> = {}
  for (const key of Object.keys(all)) {
    if (allowed.has(key)) out[key] = all[key]
  }
  if (!out.industry && all.industry) out.industry = all.industry
  return out
})

const strategyCategories = computed<Record<string, string[]>>(() => {
  const factorNames = (fieldConfig.value?.categories?.factor || [])
    .filter(name => !!strategyFields.value[name])
  return {
    factor: factorNames,
    basic: strategyFields.value.industry ? ['industry'] : []
  }
})

const styleTagType = (s: string) =>
  s === 'short_term' ? 'danger' : s === 'value' ? 'success' : 'warning'
const factorLabel = (k: string) => FACTOR_LABELS[k] || k
const formatFactor = (v: number) =>
  typeof v === 'number' ? v.toFixed(2) : String(v)

const strategyConditionText = (s: StrategyInfo): string => {
  if (s.conditions) return describeConditionNode(s.conditions, fields.value)
  return formatStrategyFilters(s.filters, fields.value)
}

// 知识检索绑定当前结果快照：strategy_id + as_of（实际因子截面，缺省退回请求截止日）
interface KnowledgeQuery { strategyId: string; asOf: string | null }
const knowledgeQuery = ref<KnowledgeQuery | null>(null)
let knowledgeSeq = 0

const clearKnowledge = () => {
  knowledgeSeq++
  knowledgeLoading.value = false
  knowledgeError.value = ''
  knowledgeEntries.value = []
  knowledgeFallback.value = false
  knowledgeQuery.value = null
}

const loadKnowledge = async (query?: KnowledgeQuery) => {
  const target = query ?? knowledgeQuery.value
  if (!target) return
  const seq = ++knowledgeSeq
  knowledgeQuery.value = target
  knowledgeLoading.value = true
  knowledgeError.value = ''
  try {
    const res = await screeningApi.getKnowledge({
      strategy_id: target.strategyId || undefined,
      market: 'CN',
      limit: 5,
      ...(target.asOf ? { as_of: target.asOf } : {})
    })
    if (seq !== knowledgeSeq) return
    const data = unwrapScreeningData<ScreeningKnowledgeResp>(res)
    knowledgeEntries.value = data?.entries || []
    knowledgeFallback.value = Boolean(data?.fallback)
  } catch (e) {
    if (seq !== knowledgeSeq) return
    knowledgeError.value = extractApiErrorMessage(e)
    knowledgeEntries.value = []
    knowledgeFallback.value = false
  } finally {
    if (seq === knowledgeSeq) knowledgeLoading.value = false
  }
}

const retryKnowledge = () => {
  void loadKnowledge()
}

let runSeq = 0 // 竞态保护：丢弃过期策略运行响应

/** 清空当前展示的榜单与知识面板，切换策略/日期后不把旧结果当成新快照 */
const clearStrategyResult = () => {
  runSeq++
  knowledgeSeq++
  runLoading.value = false
  runError.value = ''
  items.value = []
  total.value = 0
  asOf.value = null
  resultDate.value = null
  runId.value = ''
  exclusions.value = null
  dataStatus.value = []
  selectedRows.value = []
  hasRun.value = false
  knowledgeLoading.value = false
  knowledgeError.value = ''
  knowledgeEntries.value = []
  knowledgeFallback.value = false
  knowledgeQuery.value = null
}

const onDateChange = () => {
  clearStrategyResult()
}

const selectStrategy = (s: StrategyInfo) => {
  const key = strategyKey(s)
  selectedStrategyId.value = key
  clearStrategyResult()
  runSelected()
}

/**
 * 按指定的截止日运行策略（null=最新）。运行、重试都传入明确快照日期，不读取编辑框。
 */
const runStrategySnapshot = async (requestDate: string | null) => {
  if (!selectedStrategyId.value) return
  if (!isValidScreeningDate(requestDate)) {
    runError.value = '截止日期格式须为 YYYY-MM-DD 且不晚于今天'
    return
  }
  const target = currentStrategy.value
  if (!target) {
    runError.value = '未找到选中的策略模板'
    return
  }
  const strategyId = selectedStrategyId.value
  lastRequestDate.value = requestDate
  const seq = ++runSeq
  insights.value = {}
  selectedRows.value = []
  clearKnowledge()
  runLoading.value = true
  runError.value = ''
  try {
    const res = await screeningApi.runStrategy(strategyId, {
      date: requestDate,
      limit: target.top_n || 30,
      offset: 0
    })
    if (seq !== runSeq) return
    const data = unwrapScreeningData<{
      total?: number
      items?: StrategyRunItem[]
      as_of?: string | null
      score_style?: string | null
      date?: string | null
      run_id?: string | null
      exclusions?: ScreeningExclusions | null
      data_status?: DataStatusEntry[]
    }>(res)
    items.value = data?.items || []
    total.value = data?.total ?? items.value.length
    asOf.value = data?.as_of || null
    resultScoreStyle.value = data?.score_style ?? null
    // 结果绑定实际请求快照：以响应 date 为准（旧后端缺字段时退回请求日）
    resultDate.value = data?.date !== undefined ? (data.date ?? null) : requestDate
    runId.value = data?.run_id || ''
    exclusions.value = data?.exclusions || null
    dataStatus.value = data?.data_status || []
    hasRun.value = true
    const knowledgeAsOf = asOf.value || resultDate.value
    void loadKnowledge({ strategyId, asOf: knowledgeAsOf })
  } catch (e) {
    if (seq !== runSeq) return
    runError.value = extractApiErrorMessage(e)
    items.value = []
    total.value = 0
    asOf.value = null
    resultDate.value = null
    runId.value = ''
    exclusions.value = null
    dataStatus.value = []
    clearKnowledge()
    hasRun.value = true
  } finally {
    if (seq === runSeq) runLoading.value = false
  }
}

/** 重新运行：使用编辑框当前选择的截止日 */
const runSelected = async () => {
  await runStrategySnapshot(asOfDate.value || null)
}

/** 重试失败请求：沿用上次请求的快照日期 */
const retryRun = async () => {
  await runStrategySnapshot(lastRequestDate.value)
}

const onSelectionChange = (rows: StrategyRunItem[]) => {
  selectedRows.value = rows
}

/** AI 研判确认框：明确告知消耗 token，用户确认后才调用 */
const confirmInsight = async () => {
  if (selectedRows.value.length === 0 || runLoading.value) return
  const seq = runSeq
  const symbols = selectedRows.value.map(r => r.symbol).slice(0, 30)
  const day = asOf.value
  if (!day) {
    ElMessage.warning('当前榜单缺少因子日期，请重新运行策略')
    return
  }
  if (quotaRemaining.value !== null && quotaRemaining.value <= 0) {
    ElMessage.warning('今日 AI 研判配额已用完')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将对选中的 ${selectedRows.value.length} 只股票调用 AI 生成快速研判，` +
        '会消耗 LLM token（计入今日配额），确定继续吗？',
      'AI 快速研判',
      {
        confirmButtonText: '开始研判',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
  } catch {
    return // 用户取消
  }

  if (seq !== runSeq) return
  insightLoading.value = true
  try {
    const res = await screeningApi.postInsights(symbols, selectedStrategyId.value, undefined, day)
    if (seq !== runSeq) return
    const data = unwrapScreeningData<{ insights?: Record<string, string>; quota_remaining?: number }>(res)
    if (data?.insights) {
      insights.value = { ...insights.value, ...data.insights }
    }
    if (data?.quota_remaining !== undefined) {
      quotaRemaining.value = data.quota_remaining
    }
    ElMessage.success('AI 研判完成，可在列表「AI 研判」列查看')
  } catch (e) {
    if (seq === runSeq) ElMessage.error(e instanceof Error ? e.message : 'AI 研判失败（失败不扣配额）')
  } finally {
    insightLoading.value = false
  }
}

const analyze = (row: StrategyRunItem) => {
  router.push({
    name: 'SingleAnalysis',
    query: {
      stock: row.symbol,
      market: normalizeMarketForAnalysis('A股')
    }
  })
}

const viewDetail = (row: StrategyRunItem) => {
  router.push({ name: 'StockDetail', params: { code: row.symbol } })
}

/** 空结果时引导去数据中心补同步因子依赖的基础数据 */
const goDataCenter = () => {
  router.push('/data')
}
const goKnowledge = () => router.push('/knowledge')

const refreshQuota = async () => {
  try {
    const res = await screeningApi.getInsightQuota()
    const data = unwrapScreeningData<{ quota_remaining?: number }>(res)
    quotaRemaining.value = data?.quota_remaining ?? null
  } catch {
    quotaRemaining.value = null
  }
}

const loadFields = async () => {
  try {
    const res = await screeningApi.getFields()
    const data = unwrapScreeningData<FieldConfigResponse>(res)
    fieldConfig.value = data
    fields.value = data?.fields || {}
  } catch {
    fields.value = {}
  }
}

const loadStrategies = async () => {
  strategiesLoading.value = true
  strategiesError.value = ''
  try {
    const res = await screeningApi.getStrategies()
    const data = unwrapScreeningData<{ strategies?: StrategyInfo[] }>(res)
    strategies.value = data?.strategies || []
  } catch (e) {
    strategies.value = []
    strategiesError.value = extractApiErrorMessage(e)
  } finally {
    strategiesLoading.value = false
  }
}

const loadCustomStrategies = async () => {
  customLoading.value = true
  customError.value = ''
  try {
    const res = await screeningApi.getCustomStrategies()
    const data = unwrapScreeningData<{ strategies?: StrategyInfo[] }>(res)
    customStrategies.value = data?.strategies || []
  } catch (e) {
    customStrategies.value = []
    customError.value = extractApiErrorMessage(e)
  } finally {
    customLoading.value = false
  }
}

const resetBuilder = (source?: StrategyInfo | null) => {
  if (source) {
    const rawConditions = source.conditions
      || (source.filters && source.filters.length
        ? { logic: 'AND', children: source.filters }
        : null)
    builder.value = conditionToBuilder(rawConditions)
    return
  }
  builder.value = createBuilderGroup('AND')
}

const openCreate = async () => {
  dialogMode.value = 'create'
  editingKey.value = ''
  editingOldSlug.value = ''
  Object.assign(form, {
    slug: '',
    name: '',
    description: '',
    style: 'balanced',
    risks: '',
    applicable_scene: '',
    score_style: '',
    top_n: 30
  })
  if (!fieldConfig.value) await loadFields()
  resetBuilder(null)
  dialogVisible.value = true
}

const openEdit = async (s: StrategyInfo) => {
  dialogMode.value = 'edit'
  editingKey.value = s.id || s.slug || ''
  editingOldSlug.value = s.slug || s.id || ''
  Object.assign(form, {
    slug: s.slug || s.id || '',
    name: s.name || '',
    description: s.description || '',
    style: s.style || 'balanced',
    risks: s.risks || '',
    applicable_scene: s.applicable_scene || '',
    score_style: (s.score_style || '') as '' | ScreeningStyle,
    top_n: s.top_n || 30
  })
  if (!fieldConfig.value) await loadFields()
  resetBuilder(s)
  dialogVisible.value = true
}

const saveCustom = async () => {
  const slug = form.slug.trim()
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(slug)) {
    ElMessage.warning('slug 必须为 1-64 位字母、数字、下划线或连字符')
    return
  }
  if (!form.name.trim()) {
    ElMessage.warning('请填写策略名称')
    return
  }
  if (!Number.isInteger(form.top_n) || form.top_n < 1 || form.top_n > 500) {
    ElMessage.warning('Top N 必须为 1-500 的整数')
    return
  }
  const treeError = validateBuilder(builder.value, strategyFields.value)
  if (treeError) {
    ElMessage.warning(`筛选条件有误：${treeError}`)
    return
  }
  const payload = {
    slug,
    name: form.name.trim(),
    description: form.description,
    style: form.style,
    risks: form.risks,
    applicable_scene: form.applicable_scene,
    score_style: form.score_style || null,
    top_n: form.top_n,
    conditions: builderToConditionTree(builder.value),
    filters: []
  }
  saving.value = true
  try {
    if (dialogMode.value === 'create') {
      await screeningApi.createCustomStrategy(payload)
      ElMessage.success('自定义策略已创建')
    } else {
      await screeningApi.updateCustomStrategy(editingKey.value, payload)
      ElMessage.success('自定义策略已更新')
      if (selectedStrategyId.value === editingOldSlug.value && editingOldSlug.value !== slug) {
        selectedStrategyId.value = slug
      }
    }
    dialogVisible.value = false
    await loadCustomStrategies()
  } catch (e) {
    ElMessage.error(`保存失败：${extractApiErrorMessage(e)}`)
  } finally {
    saving.value = false
  }
}

const removeCustom = async (s: StrategyInfo) => {
  const key = s.id || s.slug || ''
  if (!key) return
  try {
    await ElMessageBox.confirm(
      `确定删除自定义策略「${s.name}」吗？删除后不可恢复。`,
      '删除自定义策略',
      {
        confirmButtonText: '确定删除',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
  } catch {
    return
  }
  deletingKey.value = key
  try {
    await screeningApi.deleteCustomStrategy(key)
    ElMessage.success('自定义策略已删除')
    if (selectedStrategyId.value === strategyKey(s)) {
      selectedStrategyId.value = ''
      clearStrategyResult()
    }
    await loadCustomStrategies()
  } catch (e) {
    ElMessage.error(`删除失败：${extractApiErrorMessage(e)}`)
  } finally {
    deletingKey.value = ''
  }
}

const exportResult = async (format: 'csv' | 'json') => {
  if (exporting.value) return
  exporting.value = format
  try {
    const meta = {
      run_id: runId.value || null,
      kind: 'strategy',
      strategy_id: selectedStrategyId.value,
      strategy_name: currentStrategy.value?.name || null,
      created_at: new Date().toISOString(),
      conditions: null,
      conditions_summary: `策略 ${selectedStrategyId.value}`,
      order_by: [],
      universe: null,
      rule_flags: { exclude_st: true, exclude_suspended: true, exclude_new_days: 60 },
      exclusions: exclusions.value,
      data_status: dataStatus.value,
      total: total.value,
      date: resultDate.value,
      market: 'CN',
      adj: resultDate.value ? 'none' : 'qfq',
      score_style: resultScoreStyle.value,
      as_of: asOf.value
    }
    const rawItems = items.value as unknown as Array<Record<string, unknown>>
    if (runId.value) {
      if (format === 'csv') {
        const blob = await screeningApi.exportRunCsv(runId.value)
        await downloadCsvBlob(blob, `screening_${runId.value}.csv`)
      } else {
        const data = await screeningApi.exportRunJson(runId.value)
        downloadJsonFile(data, `screening_${runId.value}.json`)
      }
    } else if (format === 'csv') {
      downloadCsvText(buildScreeningCsv(meta, rawItems), `screening_${selectedStrategyId.value || 'strategy'}.csv`)
    } else {
      downloadJsonFile(buildScreeningExportPayload(meta, rawItems), `screening_${selectedStrategyId.value || 'strategy'}.json`)
    }
    ElMessage.success(`导出 ${format.toUpperCase()} 成功`)
  } catch (e) {
    ElMessage.error(`导出失败：${extractApiErrorMessage(e)}`)
  } finally {
    exporting.value = ''
  }
}

onMounted(async () => {
  refreshQuota()
  loadFields()
  await Promise.all([loadStrategies(), loadCustomStrategies()])
  const def = strategies.value.find(s => s.is_default) || strategies.value[0]
  if (def) {
    selectedStrategyId.value = strategyKey(def)
    await runSelected()
  }
})
</script>

<style scoped>
.strategy-panel {
  margin-bottom: 16px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.date-control {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  max-width: 100%;
}

.date-label {
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.as-of-picker {
  width: 150px;
  max-width: 100%;
}

.as-of {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.strategy-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 12px;
}

.strategy-card {
  cursor: pointer;
  border: 1px solid var(--el-border-color-light);
  transition: border-color 0.2s;
}

.strategy-card.active {
  border-color: var(--el-color-primary);
}

.strategy-card-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-weight: 600;
}

.strategy-card-desc {
  margin: 8px 0 0;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
}

.strategy-card-line {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-text-color-regular);
  line-height: 1.6;
}

.strategy-card-line.risk {
  color: var(--el-color-warning-dark-2);
}

.line-label {
  display: inline-block;
  margin-right: 6px;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 11px;
  line-height: 18px;
}

.domain-tags {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}

.custom-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

.empty-hint {
  text-align: center;
  color: var(--el-text-color-secondary);
  padding: 16px 0;
}

.empty-title {
  margin: 0;
}

.empty-desc {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
}

.quota-alert,
.block-gap {
  margin-bottom: 12px;
}

.score-value {
  font-weight: 600;
  color: var(--el-color-primary);
}

.factor-tag {
  margin: 0 4px 4px 0;
  font-size: 12px;
}

.insight-cell {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 13px;
  line-height: 1.5;
}

.expand-content {
  padding: 8px 16px;
}

.expand-factors {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.expand-signals {
  margin-top: 8px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.expand-label {
  font-weight: 600;
}

.expand-insight {
  margin-top: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-light);
  border-radius: 6px;
  font-size: 13px;
  line-height: 1.6;
}

.expand-insight .el-icon {
  vertical-align: middle;
  margin-right: 6px;
  color: var(--el-color-warning);
}

.builder-wrap {
  width: 100%;
}

.builder-tip {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>

.knowledge-panel {
  margin-top: 12px;
}
.knowledge-empty {
  color: var(--el-text-color-secondary);
  font-size: 13px;
  line-height: 1.6;
}
.knowledge-list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.knowledge-item {
  border-left: 3px solid var(--el-color-primary-light-5);
  padding: 6px 10px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}
.knowledge-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.knowledge-text {
  font-size: 13px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
