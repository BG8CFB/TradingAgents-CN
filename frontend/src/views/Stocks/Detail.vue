<template>
  <div class="stock-detail">
    <!-- 顶部：代码 / 名称 / 操作 -->
    <div class="header">
      <div class="title">
        <div class="code">{{ symbol }}</div>
        <div class="name">{{ stockName || '--' }}</div>
        <el-tag size="small">{{ market || '--' }}</el-tag>
      </div>
      <div class="actions">
        <el-button @click="onToggleFavorite">
          <el-icon><Star /></el-icon> {{ isFav ? '已自选' : '加自选' }}
        </el-button>
        <el-button
          v-if="isMainland"
          type="primary"
          @click="syncDialogVisible = true"
          :loading="syncLoading"
        >
          <el-icon><Refresh /></el-icon> 同步数据
        </el-button>
        <el-button type="warning" @click="clearCache" :loading="clearCacheLoading">
          <el-icon><Delete /></el-icon> 清除缓存
        </el-button>
      </div>
    </div>

    <el-card class="quote-card" shadow="hover">
      <div class="quote">
        <div class="price-row">
          <strong class="price" :class="changeClass">{{ pricing.price }}</strong>
          <span class="change" :class="changeClass">{{ stockValue(quote?.change_percent, '%', true) }}</span>
          <span class="quote-day">交易日 {{ pricing.tradeDate }}</span>
          <el-button text size="small" :loading="quoteLoading" @click="refreshStock" :icon="Refresh">刷新</el-button>
        </div>
        <el-alert v-if="quoteFailed" type="warning" title="行情加载失败，请刷新重试" :closable="false" show-icon />
        <div class="stats">
          <div v-for="item in quoteStats" :key="item.label" class="item">
            <span>{{ item.label }}</span><b>{{ item.value }}</b>
          </div>
        </div>
        <div class="source-line">
          <span>价格来源 <b>{{ pricing.priceSource }}</b></span>
          <span>换手率来源 <b>{{ pricing.turnoverSource }}</b></span>
          <span v-if="pricing.quoteTime">行情时刻 {{ displayTime(pricing.quoteTime) }}</span>
          <span v-if="pricing.storedAt">入库更新时间 {{ displayTime(pricing.storedAt) }}</span>
        </div>
        <div v-if="isMainland" class="sync-status" role="status">
          <strong>A股全市场行情同步</strong>
          <template v-if="syncFailed">
            <span>状态加载失败</span>
            <el-button link type="primary" :loading="statusLoading" @click="fetchSyncStatus">重试</el-button>
          </template>
          <span v-else-if="!syncStatus && statusLoading">加载中…</span>
          <template v-else>
            <el-tag :type="marketSync.tone" size="small">{{ marketSync.label }}</el-tag>
            <template v-if="marketSync.completed">
              <span>任务时间 {{ displayTime(marketSync.time) }}</span>
              <span>任务来源 {{ marketSync.source }}</span>
              <span>写入 {{ marketSync.count }}</span>
            </template>
            <span v-if="marketSync.interval">盘中间隔 {{ marketSync.interval }}</span>
            <span v-if="marketSync.reason">{{ marketSync.reason }}</span>
          </template>
        </div>
      </div>
    </el-card>

    <div class="body">
      <div class="stock-content">
        <!-- K线蜡烛图 -->
        <el-card shadow="hover">
          <template #header>
            <div class="card-hd">
              <div>价格K线</div>
              <div class="periods">
                <el-segmented v-model="period" :options="periodOptions" size="small" />
              </div>
            </div>
          </template>
          <div class="kline-container">
            <el-alert v-if="klineError" type="warning" title="K线加载失败" :closable="false" show-icon>
              <el-button link type="primary" @click="fetchKline">重试</el-button>
            </el-alert>
            <div v-else-if="!klineDataLoaded" class="k-chart k-chart-skeleton">
              <el-icon class="is-loading" :size="24"><Loading /></el-icon>
              <span>加载K线数据...</span>
            </div>
            <el-empty v-else-if="!lastKTime" description="该周期暂无K线数据" />
            <template v-else>
              <v-chart class="k-chart" :option="kOption" autoresize />
              <div class="legend">{{ period }} · {{ klineOrigin }} · 最近 {{ lastKTime }} · 收 {{ stockValue(lastKClose) }}</div>
            </template>
          </div>
        </el-card>

        <el-card v-if="lastAnalysis" shadow="hover" class="analysis-detail-card" id="analysis-detail">
          <template #header><div class="card-hd">详细分析结果</div></template>
          <div class="detail">
            <!-- 分析时间和信心度 -->
            <div class="analysis-meta">
              <span class="analysis-time">
                <el-icon><Clock /></el-icon>
                分析时间：{{ formatAnalysisTime(lastTaskInfo?.end_time) }}
              </span>
              <span class="confidence">
                <el-icon><TrendCharts /></el-icon>
                信心度：{{ confidenceText }}
              </span>
            </div>

            <!-- 分析参考 - 重点突出 -->
            <div class="recommendation-box">
              <div class="recommendation-header">
                <el-icon class="icon"><TrendCharts /></el-icon>
                <span class="title">分析参考</span>
              </div>
              <div class="recommendation-content">
                <div class="recommendation-text">
                  {{ lastAnalysis?.recommendation || '-' }}
                </div>
                <div class="recommendation-disclaimer">
                  以上内容由 AI 自动生成，仅供学习研究，不构成任何投资建议
                </div>
              </div>
            </div>

            <!-- 分析摘要 -->
            <div class="summary-section">
              <div class="summary-title">
                <el-icon><Reading /></el-icon>
                分析摘要
              </div>
              <div class="summary-text markdown-body" v-html="renderSafeMarkdown(lastAnalysis?.summary || '-')"></div>
            </div>

            <!-- 详细报告展示 -->
            <div v-if="lastAnalysis?.reports && Object.keys(lastAnalysis.reports).length > 0" class="reports-section">
              <el-divider />
              <div class="reports-header">
                <span class="reports-title">📊 详细分析报告 ({{ Object.keys(lastAnalysis.reports).length }})</span>
                <el-button
                  type="primary"
                  plain
                  @click="showReportsDialog = true"
                  :icon="Document"
                >
                  查看完整报告
                </el-button>
              </div>

              <!-- 报告列表预览 -->
              <div class="reports-preview">
                <el-tag
                  v-for="(_content, key) in lastAnalysis.reports"
                  :key="key"
                  size="small"
                  effect="plain"
                  class="report-tag"
                  @click="openReport(String(key))"
                >
                  {{ formatReportName(String(key)) }}
                </el-tag>
              </div>
            </div>
          </div>
        </el-card>

        <!-- 新闻与公告：位于详细分析结果下方 -->
        <el-card shadow="hover" class="news-card">
          <template #header>
            <div class="card-hd">
              <div>近 30 天新闻与公告</div>
              <el-select v-model="newsFilter" size="small" aria-label="筛选新闻与公告" style="width: 104px">
                <el-option label="全部" value="all" />
                <el-option label="新闻" value="news" />
                <el-option label="公告" value="announcement" />
              </el-select>
            </div>
          </template>
          <el-skeleton v-if="newsLoading" :rows="3" animated />
          <el-alert v-else-if="newsError" type="warning" :title="newsError" show-icon :closable="false">
            <el-button link type="primary" @click="fetchNews">重试</el-button>
          </el-alert>
          <template v-else>
            <el-alert v-if="newsNotice" :title="newsNotice" type="info" :closable="false">
              <el-button v-if="newsRetry" link type="primary" @click="fetchNews">重新加载</el-button>
            </el-alert>
            <el-empty v-if="!filteredNews.length && (!newsNotice || newsItems.length)" :description="emptyNews" />
          </template>
          <div v-if="filteredNews.length" class="news-list">
            <div v-for="(n, i) in filteredNews" :key="i" class="news-item">
              <div class="row">
                <div class="left">
                  <el-tag size="small" effect="plain" :type="n.type==='announcement' ? 'warning' : 'info'" class="tag">{{ n.type==='announcement' ? '公告' : '新闻' }}</el-tag>
                  <div class="title">
                    <template v-if="n.url">
                      <a :href="n.url" target="_blank" rel="noopener noreferrer">{{ n.title || '查看详情' }}</a>
                      <el-icon class="ext"><Link /></el-icon>
                    </template>
                    <template v-else>
                      <span>{{ n.title || '（无标题）' }}</span>
                    </template>
                  </div>
                </div>
                <div class="right">{{ formatNewsTime(n) }}</div>
              </div>
              <div class="meta">{{ n.source || '来源未注明' }}</div>
            </div>
          </div>
        </el-card>
      </div>

      <aside class="stock-sidebar">
        <el-card shadow="hover" class="fundamentals-card">
          <template #header><div class="card-hd">基本面快照</div></template>
          <el-alert v-if="basicsFailed" type="warning" title="基本面加载失败" :closable="false" show-icon>
            <el-button link type="primary" :loading="basicsLoading" @click="fetchFundamentals">重试</el-button>
          </el-alert>
          <template v-else>
            <div class="facts">
              <div class="item"><span>行业</span><b>{{ basics?.industry || '--' }}</b></div>
              <div class="item"><span>板块</span><b>{{ basics?.sector || '--' }}</b></div>
              <div class="item"><span>ROE</span><b>{{ stockValue(basics?.roe, '%') }}</b></div>
              <div class="item"><span>负债率</span><b>{{ stockValue(basics?.debt_ratio, '%') }}</b></div>
            </div>
            <div class="valuation-heading">
              <strong>估值与市值</strong>
              <span>指标交易日 {{ valuation.tradeDate }}</span>
            </div>
            <div class="facts">
              <div class="item"><span>总市值</span><b>{{ valuation.total }}</b></div>
              <div class="item"><span>流通市值</span><b>{{ valuation.circulating }}</b></div>
              <div class="item"><span>{{ valuation.peLabel }}</span><b>{{ valuation.pe }}</b></div>
              <div class="item"><span>PB</span><b>{{ stockValue(basics?.pb) }}</b></div>
              <div class="item"><span>{{ valuation.psLabel }}</span><b>{{ valuation.ps }}</b></div>
            </div>
            <div class="source-line">估值来源 <b>{{ valuation.source }}</b></div>
          </template>
        </el-card>

        <!-- 快捷操作 -->
        <el-card shadow="hover" class="actions-card">
          <template #header><div class="card-hd">快捷操作</div></template>
          <div class="quick-actions">
            <el-button type="primary" @click="onAnalyze" :icon="TrendCharts" plain>发起分析</el-button>
            <el-button @click="onToggleFavorite" :icon="Star">{{ isFav ? '移出自选' : '加入自选' }}</el-button>
          </div>
        </el-card>
      </aside>
    </div>

    <!-- 详细报告对话框 -->
    <el-dialog
      v-model="showReportsDialog"
      title="📊 详细分析报告"
      width="80%"
      :close-on-click-modal="false"
      class="reports-dialog"
    >
      <el-tabs v-model="activeReportTab" type="border-card">
        <el-tab-pane
          v-for="(content, key) in lastAnalysis?.reports"
          :key="key"
          :label="formatReportName(String(key))"
          :name="String(key)"
        >
          <div class="report-content">
            <el-scrollbar height="500px">
              <div class="markdown-body" v-html="renderSafeMarkdown(content)"></div>
            </el-scrollbar>
          </div>
        </el-tab-pane>
      </el-tabs>

      <template #footer>
        <el-button @click="showReportsDialog = false">关闭</el-button>
        <el-button type="primary" @click="exportReport">导出报告</el-button>
      </template>
    </el-dialog>

    <!-- 数据同步对话框 -->
    <el-dialog
      v-model="syncDialogVisible"
      title="同步股票数据"
      width="500px"
    >
      <el-form :model="syncForm" label-width="120px">
        <el-form-item label="股票代码">
          <el-input :model-value="code" disabled />
        </el-form-item>
        <el-form-item label="股票名称">
          <el-input :model-value="stockName" disabled />
        </el-form-item>
        <el-form-item label="同步内容">
          <el-checkbox-group v-model="syncForm.syncTypes">
            <el-checkbox label="realtime">实时行情</el-checkbox>
            <el-checkbox label="historical">历史行情数据</el-checkbox>
            <el-checkbox label="financial">财务数据</el-checkbox>
            <el-checkbox label="basic">基础数据</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="历史数据天数" v-if="syncForm.syncTypes.includes('historical')">
          <el-input-number v-model="syncForm.days" :min="1" :max="SYNC_HISTORY_DAYS_MAX" />
          <span style="margin-left: 10px; color: var(--el-text-color-secondary); font-size: 12px;">
            (最多{{ SYNC_HISTORY_DAYS_MAX }}天，约10年)
          </span>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="syncDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="handleSync" :loading="syncLoading">
          开始同步
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, shallowRef, reactive, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { TrendCharts, Star, Refresh, Link, Document, Clock, Reading, Delete, Loading } from '@element-plus/icons-vue'
import { renderMarkdown } from '@/utils/markdown'
import { stocksApi, type NewsItem } from '@/api/stocks'
import type { ApiResponse } from '@/api/request'
import { normalizeMarketCode } from '@/constants/market'
import { formatDateTimeWithRelative, formatDateTime } from '@/utils/datetime'
import { compactTradeValue, marketSyncDetails, quoteDetails, stockValue, valuationDetails } from '@/utils/stockDetail'
import { analysisApi, type AnalysisTask } from '@/api/analysis'
import { analysisPoints, confidenceLabel } from '@/utils/analysisScores'
import { analysisIntegrity } from '@/utils/analysisIntegrity'
import { stockSyncApi } from '@/api/stockSync'
import { SYNC_HISTORY_DAYS_MAX } from '@/constants/sync'
import { clearAllCache } from '@/api/cache'
import { use as echartsUse } from 'echarts/core'
import { CandlestickChart } from 'echarts/charts'

