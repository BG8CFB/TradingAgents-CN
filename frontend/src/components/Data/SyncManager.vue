<template>
  <div class="sync-manager">
    <!-- 同步操作面板 -->
    <div class="panel sync-ops">
      <div class="panel-header">
        <div class="panel-title">
          <div class="title-icon ops"><el-icon :size="18"><Promotion /></el-icon></div>
          数据同步调度器
        </div>
      </div>
      <div class="panel-body">
        <p class="ops-description">
          手动触发底层数据域的同步任务。当调度策略开启时，系统会自动执行增量更新；如果历史数据缺失或结构变更，请执行全量同步。
        </p>
        <!-- 操作行 -->
        <div class="ops-row">
          <div class="ops-field">
            <label class="ops-label">选择数据域 (Domain)</label>
            <el-select v-model="syncDomain" class="ops-select" effect="dark">
              <el-option label="所有数据域 (顺序执行)" value="__all__" />
              <el-option v-for="d in validDomains" :key="d.value" :label="d.label" :value="d.value" />
            </el-select>
          </div>
          <div class="ops-field">
            <label class="ops-label">执行模式 (Mode)</label>
            <div class="mode-switch">
              <el-tooltip content="仅拉取自上次成功同步以来的新数据，速度极快，适合日常调度" placement="top">
                <div class="mode-option" :class="{ active: syncMode === 'incremental' }" @click="syncMode = 'incremental'">
                  <el-icon><Timer /></el-icon> 增量更新
                </div>
              </el-tooltip>
              <el-tooltip content="清空当前域的本地存量并重新从远端拉取所有历史数据，耗时较长" placement="top">
                <div class="mode-option" :class="{ active: syncMode === 'full' }" @click="syncMode = 'full'">
                  <el-icon><CopyDocument /></el-icon> 全量覆盖
                </div>
              </el-tooltip>
            </div>
          </div>
          <div class="ops-field action">
            <el-button type="primary" :loading="syncing" @click="handleSync" round size="large" class="sync-btn">
              <el-icon><VideoPlay /></el-icon>
              {{ syncing ? '任务执行中...' : '立即下发同步指令' }}
            </el-button>
          </div>
        </div>

        <!-- 快捷操作 -->
        <div class="quick-ops">
          <el-button plain round @click="handleSyncAll" :loading="syncingAll" type="danger">
            <el-icon><Warning /></el-icon>
            强制全局初始化
          </el-button>
          <span class="quick-hint">危险操作：将清空当前市场所有数据并重新拉取（通常用于首次部署）</span>
        </div>
      </div>
    </div>

    <!-- 同步进度提示 -->
    <div v-if="syncProgress.show || polling" class="sync-progress panel">
      <div class="progress-body">
        <el-icon :size="16" class="spin"><Loading /></el-icon>
        <span v-if="polling">同步任务后台执行中，每 {{ POLL_INTERVAL_MS / 1000 }} 秒自动刷新状态...</span>
        <span v-else>{{ syncProgress.text }}</span>
        <el-tag v-if="!polling" size="small" type="info">{{ syncProgress.done }}/{{ syncProgress.total }}</el-tag>
      </div>
    </div>

    <!-- 双列：同步记录 + 事件日志 -->
    <div class="sync-columns">
      <!-- 同步记录 -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">
            <div class="title-icon status"><el-icon :size="18"><Clock /></el-icon></div>
            同步记录
          </div>
          <el-button
            size="small"
            :loading="loadingStatus"
            @click="loadStatus()"
            link
            type="primary"
            aria-label="刷新同步记录"
            title="刷新同步记录"
          >
            <el-icon><Refresh /></el-icon>
          </el-button>
        </div>
        <div class="panel-body">
          <div v-if="statusError && checkpoints.length > 0" class="error-banner" role="alert">
            <span>{{ statusError }}</span>
            <el-button size="small" link type="primary" @click="loadStatus()">重试</el-button>
          </div>
          <div v-if="loadingStatus && checkpoints.length === 0" class="state-compact" role="status">
            正在加载同步记录…
          </div>
          <div v-else-if="statusError && checkpoints.length === 0" class="state-compact state-error" role="alert">
            <p>{{ statusError }}</p>
            <el-button size="small" type="primary" plain @click="loadStatus()">重试</el-button>
          </div>
          <div v-else-if="checkpoints.length > 0" class="checkpoint-list">
            <div v-for="cp in checkpoints" :key="`${cp.domain}-${cp.data_source}-${cp.scope || 'all'}-${cp.symbol || ''}`" class="checkpoint-item">
              <div class="cp-left">
                <div class="cp-dot" :class="cp.status === 'success' ? 'success' : 'error'"></div>
                <div class="cp-info">
                  <div class="cp-domain">{{ domainLabel(cp.domain) }}</div>
                  <div class="cp-source">
                    <template v-if="cp.scope === 'single'">单股 · {{ cp.symbol || '--' }} · </template>
                    {{ cp.data_source?.toLowerCase() === 'scheduled' ? '定时同步' : cp.data_source?.toUpperCase() || '--' }}
                  </div>
                </div>
              </div>
              <div class="cp-right">
                <div class="cp-meta">
                  <span class="cp-date">{{ cp.last_sync_date || '--' }}</span>
                  <span v-if="cp.trade_count != null" class="cp-records record-summary">
                    <span class="record-unit">{{ cp.trade_count.toLocaleString() }} 笔</span>
                    <span class="record-unit">· 写入 {{ (cp.record_count ?? 0).toLocaleString() }} 组</span>
                  </span>
                  <span v-else-if="cp.record_count" class="cp-records">{{ cp.record_count.toLocaleString() }} 条</span>
                  <span v-if="cp.duration_ms" class="cp-duration">
                    {{ cp.duration_ms >= 1000 ? (cp.duration_ms / 1000).toFixed(1) + ' 秒' : cp.duration_ms + ' 毫秒' }}
                  </span>
                </div>
                <el-tag :type="cp.status === 'success' ? 'success' : 'danger'" size="small" round effect="light">
                  {{ cp.status === 'success' ? '成功' : '失败' }}
                </el-tag>
              </div>
            </div>
          </div>
          <div v-else class="empty-compact">
            <p>暂无同步记录</p>
          </div>

          <div class="pagination-wrap" v-if="totalCheckpoints > STATUS_PAGE_SIZE">
            <el-pagination
              v-model:current-page="page"
              :page-size="STATUS_PAGE_SIZE"
              :total="totalCheckpoints"
              layout="total, prev, pager, next"
              small
              @current-change="handleStatusPageChange"
            />
          </div>
        </div>
      </div>

      <!-- 事件日志 -->
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">
            <div class="title-icon event"><el-icon :size="18"><Document /></el-icon></div>
            事件日志
            <span v-if="!loadingEvents && !eventsError" class="event-count">共 {{ totalEvents }} 条</span>
          </div>
          <el-button
            size="small"
            :loading="loadingEvents"
            @click="loadEvents()"
            link
            type="primary"
            aria-label="刷新同步事件"
            title="刷新同步事件"
          >
            <el-icon><Refresh /></el-icon>
          </el-button>
        </div>
        <div class="panel-body">
          <div class="event-filters">
            <el-select
              v-model="eventType"
              class="event-filter-select"
              placeholder="全部事件类型"
              aria-label="按事件类型筛选"
              @change="handleEventFilterChange"
            >
              <el-option label="全部事件类型" value="" />
              <el-option
                v-for="opt in eventTypeOptions"
                :key="opt.value"
                :label="opt.label"
                :value="opt.value"
              />
            </el-select>
          </div>

          <div v-if="eventsError && events.length > 0" class="error-banner" role="alert">
            <span>{{ eventsError }}</span>
            <el-button size="small" link type="primary" @click="loadEvents()">重试</el-button>
          </div>
          <div v-if="loadingEvents && events.length === 0" class="state-compact" role="status">
            正在加载同步事件…
          </div>
          <div v-else-if="eventsError && events.length === 0" class="state-compact state-error" role="alert">
            <p>{{ eventsError }}</p>
            <el-button size="small" type="primary" plain @click="loadEvents()">重试</el-button>
          </div>
          <div v-else-if="events.length > 0" class="event-list">
            <div v-for="(ev, idx) in events" :key="ev.event_id || `event-${idx}`" class="event-item">
              <div class="event-left">
                <div class="event-dot" :class="eventTypeClass(ev.event_type)"></div>
                <div class="event-info">
                  <div class="event-type-row">
                    <span class="event-type">{{ eventTypeLabel(ev.event_type) }}</span>
                    <span class="event-domain">{{ domainLabel(ev.domain) }}</span>
                  </div>
                  <div class="event-detail">
                    <span v-if="eventSourceText(ev)">{{ eventSourceText(ev) }}</span>
                    <span v-if="ev.source_from || ev.source_to" class="fallback">
                      {{ ev.source_from || '--' }} → {{ ev.source_to || '--' }}
                    </span>
                    <span v-else-if="ev.fallback_from" class="fallback">从 {{ ev.fallback_from }} 降级</span>
                    <span v-if="ev.trade_count != null" class="record-summary">
                      <span class="record-unit">{{ ev.trade_count.toLocaleString() }} 笔</span>
                      <span class="record-unit">· 写入 {{ (ev.record_count ?? 0).toLocaleString() }} 组</span>
                    </span>
                    <span v-else-if="ev.record_count != null">{{ ev.record_count.toLocaleString() }} 条</span>
                    <span v-if="ev.failed_count != null">失败 {{ ev.failed_count.toLocaleString() }} 条</span>
                    <span v-if="ev.duration_ms != null">{{ formatDuration(ev.duration_ms) }}</span>
                  </div>
                  <div v-if="hasRetryInfo(ev)" class="event-retry">
                    <span v-if="ev.attempt != null">第 {{ ev.attempt }} 次尝试</span>
                    <span v-if="ev.backoff_seconds != null">退避 {{ ev.backoff_seconds }} 秒</span>
                    <span v-if="ev.next_attempt != null">下次重试 {{ formatNextAttempt(ev.next_attempt) }}</span>
                  </div>
                  <div v-if="eventReasonText(ev)" class="event-error">{{ eventReasonText(ev) }}</div>
                </div>
              </div>
              <div class="event-time">{{ formatTime(ev.created_at || ev.updated_at) }}</div>
            </div>
          </div>
          <div v-else class="empty-compact">
            <p>暂无同步事件</p>
          </div>

          <div class="pagination-wrap" v-if="totalEvents > EVENT_PAGE_SIZE">
            <el-pagination
              v-model:current-page="eventPage"
              :page-size="EVENT_PAGE_SIZE"
              :total="totalEvents"
              layout="prev, pager, next"
              small
              @current-change="handleEventPageChange"
            />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh, Clock, Document, Promotion, Loading, Timer, CopyDocument, VideoPlay, Warning } from '@element-plus/icons-vue'
