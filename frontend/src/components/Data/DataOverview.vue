<template>
  <div class="data-overview" v-loading="loading">
    <!-- 市场整体健康横幅（状态页规范：顶部总览） -->
    <el-alert
      v-if="marketBanner"
      :title="marketBanner.title"
      :description="marketBanner.desc"
      :type="marketBanner.type"
      show-icon
      :closable="false"
      class="market-banner"
    />

    <!-- 监控失联横幅：请求失败绝不退回"推断正常" -->
    <el-alert
      v-if="loadErrors.length > 0"
      :title="`部分监控数据加载失败（${loadErrors.join('、')}），以下状态可能不完整`"
      type="warning"
      show-icon
      class="market-banner"
    >
      <el-button size="small" type="warning" plain @click="loadData">重试加载</el-button>
    </el-alert>

    <!-- 质量总览 + 抽样校验 -->
    <div class="overview-top">
      <!-- 左：质量评分 -->
      <div class="quality-summary panel" v-if="overallScore !== null">
        <div class="summary-body">
          <div class="score-ring" :style="{ '--score-color': scoreColor, '--score-pct': overallScore + '%' }">
            <svg viewBox="0 0 100 100" class="ring-svg">
              <circle cx="50" cy="50" r="42" class="ring-bg" />
              <circle cx="50" cy="50" r="42" class="ring-fill" />
            </svg>
            <div class="score-text">
              <span class="score-value">{{ overallScore }}</span>
              <span class="score-unit">%</span>
            </div>
          </div>
          <div class="summary-info">
            <div class="summary-title">平均字段完整度</div>
            <div class="summary-desc" :style="{ color: scoreColor }">
              评级：{{ scoreLabel }}
            </div>
            <div class="summary-meta">
              包含 {{ totalDomains }} 个数据域 | 共计 {{ formatNumber(totalRecords) }} 条底层记录
            </div>
            <p class="summary-explanation">
              按有完整度记录的数据域取平均值。数据是否及时更新，请查看下方各域的最近同步时间和状态。
            </p>
          </div>
        </div>
      </div>

      <!-- 右：数据抽样校验 -->
      <div ref="searchPanel" class="stock-search panel">
        <div class="search-body">
          <div class="search-title">
            <el-icon :size="18" color="var(--el-color-primary)"><Microphone /></el-icon>
            按股票查数据
          </div>
          <p class="search-desc">
            输入股票代码，选择数据域，查看已入库的记录。A 股公司行为可按历史截止日核对分红与送转。
          </p>
          <div class="search-row">
            <el-input
              v-model="stockSymbol"
              aria-label="股票代码"
              placeholder="输入股票代码"
              @keyup.enter="handleStockSearch"
              clearable
            >
              <template #prefix>
                <el-icon><Search /></el-icon>
              </template>
            </el-input>
            <el-select v-model="stockDomain" clearable aria-label="数据域" placeholder="全部数据域">
              <el-option v-for="d in domainOptions" :key="d.value" :label="d.label" :value="d.value" />
            </el-select>
            <el-button type="primary" :loading="stockLoading" :disabled="!stockSymbol.trim()" @click="handleStockSearch">
              开始抽样
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <!-- CN 公司行为专用抽样与补采 -->
    <CorporateActionsDetail
      v-if="isCorporateActionsMode"
      ref="corporateActionsRef"
      :symbol="stockSymbol"
    />

    <!-- 股票查询结果 -->
    <transition name="el-zoom-in-top">
      <div v-if="stockData && !isCorporateActionsMode" class="stock-result panel">
        <div class="panel-header">
          <div class="panel-title">
            <el-icon :size="16"><DocumentChecked /></el-icon>
            标的 [{{ stockSymbol }}] 抽样校验报告
          </div>
          <el-button size="small" type="danger" plain @click="stockData = null">关闭校验结果</el-button>
        </div>
        <div class="panel-body">
          <el-alert
            v-if="Object.keys(stockData).length === 0"
            title="未命中任何数据"
            type="warning"
            description="数据库中不存在该标的的信息，请检查同步任务是否已执行或标的代码是否正确。"
            show-icon
            :closable="false"
          />
          <div v-for="(domainResult, domain) in (stockData as Record<string, any>)" :key="domain" class="result-domain">
            <div class="result-domain-header">
              <el-tag effect="dark" :type="domainResult.error ? 'danger' : 'success'">{{ domainLabel(domain as string) }}</el-tag>
              <span class="result-count">共检索到 {{ domainResult.total }} 条落库记录</span>
              <el-tag v-if="domainResult.error" type="danger" size="small" effect="light">{{ domainResult.error }}</el-tag>
            </div>
            <div v-if="!domainResult.error && domainResult.items?.length" class="result-table-wrap">
              <el-table :data="domainResult.items.slice(0, 10)" size="small" stripe border max-height="240">
                <el-table-column
                  v-for="col in getColumns(domainResult.items[0])"
                  :key="col"
                  :prop="col"
                  :label="col"
                  :min-width="120"
                >
                  <template #default="{ row }">{{ formatCell(row[col]) }}</template>
                </el-table-column>
              </el-table>
              <div class="table-footer-hint" v-if="domainResult.items.length > 10">
                * 仅展示前 10 条最新记录，其余 {{ domainResult.total - 10 }} 条已折叠。
              </div>
            </div>
          </div>
        </div>
      </div>
    </transition>

    <!-- 数据域卡片网格 -->
    <div class="section-title">
      <div class="title-left">
        <el-icon :size="18"><Grid /></el-icon>
        数据域落库状态总览
      </div>
      <div class="title-right">
        <span class="update-hint">60秒自动刷新{{ lastRefreshTime ? ` · 上次刷新 ${lastRefreshTime}` : '' }}</span>
        <el-button size="small" plain type="primary" @click="loadData" :loading="loading">
          <el-icon><Refresh /></el-icon> 刷新状态
        </el-button>
      </div>
    </div>

    <div v-if="domainCards.length > 0" class="domain-grid">
      <div
        v-for="card in domainCards"
        :key="card.domain"
        class="domain-card"
        :class="card.healthClass"
      >
        <div class="card-header">
          <div class="card-name">
            <el-icon :size="18"><component :is="card.icon" /></el-icon>
            {{ card.label }}
          </div>
          <el-tooltip :content="card.reason" placement="top">
            <el-tag :type="card.healthTagType" size="small" effect="dark" round class="health-tag">
              {{ card.healthText }}
            </el-tag>
          </el-tooltip>
        </div>

        <p class="domain-business-desc">{{ card.description }}</p>

        <div class="card-metrics">
          <div class="metric-item">
            <span class="metric-value">{{ formatNumber(card.records) }}</span>
            <span class="metric-label">本地存量(条)</span>
          </div>
          <div class="metric-item">
            <span class="metric-value" :class="freshnessClass(card.freshnessMinutes)" :title="card.lastUpdated || undefined">{{ card.freshness }}</span>
            <span class="metric-label">{{ card.timeLabel }}</span>
          </div>
          <div class="metric-item" v-if="card.coverage !== null">
            <span class="metric-value" :style="{ color: coverageColor(card.coverage) }">
              {{ Math.round(card.coverage * 100) }}%
            </span>
            <span class="metric-label">标的覆盖率</span>
          </div>
          <div class="metric-item" v-else-if="card.completeness !== null">
            <span class="metric-value" :style="{ color: completenessColor(card.completeness) }">
              {{ Math.round(card.completeness * 100) }}%
            </span>
            <span class="metric-label">字段完整度</span>
          </div>
        </div>

        <!-- 完整度进度条 -->
        <div class="card-bar-wrap" v-if="card.completeness !== null">
          <div class="card-bar">
            <div
              class="card-bar-fill"
              :style="{ width: Math.round(card.completeness * 100) + '%', background: completenessColor(card.completeness) }"
            ></div>
          </div>
          <span class="bar-hint" v-if="card.completeness < 1">部分历史或罕见字段缺失</span>
          <span class="bar-hint" style="color:var(--el-color-success)" v-else>已检查字段完整</span>
        </div>

        <div class="card-actions">
          <el-button
            v-if="authStore.isAdmin && syncable.has(card.domain)"
            size="small" type="primary" plain
            :loading="pendingSync.has(card.domain)"
            @click="handleQuickSync(card.domain)"
          >
            <el-icon><RefreshRight /></el-icon> 触发增量同步
          </el-button>
          <el-button size="small" @click="handleViewData(card.domain)">
            <el-icon><Filter /></el-icon> 抽样校验
          </el-button>
        </div>
      </div>
    </div>

    <div v-else-if="!loading" class="empty-state">
      <el-icon :size="48" class="empty-icon"><WarningFilled /></el-icon>
      <p class="empty-title">当前市场暂无落库数据</p>
      <p class="empty-desc">请前往「同步管理」配置并执行同步任务以初始化数据库。</p>
      <el-button type="primary" @click="loadData">重新检查状态</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { marketLabel } from '@/constants/market'
