<template>
  <section class="corp-actions panel" aria-label="A 股公司行为抽样校验">
    <div class="panel-header">
      <div class="panel-title">
        <div class="title-icon"><el-icon :size="18"><Search /></el-icon></div>
        <div>
          <div class="title-text">A 股公司行为抽样校验</div>
          <p class="title-hint">
            查询只读标准库；按除权日筛选（含首尾）；历史截止日仅展示该日及以前已公告且已除权的事件。
          </p>
        </div>
      </div>
    </div>

    <div class="panel-body">
      <div class="current-symbol">
        当前标的：<strong>{{ normalizedSymbol || '未输入' }}</strong>
        <span class="symbol-hint">（在上方输入 6 位代码后按回车或点击“开始抽样”）</span>
      </div>
      <p v-if="fieldErrors.symbol" class="field-error" role="alert">{{ fieldErrors.symbol }}</p>

      <el-form class="corp-form" label-position="top" @submit.prevent="handleQuery">
        <div class="form-grid">
          <el-form-item label="除权开始日" :error="fieldErrors.startDate">
            <el-date-picker
              v-model="startDate" class="date-picker" type="date"
              value-format="YYYY-MM-DD" format="YYYY-MM-DD"
              placeholder="不限开始日期" clearable :disabled="queryLoading"
            />
          </el-form-item>
          <el-form-item label="除权结束日" :error="fieldErrors.endDate">
            <el-date-picker
              v-model="endDate" class="date-picker" type="date"
              value-format="YYYY-MM-DD" format="YYYY-MM-DD"
              placeholder="不限结束日期" clearable :disabled="queryLoading"
            />
          </el-form-item>
          <el-form-item label="查询历史截止日（可选）" :error="fieldErrors.asOf">
            <el-date-picker
              v-model="asOf" class="date-picker" type="date"
              value-format="YYYY-MM-DD" format="YYYY-MM-DD"
              placeholder="不填按最新" clearable :disabled="queryLoading"
            />
          </el-form-item>
        </div>
        <div class="form-actions">
          <el-button type="primary" :loading="queryLoading" :disabled="queryLoading" @click="handleQuery">
            <el-icon v-if="!queryLoading"><Search /></el-icon>查询公司行为
          </el-button>
          <span v-if="queryLoading" class="loading-hint">正在读取标准库，请稍候…</span>
        </div>
      </el-form>

      <div v-if="queryError" class="error-box" role="alert">
        <el-alert :title="queryTimedOut ? '查询超时' : '查询失败'" :description="queryError"
          type="error" :closable="false" show-icon />
        <div class="error-actions">
          <el-button size="small" :loading="queryLoading" :disabled="queryLoading" @click="retryQuery">
            <el-icon v-if="!queryLoading"><Refresh /></el-icon>重试查询
          </el-button>
        </div>
      </div>

      <div v-if="result" class="result-area">
        <div class="result-header">
          <div class="result-title">查询结果</div>
          <div class="result-tags">
            <el-tag size="small" :type="freshnessMeta.tag" effect="dark">{{ freshnessMeta.label }}</el-tag>
            <el-tag size="small" type="info" effect="plain">共 {{ result.total }} 条</el-tag>
          </div>
        </div>

        <div class="result-metrics">
          <span>标的：<strong>{{ result.symbol }}</strong></span>
          <span>除权区间：<strong>{{ rangeLabel }}</strong></span>
          <span>历史截止日：<strong>{{ result.as_of || '未指定' }}</strong></span>
          <span>最近可见数据日：<strong>{{ result.data_cutoff || '—' }}</strong></span>
        </div>

        <el-alert v-if="result.freshness === 'stale'" title="数据已过期"
          description="返回数据判定为已过期，结果不代表最新状态；请确认同步或由管理员补采后重新查询。"
          type="warning" :closable="false" show-icon />
        <el-alert v-else-if="result.freshness !== 'fresh'" title="数据新鲜度未知"
          description="无法确认返回数据是否为最新，请勿将本结果视为已同步成功。"
          type="info" :closable="false" show-icon />

        <el-alert v-if="result.total === 0" title="该区间暂无已实施公司行为记录"
          description="公司行为事件稀疏，空窗不代表该标的未分红；可调整除权起止日期，或由管理员补采后重新查询。"
          type="info" :closable="false" show-icon />
        <el-alert v-else-if="result.items.length === 0" title="当前页没有记录"
          description="可能页码超出结果范围，请返回上一页或重新查询。"
          type="warning" :closable="false" show-icon />

        <div v-if="result.items.length > 0" class="action-list">
          <article v-for="(item, index) in result.items" :key="cardKey(item, index)" class="action-card">
            <div class="action-head">
              <el-tag size="small" effect="dark" :type="actionMeta(item.action_type).tag">
                {{ actionMeta(item.action_type).label }}
              </el-tag>
              <span class="action-date">除权日 <strong>{{ item.ex_date || '—' }}</strong></span>
            </div>
            <div class="action-primary">{{ actionSummary(item) }}</div>
            <div class="action-fields">
              <div class="field">
                <span class="field-label">实施公告日</span>
                <span class="field-value">{{ item.announce_date || '未提供' }}</span>
              </div>
              <div class="field">
                <span class="field-label">登记日</span>
                <span class="field-value">{{ item.record_date || '未提供' }}</span>
              </div>
              <div class="field">
                <span class="field-label">派息/到账日</span>
                <span class="field-value">{{ item.pay_date || '未提供' }}</span>
              </div>
              <div class="field">
                <span class="field-label">来源</span>
                <span class="field-value">{{ sourceLabel(item.data_source) }}</span>
              </div>
              <div class="field">
                <span class="field-label">更新时间</span>
                <span class="field-value">{{ formatTimestamp(item.updated_at) }}</span>
              </div>
            </div>

            <div v-if="componentsOf(item).length > 0" class="components">
              <div class="components-title">分项明细（{{ componentsOf(item).length }} 项）</div>
              <div
                v-for="(comp, cIdx) in componentsOf(item)"
                :key="`${comp.report_period || 'none'}-${comp.distribution || 'none'}-${cIdx}`"
                class="component-row"
              >
                <div class="component-head">
                  <strong>{{ comp.distribution || '未标注分配类型' }}</strong>
                  <span>报告期：{{ comp.report_period || '未提供' }}</span>
                </div>
                <div class="component-fields">
                  <span>每股分量：<strong>{{ componentPerShareLabel(item, comp.per_share) }}</strong></span>
                  <span>实施公告日：{{ comp.announce_date || '未提供' }}</span>
                  <span v-if="comp.record_date">登记日：{{ comp.record_date }}</span>
                  <span v-if="comp.pay_date">到账/派发日：{{ comp.pay_date }}</span>
                </div>
              </div>
            </div>
          </article>
        </div>

        <div v-if="result.total > 0" class="pagination-bar">
          <span class="page-info">第 {{ result.page }} / {{ pageCount }} 页 · 共 {{ result.total }} 条</span>
          <el-pagination
            :current-page="result.page" :page-size="PAGE_SIZE" :total="result.total"
            :pager-count="5" layout="prev, pager, next" background
            :disabled="queryLoading" @current-change="handlePageChange"
          />
        </div>
      </div>

      <div v-if="authStore.isAdmin" class="refresh-section">
        <div class="refresh-head">
          <div class="refresh-title">管理员补采</div>
          <p class="refresh-hint">
            与查询参数独立：使用下方截止日与回看天数（1–3650 天，默认 365），仅补采截止日及以前已公告且已除权的事件。
          </p>
        </div>

        <el-form class="corp-form" label-position="top" @submit.prevent="handleRefresh">
          <div class="refresh-grid">
            <el-form-item label="补采历史截止日（可选）" :error="fieldErrors.refreshAsOf">
              <el-date-picker
                v-model="refreshAsOf" class="date-picker" type="date"
                value-format="YYYY-MM-DD" format="YYYY-MM-DD"
                placeholder="不填按当日" clearable :disabled="refreshing"
              />
            </el-form-item>
            <el-form-item label="回看天数（1 至 3650）" :error="fieldErrors.historyDays">
              <el-input-number
                v-model="historyDays" class="days-input" :min="1" :max="3650"
                :step="1" step-strictly controls-position="right" :disabled="refreshing"
              />
            </el-form-item>
          </div>
          <div class="form-actions">
            <el-button type="warning" plain :loading="refreshing" :disabled="refreshing" @click="handleRefresh">
              <el-icon v-if="!refreshing"><Refresh /></el-icon>补采公司行为
            </el-button>
            <span v-if="refreshing" class="loading-hint">正在补采（单次最长等待 {{ timeoutSeconds }} 秒）…</span>
          </div>
        </el-form>

        <div v-if="refreshError" class="error-box" role="alert">
          <el-alert :title="refreshTimedOut ? '补采超时' : '补采失败'" :description="refreshError"
            type="error" :closable="false" show-icon />
          <div class="error-actions">
            <el-button size="small" :loading="refreshing" :disabled="refreshing" @click="handleRefresh">
              <el-icon v-if="!refreshing"><Refresh /></el-icon>重试补采
            </el-button>
          </div>
        </div>

        <div v-if="refreshResult" class="refresh-result" role="status">
          <el-alert :title="refreshMeta.label" :description="refreshMeta.description"
            :type="refreshMeta.type" :closable="false" show-icon />
          <div class="result-metrics">
            <span>状态：<strong>{{ refreshMeta.label }}</strong></span>
            <span>来源：<strong>{{ sourceLabel(refreshResult.data_source) }}</strong></span>
            <span>写入记录：<strong>{{ refreshResult.records ?? '—' }}</strong></span>
          </div>
          <el-alert v-if="refreshResult.error" :title="`补采错误：${refreshResult.error}`"
            type="error" :closable="false" show-icon />
          <div class="result-actions">
            <el-button size="small" :disabled="refreshing" @click="handleQuery">
              <el-icon><Refresh /></el-icon>重新查询
            </el-button>
            <el-button v-if="refreshNeedsRetry" size="small" :disabled="refreshing" @click="handleRefresh">
              重试补采
            </el-button>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Search, Refresh } from '@element-plus/icons-vue'
