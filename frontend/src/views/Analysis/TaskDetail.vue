<template>
  <div class="task-detail">
    <!-- 顶栏 -->
    <div class="task-header">
      <el-button text class="back-btn" @click="goBack">← 返回</el-button>

      <div class="task-title">
        <span class="symbol" :title="symbolText">{{ symbolText }}</span>
        <span v-if="stockName" class="stock-name" :title="stockName">{{ stockName }}</span>
        <!-- 状态未加载完成时显示占位，避免闪现"未知" -->
        <el-skeleton-item v-if="!taskStatus" variant="text" class="status-skeleton" />
        <el-tag v-else :type="statusTagType" size="small">{{ statusLabel }}</el-tag>
        <SettlementBadge :task-id="taskId" style="margin-left: 8px;" />
      </div>

      <span
        v-if="elapsedText"
        class="elapsed"
        :title="startedAtMs ? '起算时间：' + startedAtText : ''"
      >已耗时 {{ elapsedText }}</span>

      <div class="actions">
        <el-button
          v-if="showCancelButton"
          type="danger"
          plain
          :loading="cancelling"
          :disabled="!canCancel"
          :title="isSaving ? '任务正在保存，无法取消' : ''"
          @click="handleCancel"
        >
          取消任务
        </el-button>
        <el-dropdown
          v-if="resultAccess.available"
          trigger="click"
          @command="handleDownload"
        >
          <el-button type="primary" :loading="reportDownloading">
            下载报告
            <el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="markdown">Markdown</el-dropdown-item>
              <el-dropdown-item command="docx">Word 文档</el-dropdown-item>
              <el-dropdown-item command="pdf">PDF</el-dropdown-item>
              <el-dropdown-item command="json" divided>JSON (原始数据)</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button
          v-if="taskStatus === 'cancelled'"
          type="primary"
          plain
          @click="restartAnalysis"
        >
          重新发起分析
        </el-button>
      </div>
    </div>

    <!-- 错误 / 取消提示 -->
    <el-alert
      v-if="taskStatus === 'failed'"
      type="error"
      :title="errorMessage || '分析过程中发生错误'"
      :closable="false"
      show-icon
      class="task-alert"
    />
    <el-alert
      v-else-if="taskStatus === 'cancelled'"
      type="info"
      title="任务已取消"
      :closable="false"
      show-icon
      class="task-alert"
    />

    <!-- WS 断连提示（live 且曾连上后断开；进度由 5s 轮询兜底） -->
    <el-alert
      v-if="wsDisconnected"
      type="warning"
      title="连接中断，重连中…"
      :closable="false"
      show-icon
      class="task-alert ws-alert"
    />

    <!-- 加载失败 -->
    <el-alert
      v-if="loadError"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
      class="task-alert"
    >
      <el-button size="small" :loading="loading" :disabled="loading" @click="init">重试</el-button>
    </el-alert>

    <!-- 三区主体 -->
    <el-container v-if="!loadError" v-loading="loading" class="task-body">
      <el-aside width="280px" class="task-aside">
        <TaskDetailSidebar :overview="overview" :loading="loading" />
      </el-aside>

      <el-main class="task-main">
        <!-- 阶段化进度 -->
        <el-card shadow="never" class="progress-card">
          <div class="progress-head">
            <span class="step-name">{{ displayStepName }}</span>
            <span class="progress-percent">{{ displayPercentage === null ? '—' : displayPercentage + '%' }}</span>
          </div>
          <el-progress
            :percentage="displayPercentage ?? 0"
            :status="progressStatus"
            :stroke-width="10"
            :show-text="false"
          />
          <div v-if="displayStatusMessage" class="status-message">{{ displayStatusMessage }}</div>
        </el-card>

        <!-- 实时过程 / 实时报告 / 分析报告 -->
        <el-card shadow="never" class="tabs-card">
          <el-tabs v-model="activeTab">
            <el-tab-pane label="实时过程" name="process">
              <!-- live：store 已由 loadLatestAndConnect 启动（WS+历史回填），不传 taskId 避免面板重复 start -->
              <ProcessPanel v-if="isActive" />
              <!-- 终态：store 已由 loadReplay 填充，事件定格展示 -->
              <ProcessPanel v-else replay />
            </el-tab-pane>
            <el-tab-pane label="实时报告" name="live_report" lazy>
              <!-- report_ready 事件到达即出现内容：智能体完成的报告实时可看 -->
              <LiveReportPanel />
            </el-tab-pane>
            <!-- 失败和取消仍有过程事件，只有完成的任务可读取最终报告。 -->
            <el-tab-pane v-if="resultAccess.available" label="分析报告" name="report">
              <TaskReportPanel
                :key="taskId"
                ref="reportPanelRef"
                :task-id="taskId"
                :visible="activeTab === 'report'"
                :status="taskStatus"
                @restart="restartAnalysis"
              />
            </el-tab-pane>
          </el-tabs>
        </el-card>
      </el-main>
    </el-container>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown } from '@element-plus/icons-vue'