import { ref, computed, onMounted, markRaw, watch, nextTick } from 'vue'
import { ElMessage } from 'element-plus'
import {
  Monitor, Refresh, Search, Grid, Document, WarningFilled,
  InfoFilled, DataAnalysis, DataLine, Connection, Coin,
  ChatDotRound, Calendar, Microphone, DocumentChecked, RefreshRight, Filter
} from '@element-plus/icons-vue'
import {
  getDashboard, getSourceConfig, getQualityOverview, triggerSync, getStockData,
  type DomainHealth, type DomainHealthStatus, type DomainStat, type MarketOverall,
  DOMAIN_LABELS,
} from '@/api/marketData'
import type { MarketCode } from '@/api/marketData'
import { usePolling } from '@/composables/usePolling'
import CorporateActionsDetail from '@/components/Data/CorporateActionsDetail.vue'
import { useAuthStore } from '@/stores/auth'

const authStore = useAuthStore()
const syncable = ref(new Set<string>())
const pendingSync = ref(new Set<string>())
let dashboardRequest = 0

const props = defineProps<{ market: MarketCode }>()
const emit = defineEmits<{
  statsLoaded: [stats: {
    overall: MarketOverall
    healthyDomains: number
    warningDomains: number
    problemDomains: number
    totalDomains: number
    totalRecords: number
    lastSync: string
  }]
}>()