import {
  getCorporateActionsSample,
  refreshStockData,
  STOCK_REFRESH_TIMEOUT_MS,
  type CorporateActionComponent,
  type CorporateActionItem,
} from '@/api/marketData'
import { formatDateTime } from '@/utils/datetime'
import { corporateActionSummary, formatComponentPerShare } from '@/utils/corporateActions'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ symbol: string }>()
const PAGE_SIZE = 5
const timeoutSeconds = STOCK_REFRESH_TIMEOUT_MS / 1000

interface FieldErrors {
  symbol: string
  startDate: string
  endDate: string
  asOf: string
  refreshAsOf: string
  historyDays: string
}
interface QueryParams { page: number; page_size: number; start_date?: string; end_date?: string; as_of?: string }
interface QueryResult {
  symbol: string
  range_start: string
  range_end: string
  page: number
  total: number
  items: CorporateActionItem[]
  as_of: string | null
  data_cutoff: string | null
  freshness: string | null
}
interface RefreshView { status: string; data_source: string | null; records: number | null; error: string | null }
type TagType = 'success' | 'warning' | 'info' | 'danger'
interface RefreshStatusMeta { label: string; type: 'success' | 'warning' | 'info' | 'error'; description: string }
interface ApiErrorLike {
  response?: { status?: number; data?: { detail?: unknown; message?: unknown } }
  message?: unknown
  code?: unknown
}

