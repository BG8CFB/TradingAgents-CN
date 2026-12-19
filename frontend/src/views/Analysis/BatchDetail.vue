<template>
  <div class="batch-detail">
    <!-- 顶栏 -->
    <div class="batch-header">
      <div class="header-main">
        <el-button text class="back-btn" @click="goBack">← 返回</el-button>
        <div class="title-block">
          <div class="batch-title">
            <span class="title-text">{{ batchTitle }}</span>
            <span v-if="batchId" class="batch-id" :title="batchId">{{ batchId.slice(0, 8) }}…</span>
          </div>
          <div v-if="batch?.description" class="batch-desc" :title="batch.description">
            {{ batch.description }}
          </div>
        </div>
      </div>
      <span v-if="createdAtText" class="created-at">提交时间：{{ createdAtText }}</span>
    </div>

    <!-- 加载失败 -->
    <el-alert
      v-if="loadError"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
      class="batch-alert"
    >
      <el-button size="small" :loading="loading" @click="init">重试</el-button>
    </el-alert>

    <el-skeleton v-else-if="loading" :rows="5" animated aria-label="正在加载批次详情" />
    <div v-else class="batch-body">
      <!-- 汇总卡 -->
      <el-card shadow="never" class="summary-card">
        <div class="summary-layout">
          <div class="summary-progress">
            <el-progress
              type="circle"
              :percentage="donePercentage"
              :width="110"
              :status="ringStatus"
            >
              <template #default>
                <div class="progress-inner">
                  <span class="progress-num">{{ doneCount }}/{{ totalCount }}</span>
                  <span class="progress-label">已完成</span>
                </div>
              </template>
            </el-progress>
          </div>
          <div class="summary-status">
            <div class="status-tags">
              <el-tag
                v-for="item in statusCountList"
                :key="item.status"
                :type="STATUS_META[item.status]?.tag ?? 'info'"
                :effect="item.count > 0 ? 'light' : 'plain'"
                class="status-tag"
              >
                {{ STATUS_META[item.status]?.label ?? item.status }}：{{ item.count }}
              </el-tag>
            </div>
            <div v-if="polling" class="polling-hint" :class="{ error: !!pollError }">
              <el-icon class="is-loading"><Loading /></el-icon>
              {{ pollError || '每 5 秒自动刷新，全部任务结束后停止' }}
            </div>
            <div v-else-if="allDone" class="polling-hint" :class="allSuccess ? 'done' : 'partial'">
              {{ terminalSummaryText }}
            </div>
          </div>
          <div class="summary-actions">
            <el-button class="refresh-btn" :loading="loading" @click="init">刷新</el-button>
            <el-button
              type="primary"
              :disabled="completedCount === 0"
              :loading="downloadingAll"
              @click="downloadAll"
            >
              全部下载{{ completedCount > 0 ? `（${completedCount}）` : '' }}
            </el-button>
          </div>
        </div>
      </el-card>

      <!-- 空状态 -->
      <el-empty v-if="totalCount === 0" description="该批次下暂无任务" />

      <!-- 任务卡片网格 -->
      <el-row v-else :gutter="16" class="task-grid">
        <el-col
          v-for="task in tasks"
          :key="task.task_id"
          :xs="24"
          :sm="12"
          :md="8"
        >
          <el-card shadow="never" class="task-card" :class="{ 'is-terminal': isTerminal(task.status) }">
            <div class="card-head">
              <div class="card-title">
                <span class="symbol" :title="symbolText(task)">{{ symbolText(task) }}</span>
                <span v-if="task.stock_name" class="stock-name" :title="task.stock_name">{{ task.stock_name }}</span>
              </div>
              <el-tag :type="taskStatusTag(task)" size="small" effect="light">
                <el-icon v-if="task.status === 'running'" class="is-loading tag-icon"><Loading /></el-icon>
                {{ taskStatusLabel(task) }}
              </el-tag>
            </div>

            <div class="card-body">
              <!-- 进度：非终态显示步骤提示，终态显示结果摘要 -->
              <div v-if="task.status === 'unknown'" class="card-line muted">状态确认中，等待下次刷新…</div>
              <div v-else-if="isSavingTask(task)" class="card-line muted">正在保存报告，暂不可取消</div>
              <div v-else-if="!isTerminal(task.status)" class="card-line muted">
                {{ taskProgressText(task) }}
              </div>
              <div v-else-if="task.status === 'completed'" class="card-line muted">
                分析完成，可下载报告或查看详情
              </div>
              <div v-else-if="task.status === 'failed'" class="card-line error" :title="task.error_message || ''">
                {{ truncate(task.error_message || '分析失败，请查看详情', 40) }}
              </div>
              <div v-else class="card-line muted">任务已取消</div>
              <div v-if="durationText(task)" class="card-line muted">耗时 {{ durationText(task) }}</div>
            </div>

            <div class="card-actions">
              <el-button class="card-btn" @click="goTaskDetail(task.task_id)">查看详情</el-button>
              <el-button
                v-if="showCancelButton(task)"
                class="card-btn"
                type="danger"
                plain
                :loading="isCancelling(task.task_id)"
                :disabled="!canCancelTask(task) || isCancelling(task.task_id)"
                :title="isSavingTask(task) ? '任务正在保存，无法取消' : ''"
                @click="handleCancelTask(task)"
              >
                取消任务
              </el-button>
              <el-button
                class="card-btn"
                type="primary"
                :disabled="task.status !== 'completed' || isDownloadingTask(task.task_id) || downloadingAll"
                :loading="isDownloadingTask(task.task_id)"
                @click="downloadOne(task)"
              >
                下载报告
              </el-button>
            </div>
          </el-card>
        </el-col>
      </el-row>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import { analysisApi, type TaskStatusData } from '@/api/analysis'