// 域图标映射
const DOMAIN_ICON_MAP: Record<string, any> = {
  basic_info: markRaw(InfoFilled),
  daily_quotes: markRaw(DataLine),
  daily_indicators: markRaw(DataAnalysis),
  adj_factors: markRaw(Connection),
  financial_data: markRaw(Coin),
  market_quotes: markRaw(Monitor),
  news: markRaw(ChatDotRound),
  trade_calendar: markRaw(Calendar),
  corporate_actions: markRaw(Document),
  intraday_quotes: markRaw(DataLine),
  money_flow: markRaw(Coin),
  margin_trading: markRaw(DataAnalysis),
  dragon_tiger: markRaw(Microphone),
  block_trade: markRaw(DocumentChecked),
  connect_status: markRaw(Connection),
  southbound_holding: markRaw(Coin),
  pre_post_market: markRaw(Monitor),
  index_quotes: markRaw(DataLine),
  sector_quotes: markRaw(DataAnalysis),
  dividend: markRaw(Coin),
  shareholder: markRaw(Coin),
  research_reports: markRaw(DocumentChecked),
  announcements: markRaw(Document),
  macro: markRaw(DataAnalysis),
  concepts: markRaw(Connection),
  trading_suspensions: markRaw(WarningFilled),
  earnings_forecast: markRaw(DataLine),
  factor_scores: markRaw(DataAnalysis),
}


interface DomainCard {
  domain: string
  label: string
  icon: any
  records: number
  lastUpdated: string | null
  description: string
  timeLabel: string
  freshness: string
  freshnessMinutes: number
  reason: string
  coverage: number | null
  healthTagType: 'success' | 'warning' | 'danger' | 'info'
  healthText: string
  healthClass: string
  completeness: number | null
}