import { GridComponent, TooltipComponent, DataZoomComponent, LegendComponent, TitleComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'
import type { EChartsOption } from 'echarts'
import { favoritesApi } from '@/api/favorites'
import { useFavoritesStore } from '@/stores/favorites'
import { loadAgentDisplayNames } from '@/utils/agentDisplayNames'


echartsUse([CandlestickChart, GridComponent, TooltipComponent, DataZoomComponent, LegendComponent, TitleComponent, CanvasRenderer])

const route = useRoute()
const router = useRouter()


const lastAnalysis = ref<any | null>(null)
const lastTaskInfo = ref<AnalysisTask | null>(null)

// 报告对话框
const showReportsDialog = ref(false)
const activeReportTab = ref('')

const favoritesStore = useFavoritesStore()

// 股票代码（从路由参数获取；computed 保持纯函数，校验副作用放 watch）
const code = computed(() => String(route.params.code || '').toUpperCase())

// 空代码防御：提示并跳回首页（副作用不能放 computed，否则触发 vue/no-side-effects）
watch(code, (v) => {
  if (!v) {
    ElMessage.error('股票代码不能为空')
    router.push({ name: 'Dashboard' })
  }
}, { immediate: true })
const symbol = computed(() => code.value.replace(/\.\w+$/, ''))  // 去掉后缀（如 .SZ）
// 独立替换整份响应。不能用上个交易日或上个标的的值补本次快照里的空字段。
function useStockSnapshot<T>(load: (id: string) => Promise<ApiResponse<T>>, enabled = () => true) {
  const data = shallowRef<T>()
  const loading = shallowRef(false)
  const failed = shallowRef(false)
  let sequence = 0

  async function refresh() {
    const id = symbol.value
    if (!id || !enabled()) return
    const current = ++sequence
    loading.value = true
    try {
      const response = await load(id)
      if (current !== sequence) return
      failed.value = !response.success || !response.data
      data.value = failed.value ? undefined : response.data
    } catch {
      if (current !== sequence) return
      failed.value = true
      data.value = undefined
    } finally {
      if (current === sequence) loading.value = false
    }
  }

  watch(() => enabled() ? symbol.value : '', (id) => {
    sequence++
    data.value = undefined
    failed.value = loading.value = false
    if (id) void refresh()
  }, { immediate: true })
  return { data, failed, loading, refresh }
}

const { data: quote, failed: quoteFailed, loading: quoteLoading, refresh: fetchQuote } = useStockSnapshot(stocksApi.getQuote)
const { data: basics, failed: basicsFailed, loading: basicsLoading, refresh: fetchFundamentals } = useStockSnapshot(stocksApi.getFundamentals)
const stockName = computed(() => quote.value?.name || basics.value?.name || '')
const market = computed(() => quote.value?.market || basics.value?.market || '')
const isMainland = computed(() => {
  const marketCode = normalizeMarketCode(market.value)
  return /^\d{6}(?:\.(?:SH|SZ|BJ))?$/.test(code.value) && (!marketCode || marketCode === 'CN')
})
const { data: syncStatus, failed: syncFailed, loading: statusLoading, refresh: fetchSyncStatus } =
  useStockSnapshot(stocksApi.getSyncStatus, () => isMainland.value)

const pricing = computed(() => quoteDetails(quote.value))
const valuation = computed(() => valuationDetails(basics.value))
const marketSync = computed(() => marketSyncDetails(syncStatus.value))
const changeClass = computed(() => {
  const value = quote.value?.change_percent ?? 0
  return value > 0 ? 'up' : value < 0 ? 'down' : ''
})
const quoteStats = computed(() => {
  const value = quote.value
  return [
    { label: '开盘', value: stockValue(value?.open) },
    { label: '最高', value: stockValue(value?.high) },
    { label: '最低', value: stockValue(value?.low) },
    { label: '昨收', value: stockValue(value?.prev_close) },
    { label: '成交量', value: compactTradeValue(value?.volume, '股') },
    { label: '成交额', value: compactTradeValue(value?.amount, '元') },
    { label: '换手率', value: stockValue(value?.turnover_rate, '%') },
    { label: '振幅', value: stockValue(value?.amplitude, '%') }
  ]
})

function refreshStock() {
  return Promise.all([fetchQuote(), fetchFundamentals(), fetchSyncStatus()])
}

const isFav = ref(false)

// ECharts K线配置
const kOption = ref<EChartsOption>({
  grid: { left: 40, right: 20, top: 20, bottom: 40 },
  tooltip: {
    trigger: 'axis',
    axisPointer: { type: 'cross' }
  },
  xAxis: {
    type: 'category',
    data: [],
    boundaryGap: true,
    axisLine: { onZero: false }
  },
  yAxis: {
    scale: true,
    type: 'value'
  },
  dataZoom: [
    { type: 'inside', start: 70, end: 100 },
    { start: 70, end: 100 }
  ],
  series: [
    {
      type: 'candlestick',
      name: 'K线',
      data: [],
      itemStyle: {
        color: '#ef4444',
        color0: '#16a34a',
        borderColor: '#ef4444',
        borderColor0: '#16a34a'
      }
    }
  ]
})
const lastKTime = ref<string | null>(null)
const lastKClose = ref<number | null>(null)
const klineDataLoaded = ref(false)

// 分析师名称映射
const analystNameMap = ref<Record<string, string>>({})

// 获取智能体显示名映射（阶段 1-3 后端配置统一构建，前端不写死名称）
const loadAnalystNameMap = async () => {
  try {
    analystNameMap.value = await loadAgentDisplayNames()
  } catch (error) {
    console.error('获取智能体配置失败:', error)
    analystNameMap.value = {}
  }
}

// 数据同步对话框
const syncDialogVisible = ref(false)
const syncLoading = ref(false)
const syncForm = reactive({
  syncTypes: ['realtime'],  // 默认选中实时行情
  days: 365
})

// 清除缓存
const clearCacheLoading = ref(false)

// 执行同步
async function handleSync() {
  if (syncForm.syncTypes.length === 0) {
    ElMessage.warning('请至少选择一种同步内容')
    return
  }

  syncLoading.value = true
  try {
    const res = await stockSyncApi.syncSingle({
      symbol: symbol.value,
      sync_realtime: syncForm.syncTypes.includes('realtime'),
      sync_historical: syncForm.syncTypes.includes('historical'),
      sync_financial: syncForm.syncTypes.includes('financial'),
      sync_basic: syncForm.syncTypes.includes('basic'),
      days: syncForm.days
    })

    if (res.success) {
      const data = res.data
      let message = `股票 ${code.value} 数据同步完成\n`

      if (data.realtime_sync) {
        if (data.realtime_sync.status === 'no_data') {
          message += `⚠ 实时行情: 该标的暂无数据\n`
        } else if (data.realtime_sync.success) {
          message += `✅ 实时行情同步成功\n`
        } else {
          message += `❌ 实时行情同步失败: ${data.realtime_sync.error || '未知错误'}\n`
        }
      }

      if (data.historical_sync) {
        if (data.historical_sync.status === 'no_data') {
          message += `⚠ 历史数据: 该标的暂无数据\n`
        } else if (data.historical_sync.success) {
          if (data.historical_sync.status === 'fresh') {
            message += `✅ 历史数据: 已是最新\n`
          } else {
            message += `✅ 历史数据: ${data.historical_sync.records || 0} 条记录\n`
          }
        } else {
          message += `❌ 历史数据同步失败: ${data.historical_sync.error || '未知错误'}\n`
        }
      }

      if (data.financial_sync) {
        if (data.financial_sync.status === 'no_data') {
          message += `⚠ 财务数据: 该标的暂无数据\n`
        } else if (data.financial_sync.success) {
          message += `✅ 财务数据同步成功\n`
        } else {
          message += `❌ 财务数据同步失败: ${data.financial_sync.error || '未知错误'}\n`
        }
      }

      if (data.basic_sync) {
        if (data.basic_sync.status === 'no_data') {
          message += `⚠ 基础数据: 该标的暂无数据\n`
        } else if (data.basic_sync.success) {
          message += `✅ 基础数据同步成功\n`
        } else {
          message += `❌ 基础数据同步失败: ${data.basic_sync.error || '未知错误'}\n`
        }
      }

      ElMessage.success(message)
      syncDialogVisible.value = false

      await refreshStock()
    } else {
      ElMessage.error(res.message || '同步失败')
    }
  } catch (error: any) {
    console.error('同步失败:', error)
    ElMessage.error(error.message || '同步失败，请稍后重试')
  } finally {
    syncLoading.value = false
  }
}

// 清除缓存
async function clearCache() {
  try {
    await ElMessageBox.confirm(
      '确定要清除所有缓存吗？清除后需要重新从数据源获取数据。',
      '清除缓存',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )

    clearCacheLoading.value = true
    await clearAllCache()
    ElMessage.success('缓存已清除，正在刷新数据...')

    // 刷新当前页面数据
    await Promise.all([
      refreshStock(),
      fetchKline(),
      fetchNews()
    ])

    ElMessage.success('数据已刷新')
  } catch (error: any) {
    if (error !== 'cancel') {
      console.error('清除缓存失败:', error)
      ElMessage.error(error.message || '清除缓存失败')
    }
  } finally {
    clearCacheLoading.value = false
  }
}

let timer: ReturnType<typeof setInterval> | undefined
async function checkFavorite() {
  try {
    const res: any = await favoritesApi.check(symbol.value)
    const d: any = (res as any)?.data || {}
    isFav.value = !!d.is_favorite
  } catch (e) {
    console.warn('检查自选失败', e)
  }
}
onMounted(() => {
  void loadAnalystNameMap()
  void fetchKline()
  void fetchNews()
  void checkFavorite()
  // 页面轮询只读现有数据，与后端实际采集间隔分开。
  timer = setInterval(() => {
    if (!quoteLoading.value) void fetchQuote()
    if (!statusLoading.value) void fetchSyncStatus()
  }, 30000)
})
onUnmounted(() => clearInterval(timer))

const periods = { '日K': 'day', '周K': 'week', '月K': 'month' } as const
const periodOptions = Object.keys(periods)
const period = ref<keyof typeof periods>('日K')
const klineOrigin = shallowRef('')
const klineError = shallowRef(false)

// 当周期切换时刷新K线
watch(period, () => { fetchKline() })

// K 线请求序列号：用于丢弃旧响应，避免快速切换周期时的竞态覆盖
let klineSeq = 0

async function fetchKline() {
  const seq = ++klineSeq
  klineError.value = false
  klineDataLoaded.value = false
  lastKTime.value = null
  lastKClose.value = null
  try {
    const { data } = await stocksApi.getKline(symbol.value, periods[period.value], 200, 'none')
    if (seq !== klineSeq) return
    // 旧响应也可能把新鲜度写入 source，这类值不能作为行情供应商。
    const source = data.freshness || data.source || ''
    const freshness: Record<string, string> = { fresh: '已更新', stale: '已过期', unknown: '未知' }
    const paths: Record<string, string> = {
      mongodb: '本地日线', mongodb_aggregated: '本地日线聚合',
      'mongodb+market_quotes': '本地日线与行情快照'
    }
    klineOrigin.value = data.freshness || freshness[source]
      ? `新鲜度 ${freshness[source] || source}` : `数据来源 ${paths[source] || source || '--'}`
    const items = data.items || []

    const category: string[] = []
    const values: number[][] = [] // [open, close, low, high]

    for (const it of items) {
      const t = it.time || it.trade_time || it.trade_date || ''
      const o = Number(it.open ?? NaN)
      const h = Number(it.high ?? NaN)
      const l = Number(it.low ?? NaN)
      const c = Number(it.close ?? NaN)
      if (!Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c) || !t) continue
      category.push(t)
      values.push([o, c, l, h])
    }

    if (category.length) {
      lastKTime.value = category[category.length - 1]
      lastKClose.value = values[values.length - 1][1]
    }

    kOption.value = {
      ...kOption.value,
      xAxis: { type: 'category', data: category, boundaryGap: true, axisLine: { onZero: false } },
      series: [
        {
          type: 'candlestick',
          name: 'K线',
          data: values,
          itemStyle: {
            color: '#ef4444',
            color0: '#16a34a',
            borderColor: '#ef4444',
            borderColor0: '#16a34a'
          }
        }
      ]
    }
    klineDataLoaded.value = true
  } catch (e) {
    if (seq !== klineSeq) return
    klineError.value = true
    console.error('获取K线失败', e)
  }
}