import { downloadReportFile } from '@/utils/reportDownload'
import { request } from '@/api/request'

/**
 * 批次接口返回结构（批次清单记录，兼容旧队列记录）：
 * { id, user, status, submitted: number, created_at: number(unix 秒), tasks: string[], title?, description? }
 * tasks 仅为 task_id 字符串数组，不含各任务状态——因此轮询时对每个任务
 * 追加轻量的 getTaskStatus 查询（不拉 getTaskResult 重接口）。
 */
interface BatchInfo {
  id?: string
  status?: string
  submitted?: number
  created_at?: number | string
  tasks?: string[]
  title?: string
  description?: string
}

/** 卡片任务（字段来自 getTaskStatus 的 data，均为可选，缺失不显示） */
interface BatchTask {
  task_id: string
  status: string
  symbol?: string
  stock_symbol?: string
  stock_code?: string
  stock_name?: string
  /** 已过滤为可读中文的步骤提示；内部阶段标识另存 step_key */
  current_step?: string
  step_key?: string
  error_message?: string
  elapsed_time?: number
  start_time?: number | string
  created_at?: number | string
  end_time?: number | string
  completed_at?: number | string
}

const STATUS_META: Record<string, { label: string; tag: 'success' | 'danger' | 'info' | 'warning' }> = {
  queued: { label: '排队中', tag: 'info' },
  pending: { label: '等待中', tag: 'info' },
  running: { label: '执行中', tag: 'warning' },
  completed: { label: '已完成', tag: 'success' },
  failed: { label: '失败', tag: 'danger' },
  cancelled: { label: '已取消', tag: 'info' },
  // 查询失败或后端返回未识别状态时的占位，不计入终态、不停止轮询
  unknown: { label: '状态确认中', tag: 'info' },
}

const RAW_STATUS_ALIAS: Record<string, string> = {
  processing: 'running',
  canceled: 'cancelled',
}

const CANCELABLE_STATUSES = ['pending', 'queued', 'running']
const WAITING_STATUSES = ['pending', 'queued']

function normalizeStatus(raw: unknown): string {
  const key = String(raw ?? '').trim().toLowerCase()
  if (!key) return 'unknown'
  const canonical = RAW_STATUS_ALIAS[key] ?? key
  return Object.prototype.hasOwnProperty.call(STATUS_META, canonical) ? canonical : 'unknown'
}