// 后端 6 态健康 → 展示元数据（颜色语义：绿/黄/红/橙/灰）
const HEALTH_META: Record<DomainHealthStatus, {
  tagType: 'success' | 'warning' | 'danger' | 'info'
  text: string
  cls: string
}> = {
  healthy: { tagType: 'success', text: '健康', cls: 'state-healthy' },
  degraded: { tagType: 'warning', text: '降级', cls: 'state-warning' },
  unhealthy: { tagType: 'danger', text: '异常', cls: 'state-error' },
  stale: { tagType: 'warning', text: '数据过期', cls: 'state-warning' },
  no_data: { tagType: 'info', text: '无数据', cls: '' },
  unknown: { tagType: 'info', text: '未知', cls: '' },
}

const OVERALL_META: Record<MarketOverall, {
  title: string
  type: 'success' | 'warning' | 'error' | 'info'
}> = {
  all_healthy: { title: '市场数据全部健康', type: 'success' },
  degraded: { title: '市场数据部分降级', type: 'warning' },
  partial_outage: { title: '市场数据部分异常', type: 'error' },
  unknown: { title: '市场数据状态未知', type: 'info' },
}

const loading = ref(false)
const domainHealth = ref<DomainHealth[]>([])
const summary = ref<DashboardSummary | null>(null)
const loadErrors = ref<string[]>([])
const domainStats = ref<Record<string, DomainStat>>({})
const qualityData = ref<Record<string, any>>({})


const marketBanner = computed(() => {
  const s = summary.value
  if (!s) return null
  const meta = OVERALL_META[s.overall] || OVERALL_META.unknown
  const desc = `健康 ${s.healthy_domains} · 降级 ${s.warning_domains} · 异常 ${s.problem_domains} · 未知 ${s.unknown_domains}（共 ${s.total_domains} 个数据域）`
  return {
    title: `${marketLabel(props.market)} · ${meta.title}`,
    desc,
    type: meta.type,
  }
})

// 股票查询
const searchPanel = ref<HTMLElement | null>(null)
const stockSymbol = ref('')
const stockDomain = ref<string | undefined>(undefined)
const stockLoading = ref(false)
const stockData = ref<any>(null)
const isCorporateActionsMode = computed(() =>
  props.market === 'cn' && stockDomain.value === 'corporate_actions'
)
const corporateActionsRef = ref<InstanceType<typeof CorporateActionsDetail> | null>(null)
let stockRequestSeq = 0

const domainOptions = computed(() =>
  domainCards.value.map(card => ({ value: card.domain, label: card.label }))
)

// 质量评分
const totalDomains = computed(() => Object.keys(domainStats.value).length)
const totalRecords = computed(() =>
  Object.values(domainStats.value).reduce((sum, s) => sum + s.records, 0),
)

const overallScore = computed(() => {
  const rates = Object.values(qualityData.value)
    .map(info => info?.completeness)
    .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
  return rates.length ? Math.round(100 * rates.reduce((sum, rate) => sum + rate, 0) / rates.length) : null
})

const scoreColor = computed(() => {
  const s = overallScore.value ?? 0
  if (s >= 95) return 'var(--el-color-success)'
  if (s >= 80) return 'var(--el-color-primary)'
  if (s >= 60) return 'var(--el-color-warning)'
  return 'var(--el-color-danger)'
})

const scoreLabel = computed(() => {
  const s = overallScore.value ?? 0
  if (s >= 95) return '优秀'
  if (s >= 80) return '良好'
  if (s >= 60) return '一般'
  return '需改善'
})

function domainLabel(domain: string) { return DOMAIN_LABELS[domain] || domain }
function domainDescription(_domain: string) { return '该数据域提供相关的专业数据支撑。' }

function formatNumber(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(0) + 'K'
  return String(n)
}

function freshnessClass(minutes: number): string {
  if (minutes < 0) return 'color-danger'
  if (minutes <= 60) return 'color-success'
  if (minutes <= 1440) return 'color-warning'
  return 'color-danger'
}