const REFRESH_STATUS_META: Record<string, RefreshStatusMeta> = {
  fresh: {
    label: '无新增记录',
    type: 'success',
    description: '补采已完成，本次未写入新记录；0 条变更不等于区间内无公司行为，请重新查询确认。',
  },
  refreshed: { label: '补采成功', type: 'success', description: '已从数据源拉取并写入标准库；请重新查询确认结果。' },
  no_data: { label: '窗口内无事件', type: 'info', description: '补采正常完成但窗口内无已实施公司行为；空窗不代表未分红，可调整窗口或重试。' },
  partial: { label: '部分成功', type: 'warning', description: '部分数据源或记录未完成，请核对状态与错误信息后重试。' },
  failed: { label: '补采失败', type: 'error', description: '补采未成功，检查水位不推进；请查看错误信息后重试。' },
  timeout: { label: '补采超时', type: 'error', description: '补采未在时限内完成，可稍后重新查询确认后重试。' },
  busy: { label: '补采繁忙', type: 'warning', description: '该标的正在补采或服务繁忙，请稍后重试。' },
  skipped: { label: '已跳过', type: 'warning', description: '补采未执行（如无可用数据源或未满足条件），请核对状态与错误信息后重试。' },
}
const RETRY_STATUSES = new Set(['failed', 'partial', 'timeout', 'busy', 'skipped', 'error'])
const SOURCE_LABELS: Record<string, string> = {
  tushare: 'Tushare',
  akshare: 'AKShare',
  baostock: 'BaoStock',
  eastmoney: '东方财富',
  cninfo: '巨潮资讯',
  sina: '新浪财经',
  akshare_cninfo: 'AKShare·巨潮资讯',
  akshare_eastmoney: 'AKShare·东方财富',
  akshare_sina: 'AKShare·新浪财经',
  eastmoney_fhps: '东方财富',
}