const newsFilter = ref<'all' | 'news' | 'announcement'>('all')
const newsItems = ref<NewsItem[]>([])
const newsLoading = ref(false)
const newsError = ref('')
const newsNotice = ref('')
const newsRetry = ref(false)
const filteredNews = computed(() => newsFilter.value === 'all'
  ? newsItems.value : newsItems.value.filter(item => item.type === newsFilter.value))
const emptyNews = computed(() => newsItems.value.length
  ? `已加载的 ${newsItems.value.length} 条记录中没有${newsFilter.value === 'announcement' ? '公告' : '新闻'}`
  : '近 30 天暂无新闻与公告')

async function fetchNews() {
  if (!symbol.value || newsLoading.value) return
  newsLoading.value = true
  newsItems.value = []
  newsError.value = newsNotice.value = ''
  newsRetry.value = false
  try {
    const { data, message } = await stocksApi.getNews(symbol.value)
    newsRetry.value = data.status === 'already_running' || data.status === 'partial'
    if (data.supported === false || newsRetry.value) newsNotice.value = message
    newsItems.value = data.items.map(item => ({
      ...item,
      title: (item.title || item.summary || '').replace(/<[^>]+>/g, '').replace(/&nbsp;/g, ' ').trim(),
      time: item.time || item.publish_time || '',
      source: item.source || item.data_source || '',
      url: /^https?:\/\//i.test(item.url) ? item.url : '',
      type: item.type === 'announcement' ? 'announcement' : 'news'
    }))
  } catch {
    newsError.value = '暂时无法加载新闻与公告'
  } finally {
    newsLoading.value = false
  }
}