function normalizeStepKey(raw: unknown): string {
  return String(raw ?? '').trim().toLowerCase()
}

/** 只展示可读中文，过滤内部阶段/状态标识（如 snake_case） */
function readableText(raw: unknown): string {
  return typeof raw === 'string' && /[㐀-鿿]/.test(raw) ? raw.trim() : ''
}

function errorStatus(error: unknown): number | undefined {
  return (error as { response?: { status?: number } })?.response?.status
}

const TERMINAL_STATUSES = ['completed', 'failed', 'cancelled']
const POLL_INTERVAL_MS = 5000
/** 单轮任务状态查询的并发分批大小 */
const TASK_FETCH_CHUNK = 8

const route = useRoute()
const router = useRouter()

const loading = ref(true)
const loadError = ref('')
const pollError = ref('')
const batch = ref<BatchInfo | null>(null)
const tasks = ref<BatchTask[]>([])
const polling = ref(false)
const downloadingAll = ref(false)
const cancellingIds = ref<Record<string, boolean>>({})
const downloadingTaskIds = ref<Record<string, boolean>>({})

let pollTimer: ReturnType<typeof setInterval> | null = null

const batchId = computed(() => route.params.batchId as string)
const batchTitle = computed(() => batch.value?.title?.trim() || '批量分析详情')
// 总数固定取批次 tasks 数组长度：单任务查询失败保留占位卡片，不会因过滤而减少
const totalCount = computed(() => batch.value?.tasks?.length ?? tasks.value.length)
const doneCount = computed(() => tasks.value.filter(t => t.status === 'completed').length)
const terminalCount = computed(() => tasks.value.filter(t => isTerminal(t.status)).length)
const completedCount = computed(() => doneCount.value)
const allDone = computed(() => totalCount.value > 0 && terminalCount.value === totalCount.value)
// 只有全部为 completed 才算成功；含失败/取消时环用 warning 区分
const allSuccess = computed(() => allDone.value && tasks.value.every(t => t.status === 'completed'))
const allCancelled = computed(() => allDone.value && tasks.value.every(t => t.status === 'cancelled'))
const allFailed = computed(() => allDone.value && tasks.value.every(t => t.status === 'failed'))
// 混合终态保留计数标签与各自真实状态，仅总文案提示存在未成功任务
const terminalSummaryText = computed(() => {
  if (!allDone.value) return ''
  if (allSuccess.value) return '全部任务已完成'
  if (allCancelled.value) return '全部任务已取消'
  if (allFailed.value) return '全部任务均未成功'
  return '任务已结束，部分任务未成功'
})
const ringStatus = computed<'success' | 'warning' | undefined>(() => {
  if (!allDone.value) return undefined
  return allSuccess.value ? 'success' : 'warning'
})
// 口径统一：环内数字与百分比都用 completed/总数，部分终态（失败/取消）只推进计数不推进进度环
const donePercentage = computed(() =>
  totalCount.value === 0 ? 0 : Math.min(100, Math.round((doneCount.value / totalCount.value) * 100)))

const statusCountList = computed(() =>
  Object.keys(STATUS_META).map(status => ({
    status,
    count: tasks.value.filter(t => t.status === status).length,
  })))

const createdAtText = computed(() => {
  const d = toDate(batch.value?.created_at)
  return d ? d.toLocaleString() : ''
})

function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.includes(status)
}

function isWaitingStatus(status: string): boolean {
  return WAITING_STATUSES.includes(status)
}

function isSavingTask(task: BatchTask): boolean {
  return task.step_key === 'saving'
}

function isCancelling(taskId: string): boolean {
  return !!cancellingIds.value[taskId]
}

function isDownloadingTask(taskId: string): boolean {
  return !!downloadingTaskIds.value[taskId]
}

function setDownloadingTask(taskId: string, busy: boolean): void {
  const next = { ...downloadingTaskIds.value }
  if (busy) next[taskId] = true
  else delete next[taskId]
  downloadingTaskIds.value = next
}