const authStore = useAuthStore()
const startDate = ref('')
const endDate = ref('')
const asOf = ref('')
const page = ref(1)
const fieldErrors = reactive<FieldErrors>({
  symbol: '',
  startDate: '',
  endDate: '',
  asOf: '',
  refreshAsOf: '',
  historyDays: '',
})
const queryLoading = ref(false)
const result = ref<QueryResult | null>(null)
const queryError = ref('')
const queryTimedOut = ref(false)
const refreshAsOf = ref('')
const historyDays = ref<number | undefined>(365)
const refreshing = ref(false)
const refreshResult = ref<RefreshView | null>(null)
const refreshError = ref('')
const refreshTimedOut = ref(false)
let querySeq = 0
let refreshSeq = 0

const normalizedSymbol = computed(() => props.symbol.trim())
const pageCount = computed(() => {
  const total = result.value?.total ?? 0
  return Math.max(1, Math.ceil(total / PAGE_SIZE))
})
const rangeLabel = computed(() => {
  const r = result.value
  if (!r) return '不限'
  return `${r.range_start || '不限'} 至 ${r.range_end || '不限'}`
})
const freshnessMeta = computed<{ label: string; tag: TagType }>(() => {
  const freshness = result.value?.freshness
  if (freshness === 'fresh') return { label: '最新', tag: 'success' }
  if (freshness === 'stale') return { label: '已过期', tag: 'warning' }
  if (freshness === 'unknown') return { label: '未知', tag: 'info' }
  return { label: freshness || '未提供', tag: 'info' }
})
const refreshMeta = computed<RefreshStatusMeta>(() => {
  const current = refreshResult.value
  if (!current) return { label: '', type: 'info', description: '' }
  const rawStatus = (current.status || '').trim()
  const status = rawStatus.toLowerCase()
  const base: RefreshStatusMeta = REFRESH_STATUS_META[status] ?? {
    label: rawStatus ? `状态：${rawStatus}` : '状态未提供',
    type: 'info',
    description: '请结合状态、来源、写入记录与错误信息判断补采结果。',
  }
  if ((status === 'fresh' || status === 'refreshed') && current.records === 0) {
    return {
      ...base,
      description: '补采已执行，写入 0 条仅表示本次无变更，不代表区间内无公司行为；请重新查询确认。',
    }
  }
  return base
})
const refreshNeedsRetry = computed(() => {
  const current = refreshResult.value
  if (!current) return false
  if (current.error) return true
  return RETRY_STATUSES.has((current.status || '').trim().toLowerCase())
})