// 操作
function onAnalyze() {
  router.push({ name: 'SingleAnalysis', query: { stock: symbol.value } })
}
async function onToggleFavorite() {
  try {
    if (!isFav.value) {
      const payload = {
        symbol: symbol.value,
        stock_code: symbol.value,  // 兼容字段
        stock_name: stockName.value,
        market: market.value
      }
      await favoritesStore.add(payload)
      isFav.value = true
      ElMessage.success('已加入自选')
    } else {
      await favoritesStore.remove(symbol.value)
      isFav.value = false
      ElMessage.success('已移出自选')
    }
  } catch (e: any) {
    console.error('自选操作失败', e)
    ElMessage.error(e?.message || '自选操作失败')
  }
}
// 个股详情只读本人最近一次已完成的分析。切股后不复用上一标的的结果或异步响应。
watch(symbol, async (current, _, onCleanup) => {
  let outdated = false
  onCleanup(() => { outdated = true })
  lastAnalysis.value = null
  lastTaskInfo.value = null
  showReportsDialog.value = false
  if (!current) return
  try {
    const { data } = await analysisApi.getHistory({ symbol: current, page: 1, page_size: 1, status: 'completed' })
    const task = data?.tasks[0]
    if (outdated || !task?.task_id) return
    const result = await analysisApi.getTaskResult(task.task_id)
    if (outdated) return
    lastAnalysis.value = result.data
    lastTaskInfo.value = task
  } catch (error) {
    if (!outdated) console.warn('获取历史分析报告失败', error)
  }
}, { immediate: true })

