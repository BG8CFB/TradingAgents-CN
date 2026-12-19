<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Coin, Download, Refresh, Search } from '@element-plus/icons-vue'
import VChart from 'vue-echarts'
import type { EChartsOption } from 'echarts'
import { use as echartsUse } from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { deleteOldRecords, getUsageRecords, getUsageStatistics, type UsageRecord, type UsageStatistics } from '@/api/usage'
import { useAuthStore } from '@/stores/auth'
import { formatDate, formatDateTime } from '@/utils/datetime'
import { recordLimit, tokenCount, usageCost, usageQuery, usageSummary } from '@/utils/usageStatistics'

echartsUse([BarChart, LineChart, PieChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const providerNames: Record<string, string> = {
  dashscope: '阿里百炼', openai: 'OpenAI', google: 'Google', deepseek: 'DeepSeek',
  anthropic: 'Anthropic', siliconflow: '硅基流动', openrouter: 'OpenRouter'
}
const providerName = (name: string) => providerNames[name] || name
const providers = ref(Object.keys(providerNames))
const props = defineProps<{ adminSettings?: boolean }>()
const authStore = useAuthStore()
const canClean = computed(() => props.adminSettings && authStore.isAdmin)
const days = ref(props.adminSettings ? 7 : 30)
const provider = ref('')
const chartCurrency = ref('')
const loading = ref(true)
const taskFilter = ref('')
const activeTask = ref('')
const recordsLoading = ref(false)
const records = shallowRef<UsageRecord[] | null>(null)
const snapshot = shallowRef<{
  stats: UsageStatistics
  summary: ReturnType<typeof usageSummary>
  filters: ReturnType<typeof usageQuery>['filters']
} | null>(null)
const summary = computed(() => snapshot.value?.summary)
const config = { skipErrorHandler: true, retryCount: 0 }
let query: ReturnType<typeof usageQuery>
let latestRequest = 0
let latestDetail = 0
let disposed = false

async function loadRecords() {
  const request = ++latestDetail
  recordsLoading.value = true
  records.value = null
  currentPage.value = 1
  const params = query.records(taskFilter.value)
  activeTask.value = params.task_id || ''
  const response = await getUsageRecords(params, config).catch(() => null)
  if (disposed || request !== latestDetail) return
  if (response?.success && Array.isArray(response.data?.records)) records.value = response.data.records
  recordsLoading.value = false
}

// 汇总和明细并行读取，各自隔离过期响应，失败时对应区域单独报错。
async function loadStatistics() {
  const request = ++latestRequest
  query = usageQuery(days.value, provider.value, Date.now())
  loading.value = true
  snapshot.value = null
  void loadRecords()
  const overview = await getUsageStatistics(query.statistics, config).catch(() => null)
  if (disposed || request !== latestRequest) return
  if (overview?.success && Number.isFinite(overview.data?.total_requests)) {
    const stats = overview.data
    const result = usageSummary(stats)
    snapshot.value = { stats, summary: result, filters: query.filters }
    if (!result.currencies.includes(chartCurrency.value)) chartCurrency.value = result.currencies[0] || ''
    providers.value = [...new Set([...providers.value, ...result.providers.map(row => row.name)])]
  }
  loading.value = false
}

onMounted(loadStatistics)
onBeforeUnmount(() => { disposed = true })

const cleaning = ref(false)
async function confirmCleanup() {
  if (!canClean.value || cleaning.value) return
  const confirmed = await ElMessageBox.confirm(
    '将永久删除所有用户 90 天前的用量记录。时间、供应商和任务等筛选条件不会缩小清理范围。此操作不可恢复。',
    '清理旧记录',
    { type: 'warning', confirmButtonText: '确认清理', cancelButtonText: '取消' }
  ).catch(() => null)
  if (!confirmed || disposed || !canClean.value) return
  cleaning.value = true
  const response = await deleteOldRecords(90).catch(() => null)
  cleaning.value = false
  if (!response || disposed) return
  if (!response.success || !Number.isInteger(response.data?.deleted_count)) {
    ElMessage.error('未能确认清理结果，请刷新核对记录')
    return
  }
  ElMessage.success(`已删除 ${response.data.deleted_count} 条旧记录`)
  await loadStatistics()
}

const numberLabel = (value?: number | null) =>
  value != null && Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—'
const metrics = computed(() => {
  if (!snapshot.value) return []
  const { stats, summary: data } = snapshot.value
  return [
    { label: '总请求数', value: numberLabel(stats.total_requests), note: '关联任务数 ' + data.taskCount },
    {
      label: '总 Token 数', value: numberLabel(data.tokens),
      note: '输入 ' + numberLabel(stats.total_input_tokens) + ' · 输出 ' + numberLabel(stats.total_output_tokens)
    },
    { label: '总成本', value: data.costs, note: data.costs === '—' ? '未记录分币种成本' : '按原币种列示' },
    {
      label: '平均单次成本', value: data.average,
      note: data.currencies.length > 1 ? '缺少各币种请求数，无法计算均价' : data.average === '—' ? '缺少成本数据' : ''
    }
  ]
})

// 趋势和分布只展示所选币种，不能把另一币种的费用补作零或参与占比。
const grid = { left: 10, right: 12, top: 48, bottom: 10, containLabel: true }
const trendOption = computed<EChartsOption>(() => {
  const daily = summary.value?.dates ?? []
  const currency = chartCurrency.value
  return {
    grid, tooltip: { trigger: 'axis' }, legend: { top: 0 },
    xAxis: { type: 'category', data: daily.map(([date]) => date) },
    yAxis: [{ type: 'value' }, { type: 'value', show: !!currency }],
    series: [
      {
        name: 'Token', type: 'line',
        data: daily.map(([, row]) => tokenCount(row.input_tokens, row.output_tokens) ?? '-')
      },
      ...(currency ? [{
        name: '成本（' + currency + '）', type: 'line' as const, yAxisIndex: 1,
        data: daily.map(([, row]) => row.cost_by_currency?.[currency] ?? '-')
      }] : [])
    ]
  }
})
const costShares = computed(() => (summary.value?.providers ?? [])
  .map(row => ({ name: providerName(row.name), value: row.cost_by_currency?.[chartCurrency.value] }))
  .filter(row => Number.isFinite(row.value) && row.value > 0))
const costOption = computed<EChartsOption>(() => ({
  tooltip: { trigger: 'item' },
  legend: { type: 'scroll', bottom: 0 },
  series: [{
    name: '成本（' + chartCurrency.value + '）', type: 'pie', radius: ['36%', '64%'],
    center: ['50%', '44%'], label: { show: false }, data: costShares.value
  }]
}))
const providerOption = computed<EChartsOption>(() => {
  const rows = summary.value?.providers ?? []
  return {
    grid, tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: rows.map(row => providerName(row.name)), axisLabel: { rotate: 25 } },
    yAxis: { type: 'value', name: '请求数', minInterval: 1 },
    series: [{ type: 'bar', name: '请求数', data: rows.map(row => row.requests), barMaxWidth: 48 }]
  }
})

const currentPage = ref(1)
const pageSize = ref(20)
const searchKeyword = ref('')
watch([searchKeyword, pageSize], () => { currentPage.value = 1 })
const filteredRecords = computed(() => {
  const keyword = searchKeyword.value.trim().toLowerCase()
  return (records.value ?? []).filter(row => !keyword ||
    [row.task_id, row.agent_key, row.model_name, row.stock_code].some(text => text?.toLowerCase().includes(keyword))
  )
})
const pageRecords = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return filteredRecords.value.slice(start, start + pageSize.value)
})