function parseYmd(value: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const date = new Date(0)
  date.setUTCHours(0, 0, 0, 0)
  date.setUTCFullYear(year, month - 1, day)
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) {
    return null
  }
  return Math.floor(date.getTime() / 86_400_000)
}

function actionMeta(actionType: string): { label: string; tag: TagType } {
  if (actionType === 'cash_dividend') return { label: '现金分红', tag: 'success' }
  if (actionType === 'bonus_issue') return { label: '送股', tag: 'warning' }
  if (actionType === 'capital_transfer') return { label: '转增', tag: 'info' }
  return { label: actionType || '未知类型', tag: 'info' }
}

function actionSummary(item: CorporateActionItem): string {
  return corporateActionSummary(item, 'CN')
}

function componentPerShareLabel(item: CorporateActionItem, perShare: number | null | undefined): string {
  return formatComponentPerShare(perShare, item, 'CN')
}

function componentsOf(item: CorporateActionItem): CorporateActionComponent[] {
  return Array.isArray(item.components) ? item.components : []
}
function cardKey(item: CorporateActionItem, index: number): string {
  return `${item.symbol || normalizedSymbol.value}-${item.ex_date}-${item.action_type}-${index}`
}
function sourceLabel(value: string | null | undefined): string {
  if (!value) return '—'
  const key = value.trim().toLowerCase()
  return SOURCE_LABELS[key] || value.trim()
}
function formatTimestamp(value: string | null | undefined): string {
  return value ? formatDateTime(value) : '—'
}
function detailToMessage(detail: unknown): string | null {
  return typeof detail === 'string' && detail.trim() ? detail.trim() : null
}
function isTimeoutError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const err = error as ApiErrorLike
  if (err.code === 'ECONNABORTED' || err.code === 'ETIMEDOUT') return true
  return typeof err.message === 'string' && /timeout/i.test(err.message)
}
function getRequestError(error: unknown, fallback: string): string {
  if (error && typeof error === 'object') {
    const err = error as ApiErrorLike
    const detail = detailToMessage(err.response?.data?.detail)
    if (detail) return detail
    const message = err.response?.data?.message
    if (typeof message === 'string' && message.trim()) return message.trim()
    const status = err.response?.status
    if (status === 422) return '输入有误，请检查股票代码和日期后重试'
    if (status === 403) return '权限不足，请使用管理员账号操作'
    if (status === 401) return '登录已过期，请重新登录'
    if (status === 500) return '服务器处理失败，请稍后重试'
    if (typeof err.message === 'string' && err.message.trim()) return err.message.trim()
  }
  return fallback
}

function buildQueryParams(): QueryParams | null {
  fieldErrors.symbol = ''
  fieldErrors.startDate = ''
  fieldErrors.endDate = ''
  fieldErrors.asOf = ''
  if (!/^\d{6}$/.test(normalizedSymbol.value)) {
    fieldErrors.symbol = '请输入 6 位数字股票代码，例如 600000'
  }
  const start = (startDate.value || '').trim()
  const end = (endDate.value || '').trim()
  const cutoff = (asOf.value || '').trim()
  if (start && parseYmd(start) === null) fieldErrors.startDate = '开始日期格式应为 YYYY-MM-DD'
  if (end && parseYmd(end) === null) fieldErrors.endDate = '结束日期格式应为 YYYY-MM-DD'
  const startDay = start ? parseYmd(start) : null
  const endDay = end ? parseYmd(end) : null
  if (startDay !== null && endDay !== null && startDay > endDay) {
    fieldErrors.endDate = '结束日期不能早于开始日期'
  }
  if (cutoff && parseYmd(cutoff) === null) fieldErrors.asOf = '历史截止日格式应为 YYYY-MM-DD'
  if (fieldErrors.symbol || fieldErrors.startDate || fieldErrors.endDate || fieldErrors.asOf) return null
  return {
    page: Math.max(1, Math.floor(page.value)),
    page_size: PAGE_SIZE,
    ...(start ? { start_date: start } : {}),
    ...(end ? { end_date: end } : {}),
    ...(cutoff ? { as_of: cutoff } : {}),
  }
}