// 日期或时分秒单独返回时，保留原精度，不能推算出另一半。
function displayTime(value: string | null): string {
  if (!value) return '--'
  if (/^\d{4}-\d{2}-\d{2}$|^\d{2}:\d{2}(:\d{2})?$/.test(value)) return value
  return formatDateTime(value.replace(' ', 'T'))
}

const confidenceText = computed(() => {
  const data = lastAnalysis.value
  if (!data || analysisIntegrity(data.structured_summary, data.reports, data.summary).fallback) return '暂无'
  const trader = data.decision?.decision_fallback ? null : data.decision?.confidence ?? data.confidence_score
  return confidenceLabel(analysisPoints(data.structured_summary, trader))
})

// 格式化分析时间（处理UTC时间转换为中国本地时间）
function formatAnalysisTime(dateStr: any): string {
  return formatDateTimeWithRelative(dateStr)
}

// 标准记录已是交易所当地钟面。仅有日期的公告不能显示成零点发布。
function formatNewsTime({ type, time: value }: NewsItem): string {
  if (!value) return '时间未注明'
  if (type === 'announcement' && value.endsWith(' 00:00:00')) return value.slice(0, 10)
  if (/^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}:\d{2})?$/.test(value)) return value.slice(0, 16)
  return formatDateTime(value)
}