function completenessColor(c: number): string {
  if (c >= 0.99) return 'var(--el-color-success)'
  if (c >= 0.8) return 'var(--el-color-primary)'
  if (c >= 0.5) return 'var(--el-color-warning)'
  return 'var(--el-color-danger)'
}

function getRelativeTime(iso: string | null): { text: string; minutes: number } {
  const diffMs = iso ? Date.now() - new Date(iso).getTime() : NaN
  if (!Number.isFinite(diffMs)) return { text: '未知', minutes: -1 }
  const diffMin = Math.floor(diffMs / 60_000)
  if (diffMin < 1) return { text: '刚刚', minutes: 0 }
  if (diffMin < 60) return { text: `${diffMin}分钟前`, minutes: diffMin }
  const diffHr = Math.floor(diffMin / 60)
  if (diffHr < 24) return { text: `${diffHr}小时前`, minutes: diffMin }
  const diffDay = Math.floor(diffHr / 24)
  if (diffDay < 30) return { text: `${diffDay}天前`, minutes: diffMin }
  return { text: new Date(iso!).toLocaleDateString('zh-CN'), minutes: diffMin }
}

/** 后端 dashboard summary 聚合口径（市场整体状态 + 各态计数） */
interface DashboardSummary {
  overall: MarketOverall
  total_domains: number
  healthy_domains: number
  warning_domains: number
  problem_domains: number
  unknown_domains: number
  degraded_fields?: string[]
}

function coverageColor(c: number): string {
  if (c >= 0.99) return 'var(--el-color-success)'
  if (c >= 0.8) return 'var(--el-color-primary)'
  if (c >= 0.5) return 'var(--el-color-warning)'
  return 'var(--el-color-danger)'
}

const domainCards = computed<DomainCard[]>(() => {
  // 以后端 domain_health 为主构建卡片；domain_stats 仅补 records 兜底
  const statsDomains = Object.keys(domainStats.value)
  const healthDomains = domainHealth.value.map(h => h.domain)
  const domains = healthDomains.length > 0
    ? [...new Set([...healthDomains, ...statsDomains])]
    : statsDomains
  if (domains.length === 0) return []

  return domains.map(domain => {
    const stat = domainStats.value[domain]
    const health = domainHealth.value.find(h => h.domain === domain)
    const quality = (qualityData.value as Record<string, any>)?.[domain]
    const lastUpdated = health?.last_sync_time ?? stat?.last_updated ?? null
    const freshness = getRelativeTime(lastUpdated)
    const meta = HEALTH_META[health?.status ?? 'unknown'] ?? HEALTH_META.unknown

    return {
      domain,
      label: health?.label || domainLabel(domain),
      description: props.market === 'cn' && domain === 'corporate_actions'
        ? '已实施的现金分红、送红股和转增。按除权日查询，分项可核对实施公告。'
        : health?.description || domainDescription(domain),
      icon: DOMAIN_ICON_MAP[domain] || markRaw(Document),
      records: health?.record_count ?? stat?.records ?? 0,
      lastUpdated,
      timeLabel: health?.last_sync_time ? '最近同步' : '最近写入',
      freshness: freshness.text,
      freshnessMinutes: freshness.minutes,
      reason: health?.reason || '暂无健康信号',
      coverage: health?.coverage ?? null,
      healthTagType: meta.tagType,
      healthText: meta.text,
      healthClass: meta.cls,
      completeness: quality?.completeness ?? null,
    }
  })
})