function buildRefreshPayload(): { historyDays: number; as_of?: string } | null {
  fieldErrors.symbol = ''
  fieldErrors.refreshAsOf = ''
  fieldErrors.historyDays = ''
  if (!/^\d{6}$/.test(normalizedSymbol.value)) {
    fieldErrors.symbol = '请输入 6 位数字股票代码，例如 600000'
  }
  const cutoff = (refreshAsOf.value || '').trim()
  if (cutoff && parseYmd(cutoff) === null) fieldErrors.refreshAsOf = '补采截止日格式应为 YYYY-MM-DD'
  const days = historyDays.value
  if (typeof days !== 'number' || !Number.isInteger(days) || days < 1 || days > 3650) {
    fieldErrors.historyDays = '回看天数需为 1 至 3650 的整数'
  }
  if (fieldErrors.symbol || fieldErrors.refreshAsOf || fieldErrors.historyDays) return null
  return { historyDays: days as number, ...(cutoff ? { as_of: cutoff } : {}) }
}

function invalidateQuery() {
  querySeq += 1
  queryLoading.value = false
  result.value = null
  queryError.value = ''
  queryTimedOut.value = false
}
function invalidateRefresh() {
  refreshSeq += 1
  refreshing.value = false
  refreshResult.value = null
  refreshError.value = ''
  refreshTimedOut.value = false
}

async function runQuery() {
  const params = buildQueryParams()
  if (!params) return
  const symbol = normalizedSymbol.value
  const seq = ++querySeq
  queryLoading.value = true
  queryError.value = ''
  queryTimedOut.value = false
  result.value = null
  try {
    const res = await getCorporateActionsSample(symbol, params)
    if (seq !== querySeq) return
    if (!res.success) {
      queryError.value = res.message || '查询失败，请稍后重试'
      return
    }
    const domainResult = res.data?.corporate_actions
    if (!domainResult) {
      queryError.value = '响应中缺少公司行为数据，请稍后重试'
      return
    }
    if (domainResult.error) {
      queryError.value = String(domainResult.error)
      return
    }
    result.value = {
      symbol,
      range_start: params.start_date || '',
      range_end: params.end_date || '',
      page: params.page,
      total: typeof domainResult.total === 'number' ? domainResult.total : Number(domainResult.total) || 0,
      items: Array.isArray(domainResult.items) ? domainResult.items : [],
      as_of: domainResult.as_of ?? null,
      data_cutoff: domainResult.data_cutoff ?? null,
      freshness: domainResult.freshness ?? null,
    }
    page.value = params.page
  } catch (error) {
    if (seq !== querySeq) return
    if (isTimeoutError(error)) {
      queryTimedOut.value = true
      queryError.value = '查询超时，请稍后重试'
    } else {
      queryError.value = getRequestError(error, '查询失败，请稍后重试')
    }
  } finally {
    if (seq === querySeq) queryLoading.value = false
  }
}