// 只导出已展示的聚合口径与筛选范围，排除用户、任务、会话和原始调用记录。
function exportData() {
  if (!snapshot.value) return
  const { filters, stats } = snapshot.value
  const report = {
    filters, total_requests: stats.total_requests,
    total_input_tokens: stats.total_input_tokens, total_output_tokens: stats.total_output_tokens,
    total_cache_read_tokens: stats.total_cache_read_tokens, total_cache_creation_tokens: stats.total_cache_creation_tokens,
    total_cache_inconsistent_requests: stats.total_cache_inconsistent_requests,
    cost_by_currency: stats.cost_by_currency
  }
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
  link.download = 'token-statistics-' + formatDate(filters.end_date).split('/').join('-') + '.json'
  link.click()
  URL.revokeObjectURL(link.href)
}
</script>

<template>
  <div class="token-statistics">
    <header>
      <h1 class="page-title"><el-icon><Coin /></el-icon>Token 使用统计</h1>
      <p class="muted">统计范围为{{ authStore.isAdmin ? '所有用户' : '本人' }}，费用按本地定价估算，未配置单价时也会记为 0。</p>
    </header>

    <el-card class="control-panel" shadow="never">
      <el-form label-position="top" class="controls">
        <el-form-item label="统计时间范围">
          <el-select v-model="days" @change="loadStatistics">
            <el-option label="最近 24 小时" :value="1" />
            <el-option v-for="day in [7, 30, 90, 365]" :key="day" :label="'最近 ' + day + ' 天'" :value="day" />
          </el-select>
        </el-form-item>
        <el-form-item label="供应商筛选">
          <el-select v-model="provider" clearable filterable placeholder="全部供应商" @change="loadStatistics">
            <el-option label="全部供应商" value="" />
            <el-option v-for="name in providers" :key="name" :label="providerName(name)" :value="name" />
          </el-select>
        </el-form-item>
        <div class="control-buttons">
          <el-button :icon="Refresh" :loading="loading" @click="loadStatistics">刷新数据</el-button>
          <el-button :icon="Download" :disabled="!snapshot?.stats.total_requests" @click="exportData">导出统计</el-button>
        </div>
      </el-form>
    </el-card>

    <el-skeleton v-if="loading" :rows="6" animated aria-label="正在加载统计数据" />
    <template v-else>
      <el-alert v-if="!snapshot" type="error" title="统计数据加载失败，请刷新重试" :closable="false" show-icon />
      <el-empty v-else-if="!snapshot.stats.total_requests" description="当前筛选范围内暂无 Token 使用记录" />
      <template v-else-if="summary">
        <section class="metrics">
          <el-card v-for="item in metrics" :key="item.label" class="metric-card" shadow="never">
            <span class="muted">{{ item.label }}</span>
            <div class="metric-value">{{ item.value }}</div>
            <small v-if="item.note" class="muted">{{ item.note }}</small>
          </el-card>
        </section>

        <div class="chart-controls">
          <span class="muted">
            缓存读取 {{ numberLabel(snapshot.stats.total_cache_read_tokens) }} Token ·
            写入 {{ numberLabel(snapshot.stats.total_cache_creation_tokens) }} Token
            <template v-if="summary.incompatible">
              <br>{{ snapshot.stats.total_cache_inconsistent_requests || '部分' }} 笔调用的缓存与输入计数不符，保留原记录，不计算占比。
            </template>
            <template v-else-if="summary.cacheReadShare !== '—'"> · 读取占输入 {{ summary.cacheReadShare }}</template>
          </span>
          <el-select
            v-if="summary.currencies.length > 1"
            v-model="chartCurrency"
            aria-label="图表币种"
            class="currency-filter"
          >
            <el-option v-for="code in summary.currencies" :key="code" :label="'图表币种 ' + code" :value="code" />
          </el-select>
        </div>

        <section class="charts">
          <el-card shadow="never" class="chart-card">
            <template #header><h3>Token 使用趋势 <small class="muted">按上海日期</small></h3></template>
            <VChart v-if="summary.dates.length" class="chart-container" :option="trendOption" autoresize />
            <el-empty v-else description="暂无每日统计" />
          </el-card>
          <el-card shadow="never" class="chart-card">
            <template #header><h3>成本分布 {{ chartCurrency }}</h3></template>
            <VChart v-if="costShares.length" class="chart-container" :option="costOption" autoresize />
            <el-empty v-else description="该币种暂无可计算占比的成本" />
          </el-card>
          <el-card shadow="never" class="chart-card">
            <template #header><h3>供应商统计</h3></template>
            <VChart v-if="summary.providers.length" class="chart-container" :option="providerOption" autoresize />
            <el-empty v-else description="暂无供应商统计" />
          </el-card>
          <el-card shadow="never" class="chart-card">
            <template #header><h3>模型使用排行</h3></template>
            <ol v-if="summary.models.length" class="model-ranking">
              <li v-for="model in summary.models" :key="model.name" class="ranking-item">
                <strong>{{ model.name }}</strong>
                <p class="muted">
                  {{ numberLabel(model.requests) }} 次请求 · {{ numberLabel(model.tokens) }} Token · {{ model.costs }}
                </p>
                <el-progress
                  v-if="summary.models[0].requests > 0 && Number.isFinite(model.requests)"
                  :percentage="model.requests / summary.models[0].requests * 100"
                  :show-text="false"
                  :stroke-width="5"
                />
              </li>
            </ol>
            <el-empty v-else description="暂无模型统计" />
          </el-card>
        </section>
      </template>

      <el-card class="records-table" shadow="never">
        <template #header>
          <h3>详细记录 <small class="muted">最多显示最新 {{ numberLabel(recordLimit) }} 条</small></h3>
          <div class="record-filters">
            <el-input
              v-model="taskFilter" class="task-filter" placeholder="完整任务 ID" aria-label="按任务 ID 精确查询"
              clearable @keyup.enter="loadRecords" @clear="loadRecords"
            >
              <template #append><el-button @click="loadRecords">精确查询</el-button></template>
            </el-input>
            <el-input
              v-model="searchKeyword" class="record-search" aria-label="搜索已加载记录" clearable
              placeholder="在结果中搜股票、任务、模型或智能体" :prefix-icon="Search"
            />
          </div>
          <p class="muted record-scope" aria-live="polite">
            任务 ID 仅筛选明细，上方统计和导出涵盖所选时间与供应商的全部任务。当前查询{{ activeTask ? '任务 ' + activeTask : '全部任务' }}。
          </p>
        </template>
        <el-skeleton v-if="recordsLoading" :rows="3" animated aria-label="正在查询详细记录" />
        <el-alert v-else-if="!records" type="error" title="详细记录加载失败，请重试" :closable="false" show-icon />
        <template v-else>
          <el-table :data="pageRecords" :empty-text="searchKeyword ? '没有匹配的记录' : '暂无详细记录'">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="record-detail">
                  <span>任务 ID {{ row.task_id || '—' }}</span>
                  <span>股票代码 {{ row.stock_code || '—' }}</span>
                  <span>智能体 {{ row.agent_key || '—' }}</span>
                  <span>阶段 {{ row.phase || '—' }}</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="timestamp" label="时间" width="175" sortable>
              <template #default="{ row }">{{ formatDateTime(row.timestamp) }}</template>
            </el-table-column>
            <el-table-column prop="provider" label="供应商" min-width="115" show-overflow-tooltip>
              <template #default="{ row }">{{ providerName(row.provider) }}</template>
            </el-table-column>
            <el-table-column prop="model_name" label="模型" min-width="150" show-overflow-tooltip />
            <el-table-column label="成本" min-width="150">
              <template #default="{ row }">{{ usageCost(row.cost, row.currency) }}</template>
            </el-table-column>
            <el-table-column label="总 Token" min-width="110">
              <template #default="{ row }">{{ numberLabel(tokenCount(row.input_tokens, row.output_tokens)) }}</template>
            </el-table-column>
            <el-table-column prop="input_tokens" label="输入" width="95" sortable>
              <template #default="{ row }">{{ numberLabel(row.input_tokens) }}</template>
            </el-table-column>
            <el-table-column prop="output_tokens" label="输出" width="95" sortable>
              <template #default="{ row }">{{ numberLabel(row.output_tokens) }}</template>
            </el-table-column>
            <el-table-column prop="cache_read_input_tokens" label="缓存命中" width="115" sortable>
              <template #default="{ row }">{{ numberLabel(row.cache_read_input_tokens) }}</template>
            </el-table-column>
            <el-table-column prop="cache_creation_input_tokens" label="缓存写入" width="115" sortable>
              <template #default="{ row }">{{ numberLabel(row.cache_creation_input_tokens) }}</template>
            </el-table-column>
          </el-table>
          <el-pagination
            v-if="filteredRecords.length"
            v-model:current-page="currentPage"
            v-model:page-size="pageSize"
            :total="filteredRecords.length"
            :page-sizes="[10, 20, 50, 100]"
            :pager-count="5"
            layout="total, sizes, prev, pager, next"
          />
        </template>
      </el-card>
    </template>
    <div v-if="canClean" class="cleanup">
      <span class="muted">清理所有用户 90 天前的用量记录，不受本页筛选条件限制。</span>
      <el-button type="danger" plain :loading="cleaning" @click="confirmCleanup">清理旧记录</el-button>
    </div>
  </div>