// 格式化报告名称
function formatReportName(key: string): string {
  // 优先使用后端配置映射（阶段 1-3 智能体，含报告 key 别名）
  if (analystNameMap.value && analystNameMap.value[key]) {
    return analystNameMap.value[key]
  }

  // 非智能体产出的固定文档段落标题（决策汇总类，不属于任何智能体名称）
  const fixedNameMap: Record<string, string> = {
    'final_trade_decision': '最终交易决策',
    'investment_plan': '分析参考',
    'investment_debate_state': '研究团队决策（旧）',
    'risk_debate_state': '风险管理团队（旧）'
  }

  if (fixedNameMap[key]) {
    return fixedNameMap[key]
  }

  // 对于第1阶段分析师报告，尝试按 base key 匹配配置
  if (key.endsWith('_report') && analystNameMap.value) {
    const base = key.replace('_report', '')
    if (analystNameMap.value[base]) return analystNameMap.value[base]
  }

  return key.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase())
}

// 安全渲染 Markdown（通过 @/utils/markdown 的 renderMarkdown 已含 DOMPurify 消毒）
function renderSafeMarkdown(content: string): string {
  if (!content) return '<p>暂无内容</p>'
  try {
    return renderMarkdown(content)
  } catch (e) {
    console.error('Markdown渲染失败:', e)
    // catch 路径 content 未经 DOMPurify 消毒，需手动转义 HTML 特殊字符防 XSS
    const escaped = content.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    return `<pre>${escaped}</pre>`
  }
}