import { analysisApi, type TaskOverview, type TaskStatusData } from '@/api/analysis'
import TaskDetailSidebar from '@/components/Analysis/TaskDetailSidebar.vue'
import ProcessPanel from '@/components/Analysis/ProcessPanel.vue'
import LiveReportPanel from '@/components/Analysis/LiveReportPanel.vue'
import TaskReportPanel from '@/components/Analysis/TaskReportPanel.vue'
import SettlementBadge from '@/components/Settlement/SettlementBadge.vue'
import { useAnalysisProcessStore } from '@/stores/analysisProcess'
import { isTerminalStatus, mergeTerminalTask, taskResultAccess, type TaskDetailTab } from '@/utils/taskResultAccess'

const processStore = useAnalysisProcessStore()

const route = useRoute()
const router = useRouter()
const taskId = computed(() => String(route.params.taskId ?? ''))

const overview = ref<TaskOverview | null>(null)
const loading = ref(true)
const loadError = ref('')
const taskStatus = ref('')
const activeTab = ref<TaskDetailTab>('process')
const errorMessage = ref('')

// 进度（来自 getTaskStatus / 概览；缺失字段时为 null 表示未知）
const progressPercentage = ref<number | null>(null)
const currentStepName = ref('')
const currentStepRaw = ref('')
const statusMessage = ref('')

// 轮询与计时
let pollTimer: ReturnType<typeof setInterval> | null = null
let tickTimer: ReturnType<typeof setInterval> | null = null
let pollSeq = 0
let detailSeq = 0

const cancelling = ref(false)
const nowMs = ref(Date.now())
const serverElapsedSeconds = ref<number | null>(null)
const serverElapsedAtMs = ref(0)

const WAITING_STATUSES = ['pending', 'queued']
const CANCELLABLE_STATUSES = ['pending', 'queued', 'processing', 'running']

const STATUS_META: Record<string, { label: string; tag: 'success' | 'danger' | 'info' | 'warning' | 'primary' }> = {
  pending: { label: '等待中', tag: 'warning' },
  queued: { label: '排队中', tag: 'info' },
  processing: { label: '执行中', tag: 'warning' },
  running: { label: '执行中', tag: 'primary' },
  completed: { label: '已完成', tag: 'success' },
  failed: { label: '失败', tag: 'danger' },
  cancelled: { label: '已取消', tag: 'info' },
  unknown: { label: '状态确认中', tag: 'info' },
}
const RAW_STATUS_ALIAS: Record<string, string> = {
  canceled: 'cancelled',
}