async function runRefresh() {
  if (!authStore.isAdmin) return
  const payload = buildRefreshPayload()
  if (!payload) return
  const symbol = normalizedSymbol.value
  const seq = ++refreshSeq
  refreshing.value = true
  refreshError.value = ''
  refreshTimedOut.value = false
  refreshResult.value = null
  try {
    const res = await refreshStockData('cn', symbol, {
      domains: ['corporate_actions'],
      force: true,
      history_days: payload.historyDays,
      ...(payload.as_of ? { as_of: payload.as_of } : {}),
    })
    if (seq !== refreshSeq) return
    if (!res.success) {
      refreshError.value = res.message || '补采失败，请稍后重试'
      return
    }
    const domainResult = res.data?.domains?.corporate_actions
    if (!domainResult) {
      refreshError.value = '响应中缺少公司行为补采结果，请稍后重试'
      return
    }
    refreshResult.value = {
      status: domainResult.status || '',
      data_source: domainResult.data_source ?? null,
      records: domainResult.records ?? null,
      error: domainResult.error ?? null,
    }
  } catch (error) {
    if (seq !== refreshSeq) return
    if (isTimeoutError(error)) {
      refreshTimedOut.value = true
      refreshError.value = `补采超时（超过 ${timeoutSeconds} 秒），服务端可能仍在处理，请稍后重新查询确认结果`
    } else {
      refreshError.value = getRequestError(error, '补采失败，请稍后重试')
    }
  } finally {
    if (seq === refreshSeq) refreshing.value = false
  }
}

function handleQuery() {
  page.value = 1
  void runQuery()
}
function search() {
  handleQuery()
}
function retryQuery() {
  void runQuery()
}
function handleRefresh() {
  if (!authStore.isAdmin) return
  void runRefresh()
}
function handlePageChange(nextPage: number) {
  page.value = nextPage
  void runQuery()
}

watch(
  () => props.symbol,
  () => {
    page.value = 1
    fieldErrors.symbol = ''
    fieldErrors.refreshAsOf = ''
    fieldErrors.historyDays = ''
    invalidateQuery()
    invalidateRefresh()
  },
)
watch([startDate, endDate, asOf], () => {
  page.value = 1
  fieldErrors.startDate = ''
  fieldErrors.endDate = ''
  fieldErrors.asOf = ''
  invalidateQuery()
})
watch([refreshAsOf, historyDays], () => {
  fieldErrors.refreshAsOf = ''
  fieldErrors.historyDays = ''
  invalidateRefresh()
})
onBeforeUnmount(() => {
  querySeq += 1
  refreshSeq += 1
})
defineExpose({ search })
</script>