// 打开指定报告
function openReport(reportKey: string) {
  showReportsDialog.value = true
  activeReportTab.value = reportKey
}

// 导出报告
function exportReport() {
  if (!lastAnalysis.value?.reports) {
    ElMessage.warning('暂无报告可导出')
    return
  }

  // 生成Markdown格式的完整报告
  let fullReport = `# ${code.value} 股票分析报告\n\n`

  // 格式化分析时间用于报告
  const reportTime = lastTaskInfo.value?.end_time
    ? new Date(lastTaskInfo.value.end_time).toLocaleString('zh-CN', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false
      })
    : lastAnalysis.value?.analysis_date

  fullReport += `**分析时间**: ${reportTime}\n`
  fullReport += `**分析参考**: ${lastAnalysis.value.recommendation}\n`
  fullReport += `**信心度**: ${confidenceText.value}\n\n`
  fullReport += `---\n\n`

  for (const [key, content] of Object.entries(lastAnalysis.value.reports)) {
    fullReport += `## ${formatReportName(key)}\n\n`
    fullReport += `${content}\n\n`
    fullReport += `---\n\n`
  }

  // 创建下载链接
  const blob = new Blob([fullReport], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url

  // 使用分析日期作为文件名（简化格式）
  const fileDate = lastAnalysis.value.analysis_date || new Date().toISOString().slice(0, 10)
  link.download = `${code.value}_分析报告_${fileDate}.md`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)

  ElMessage.success('报告已导出')
}

</script>

<style scoped lang="scss">
.stock-detail {
  display: flex; flex-direction: column; gap: 16px;
}

.header,
.header .title,
.actions,
.price-row,
.card-hd,
.valuation-heading,
.source-line,
.sync-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}
.header, .card-hd, .valuation-heading { justify-content: space-between; }
.header .title { min-width: 0; overflow-wrap: anywhere; }
.code { font-size: 22px; font-weight: 700; }
.name { font-size: 18px; color: var(--el-text-color-regular); }
.actions { gap: 8px; }
.actions .el-button + .el-button, .quick-actions .el-button + .el-button { margin-left: 0; }

.quote-card { border-radius: 12px; }
.quote { display: flex; flex-direction: column; gap: 12px; }
.price { font-size: 32px; font-weight: 800; }
.change { font-size: 16px; font-weight: 700; }
.quote-day, .valuation-heading span { font-size: 13px; color: var(--el-text-color-regular); }
.price-row .el-button { margin-left: auto; }
.up { color: var(--el-color-danger); }
.down { color: var(--el-color-success); }

.stats, .facts { display: grid; gap: 12px 10px; }
.stats { grid-template-columns: repeat(8, minmax(0, 1fr)); }
.facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  color: var(--el-text-color-regular);
  overflow-wrap: anywhere;
}
.item b { font-size: 14px; color: var(--el-text-color-primary); font-variant-numeric: tabular-nums; }
.source-line, .sync-status {
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
  overflow-wrap: anywhere;
}
.source-line { gap: 4px 18px; }
.source-line b { font-weight: 500; color: var(--el-text-color-primary); }
.sync-status { padding: 8px 12px; background: var(--el-fill-color-light); border-radius: 8px; }

.body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 26%);
  gap: 16px;
}
.stock-content, .stock-sidebar { display: flex; flex-direction: column; min-width: 0; gap: 16px; }
.valuation-heading { margin: 14px 0 12px; padding-top: 14px; border-top: 1px solid var(--el-border-color-lighter); }
.fundamentals-card .source-line { margin-top: 12px; gap: 4px; }
.k-chart { height: 320px; }
.k-chart-skeleton {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--el-text-color-secondary);
  font-size: 14px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}
.legend { margin-top: 8px; font-size: 12px; color: var(--el-text-color-secondary); }