function normalizeStatus(raw: unknown): string {
  const key = String(raw ?? '').trim().toLowerCase()
  if (!key) return ''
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

const isActive = computed(() => !!taskStatus.value && !isTerminalStatus(taskStatus.value))
const resultAccess = computed(() =>
  taskResultAccess(taskStatus.value, activeTab.value, normalizeStatus(overview.value?.task.status))
)
const isSaving = computed(
  () => isActive.value && (currentStepRaw.value === 'saving' || normalizeStepKey(currentStepName.value) === 'saving')
)
const showCancelButton = computed(() => CANCELLABLE_STATUSES.includes(taskStatus.value))
const canCancel = computed(() => showCancelButton.value && !isSaving.value && !cancelling.value)
const statusLabel = computed(() =>
  isSaving.value ? '保存中' : STATUS_META[taskStatus.value]?.label ?? (taskStatus.value ? '状态确认中' : '未知')
)
const statusTagType = computed(() =>
  isSaving.value ? 'warning' : STATUS_META[taskStatus.value]?.tag ?? 'warning'
)

const symbolText = computed(() => overview.value?.task.symbol || taskId.value)
const stockName = computed(() => overview.value?.stock_info?.name || '')

// WS 断连提示：仅 live 模式且"曾连上后断开"时显示（避免首连阶段闪现），进度由 5s 轮询兜底
const wsEverConnected = ref(false)
watch(() => processStore.connected, (c) => {
  if (c) wsEverConnected.value = true
})
watch(() => processStore.mode, () => {
  // 切换模式（如 stop 后 idle）重置，避免下次 live 复用旧标记
  if (processStore.mode !== 'live') wsEverConnected.value = false
})
const wsDisconnected = computed(() =>
  processStore.mode === 'live' && wsEverConnected.value && !processStore.connected)

function parseTs(v?: string | null): number | null {
  if (!v) return null
  // 兼容 "YYYY-MM-DD HH:mm:ss"（空格分隔无时区）：统一成 ISO 的 "T" 分隔，规避各浏览器 Date.parse 差异
  const t = Date.parse(v.replace(' ', 'T'))
  return Number.isNaN(t) ? null : t
}
const startedAtMs = computed(() => parseTs(overview.value?.task.started_at))
const completedAtMs = computed(() => parseTs(overview.value?.task.completed_at))
const startedAtText = computed(() =>
  startedAtMs.value ? new Date(startedAtMs.value).toLocaleString() : '未开始'
)

function formatDuration(totalSeconds: number): string {
  const sec = Math.max(0, Math.floor(totalSeconds))
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = sec % 60
  const mm = String(m).padStart(2, '0')
  const ss = String(s).padStart(2, '0')
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}

const elapsedText = computed(() => {
  const status = taskStatus.value
  // 等待与未知状态不计执行耗时；终态没有可信时间/时长时也不占位
  if (!status || WAITING_STATUSES.includes(status) || status === 'unknown') return ''
  if (isTerminalStatus(status)) {
    if (serverElapsedSeconds.value !== null) return formatDuration(serverElapsedSeconds.value)
    if (startedAtMs.value === null || completedAtMs.value === null) return ''
    return formatDuration((completedAtMs.value - startedAtMs.value) / 1000)
  }
  if (!CANCELLABLE_STATUSES.includes(status)) return ''
  if (startedAtMs.value !== null) return formatDuration((nowMs.value - startedAtMs.value) / 1000)
  if (serverElapsedSeconds.value !== null) {
    return formatDuration(serverElapsedSeconds.value + (nowMs.value - serverElapsedAtMs.value) / 1000)
  }
  return ''
})

const progressStatus = computed(() => {
  if (taskStatus.value === 'completed') return 'success'
  if (taskStatus.value === 'failed') return 'exception'
  return undefined
})
const defaultStepName = computed(() => {
  switch (taskStatus.value) {
    case 'completed':
      return '分析完成'
    case 'failed':
      return '分析失败'
    case 'cancelled':
      return '任务已取消'
    case 'processing':
    case 'running':
      return '执行中…'
    case 'pending':
    case 'queued':
      return '等待任务启动…'
    default:
      return '状态确认中…'
  }
})

function parseProgressPercentage(value: unknown): number | null {
  if (typeof value !== 'number' && !(typeof value === 'string' && value.trim())) return null
  const pct = Number(value)
  return Number.isFinite(pct) ? Math.min(100, Math.max(0, pct)) : null
}

// 首屏与轮询共用状态接口解析：显式 0 是真实进度，缺失或非法值为未知
function readProgressPercentage(
  data: Pick<TaskStatusData, 'progress_percentage' | 'progress'>,
): number | null {
  return parseProgressPercentage(data.progress_percentage ?? data.progress)
}

// 实时进度：仅执行中参考 WS 进度；保存中与终态以持久状态接口为准
const displayPercentage = computed<number | null>(() => {
  if (taskStatus.value === 'completed') return 100
  const wsPercent = processStore.taskId === taskId.value ? processStore.progressInfo?.percent : undefined
  if (
    isActive.value &&
    !isSaving.value &&
    typeof wsPercent === 'number' &&
    Number.isFinite(wsPercent) &&
    wsPercent >= 0
  ) {
    return Math.min(100, Math.max(progressPercentage.value ?? 0, wsPercent))
  }
  return progressPercentage.value
})
const displayStepName = computed(() => {
  if (isSaving.value) return '保存中'
  const wsStep = isActive.value && processStore.taskId === taskId.value
    ? readableText(processStore.progressInfo?.stepText)
    : ''
  if (wsStep) return wsStep
  const stepName = readableText(currentStepName.value)
  if (stepName) return stepName
  const msg = readableText(statusMessage.value)
  if (msg) return msg
  return defaultStepName.value
})
const displayStatusMessage = computed(() => {
  const msg = readableText(statusMessage.value)
  return msg && msg !== displayStepName.value ? msg : ''
})

function stopTimers() {
  // 递增序号使在途的 getTaskStatus 回包作废，防止取消/切换后旧响应把状态翻回 processing
  pollSeq++
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (tickTimer) {
    clearInterval(tickTimer)
    tickTimer = null
  }
}

function startTick() {
  if (tickTimer) return
  tickTimer = setInterval(() => {
    nowMs.value = Date.now()
  }, 1000)
}

function resetState() {
  overview.value = null
  loadError.value = ''
  taskStatus.value = ''
  activeTab.value = 'process'
  errorMessage.value = ''
  progressPercentage.value = null
  currentStepName.value = ''
  currentStepRaw.value = ''
  statusMessage.value = ''
  serverElapsedSeconds.value = null
  serverElapsedAtMs.value = 0
  cancelling.value = false
  nowMs.value = Date.now()
}

async function loadOverview(seq: number) {
  loadError.value = ''
  loading.value = true
  try {
    const res = await analysisApi.getTaskOverview(taskId.value)
    if (seq !== detailSeq) return
    overview.value = res.data
    if (res.data?.task) {
      applyStatus(res.data.task, { stopOnTerminal: false })
    }
  } catch (e: unknown) {
    if (seq !== detailSeq) return
    const msg = e instanceof Error ? e.message : String(e)
    loadError.value = `任务信息加载失败：${msg}`
  } finally {
    if (seq === detailSeq) loading.value = false
  }
}

/** 只补充同一任务结束时的执行档案。保留已有错误提示、事件和所选过程标签。 */
async function refreshFinalOverview(seq: number, id: string, status: string) {
  try {
    const res = await analysisApi.getTaskOverview(id)
    if (seq !== detailSeq || id !== taskId.value || status !== taskStatus.value) return
    const current = overview.value
    const latest = res.data?.task
    if (!current || current.task.task_id !== id || !latest) return
    current.task = mergeTerminalTask(current.task, { ...latest, status: normalizeStatus(latest.status) }, status)
  } catch {
    // 首屏概览已可用，补读失败不应触发整页加载失败或清空实时过程。
  }
}

function showTerminalView() {
  const { terminalTab, refreshOverview } = resultAccess.value
  activeTab.value = terminalTab
  if (refreshOverview) void refreshFinalOverview(detailSeq, taskId.value, taskStatus.value)
}

function settle() {
  stopTimers()
  processStore.stop()
  showTerminalView()
}

function applyStatus(data: TaskStatusData, options: { stopOnTerminal?: boolean } = {}) {
  const status = normalizeStatus(data.status)
  if (!status) return
  // 终态优先：已有终态时忽略迟到的运行中响应
  if (isTerminalStatus(taskStatus.value) && !isTerminalStatus(status)) return
  taskStatus.value = status
  progressPercentage.value = readProgressPercentage(data)
  currentStepName.value = typeof data.current_step_name === 'string' ? data.current_step_name : ''
  currentStepRaw.value = normalizeStepKey(data.current_step) || normalizeStepKey(data.current_step_name)
  statusMessage.value = typeof data.message === 'string' ? data.message : ''
  if (
    typeof data.elapsed_time === 'number' &&
    Number.isFinite(data.elapsed_time) &&
    data.elapsed_time >= 0
  ) {
    serverElapsedSeconds.value = data.elapsed_time
    serverElapsedAtMs.value = Date.now()
  } else {
    serverElapsedSeconds.value = null
    serverElapsedAtMs.value = 0
  }
  if (status === 'completed') {
    progressPercentage.value = 100
    errorMessage.value = ''
  } else if (status === 'failed') {
    errorMessage.value = readableText(data.error_message) || errorMessage.value || readableText(data.message)
  } else {
    errorMessage.value = ''
  }
  if (isTerminalStatus(status) && options.stopOnTerminal !== false) settle()
}

// 单次状态拉取：请求序号与页面代次双重校验，丢弃过期响应
async function fetchStatus(seq: number, stopOnTerminal = true): Promise<boolean> {
  if (seq !== detailSeq) return false
  const reqSeq = ++pollSeq
  try {
    const res = await analysisApi.getTaskStatus(taskId.value)
    if (seq !== detailSeq || reqSeq !== pollSeq) return false
    const data = res.data
    if (!data?.status) return false
    applyStatus(data, { stopOnTerminal })
    return true
  } catch {
    return false
  }
}

function startPolling(seq: number) {
  if (pollTimer || seq !== detailSeq) return
  pollTimer = setInterval(() => {
    if (seq === detailSeq) void fetchStatus(seq)
  }, 5000)
}

function needsInitialStatus(task: TaskOverview['task'] | undefined): boolean {
  return !task || readProgressPercentage(task) === null
}

async function init() {
  const seq = ++detailSeq
  stopTimers()
  processStore.stop()
  resetState()
  if (!taskId.value) {
    loadError.value = '任务不存在'
    loading.value = false
    return
  }
  await loadOverview(seq)
  if (seq !== detailSeq || loadError.value) return
  // 旧服务未返回概览进度字段时立即查一次状态，不等首个 5 秒轮询
  if (needsInitialStatus(overview.value?.task)) {
    await fetchStatus(seq, false)
    if (seq !== detailSeq || loadError.value) return
  }
  if (isActive.value) {
    startTick()
    startPolling(seq)
    // running 主入口：连 WS + desc 首拉回填历史（不阻塞首屏，面板渲染 store 响应式更新）
    void processStore.loadLatestAndConnect(taskId.value)
  } else {
    // 终态（completed/failed/cancelled）：纯回放，事件定格展示
    void processStore.loadReplay(taskId.value)
    showTerminalView()
  }
}

function goBack() {
  router.back()
}

async function handleCancel() {
  if (cancelling.value || !canCancel.value) return
  const seq = detailSeq
  const id = taskId.value
  if (!id) return
  cancelling.value = true
  try {
    await ElMessageBox.confirm(
      '确定取消该分析任务？取消只中止后续步骤，已经发出的外部请求可能仍会计费。',
      '取消任务',
      {
        type: 'warning',
        confirmButtonText: '确定取消',
        cancelButtonText: '再想想',
      }
    )
  } catch {
    if (seq === detailSeq && id === taskId.value) cancelling.value = false
    return // 用户放弃，不发送请求
  }
  if (seq !== detailSeq || id !== taskId.value) return
  try {
    const res = await analysisApi.cancelTask(id)
    if (seq !== detailSeq || id !== taskId.value) return
    if (res.success) {
      // 不按成功响应直接改本地状态，以 GET 状态接口为准
      const refreshed = await fetchStatus(seq)
      if (seq !== detailSeq || id !== taskId.value) return
      if (!refreshed) {
        ElMessage.info('取消请求已提交，状态刷新失败，请稍后查看')
      } else if (taskStatus.value === 'cancelled') {
        ElMessage.success('任务已取消')
      } else {
        ElMessage.info('取消请求已提交，当前状态待确认')
      }
    } else {
      ElMessage.error(res.message || '取消失败，请重试')
    }
  } catch (e: unknown) {
    if (seq !== detailSeq || id !== taskId.value) return
    if (errorStatus(e) === 409) {
      // 竞态冲突：刷新最新状态；其他错误提示由请求拦截器统一展示
      await fetchStatus(seq)
    }
  } finally {
    if (seq === detailSeq && id === taskId.value) cancelling.value = false
  }
}

function restartAnalysis() {
  router.push('/analysis/single')
}

// 报告下载：委托报告面板（失败提示含后端 message，如 pandoc 缺失）
const reportPanelRef = ref<InstanceType<typeof TaskReportPanel> | null>(null)
const reportDownloadingCount = ref(0)
const reportDownloading = computed(() => reportDownloadingCount.value > 0)
function handleDownload(format: string) {
  if (!resultAccess.value.available || !reportPanelRef.value) {
    ElMessage.error('报告尚未生成，无法下载')
    return
  }
  reportDownloadingCount.value++
  void Promise.resolve(reportPanelRef.value.download(format)).finally(() => {
    reportDownloadingCount.value--
  })
}

onMounted(() => {
  void init()
})

watch(taskId, (val, old) => {
  if (val && val !== old) void init()
})

onBeforeUnmount(() => {
  detailSeq += 1
  stopTimers()
  processStore.stop()
})
</script>

<style scoped>
.task-detail {
  padding: 16px;
  height: 100%;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
}

/* ── 顶栏 ── */
.task-header {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.back-btn {
  padding: 4px 8px;
}

.task-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.symbol {
  font-size: 18px;
  font-weight: 700;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stock-name {
  color: var(--el-text-color-secondary);
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-skeleton {
  width: 48px;
  height: 22px;
}

.elapsed {
  color: var(--el-text-color-secondary);
  font-variant-numeric: tabular-nums;
}

/* 操作组统一右对齐、等高 */
.actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

.actions .el-button {
  height: 32px;
  margin: 0;
}

.task-alert {
  margin-top: 12px;
}

/* ── 主体 ── */
.task-body {
  flex: 1;
  min-height: 0;
  margin-top: 12px;
}

.task-aside {
  min-height: 0;
  overflow-y: auto;
}

.task-main {
  padding: 0 0 0 12px;
  min-height: 0;
  overflow-y: auto;
}

.progress-card {
  margin-bottom: 12px;
}

.progress-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  gap: 12px;
}

.step-name {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.progress-percent {
  color: var(--el-text-color-secondary);
  font-variant-numeric: tabular-nums;
}

.status-message {
  margin-top: 8px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  word-break: break-all;
}

.tabs-card {
  min-height: 240px;
}

.tab-placeholder {
  padding: 32px 0;
  text-align: center;
  color: var(--el-text-color-placeholder);
}

/* ── 窄屏：<1200px 左栏折叠为顶部摘要 ── */
@media (max-width: 1199px) {
  .task-body {
    flex-direction: column;
  }

  .task-aside {
    width: 100% !important;
    overflow: visible;
  }

  /* 侧栏两卡片并排成摘要行 */
  .task-aside :deep(.task-sidebar) {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 12px;
  }

  .task-aside :deep(.sidebar-card) {
    margin-bottom: 0;
  }

  .task-main {
    padding-left: 0;
    margin-top: 12px;
  }
}

@media (max-width: 600px) {
  .task-detail {
    padding: 12px;
  }

  .task-header {
    gap: 8px;
  }

  .task-title {
    flex: 1 1 200px;
    flex-wrap: wrap;
    row-gap: 4px;
  }

  .symbol,
  .stock-name {
    max-width: 100%;
  }

  .actions {
    margin-left: 0;
    width: 100%;
    flex-wrap: wrap;
  }

  .actions .el-button {
    flex: 1 1 auto;
  }

  .task-aside :deep(.task-sidebar) {
    grid-template-columns: 1fr;
  }

  .status-message {
    overflow-wrap: anywhere;
  }
}
</style>