function setCancelling(taskId: string, busy: boolean): void {
  const next = { ...cancellingIds.value }
  if (busy) next[taskId] = true
  else delete next[taskId]
  cancellingIds.value = next
}

function showCancelButton(task: BatchTask): boolean {
  return CANCELABLE_STATUSES.includes(task.status)
}

function canCancelTask(task: BatchTask): boolean {
  return CANCELABLE_STATUSES.includes(task.status) && !isSavingTask(task)
}

function taskStatusLabel(task: BatchTask): string {
  if (isSavingTask(task)) return '保存中'
  return STATUS_META[task.status]?.label ?? '状态确认中'
}

function taskStatusTag(task: BatchTask): 'success' | 'danger' | 'info' | 'warning' {
  if (isSavingTask(task)) return 'warning'
  return STATUS_META[task.status]?.tag ?? 'info'
}

function taskProgressText(task: BatchTask): string {
  if (task.current_step) return task.current_step
  if (task.status === 'pending') return '等待中…'
  if (task.status === 'queued') return '排队等待中…'
  if (task.status === 'running') return '执行中…'
  return ''
}

function symbolText(task: BatchTask): string {
  return task.symbol || task.stock_symbol || task.stock_code || task.task_id.slice(0, 8)
}

function truncate(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max)}…` : text
}

function formatDuration(totalSeconds: number): string {
  const sec = Math.max(0, Math.floor(totalSeconds))
  if (sec < 60) return `${sec}s`
  const min = Math.floor(sec / 60)
  if (min < 60) return `${min}m${sec % 60}s`
  return `${Math.floor(min / 60)}h${min % 60}m`
}

/** 耗时：等待状态不计；未开跑的取消不渲染；已开跑后按服务端值，缺失时用起止时间 */
function durationText(task: BatchTask): string {
  if (isWaitingStatus(task.status)) return ''
  const elapsed = typeof task.elapsed_time === 'number' &&
    Number.isFinite(task.elapsed_time) && task.elapsed_time >= 0
    ? task.elapsed_time
    : null
  if (task.status === 'cancelled') {
    const hasStartTime = toDate(task.start_time) !== null
    if (!hasStartTime && (elapsed === null || elapsed <= 0)) return ''
    if (elapsed !== null) return formatDuration(elapsed)
  } else if (elapsed !== null) {
    return formatDuration(elapsed)
  }
  if (!isTerminal(task.status)) return ''
  const start = toDate(task.start_time) ?? (task.status === 'completed' ? toDate(task.created_at) : null)
  const end = toDate(task.completed_at ?? task.end_time)
  if (!start || !end || end <= start) return ''
  return formatDuration((end.getTime() - start.getTime()) / 1000)
}

function toDate(v: number | string | undefined | null): Date | null {
  if (v === undefined || v === null || v === '') return null
  // 兼容 unix 秒/毫秒（number 或数字字符串）与 ISO 字符串两种真实返回
  const numeric = typeof v === 'number' ? v : /^\d+(\.\d+)?$/.test(v) ? Number(v) : NaN
  const d = Number.isNaN(numeric) ? new Date(v) : new Date(numeric < 1e12 ? numeric * 1000 : numeric)
  return Number.isNaN(d.getTime()) ? null : d
}

async function fetchBatch(): Promise<BatchInfo> {
  // 后端该端点直接返回批次对象（无 success/data 包装），响应拦截器原样透传
  return (await request.get(`/api/analysis/batches/${encodeURIComponent(batchId.value)}`)) as BatchInfo
}

/** 同一任务的终态不可回退。单卡刷新与轮询并发时保留已经确认的终态。 */
const lastKnownTasks = new Map<string, BatchTask>()

function taskFromStatus(taskId: string, data: TaskStatusData): BatchTask {
  const previous = lastKnownTasks.get(taskId)
  if (previous && isTerminal(previous.status)) return previous
  return {
    task_id: taskId,
    status: normalizeStatus(data.status),
    symbol: data.symbol ?? previous?.symbol,
    stock_symbol: data.stock_symbol ?? previous?.stock_symbol,
    stock_code: data.stock_code ?? previous?.stock_code,
    stock_name: data.stock_name || data.name || previous?.stock_name,
    current_step: readableText(data.current_step_name) || readableText(data.message) || readableText(data.current_step),
    step_key: normalizeStepKey(data.current_step) || normalizeStepKey(data.current_step_name) || undefined,
    error_message: readableText(data.error_message) || readableText(data.last_error) || undefined,
    elapsed_time: typeof data.elapsed_time === 'number' && Number.isFinite(data.elapsed_time) && data.elapsed_time >= 0
      ? data.elapsed_time
      : undefined,
    start_time: data.start_time ?? previous?.start_time,
    created_at: data.created_at ?? previous?.created_at,
    end_time: data.end_time ?? previous?.end_time,
    completed_at: data.completed_at ?? previous?.completed_at,
  }
}

async function fetchTask(taskId: string, seq: number): Promise<boolean> {
  try {
    const { data } = await analysisApi.getTaskStatus(taskId)
    if (seq !== loadSeq || !data?.status) return false
    lastKnownTasks.set(taskId, taskFromStatus(taskId, data))
    return true
  } catch {
    return false
  }
}

/** 取消后按任务号重新读状态，失败保留卡片并在下一轮重试。 */
async function refreshTaskStatus(taskId: string, seq: number): Promise<boolean> {
  if (seq !== loadSeq) return false
  const refreshed = await fetchTask(taskId, seq)
  if (seq !== loadSeq) return false
  if (!refreshed) {
    pollError.value = '状态刷新失败，将自动重试'
    return false
  }
  tasks.value = tasks.value.map(t => lastKnownTasks.get(t.task_id) ?? t)
  if (tasks.value.every(t => isTerminal(t.status))) stopPolling()
  else if (!polling.value) startPolling(seq)
  return true
}

async function handleCancelTask(task: BatchTask) {
  const id = task.task_id
  if (isCancelling(id) || !canCancelTask(task)) return
  const seq = loadSeq
  setCancelling(id, true)
  try {
    await ElMessageBox.confirm(
      `确定取消 ${symbolText(task)} 的分析任务？取消只中止后续步骤，已经发出的外部请求可能仍会计费。`,
      '取消任务',
      {
        type: 'warning',
        confirmButtonText: '确定取消',
        cancelButtonText: '再想想',
      }
    )
  } catch {
    if (seq === loadSeq) setCancelling(id, false)
    return // 用户放弃，不发送请求
  }
  if (seq !== loadSeq) return
  try {
    const res = await analysisApi.cancelTask(id)
    if (seq !== loadSeq) return
    if (res.success) {
      // 不按响应直接改本地状态，以 GET 状态接口为准
      const refreshed = await refreshTaskStatus(id, seq)
      if (seq !== loadSeq) return
      if (!refreshed) {
        ElMessage.info('取消请求已提交，状态刷新失败，请稍后查看')
      } else {
        const latest = tasks.value.find(t => t.task_id === id)
        if (latest?.status === 'cancelled') ElMessage.success('任务已取消')
        else ElMessage.info('取消请求已提交，当前状态待确认')
      }
    } else {
      ElMessage.error(res.message || '取消失败，请重试')
    }
  } catch (e: unknown) {
    if (seq !== loadSeq) return
    if (errorStatus(e) === 409) {
      // 竞态冲突：刷新最新状态；其他错误提示由请求拦截器统一展示
      await refreshTaskStatus(id, seq)
    }
  } finally {
    if (seq === loadSeq) setCancelling(id, false)
  }
}

/** 轮次序号：batchId 变化或重新加载时递增，使仍在途的旧轮次结果作废 */
let loadSeq = 0
/** 当前轮次是否已有一次 loadOnce 在途（防重复触发）；null 表示空闲 */
let loadInFlightSeq: number | null = null

async function loadOnce(seq: number): Promise<boolean> {
  // 旧轮次或同一轮次已有请求在途时直接返回，不发起新请求
  if (seq !== loadSeq || loadInFlightSeq === seq) return false
  loadInFlightSeq = seq
  try {
    const info = await fetchBatch()
    if (seq !== loadSeq) return false // 轮次已过期，丢弃结果
    const ids = Array.isArray(info.tasks) ? info.tasks : []
    let incomplete = false
    // 分批并行（每批 8 个），避免大批次一次性打满后端
    for (let i = 0; i < ids.length; i += TASK_FETCH_CHUNK) {
      if (seq !== loadSeq) return false
      const chunk = ids.slice(i, i + TASK_FETCH_CHUNK)
      const refreshed = await Promise.all(chunk.map(taskId => fetchTask(taskId, seq)))
      if (refreshed.includes(false)) incomplete = true
    }
    if (seq !== loadSeq) return false
    batch.value = { ...info, tasks: ids }
    tasks.value = ids.map(id => lastKnownTasks.get(id) ?? { task_id: id, status: 'unknown' })
    const done = tasks.value.every(task => isTerminal(task.status))
    pollError.value = incomplete && !done ? '部分任务状态刷新失败，将自动重试' : ''
    return done
  } finally {
    if (loadInFlightSeq === seq) loadInFlightSeq = null
  }
}

function stopPolling() {
  polling.value = false
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function startPolling(seq: number) {
  stopPolling()
  if (seq !== loadSeq) return
  polling.value = true
  pollTimer = setInterval(() => {
    if (seq === loadSeq) void pollOnce(seq)
  }, POLL_INTERVAL_MS)
}

async function pollOnce(seq: number) {
  if (seq !== loadSeq || loadInFlightSeq === seq) return
  try {
    const done = await loadOnce(seq)
    if (seq !== loadSeq) return
    if (done) stopPolling()
  } catch {
    if (seq !== loadSeq) return
    // 轮询失败保留现有卡片，下一轮继续重试
    pollError.value = '状态刷新失败，将自动重试'
  }
}

async function init() {
  // 递增轮次使旧轮次在途请求作废，并清理上一批次的状态缓存
  const seq = ++loadSeq
  lastKnownTasks.clear()
  cancellingIds.value = {}
  downloadingTaskIds.value = {}
  batch.value = null
  tasks.value = []
  loading.value = true
  loadError.value = ''
  pollError.value = ''
  stopPolling()
  try {
    const done = await loadOnce(seq)
    if (seq !== loadSeq) return
    if (!done) startPolling(seq)
  } catch (err: unknown) {
    if (seq !== loadSeq) return
    const status = (err as { response?: { status?: number } })?.response?.status
    loadError.value = status === 404 ? '批次不存在或当前账号无法查看' : '暂时无法加载批次，请重试'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function goBack() {
  router.back()
}

function goTaskDetail(taskId: string) {
  void router.push({ name: 'AnalysisTaskDetail', params: { taskId } })
}

/** 单任务下载：批次任务无单独分析日期，文件名沿用下载当日 */
async function downloadReport(task: BatchTask, format = 'markdown'): Promise<void> {
  const reportId = task.task_id
  const code = symbolText(task)
  await downloadReportFile({ reportId, code, format })
}

async function downloadOne(task: BatchTask) {
  if (task.status !== 'completed' || downloadingAll.value || isDownloadingTask(task.task_id)) return
  setDownloadingTask(task.task_id, true)
  try {
    await downloadReport(task)
    ElMessage.success(`已下载 ${symbolText(task)} 的分析报告`)
  } catch (err: unknown) {
    console.error('下载报告出错:', err)
    // reportsApi.download 已把后端返回的文案（如缺少哪个导出依赖）解析进 err.message
    const reason = err instanceof Error ? err.message : '未知错误'
    ElMessage.error(`下载报告失败: ${symbolText(task)}（${reason}）`)
  } finally {
    setDownloadingTask(task.task_id, false)
  }
}

/** 全部下载：completed 任务串行下载，避免并发请求压垮报告生成 */
async function downloadAll() {
  if (downloadingAll.value) return
  const targets = tasks.value.filter(t => t.status === 'completed')
  if (targets.length === 0) {
    ElMessage.warning('暂无已完成的任务')
    return
  }
  downloadingAll.value = true
  let ok = 0
  try {
    for (const task of targets) {
      setDownloadingTask(task.task_id, true)
      try {
        await downloadReport(task)
        ok += 1
      } catch (err: unknown) {
        console.error('下载报告出错:', err, task.task_id)
      } finally {
        setDownloadingTask(task.task_id, false)
      }
    }
    if (ok === targets.length) {
      ElMessage.success(`已下载全部 ${ok} 份报告`)
    } else {
      ElMessage.warning(`已下载 ${ok}/${targets.length} 份报告，失败任务请单独重试`)
    }
  } finally {
    downloadingAll.value = false
  }
}

onMounted(() => {
  void init()
})

// 深浅路由复用：batchId 变化时重置轮询并重新加载
watch(batchId, (val, old) => {
  if (val && val !== old) void init()
})

onBeforeUnmount(() => {
  // init() 可能仍在等待批次读取。令它失效，避免页面卸载后重新启动计时器。
  loadSeq += 1
  stopPolling()
})
</script>

<style scoped>
.batch-detail {
  padding: 16px;
}

.batch-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.header-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 260px;
}

.back-btn {
  padding: 4px 8px;
  flex-shrink: 0;
}

.title-block {
  min-width: 0;
}

.batch-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.title-text {
  font-size: 18px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.batch-desc {
  margin-top: 2px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.batch-id {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  font-family: monospace;
}

.created-at {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.batch-alert {
  margin-bottom: 16px;
}

.summary-card {
  margin-bottom: 16px;
}

.summary-layout {
  display: flex;
  align-items: center;
  gap: 32px;
  flex-wrap: wrap;
}

.progress-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  line-height: 1.3;
}

.progress-num {
  font-size: 18px;
  font-weight: 600;
}

.progress-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.summary-status {
  flex: 1;
  min-width: 220px;
}

.status-tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.status-tag {
  font-variant-numeric: tabular-nums;
}

.polling-hint {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.polling-hint.done {
  color: var(--el-color-success);
}

.polling-hint.partial {
  color: var(--el-color-warning);
}

.polling-hint.error {
  color: var(--el-color-danger);
}

.summary-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.summary-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.task-grid {
  row-gap: 16px;
}

.task-card {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.task-card :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 12px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.symbol {
  font-size: 16px;
  font-weight: 600;
  white-space: nowrap;
}

.stock-name {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tag-icon {
  margin-right: 2px;
  vertical-align: -2px;
}

.card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 44px;
}

.card-line {
  font-size: 13px;
  line-height: 1.5;
}

.card-line.muted {
  color: var(--el-text-color-secondary);
}

.card-line.error {
  color: var(--el-color-danger);
}

.card-actions {
  display: flex;
  gap: 8px;
}

/* 两个等宽按钮，窄屏不换行不溢出 */
.card-btn {
  flex: 1 1 0;
  min-width: 0;
  margin-left: 0 !important;
}

.card-actions .card-btn + .card-btn {
  margin-left: 0 !important;
}

@media (max-width: 600px) {
  .batch-detail {
    padding: 12px;
  }

  .batch-header {
    flex-direction: column;
    gap: 8px;
  }

  .header-main {
    flex: 0 0 auto;
    width: 100%;
    align-items: flex-start;
  }

  .title-text {
    font-size: 16px;
  }

  .created-at {
    font-size: 12px;
  }

  .summary-card :deep(.el-card__body) {
    padding: 14px;
  }

  .summary-layout {
    flex-direction: column;
    align-items: stretch;
    gap: 14px;
  }

  .summary-progress {
    display: flex;
    justify-content: center;
  }

  .summary-status {
    min-width: 0;
  }

  .status-tags {
    gap: 6px;
  }

  .summary-actions {
    flex-direction: column;
    align-items: stretch;
  }

  .summary-actions .el-button {
    width: 100%;
    margin-left: 0;
  }

  .task-card :deep(.el-card__body) {
    padding: 12px;
  }

  .card-title {
    flex-wrap: wrap;
    gap: 4px 8px;
  }

  .card-head {
    align-items: flex-start;
  }
}
</style>