.news-card .news-list { display: flex; flex-direction: column; }
.news-item { padding: 10px 12px; border-bottom: 1px solid var(--el-border-color-lighter); transition: background-color .2s ease; }
.news-item:last-child { border-bottom: none; }
.news-item:hover { background: var(--el-fill-color-light); border-radius: 8px; }
.news-item .row { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.news-item .left { display: flex; align-items: flex-start; gap: 8px; flex: 1 1 auto; min-width: 0; }
.news-item .tag { flex: 0 0 auto; }
.news-item .title { font-weight: 600; display: flex; align-items: center; gap: 6px; flex: 1 1 auto; min-width: 0; }
.news-item .title a, .news-item .title span { color: var(--el-text-color-primary); text-decoration: none; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.news-item .title a:hover { text-decoration: underline; }
.news-item .ext { color: var(--el-text-color-placeholder); font-size: 14px; }
.news-item .title:hover .ext { color: var(--el-color-primary); }
.news-item .right { color: var(--el-text-color-secondary); font-size: 12px; white-space: nowrap; margin-left: 8px; }
.news-item .meta { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 4px; overflow-wrap: anywhere; }
@media (max-width: 640px) {
  .news-item { padding-inline: 0; }
  .news-item .row { flex-direction: column; gap: 4px; }
  .news-item .left { width: 100%; overflow-wrap: anywhere; }
  .news-item .right { margin-left: 0; }
}

.quick-actions { display: grid; gap: 8px; }

@media (max-width: 1150px) {
  .stats { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@media (max-width: 960px) {
  .body { grid-template-columns: minmax(0, 1fr); }
  .stock-sidebar { order: -1; }
  .quick-actions { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .price-row { gap: 5px 12px; }
  .price { font-size: 28px; }
  .quote-day { order: 1; flex-basis: 100%; }
  .actions { width: 100%; }
  .actions .el-button { flex: 1; padding-inline: 8px; }
  .reports-header { flex-wrap: wrap; gap: 8px; }
  .sync-status { gap: 6px 12px; }
  .source-line { align-items: flex-start; flex-direction: column; }
}

/* 报告相关样式 */
.reports-section {
  margin-top: 8px;
}

.reports-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  margin-top: 8px;
}

.reports-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  display: flex;
  align-items: center;
  gap: 6px;
}

.reports-preview {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
}

.report-tag {
  cursor: pointer;
  transition: all 0.2s ease;
  font-size: 13px;
  padding: 6px 12px;
}

.report-tag:hover {
  transform: translateY(-2px);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
}

/* 报告对话框样式 */
.reports-dialog :deep(.el-dialog__body) {
  padding: 0;
}

.report-content {
  padding: 20px;
}

.markdown-body {
  font-size: 14px;
  line-height: 1.8;
  color: var(--el-text-color-primary);
}

.markdown-body h1 {
  font-size: 24px;
  font-weight: 700;
  margin: 20px 0 16px;
  padding-bottom: 8px;
  border-bottom: 2px solid var(--el-border-color);
}

.markdown-body h2 {
  font-size: 20px;
  font-weight: 600;
  margin: 16px 0 12px;
}

.markdown-body h3 {
  font-size: 16px;
  font-weight: 600;
  margin: 12px 0 8px;
}

.markdown-body p {
  margin: 8px 0;
}

.markdown-body ul, .markdown-body ol {
  margin: 8px 0;
  padding-left: 24px;
}

.markdown-body li {
  margin: 4px 0;
}

.markdown-body code {
  background: var(--el-fill-color-light);
  padding: 2px 6px;
  border-radius: 4px;
  font-family: 'Courier New', monospace;
}

.markdown-body pre {
  background: var(--el-fill-color-light);
  padding: 12px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 12px 0;
}

.markdown-body blockquote {
  border-left: 4px solid var(--el-color-primary);
  padding-left: 12px;
  margin: 12px 0;
  color: var(--el-text-color-secondary);
}

.markdown-body table {
  width: 100%;
  border-collapse: collapse;
  margin: 12px 0;
}

.markdown-body th, .markdown-body td {
  border: 1px solid var(--el-border-color);
  padding: 8px 12px;
  text-align: left;
}

.markdown-body th {
  background: var(--el-fill-color-light);
  font-weight: 600;
}

.analysis-detail-card .detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* 分析时间元信息 */
.analysis-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 24px;
  padding: 8px 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 6px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.analysis-meta .analysis-time,
.analysis-meta .confidence {
  display: flex;
  max-width: 100%;
  overflow-wrap: anywhere;
  align-items: center;
  gap: 6px;
}

.analysis-meta .el-icon {
  font-size: 14px;
}

/* 分析参考盒子 */
.recommendation-box {
  background: var(--app-card-header-bg);
  border-radius: 12px;
  padding: 20px 24px;
  box-shadow: 0 4px 16px rgba(197, 165, 90, 0.25);
  transition: all 0.3s ease;
  margin: 16px 0;
}

.recommendation-box:hover {
  box-shadow: 0 6px 20px rgba(197, 165, 90, 0.35);
  transform: translateY(-2px);
}

.recommendation-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
  color: var(--app-card-header-color);
  font-size: 15px;
  font-weight: 600;
}

.recommendation-header .icon {
  font-size: 20px;
}

.recommendation-content {
  background: var(--el-bg-color);
  border-radius: 8px;
  padding: 16px 20px;
  border: 1px solid var(--el-border-color-lighter);
}

.recommendation-text {
  color: var(--el-text-color-primary);
  font-size: 15px;
  line-height: 1.8;
  font-weight: 500;
  word-wrap: break-word;
  word-break: break-word;
  white-space: pre-wrap;
}

.recommendation-disclaimer {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--el-border-color-lighter);
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

/* 分析摘要 */
.summary-section {
  padding: 18px 20px;
  background: var(--el-fill-color-light);
  border-radius: 8px;
  border-left: 4px solid var(--el-color-primary);
  margin-top: 16px;
}

.summary-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--el-color-primary);
  margin-bottom: 12px;
}

.summary-title .el-icon {
  font-size: 18px;
  color: var(--el-color-primary);
}

.summary-text {
  color: var(--el-text-color-regular);
  line-height: 1.8;
  font-size: 14px;
  word-wrap: break-word;
  word-break: break-word;
  white-space: pre-wrap;
}
</style>