async function loadData() {
  const seq = ++dashboardRequest
  loading.value = true
  loadErrors.value = []
  try {
    const [dashRes, qualRes, config] = await Promise.allSettled([
      getDashboard(props.market),
      getQualityOverview(props.market),
      authStore.isAdmin ? getSourceConfig(props.market) : Promise.resolve(null),
    ])
    if (seq !== dashboardRequest) return
    const configData = config.status === 'fulfilled' && config.value?.success ? config.value.data : null
    syncable.value = new Set(configData?.syncable_domains || [])

    // 失败可见：收集 rejected，绝不静默吞掉退回"推断正常"
    const errors: string[] = []
    if (authStore.isAdmin && !configData) errors.push('可同步数据域')
    if (dashRes.status === 'rejected' || (dashRes.status === 'fulfilled' && !dashRes.value.success)) {
      errors.push('数据总览')
    }
    if (qualRes.status === 'rejected' || (qualRes.status === 'fulfilled' && !qualRes.value.success)) {
      errors.push('质量评分')
    }
    loadErrors.value = errors
    if (errors.length > 0) {
      ElMessage.error('监控数据加载失败，请点击重试')
    }

    if (dashRes.status === 'fulfilled' && dashRes.value.success) {
      const d = dashRes.value.data
      domainStats.value = d?.domain_stats || {}
      domainHealth.value = d?.domain_health || []
      summary.value = d?.summary || null
    }

    if (qualRes.status === 'fulfilled' && qualRes.value.success) {
      qualityData.value = qualRes.value.data || {}
    }

    // 向父组件发送统计（新口径：域健康计数）
    const s = summary.value
    const records = Object.values(domainStats.value).reduce((sum, st) => sum + st.records, 0)
    const allUpdated = domainHealth.value
      .map(h => h.last_sync_time).filter(Boolean).sort().reverse() as string[]
    const lastSync = allUpdated.length > 0 ? getRelativeTime(allUpdated[0]).text : '--'

    emit('statsLoaded', {
      overall: s?.overall ?? 'unknown',
      healthyDomains: s?.healthy_domains ?? 0,
      warningDomains: s?.warning_domains ?? 0,
      problemDomains: s?.problem_domains ?? 0,
      totalDomains: s?.total_domains ?? Object.keys(domainStats.value).length,
      totalRecords: records,
      lastSync,
    })
  } catch {
    ElMessage.error('加载数据失败')
  } finally {
    if (seq === dashboardRequest) loading.value = false
  }
}

async function handleQuickSync(domain: string) {
  if (pendingSync.value.has(domain)) return
  const market = props.market
  const pending = pendingSync.value
  pending.add(domain)
  try {
    const res = await triggerSync(market, domain, 'incremental')
    if (props.market !== market) return
    if (!res.success || res.data?.status === 'failed') {
      ElMessage.error(res.message || '触发同步失败')
      return
    }
    if (res.data?.status === 'already_running') ElMessage.info('该数据域正在同步，可在同步管理查看进度')
    else ElMessage.success(`${domainLabel(domain)} 同步已触发，可在同步管理查看进度`)
    await loadData()
  } catch {
    if (props.market === market) ElMessage.error('触发同步失败')
  } finally {
    pending.delete(domain)
  }
}

async function handleViewData(domain: string) {
  stockDomain.value = domain
  await nextTick()
  searchPanel.value?.scrollIntoView({ block: 'center' })
  if (stockSymbol.value) {
    void handleStockSearch()
  } else {
    ElMessage.info('请在上方输入股票代码后查询')
  }
}

async function handleStockSearch() {
  const symbol = stockSymbol.value.trim()
  if (!symbol) return

  if (isCorporateActionsMode.value) {
    stockData.value = null
    await nextTick()
    corporateActionsRef.value?.search()
    return
  }

  const seq = ++stockRequestSeq
  stockLoading.value = true
  try {
    const res = await getStockData(props.market, symbol, {
      domain: stockDomain.value,
      page: 1,
      page_size: 20,
    })
    if (seq !== stockRequestSeq) return
    if (res.success) {
      stockData.value = res.data
      if (!stockData.value || Object.keys(stockData.value).length === 0) {
        ElMessage.warning('未找到数据，请检查股票代码')
        stockData.value = null
      }
    } else {
      stockData.value = null
    }
  } catch {
    if (seq === stockRequestSeq) stockData.value = null
  } finally {
    if (seq === stockRequestSeq) stockLoading.value = false
  }
}

function getColumns(firstItem: any): string[] {
  if (!firstItem || typeof firstItem !== 'object') return []
  return Object.keys(firstItem).filter(k => !['_id', 'id'].includes(k))
}