import {
  triggerSync, getSyncStatus, getSyncEvents, getSourceConfig,
  type SyncCheckpoint, type SyncEvent,
  DOMAIN_LABELS,
} from '@/api/marketData'
import type { MarketCode } from '@/api/marketData'

const props = defineProps<{ market: MarketCode }>()

const availableDomains = ref<string[]>([])

async function loadDomains() {
  try {
    const res = await getSourceConfig(props.market)
    if (res.success && res.data) {
      // 只展示已注册调度任务、可经 /sync/{domain} 触发的域；
      // shareholder / research_reports 等逐股域只在个股页按需刷新，避免触发 400
      const syncable = res.data.syncable_domains
      availableDomains.value = Array.isArray(syncable) && syncable.length > 0
        ? syncable
        : Object.keys(res.data.capability_matrix || {})
    }
  } catch { /* 静默 */ }
}

const validDomains = computed(() =>
  availableDomains.value.map(d => ({ value: d, label: DOMAIN_LABELS[d] || d }))
)

function domainLabel(domain: string) { return DOMAIN_LABELS[domain] || domain }
function formatTime(iso?: string | null) {
  if (!iso) return '--'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '--'
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

function formatDuration(ms: number) {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} 秒` : `${ms} 毫秒`
}

function formatNextAttempt(value: string | number) {
  if (typeof value === 'number') return String(value)
  return formatTime(value)
}

const EVENT_TYPE_LABELS: Record<string, string> = {
  SYNC_START: '开始同步',
  SYNC_SUCCESS: '同步成功',
  SYNC_FAILED: '同步失败',
  SYNC_SKIPPED: '同步跳过',
  SYNC_PARTIAL: '部分成功',
  SYNC_RETRY: '同步重试',
  SOURCE_FALLBACK: '数据源降级',
  CIRCUIT_OPEN: '熔断打开',
  CIRCUIT_CLOSE: '熔断恢复',
}

const eventTypeOptions = Object.entries(EVENT_TYPE_LABELS).map(([value, label]) => ({ value, label }))

function eventTypeClass(type: string) {
  if (type === 'SYNC_SUCCESS' || type === 'CIRCUIT_CLOSE') return 'success'
  if (type === 'SYNC_FAILED' || type === 'CIRCUIT_OPEN') return 'error'
  if (type === 'SOURCE_FALLBACK' || type === 'SYNC_PARTIAL' || type === 'SYNC_RETRY') return 'warning'
  return 'info'
}

function eventTypeLabel(type: string) {
  return EVENT_TYPE_LABELS[type] || '其他事件'
}

const KNOWN_REASONS = new Set([
  '同步超时',
  '请求被限流',
  '权限不足',
  '非交易日跳过',
  '任务锁占用',
  '连接失败',
  '数据格式错误',
  '同步失败，请查看服务端日志',
])
const FALLBACK_FAILURE_REASON = '同步失败，请查看服务端日志'

function eventReasonText(ev: SyncEvent) {
  const raw = ev.reason || ev.error_message
  if (!raw) return ''
  return KNOWN_REASONS.has(raw) ? raw : FALLBACK_FAILURE_REASON
}

function eventSourceText(ev: SyncEvent) {
  const src = ev.data_source || ev.source
  return src ? String(src).toUpperCase() : ''
}

function hasRetryInfo(ev: SyncEvent) {
  return ev.attempt != null || ev.backoff_seconds != null || ev.next_attempt != null
}

const syncDomain = ref<string>('__all__')
const syncMode = ref<'incremental' | 'full'>('incremental')
const syncing = ref(false)
const syncingAll = ref(false)

const syncProgress = ref({ show: false, text: '', done: 0, total: 0 })

const STATUS_PAGE_SIZE = 20
const EVENT_PAGE_SIZE = 10

const loadingStatus = ref(false)
const checkpoints = ref<SyncCheckpoint[]>([])
const page = ref(1)
const totalCheckpoints = ref(0)
const statusError = ref('')
let statusRequestSeq = 0

const loadingEvents = ref(false)
const events = ref<SyncEvent[]>([])
const eventPage = ref(1)
const totalEvents = ref(0)
const eventType = ref('')
const eventsError = ref('')
let eventsRequestSeq = 0

async function handleSync() {
  syncing.value = true
  try {
    if (syncDomain.value === '__all__') {
      await doSyncAll(syncMode.value)
    } else {
      const res = await triggerSync(props.market, syncDomain.value, syncMode.value)
      ElMessage.success(`${domainLabel(syncDomain.value)} 同步已触发`)
      if (res.data?.task_id) startPolling([res.data.task_id])
      loadStatus()
      loadEvents()
    }
  } catch {
    ElMessage.error('触发同步失败')
  } finally {
    syncing.value = false
  }
}

async function handleSyncAll() {
  syncingAll.value = true
  try {
    await doSyncAll('full')
  } finally {
    syncingAll.value = false
  }
}

async function doSyncAll(mode: 'incremental' | 'full') {
  const domains = validDomains.value.map(d => d.value)
  syncProgress.value = { show: true, text: '正在同步...', done: 0, total: domains.length }

  let successCount = 0
  const taskIds: string[] = []
  for (let i = 0; i < domains.length; i++) {
    syncProgress.value.text = `正在同步 ${domainLabel(domains[i])}...`
    syncProgress.value.done = i
    try {
      const res = await triggerSync(props.market, domains[i], mode)
      successCount++
      if (res.data?.task_id) taskIds.push(res.data.task_id)
    } catch { /* 继续下一个 */ }
  }

  syncProgress.value.show = false
  ElMessage.success(`${successCount}/${domains.length} 个数据域同步已触发`)
  if (taskIds.length > 0) startPolling(taskIds)
  loadStatus()
  loadEvents()
}

// ── 触发后轮询：同步改为后台执行，前端靠轮询感知进度与终态 ──

const POLL_INTERVAL_MS = 5000
const POLL_HARD_CAP_MS = 30 * 60 * 1000

const polling = ref(false)
let pollTimer: ReturnType<typeof setInterval> | null = null
let pollStartedAt = 0
/** 等待离开 running 快照的触发标识（setInterval 首次触发在 5s 后，天然满足「至少一轮」） */
let watchedTaskIds = new Set<string>()

function startPolling(taskIds: string[]) {
  watchedTaskIds = new Set([...watchedTaskIds, ...taskIds])
  if (pollTimer) return
  pollStartedAt = Date.now()
  polling.value = true
  pollTimer = setInterval(pollOnce, POLL_INTERVAL_MS)
}

async function pollOnce() {
  const market = props.market
  try {
    const res = await getSyncStatus(market, { page: page.value, page_size: STATUS_PAGE_SIZE })
    if (props.market !== market || !polling.value) return
    if (res.success && res.data) {
      checkpoints.value = res.data.items || []
      totalCheckpoints.value = res.data.total || 0
      const runningIds = new Set((res.data.running || []).map(r => r.task_id))
      const allDone = [...watchedTaskIds].every(id => !runningIds.has(id))
      if (allDone) {
        stopPolling()
        await loadEvents()
        ElMessage.success('同步任务已结束，状态已刷新')
        return
      }
    }
    loadEvents()
  } catch { /* 单轮失败静默继续，下一轮重试 */ }
  // 硬上限：防监控内存态残留导致轮询永不停止
  if (Date.now() - pollStartedAt > POLL_HARD_CAP_MS) stopPolling()
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  polling.value = false
  watchedTaskIds = new Set()
}

async function loadStatus() {
  const seq = ++statusRequestSeq
  const market = props.market
  loadingStatus.value = true
  statusError.value = ''
  try {
    const res = await getSyncStatus(market, { page: page.value, page_size: STATUS_PAGE_SIZE })
    if (seq !== statusRequestSeq || props.market !== market) return
    if (res.success && res.data) {
      checkpoints.value = Array.isArray(res.data.items) ? res.data.items : []
      totalCheckpoints.value = res.data.total ?? 0
    } else {
      statusError.value = '同步记录加载失败，请稍后重试'
    }
  } catch {
    if (seq !== statusRequestSeq || props.market !== market) return
    statusError.value = '同步记录加载失败，请检查网络后重试'
  } finally {
    if (seq === statusRequestSeq) loadingStatus.value = false
  }
}

function handleStatusPageChange(target: number) {
  page.value = target
  loadStatus()
}

async function loadEvents() {
  const seq = ++eventsRequestSeq
  const market = props.market
  const requestPage = eventPage.value
  const requestType = eventType.value || undefined
  loadingEvents.value = true
  eventsError.value = ''
  try {
    const res = await getSyncEvents(market, {
      page: requestPage,
      page_size: EVENT_PAGE_SIZE,
      event_type: requestType,
    })
    if (seq !== eventsRequestSeq || props.market !== market) return
    if (res.success && res.data) {
      events.value = Array.isArray(res.data.items) ? res.data.items : []
      totalEvents.value = res.data.total ?? 0
    } else {
      eventsError.value = '同步事件加载失败，请稍后重试'
    }
  } catch {
    if (seq !== eventsRequestSeq || props.market !== market) return
    eventsError.value = '同步事件加载失败，请检查网络后重试'
  } finally {
    if (seq === eventsRequestSeq) loadingEvents.value = false
  }
}

function handleEventFilterChange() {
  eventPage.value = 1
  events.value = []
  totalEvents.value = 0
  loadEvents()
}

function handleEventPageChange(target: number) {
  eventPage.value = target
  loadEvents()
}

watch(() => props.market, () => {
  stopPolling()
  statusRequestSeq++
  eventsRequestSeq++
  page.value = 1
  totalCheckpoints.value = 0
  checkpoints.value = []
  statusError.value = ''
  loadingStatus.value = false
  eventPage.value = 1
  totalEvents.value = 0
  eventType.value = ''
  events.value = []
  eventsError.value = ''
  loadingEvents.value = false
  loadDomains()
  loadStatus()
  loadEvents()
})

onMounted(() => { loadDomains(); loadStatus(); loadEvents() })

onUnmounted(stopPolling)
</script>

<style scoped lang="scss">
.sync-manager {
  display: flex;
  flex-direction: column;
  gap: 20px;
  animation: fadeIn 0.4s ease-out;
}

@keyframes fadeIn {
  from { opacity: 0; transform: translateY(10px); }
  to { opacity: 1; transform: translateY(0); }
}

.panel {
  scroll-margin-top: 76px;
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
  padding: 18px 24px 14px;
  border-bottom: 1px solid var(--el-border-color-extra-light);
  background: var(--el-bg-color);

  .panel-title {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 600;
    font-size: 15px;
    color: var(--el-text-color-primary);
  }

  .title-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border-radius: 9px;

    &.ops { background: var(--el-color-danger-light-9); color: var(--el-color-danger); }
    &.status { background: var(--el-color-success-light-9); color: var(--el-color-success); }
    &.event { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
  }
}

.panel-body {
  padding: 20px 24px;
}

/* ── 同步操作 ── */
.ops-description {
  margin: 0 0 20px 0;
  font-size: 13px;
  color: var(--el-text-color-regular);
  line-height: 1.6;
}

.ops-row {
  display: flex;
  align-items: flex-end;
  gap: 24px;
  flex-wrap: wrap;
}

.ops-field {
  display: flex;
  flex-direction: column;
  gap: 8px;

  .ops-label {
    font-size: 13px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }

  .ops-select {
    width: 240px;
  }

  &.action {
    margin-left: auto;
    
    .sync-btn {
      padding: 0 24px;
      font-weight: 600;
      letter-spacing: 0.5px;
    }
  }
}

.mode-switch {
  display: flex;
  gap: 4px;
  padding: 4px;
  background: var(--el-fill-color-lighter);
  border-radius: 10px;

  .mode-option {
    padding: 8px 18px;
    border-radius: 8px;
    cursor: pointer;
    font-size: 13px;
    font-weight: 500;
    color: var(--el-text-color-regular);
    transition: all 0.2s ease;
    user-select: none;

    &:hover { color: var(--el-color-primary); }

    &.active {
      background: var(--el-bg-color);
      color: var(--el-color-primary);
      font-weight: 600;
      box-shadow: 0 1px 4px rgba(0, 0, 0, 0.06);
    }
  }
}

.quick-ops {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--el-border-color-extra-light);

  .quick-hint {
    font-size: 12px;
    color: var(--el-text-color-placeholder);
  }
}

/* ── 同步进度 ── */
.sync-progress {
  .progress-body {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 14px 20px;
    font-size: 14px;
    color: var(--el-color-primary);
    font-weight: 500;

    .spin {
      animation: spin 1s linear infinite;
    }
  }
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

/* ── 双列布局 ── */
.sync-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 20px;
  min-width: 0;

  > .panel { min-width: 0; }
}

.record-summary {
  display: inline-flex;
  flex-wrap: wrap;
  column-gap: 4px;
  min-width: 0;
  white-space: normal;

  .record-unit { white-space: nowrap; }
}

/* ── 同步记录列表 ── */
.checkpoint-list {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 480px;
  overflow-y: auto;
  padding-right: 4px;

  &::-webkit-scrollbar { width: 4px; }
  &::-webkit-scrollbar-thumb { background: var(--el-border-color); border-radius: 2px; }
}

.checkpoint-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--el-border-color-lighter);
  transition: background 0.15s ease;

  &:hover { background: var(--el-fill-color-lighter); }

  .cp-left {
    display: flex;
    align-items: center;
    gap: 10px;

    .cp-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;

      &.success { background: var(--el-color-success); box-shadow: 0 0 6px rgba(124, 179, 66, 0.4); }
      &.error { background: var(--el-color-danger); box-shadow: 0 0 6px rgba(229, 115, 115, 0.4); }
    }

    .cp-info {
      .cp-domain { font-weight: 600; font-size: 13px; color: var(--el-text-color-primary); }
      .cp-source { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 1px; white-space: normal; overflow-wrap: anywhere; word-break: break-word; }
    }
  }

  .cp-right {
    display: flex;
    align-items: center;
    gap: 10px;

    .cp-meta {
      display: flex;
      gap: 6px;
      font-size: 12px;
      color: var(--el-text-color-secondary);
      text-align: right;
    }
  }
}

@container (max-width: 460px) {
  .checkpoint-item {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px 10px;

    .cp-right {
      display: contents;

      .cp-meta {
        grid-column: 1 / -1;
        grid-row: 2;
        flex-wrap: wrap;
        gap: 4px 12px;
        padding-left: 18px;
        font-variant-numeric: tabular-nums;

        span { white-space: nowrap; }
      }
    }
  }
}

/* ── 事件列表 ── */
.event-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 480px;
  overflow-y: auto;
  padding-right: 4px;

  &::-webkit-scrollbar { width: 4px; }
  &::-webkit-scrollbar-thumb { background: var(--el-border-color); border-radius: 2px; }
}

.event-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid var(--el-border-color-lighter);
  gap: 10px;
  transition: background 0.15s ease;

  &:hover { background: var(--el-fill-color-lighter); }

  .event-left {
    display: flex;
    gap: 10px;
    flex: 1;
    min-width: 0;

    .event-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      margin-top: 5px;
      flex-shrink: 0;

      &.success { background: var(--el-color-success); }
      &.error { background: var(--el-color-danger); }
      &.warning { background: var(--el-color-warning); }
      &.info { background: var(--el-color-info); }
    }

    .event-info {
      flex: 1;
      min-width: 0;
      overflow-wrap: anywhere;

      .event-type-row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;

        .event-type { font-weight: 600; font-size: 13px; color: var(--el-text-color-primary); }
        .event-domain { font-size: 12px; color: var(--el-text-color-secondary); }
      }

      .event-detail {
        display: flex;
        flex-wrap: wrap;
        gap: 4px 6px;
        font-size: 12px;
        color: var(--el-text-color-secondary);
        margin-top: 3px;

        .fallback { color: var(--el-color-warning); font-weight: 500; }
      }

      .event-retry {
        display: flex;
        flex-wrap: wrap;
        gap: 4px 8px;
        font-size: 12px;
        color: var(--el-text-color-secondary);
        margin-top: 3px;
      }

      .event-error {
        font-size: 12px;
        color: var(--el-color-danger);
        margin-top: 3px;
        line-height: 1.4;
      }
    }
  }

  .event-time {
    font-size: 12px;
    color: var(--el-text-color-placeholder);
    white-space: nowrap;
    flex-shrink: 0;
  }
}

/* ── 事件筛选 ── */
.event-count {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  font-weight: 400;
}

.event-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;

  .event-filter-select {
    width: 200px;
    max-width: 100%;
  }
}

/* ── 分页 ── */
.pagination-wrap {
  display: flex;
  justify-content: center;
  margin-top: 16px;
  max-width: 100%;
  overflow-x: auto;
}

/* ── 加载 / 错误 / 空状态 ── */
.state-compact {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  text-align: center;
  padding: 28px 16px;
  color: var(--el-text-color-secondary);
  font-size: 13px;

  p { margin: 0; }
  &.state-error { color: var(--el-color-danger); }
}

.error-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 8px;
  border-radius: 8px;
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
  font-size: 12px;
}

.empty-compact {
  text-align: center;
  padding: 32px 20px;
  color: var(--el-text-color-secondary);
  font-size: 14px;

  p { margin: 0; }
}

/* ── 响应式 ── */
@media (max-width: 900px) {
  .sync-columns { grid-template-columns: minmax(0, 1fr); }
  .ops-row { flex-direction: column; align-items: stretch; gap: 16px; }
  .ops-field { &.action { margin-left: 0; } .ops-select { width: 100%; } }
}

@media (max-width: 480px) {
  .panel-header { padding: 14px 12px 10px; }
  .panel-body { padding: 14px 12px; }
  .event-filters .event-filter-select { width: 100%; }
  .event-item { flex-direction: column; gap: 6px; padding: 10px 12px; }
  .event-item .event-time { white-space: normal; font-size: 11px; }
  .pagination-wrap { justify-content: flex-start; }
  .pagination-wrap :deep(.el-pagination) { flex-wrap: wrap; row-gap: 4px; }
}
</style>