<style scoped lang="scss">
.corp-actions {
  margin-bottom: 24px;
  background: var(--el-bg-color);
  border-radius: 16px;
  border: 1px solid var(--el-border-color-lighter);
  overflow: hidden;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.02);
}
.panel-header { padding: 18px 24px 14px; border-bottom: 1px solid var(--el-border-color-extra-light); }
.panel-title { display: flex; align-items: flex-start; gap: 12px; }
.title-icon {
  display: flex; align-items: center; justify-content: center; width: 32px; height: 32px;
  border-radius: 9px; flex-shrink: 0; background: var(--el-color-primary-light-9); color: var(--el-color-primary);
}
.title-text { font-size: 15px; font-weight: 600; line-height: 1.4; color: var(--el-text-color-primary); }
.title-hint { margin: 4px 0 0; font-size: 12px; line-height: 1.6; color: var(--el-text-color-secondary); }
.panel-body { padding: 20px 24px; }
.current-symbol {
  margin-bottom: 12px; font-size: 13px; line-height: 1.6;
  color: var(--el-text-color-secondary); overflow-wrap: anywhere;
  strong { font-weight: 600; color: var(--el-text-color-primary); }
  .symbol-hint { font-size: 12px; }
}
.field-error { margin: 0 0 12px; font-size: 12px; line-height: 1.5; color: var(--el-color-danger); }
.corp-form {
  :deep(.el-form-item) { margin-bottom: 12px; }
  :deep(.el-form-item__error) { position: static; flex-basis: 100%; line-height: 1.45; padding-top: 4px; }
  :deep(.el-form-item__label) {
    margin-bottom: 6px; font-size: 13px; font-weight: 600; color: var(--el-text-color-primary);
  }
}
.form-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0 16px; }
.refresh-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.date-picker, .days-input { width: 100%; }
.form-actions {
  display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 2px;
  :deep(.el-button + .el-button) { margin-left: 0; }
}
.loading-hint { font-size: 12px; color: var(--el-text-color-secondary); }
.error-box { display: flex; flex-direction: column; gap: 10px; margin-top: 16px; }
.error-actions, .result-actions {
  display: flex; flex-wrap: wrap; gap: 8px;
  :deep(.el-button + .el-button) { margin-left: 0; }
}
.result-area, .refresh-result { display: flex; flex-direction: column; gap: 14px; margin-top: 18px; }
.result-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.result-title { font-size: 14px; font-weight: 600; color: var(--el-text-color-primary); }
.result-tags { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.result-metrics {
  display: flex; flex-wrap: wrap; gap: 8px 18px; font-size: 13px; line-height: 1.6;
  color: var(--el-text-color-secondary);
  strong { font-weight: 600; color: var(--el-text-color-primary); overflow-wrap: anywhere; }
}
.action-list { display: flex; flex-direction: column; gap: 12px; }
.action-card {
  padding: 14px 16px; border-radius: 12px; border: 1px solid var(--el-border-color-lighter);
  background: var(--el-bg-color); display: flex; flex-direction: column; gap: 10px;
}
.action-head {
  display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;
  .action-date {
    font-size: 13px; color: var(--el-text-color-secondary);
    strong { color: var(--el-text-color-primary); }
  }
}
.action-primary {
  font-size: 15px; font-weight: 600; line-height: 1.5; color: var(--el-text-color-primary);
  white-space: normal; overflow-wrap: anywhere; word-break: break-word;
}
.action-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px 16px; }
.field { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.field-label { font-size: 12px; color: var(--el-text-color-secondary); }
.field-value {
  font-size: 13px; line-height: 1.5; color: var(--el-text-color-primary);
  white-space: normal; overflow-wrap: anywhere; word-break: break-word;
}
.components {
  padding-top: 10px; border-top: 1px dashed var(--el-border-color);
  display: flex; flex-direction: column; gap: 8px;
}
.components-title { font-size: 12px; font-weight: 600; color: var(--el-text-color-secondary); }
.component-row {
  padding: 10px 12px; border-radius: 8px; background: var(--el-fill-color-light);
  display: flex; flex-direction: column; gap: 6px;
}
.component-head {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px;
  font-size: 13px; color: var(--el-text-color-primary);
}
.component-fields {
  display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; line-height: 1.6;
  color: var(--el-text-color-regular); overflow-wrap: anywhere;
  strong { color: var(--el-text-color-primary); font-weight: 600; }
}
.pagination-bar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.page-info { font-size: 12px; color: var(--el-text-color-secondary); }
.refresh-section { margin-top: 22px; padding-top: 18px; border-top: 1px solid var(--el-border-color-extra-light); }
.refresh-head { margin-bottom: 10px; }
.refresh-title { font-size: 14px; font-weight: 600; color: var(--el-text-color-primary); }
.refresh-hint { margin: 4px 0 0; font-size: 12px; line-height: 1.6; color: var(--el-text-color-secondary); }

@media (max-width: 900px) {
  .form-grid, .refresh-grid { grid-template-columns: 1fr; }
}
@media (max-width: 480px) {
  .panel-header { padding: 16px; }
  .panel-body { padding: 16px; }
  .form-actions {
    flex-direction: column; align-items: stretch;
    :deep(.el-button) { width: 100%; }
  }
  .loading-hint { text-align: center; }
  .action-card { padding: 12px; }
  .pagination-bar { flex-direction: column; align-items: flex-start; }
  .result-actions, .error-actions {
    flex-direction: column; align-items: stretch;
    :deep(.el-button) { width: 100%; }
  }
}
</style>