function formatCell(val: any): string {
  if (val === null || val === undefined) return '-'
  if (typeof val === 'number') {
    return Number.isInteger(val) ? val.toLocaleString() : val.toFixed(4)
  }
  if (typeof val === 'object') return JSON.stringify(val)
  return String(val)
}

watch(stockSymbol, () => {
  stockRequestSeq += 1
  stockLoading.value = false
  stockData.value = null
})

watch(stockDomain, () => {
  stockRequestSeq += 1
  stockLoading.value = false
  stockData.value = null
})

watch(() => props.market, () => {
  stockRequestSeq += 1
  stockLoading.value = false
  stockData.value = null
  stockSymbol.value = ''
  stockDomain.value = undefined
  syncable.value = new Set()
  pendingSync.value = new Set()
  domainHealth.value = []
  domainStats.value = {}
  summary.value = null
  qualityData.value = {}
  loadData()
})

onMounted(loadData)

// 60s 自动轮询（页面不可见时暂停）
const { lastRefreshTime } = usePolling(loadData, 60_000)
</script>

<style scoped lang="scss">
.data-overview {
  animation: fadeIn 0.4s ease-out;
}

@keyframes fadeIn {
  from { opacity: 0; transform: translateY(10px); }
  to { opacity: 1; transform: translateY(0); }
}

/* ── 顶部双列布局 ── */
.overview-top {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 20px;
  margin-bottom: 24px;
}

.panel {
  background: var(--el-bg-color);
  border-radius: 16px;
  border: 1px solid var(--el-border-color-lighter);
  overflow: hidden;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.02);
  transition: box-shadow 0.3s ease;
  
  &:hover {
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.06);
  }
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--el-border-color-extra-light);
  background: var(--el-bg-color);

  .panel-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    font-size: 15px;
    color: var(--el-text-color-primary);
  }
}

.panel-body {
  padding: 20px;
}

/* ── 质量评分 ── */
.quality-summary .summary-body {
  display: flex;
  align-items: center;
  gap: 24px;
  padding: 24px;
  background: linear-gradient(to right, var(--el-fill-color-light), var(--el-bg-color));
}

.score-ring {
  position: relative;
  width: 80px;
  height: 80px;
  flex-shrink: 0;

  .ring-svg {
    width: 100%;
    height: 100%;
    transform: rotate(-90deg);
  }

  .ring-bg {
    fill: none;
    stroke: var(--el-border-color-lighter);
    stroke-width: 6;
  }

  .ring-fill {
    fill: none;
    stroke: var(--score-color);
    stroke-width: 6;
    stroke-linecap: round;
    stroke-dasharray: 264;
    stroke-dashoffset: calc(264 - 264 * var(--score-pct) / 100);
    transition: stroke-dashoffset 0.8s ease;
  }

  .score-text {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    margin-top: -2px; // 修复文字偏上溢出的问题

    .score-value {
      font-size: 26px;
      font-weight: 800;
      color: var(--score-color);
      line-height: 1;
    }
    .score-unit {
      font-size: 14px;
      font-weight: 700;
      color: var(--score-color);
      margin-left: 2px;
      margin-top: 4px;
    }
  }
}

.summary-info {
  .summary-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--el-text-color-primary);
    margin-bottom: 4px;
  }
  .summary-desc {
    font-size: 14px;
    font-weight: 600;
    margin-bottom: 6px;
  }
  .summary-meta {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
  .summary-explanation {
    margin: 12px 0 0 0;
    font-size: 13px;
    color: var(--el-text-color-regular);
    line-height: 1.5;
    background: rgba(0, 0, 0, 0.02);
    padding: 10px;
    border-radius: 6px;
  }
}

/* ── 股票查询 ── */
.stock-search .search-body {
  padding: 20px;
}

.search-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 15px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  margin-bottom: 8px;
}

.search-desc {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  margin: 0 0 16px 0;
  line-height: 1.5;
}

.search-row {
  display: grid;
  gap: 10px;
  grid-template-columns: minmax(0, 1fr) minmax(120px, 32%) auto;
  .el-input, .el-select { min-width: 0; width: 100%; }
}