</template>

<style lang="scss" scoped>
.token-statistics {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 18px;
  color: var(--el-text-color-primary);

  h1, h3, p { margin: 0; }
  h3 { font-size: 16px; }
  .muted { color: var(--el-text-color-regular); font-size: 13px; font-weight: 400; }
  .page-title { display: flex; align-items: center; gap: 8px; font-size: 24px; margin-bottom: 6px; }
  .controls, .metrics, .charts { display: grid; gap: 16px; }
  .controls { grid-template-columns: repeat(2, minmax(0, 1fr)) auto; align-items: end; }
  .controls :deep(.el-form-item) { margin-bottom: 0; }
  .control-buttons, .chart-controls, .record-filters, .record-detail, .cleanup {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  .control-buttons :deep(.el-button) { margin: 0; flex: 1; }
  .metrics { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .metric-value {
    margin: 6px 0;
    font-size: clamp(18px, 1.6vw, 26px);
    font-weight: 600;
    color: var(--el-color-primary);
    overflow-wrap: anywhere;
  }
  .currency-filter { width: 160px; }
  .charts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .chart-container, .model-ranking { height: 290px; }
  .model-ranking { margin: 0; overflow: auto; padding: 0 8px 0 26px; }
  .ranking-item { padding: 10px 0; overflow-wrap: anywhere; }
  .ranking-item p { margin: 4px 0 8px; }
  .record-filters { margin: 12px 0 8px; }
  .record-filters .el-input { flex: 1 1 290px; min-width: 0; }
  .record-scope { overflow-wrap: anywhere; }
  .record-detail { padding: 0 16px; overflow-wrap: anywhere; }
  .el-pagination { flex-wrap: wrap; gap: 8px 0; margin-top: 14px; justify-content: flex-end; }

  @media (max-width: 960px) {
    .metrics, .controls { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .control-buttons { grid-column: 1 / -1; }
    .charts { grid-template-columns: minmax(0, 1fr); }
  }
  @media (max-width: 600px) {
    gap: 12px;
    .controls, .metrics { gap: 10px; }
    :deep(.el-card__body), :deep(.el-card__header) { padding: 12px; }
    .el-pagination { justify-content: center; }
    .el-pagination :deep(.el-pager li) { min-width: 26px; }
    .chart-container { height: 250px; }
  }
}
</style>