/* ── 查询结果 ── */
.stock-result {
  margin-bottom: 24px;
}

.result-domain {
  margin-bottom: 16px;

  &:last-child { margin-bottom: 0; }
}

.result-domain-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;

  .result-count {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}

.result-table-wrap {
  border-radius: 8px;
  overflow: hidden;

  .table-footer-hint {
    padding: 8px 12px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
    background: var(--el-bg-color);
    border: 1px solid var(--el-border-color-lighter);
    border-top: none;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
  }
}

/* ── 区域标题 ── */
.section-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 20px;

  .title-left {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 16px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }

  .title-right {
    display: flex;
    align-items: center;
    gap: 16px;

    .update-hint {
      font-size: 13px;
      color: var(--el-text-color-secondary);
    }
  }
}

/* ── 域卡片网格 ── */
.domain-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 20px;
}

.domain-card {
  padding: 24px;
  border-radius: 16px;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-bg-color);
  transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
  display: flex;
  flex-direction: column;

  &:hover {
    box-shadow: 0 12px 24px rgba(0, 0, 0, 0.06);
    transform: translateY(-4px);
    border-color: var(--el-color-primary-light-5);
  }

  &.state-healthy { border-top: 4px solid var(--el-color-success); }
  &.state-warning { border-top: 4px solid var(--el-color-warning); }
  &.state-error { border-top: 4px solid var(--el-color-danger); }
}

.card-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 12px;

  .card-name {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 700;
    font-size: 18px;
    color: var(--el-text-color-primary);
  }

  .health-tag {
    cursor: help;
  }
}

.domain-business-desc {
  font-size: 13px;
  color: var(--el-text-color-regular);
  line-height: 1.5;
  margin: 0 0 20px;
  min-height: 40px;
}

.card-metrics {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 16px;
  background: var(--el-bg-color);
  padding: 12px;
  border-radius: 8px;
}

.metric-item {
  text-align: center;

  .metric-value {
    display: block;
    font-size: 16px;
    font-weight: 700;
    color: var(--el-text-color-primary);
    line-height: 1.3;

    &.color-success { color: var(--el-color-success); }
    &.color-warning { color: var(--el-color-warning); }
    &.color-danger { color: var(--el-color-danger); }
  }

  .metric-label {
    display: block;
    font-size: 12px;
    color: var(--el-text-color-secondary);
    margin-top: 4px;
  }
}

.card-bar-wrap {
  margin-bottom: 20px;

  .card-bar {
    height: 6px;
    border-radius: 3px;
    background: var(--el-fill-color);
    overflow: hidden;
    margin-bottom: 6px;

    .card-bar-fill {
      height: 100%;
      border-radius: 3px;
      transition: width 0.6s ease;
    }
  }

  .bar-hint {
    display: block;
    font-size: 11px;
    color: var(--el-text-color-secondary);
  }
}

.card-actions {
  display: flex;
  gap: 10px;
  margin-top: auto;
}

/* ── 空状态 ── */
.empty-state {
  text-align: center;
  padding: 48px 20px;
  color: var(--el-text-color-secondary);

  .empty-icon {
    color: var(--el-text-color-placeholder);
    margin-bottom: 12px;
  }

  p { margin: 0 0 8px; font-size: 14px; }
}

/* ── 响应式 ── */
@media (max-width: 900px) {
  .overview-top {
    grid-template-columns: 1fr;
  }
  .domain-grid {
    grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  }
}
/* 较窄的双列面板中为股票输入框单独留出整行。 */
.stock-search { container-type: inline-size; }
@container (max-width: 475px) {
  .search-row {
    grid-template-columns: minmax(0, 1fr) auto;
    .el-input { grid-column: 1 / -1; }
  }
}
@media (max-width: 600px) {
  .section-title {
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
    .title-right { width: 100%; justify-content: space-between; gap: 8px; }
  }
  .card-metrics { padding: 8px 0; gap: 4px; }
  .metric-item .metric-value { font-size: 14px; overflow-wrap: anywhere; }
  .card-actions { flex-wrap: wrap; .el-button { margin-left: 0; } }
}
</style>
