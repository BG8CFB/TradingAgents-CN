<template>
  <div class="task-center">
    <div class="page-header">
      <h1 class="page-title">
        <el-icon><List /></el-icon>
        任务中心
      </h1>
      <p class="page-description">统一查看并管理分析任务：进行中 / 已完成 / 失败</p>
    </div>

    <el-card class="tabs-card" shadow="never">
      <el-tabs v-model="activeTab" @tab-click="onTabChange">
        <el-tab-pane label="全部" name="all" />
        <el-tab-pane label="进行中" name="running" />
        <el-tab-pane label="已完成" name="completed" />
        <el-tab-pane label="失败" name="failed" />
      </el-tabs>
    </el-card>

    <!-- 筛选表单 -->
    <el-card class="filter-card" shadow="never">
      <div v-if="isMobile" class="filter-toggle-row">
        <el-button
          class="filter-toggle"
          :aria-expanded="mobileFiltersOpen"
          aria-controls="task-filter-form"
          @click="mobileFiltersOpen = !mobileFiltersOpen"
        >
          <el-icon><Filter /></el-icon>
          <span>筛选</span>
          <span class="filter-count" :class="{ 'has-value': activeFilterCount > 0 }">已选 {{ activeFilterCount }}</span>
          <el-icon class="filter-arrow" :class="{ 'is-open': mobileFiltersOpen }"><ArrowDown /></el-icon>
        </el-button>
      </div>
      <el-form v-show="!isMobile || mobileFiltersOpen" id="task-filter-form" class="filter-form" :inline="true" @submit.prevent>
        <el-form-item label="时间范围">
          <el-date-picker v-model="filters.dateRange" type="daterange" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" format="YYYY-MM-DD" value-format="YYYY-MM-DD" style="width: 260px" />
        </el-form-item>
        <el-form-item label="市场">
          <el-select v-model="filters.market" clearable placeholder="全部" style="width: 120px">
            <el-option label="全部" value="" />
            <el-option label="美股" value="美股" />
            <el-option label="A股" value="A股" />
            <el-option label="港股" value="港股" />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="filters.status" clearable placeholder="全部" style="width: 120px">
            <el-option label="全部" value="" />
            <el-option label="进行中" value="processing" />
            <el-option label="已完成" value="completed" />
            <el-option label="失败" value="failed" />
            <el-option label="已取消" value="cancelled" />
          </el-select>
        </el-form-item>
        <el-form-item label="股票">
          <el-input v-model="filters.stock" placeholder="代码或名称" style="width: 160px" />
        </el-form-item>
        <el-form-item class="filter-actions">
          <el-button type="primary" @click="applyFilters" :loading="loading">查询</el-button>
          <el-button @click="resetFilters">重置</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 统计（均基于当前页数据，与全局总数分开标注） -->
    <section class="stats-panel" aria-label="当前页任务统计">
      <div class="stats-head">
        <span class="stats-scope">当前页统计</span>
        <span class="stats-total">全局共 {{ total }} 个任务</span>
      </div>
      <div class="stat-grid">
        <div class="stat-item">
          <div class="value">{{ stats.pageTotal }}</div>
          <div class="label">当前页任务</div>
        </div>
        <div class="stat-item">
          <div class="value">{{ stats.completed }}</div>
          <div class="label">当前页已完成</div>
        </div>
        <div class="stat-item">
          <div class="value">{{ stats.failed }}</div>
          <div class="label">当前页失败</div>
        </div>
        <div class="stat-item">
          <div class="value">{{ stats.uniqueStocks }}</div>
          <div class="label">当前页股票数</div>
        </div>
      </div>
    </section>


    <el-card class="list-card" shadow="never">
      <div class="list-header">
        <div class="left">
          <el-input v-model="keyword" class="keyword-input" placeholder="搜索股票代码/名称" clearable />
          <el-button @click="refreshList" :loading="loading">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
        <div class="right">
          <el-button @click="exportSelected" :disabled="selectedRows.length===0">
            <el-icon><Download /></el-icon>
            导出所选
          </el-button>
        </div>
      </div>

      <el-alert v-if="loadError" :title="loadError" type="error" show-icon :closable="false" class="list-error" />

      <el-table :data="filteredList" v-loading="loading" :empty-text="emptyText" style="width: 100%" class="hidden-sm-and-down" @selection-change="onSelectionChange">
        <el-table-column type="selection" width="50" />
        <el-table-column prop="task_id" label="任务ID" width="220" />
        <el-table-column prop="stock_code" label="股票代码" width="120" />
        <el-table-column prop="stock_name" label="股票名称" width="150" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="getStatusType(row)">{{ getStatusText(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="progress" label="进度" width="120">
          <template #default="{ row }">
            <el-progress :percentage="row.progress || 0" :status="getProgressStatus(row)"/>
          </template>
        </el-table-column>
        <el-table-column prop="start_time" label="开始时间" width="180">
          <template #default="{ row }">
            {{ formatTime(row.start_time) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="350" fixed="right">
          <template #default="{ row }">
            <div class="task-actions">
              <el-button link size="small" type="primary" @click="openTaskDetail(row)">任务详情</el-button>
              <el-button v-if="isTaskCompleted(row)" link size="small" @click="openResult(row)">查看结果</el-button>
              <el-button v-if="isTaskCompleted(row)" link size="small" @click="openReport(row)">报告详情</el-button>
              <el-button v-if="isTaskFailed(row)" link size="small" @click="showErrorDetail(row)">查看错误</el-button>
              <el-button v-if="isTaskFailed(row)" link size="small" @click="retryTask(row)">重试</el-button>
              <el-button v-if="canInterruptTask(row)" link size="small" :loading="isActionLoading(row.task_id, 'cancel')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'cancel')">取消任务</el-button>
              <el-button v-if="canInterruptTask(row)" link size="small" :loading="isActionLoading(row.task_id, 'fail')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'fail')">标记失败</el-button>
              <el-button v-if="canDeleteTask(row)" link size="small" style="color: var(--el-color-danger);" :loading="isActionLoading(row.task_id, 'delete')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'delete')">删除</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <!-- 移动端卡片列表（与上表同数据同操作） -->
      <MobileTable
        v-model:selection="mobileSelection"
        v-loading="loading"
        class="hidden-md-and-up"
        :rows="filteredList"
        :columns="mobileColumns"
        row-key="task_id"
        head-prop="stock_code"
        head-right-prop="status"
        clickable
        @row-click="(row: any) => openTaskDetail(row)"
      >
        <template #headRight="{ row }">
          <el-tag :type="getStatusType(row)" size="small">{{ getStatusText(row) }}</el-tag>
        </template>
        <template #actions="{ row }">
          <div class="task-actions mobile-task-actions">
            <el-button link size="small" type="primary" @click="openTaskDetail(row)">详情</el-button>
            <el-button v-if="isTaskCompleted(row)" link size="small" @click="openResult(row)">结果</el-button>
            <el-button v-if="isTaskCompleted(row)" link size="small" @click="openReport(row)">报告</el-button>
            <el-button v-if="isTaskFailed(row)" link size="small" @click="showErrorDetail(row)">查看错误</el-button>
            <el-button v-if="isTaskFailed(row)" link size="small" @click="retryTask(row)">重试</el-button>
            <el-button v-if="canInterruptTask(row)" link size="small" :loading="isActionLoading(row.task_id, 'cancel')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'cancel')">取消</el-button>
            <el-button v-if="canInterruptTask(row)" link size="small" :loading="isActionLoading(row.task_id, 'fail')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'fail')">标记失败</el-button>
            <el-button v-if="canDeleteTask(row)" link size="small" style="color: var(--el-color-danger);" :loading="isActionLoading(row.task_id, 'delete')" :disabled="isTaskBusy(row.task_id)" @click="runTaskAction(row, 'delete')">删除</el-button>
          </div>
        </template>
      </MobileTable>

      <div class="pagination-wrapper">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="handleSizeChange"
          @current-change="handleCurrentChange"
        />
      </div>
    </el-card>

    <!-- 结果弹窗组件化 -->
    <TaskResultDialog
      v-model="resultVisible"
      :result="currentResult"
      @close="resultVisible=false"
      @view-report="currentRow && openReport(currentRow)"
    />

  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { List, Refresh, Download, Filter, ArrowDown } from '@element-plus/icons-vue'
import { useWindowSize } from '@vueuse/core'
import { analysisApi, type AnalysisTask } from '@/api/analysis'
import TaskResultDialog from '@/components/Global/TaskResultDialog.vue'
import MobileTable from '@/components/Global/MobileTable.vue'
import { formatDateTime } from '@/utils/datetime'

type TaskState = 'waiting' | 'running' | 'saving' | 'completed' | 'failed' | 'cancelled' | 'unknown'
type TaskAction = 'cancel' | 'fail' | 'delete'
type TagType = 'success' | 'info' | 'warning' | 'danger'
type ProgressStatus = 'success' | 'exception' | 'warning' | undefined

const TERMINAL_STATES: ReadonlySet<TaskState> = new Set(['completed', 'failed', 'cancelled'])
const STATUS_META: Record<TaskState, { text: string; type: TagType }> = {
  waiting: { text: '等待中', type: 'info' },
  running: { text: '运行中', type: 'warning' },
  saving: { text: '保存中', type: 'warning' },
  completed: { text: '已完成', type: 'success' },
  failed: { text: '失败', type: 'danger' },
  cancelled: { text: '已取消', type: 'info' },
  unknown: { text: '未知状态', type: 'info' }
}

const route = useRoute()
const router = useRouter()

const activeTab = ref<'all'|'running'|'completed'|'failed'>('all')
const loading = ref(false)
const loadError = ref('')
const keyword = ref('')
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)
const list = ref<AnalysisTask[]>([])
const selectedRows = ref<AnalysisTask[]>([])
const pendingActions = ref<Partial<Record<string, TaskAction>>>({})
// 移动端卡片列表的选中集（与桌面表格 selection 对应，导出用）
const mobileSelection = ref<any[]>([])
// 移动卡片列定义（与桌面表格列对应；task_id 进副标题行避免占宽）
const mobileColumns = [
  { prop: 'task_id', label: '任务ID' },
  { prop: 'stock_code', label: '代码', skip: true },
  { prop: 'stock_name', label: '名称' },
  { prop: 'status', label: '状态', skip: true },
  {
    prop: 'progress', label: '进度',
    formatter: (row: any) => `${Number(row.progress ?? 0)}%`
  },
  {
    prop: 'start_time', label: '开始时间',
    formatter: (row: AnalysisTask) => formatTime(row.start_time || '')
  }
]
// 筛选与统计
const filters = ref<{ dateRange: string[]; market: string; status: string; stock: string }>({
  dateRange: [], market: '', status: '', stock: ''
})
const stats = ref({ pageTotal: 0, completed: 0, failed: 0, uniqueStocks: 0 })
const { width: windowWidth } = useWindowSize()
const isMobile = computed(() => windowWidth.value < 768)
const mobileFiltersOpen = ref(false)
const activeFilterCount = computed(() => {
  const { dateRange, market, status, stock } = filters.value
  let count = 0
  if (dateRange && dateRange.length === 2) count += 1
  if (market) count += 1
  if (status) count += 1
  if (stock.trim()) count += 1
  return count
})

/** 列表空态文案：加载中与加载失败时不显示「暂无任务」 */
const emptyText = computed(() => {
  if (loading.value) return '加载中...'
  if (loadError.value) return '加载失败'
  return '暂无任务'
})

/** 合并后端状态与保存阶段，统一驱动桌面表格和手机卡片 */
const getTaskState = (row: AnalysisTask): TaskState => {
  const rawStatus = String(row.status ?? '').trim().toLowerCase()
  const status = rawStatus === 'canceled' ? 'cancelled' : rawStatus
  if (status === 'completed') return 'completed'
  if (status === 'failed') return 'failed'
  if (status === 'cancelled') return 'cancelled'
  if (String(row.current_step ?? '').trim().toLowerCase() === 'saving') return 'saving'
  if (status === 'pending' || status === 'queued') return 'waiting'
  if (status === 'running' || status === 'processing') return 'running'
  return 'unknown'
}

const getStatusMeta = (row: AnalysisTask) => STATUS_META[getTaskState(row)]
const getStatusType = (row: AnalysisTask): TagType => getStatusMeta(row).type
const getStatusText = (row: AnalysisTask): string => {
  const state = getTaskState(row)
  return state === 'unknown' ? (row.status || STATUS_META.unknown.text) : STATUS_META[state].text
}
const getProgressStatus = (row: AnalysisTask): ProgressStatus => {
  const state = getTaskState(row)
  if (state === 'failed') return 'exception'
  if (state === 'completed') return 'success'
  if (state === 'saving') return 'warning'
  return undefined
}
const isTaskCompleted = (row: AnalysisTask): boolean => getTaskState(row) === 'completed'
const isTaskFailed = (row: AnalysisTask): boolean => getTaskState(row) === 'failed'
const canInterruptTask = (row: AnalysisTask): boolean => {
  const state = getTaskState(row)
  return state === 'waiting' || state === 'running'
}
const canDeleteTask = (row: AnalysisTask): boolean => TERMINAL_STATES.has(getTaskState(row))

const isTaskBusy = (taskId?: string): boolean => Boolean(taskId && pendingActions.value[taskId])
const isActionLoading = (taskId: string | undefined, action: TaskAction): boolean =>
  Boolean(taskId && pendingActions.value[taskId] === action)
const beginTaskAction = (taskId: string, action: TaskAction): boolean => {
  if (pendingActions.value[taskId]) return false
  pendingActions.value = { ...pendingActions.value, [taskId]: action }
  return true
}
const finishTaskAction = (taskId: string): void => {
  const next = { ...pendingActions.value }
  delete next[taskId]
  pendingActions.value = next
}
const getErrorStatus = (error: unknown): number | undefined => {
  if (!error || typeof error !== 'object') return undefined
  const candidate = error as { response?: { status?: number }; status?: number }
  return candidate.response?.status ?? candidate.status
}
const taskLabel = (row: AnalysisTask): string =>
  row.stock_name || row.stock_code || row.symbol || row.stock_symbol || row.task_id

// 任务进度更新走 5s 轮询（setupPolling），不再为每个运行中任务建 WebSocket 连接
let timer: ReturnType<typeof setInterval> | null = null

const setupPolling = () => {
  if (timer !== null) {
    clearInterval(timer)
    timer = null
  }
  // 定期刷新列表（每 5 秒）
  if (activeTab.value === 'running') {
    timer = setInterval(() => loadList(), 5000)
  }
}

const statusParam = computed(() => {
  if (activeTab.value === 'all') return undefined
  if (activeTab.value === 'running') return 'processing'
  return activeTab.value
})

const loadList = async () => {
  loading.value = true
  loadError.value = ''
  try {
    const params: Record<string, string | number | undefined> = {
      page: currentPage.value,
      page_size: pageSize.value,
      status: filters.value.status || statusParam.value,
      stock_code: filters.value.stock || undefined
    }
    if (filters.value.market) params.market_type = filters.value.market
    if (filters.value.dateRange && filters.value.dateRange.length === 2) {
      params.start_date = filters.value.dateRange[0]
      params.end_date = filters.value.dateRange[1]
    }

    const res = await analysisApi.getHistory(params)
    const body = res?.data ?? { tasks: [], total: 0 }
    const tasks: AnalysisTask[] = body.tasks || []
    total.value = body.total ?? tasks.length

    list.value = tasks

    // 统计：全部基于当前页数据，与分页 total（全局总数）分离，避免口径混用
    const completed = tasks.filter((x: AnalysisTask) => x.status === 'completed').length
    const failed = tasks.filter((x: AnalysisTask) => x.status === 'failed').length
    const uniqueStocks = new Set(tasks.map((x: AnalysisTask) => x.stock_code || x.stock_symbol)).size
    stats.value = { pageTotal: tasks.length, completed, failed, uniqueStocks }
  } catch (e: unknown) {
    const message = (e as Error)?.message || '加载失败'
    loadError.value = `任务列表加载失败：${message}`
    ElMessage.error(message)
  } finally {
    loading.value = false
  }
}

// 查询/重置
const applyFilters = () => { currentPage.value = 1; loadList() }
const resetFilters = () => { filters.value = { dateRange: [], market: '', status: '', stock: '' }; currentPage.value = 1; loadList() }

// 报告详情：跳转完整报告页（ReportDetail，含关键点位/分析概览等结构化展示）

const filteredList = computed(() => {
  let arr = list.value
  if (keyword.value) {
    const k = keyword.value.toLowerCase()
    arr = arr.filter((x:any) => (x.stock_code||'').toLowerCase().includes(k) || (x.stock_name||'').toLowerCase().includes(k) || (x.task_id||'').toLowerCase().includes(k))
  }
  return arr
})

const handleSizeChange = (size:number) => { pageSize.value = size; currentPage.value = 1; loadList() }
const handleCurrentChange = (page:number) => { currentPage.value = page; loadList() }
const onTabChange = () => {
  // 使用 nextTick 确保 activeTab 的值已经更新
  nextTick(() => {
    currentPage.value = 1
    loadList()
    setupPolling()
  })
}
const refreshList = () => loadList()
const onSelectionChange = (rows: AnalysisTask[]) => { selectedRows.value = rows }

// 结果与报告
const resultVisible = ref(false)
const currentResult = ref<Record<string, unknown> | null>(null)
const currentRow = ref<AnalysisTask | null>(null)

const openResult = async (row: AnalysisTask) => {
  currentRow.value = row
  try {
    const res = await analysisApi.getTaskResult(row.task_id)
    const body = res?.data ?? {}
    currentResult.value = body
    resultVisible.value = true
  } catch {
    ElMessage.error('获取结果失败')
  }
}

/** 跳转完整报告详情页 */
const openReport = (row: AnalysisTask): void => {
  const id = row?.task_id
  if (!id) { ElMessage.warning('未找到报告ID'); return }
  currentRow.value = row
  router.push({ name: 'ReportDetail', params: { id } })
}

/** 跳转分析任务详情页（实时过程/报告/配置，全状态可进，二次进入入口） */
const openTaskDetail = (row: AnalysisTask): void => {
  const id = row?.task_id
  if (!id) { ElMessage.warning('未找到任务ID'); return }
  currentRow.value = row
  router.push({ name: 'AnalysisTaskDetail', params: { taskId: id } })
}

const retryTask = async (row: AnalysisTask) => {
  const id = row?.task_id
  if (!id) { ElMessage.warning('未找到任务ID'); return }
  try {
    const res = await analysisApi.retryTask(id)
    const newTaskId = res?.data?.task_id
    ElMessage.success(newTaskId ? '已创建重试任务' : '已提交重试')
    await loadList()
    if (newTaskId) router.push({ name: 'AnalysisTaskDetail', params: { taskId: newTaskId } })
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '重试失败')
  }
}

// 显示错误详情
const showErrorDetail = async (row: AnalysisTask) => {
  try {
    const taskId = row.task_id
    if (!taskId) {
      ElMessage.error('任务ID不存在')
      return
    }

    // 获取任务详情
    const res = await analysisApi.getTaskStatus(taskId)
    const task = res?.data ?? row

    const errorMessage = task.error_message || '未知错误'

    // 使用 ElMessageBox 显示错误详情
    await ElMessageBox.alert(
      errorMessage,
      '错误详情',
      {
        confirmButtonText: '确定',
        type: 'error',
        dangerouslyUseHTMLString: true,
        customStyle: {
          width: '600px'
        },
        // 使用 HTML 格式化显示：先转义 HTML 特殊字符防 XSS，再替换换行
        message: errorMessage
          .replace(/&/g, '&amp;')
          .replace(/</g, '&lt;')
          .replace(/>/g, '&gt;')
          .replace(/"/g, '&quot;')
          .replace(/'/g, '&#39;')
          .replace(/\n/g, '<br>')
      }
    )
  } catch (e: unknown) {
    if (e !== 'cancel' && e !== 'close') {
      ElMessage.error((e as Error)?.message || '获取错误详情失败')
    }
  }
}

/** 操作期间按任务锁定按钮。取消确认不发请求，提交或状态冲突后重新读取持久状态。 */
const runTaskAction = async (row: AnalysisTask, action: TaskAction) => {
  const id = row.task_id
  if (!id) { ElMessage.warning('未找到任务 ID'); return }
  const allowed = action === 'delete' ? canDeleteTask(row) : canInterruptTask(row)
  if (!allowed || !beginTaskAction(id, action)) return

  const label = taskLabel(row)
  const options = {
    cancel: {
      title: '取消任务', confirm: '确定取消', submit: analysisApi.cancelTask,
      message: `确定取消 ${label} 的分析任务？取消只中止后续步骤，已经发出的外部请求仍可能计费。`,
      success: '任务已取消',
    },
    fail: {
      title: '标记失败', confirm: '确定标记', submit: analysisApi.markTaskAsFailed,
      message: `确定将 ${label} 的分析任务标记为失败吗？`, success: '任务已标记为失败',
    },
    delete: {
      title: '删除任务', confirm: '确定删除', submit: analysisApi.deleteTask,
      message: `确定删除 ${label} 的分析任务吗？此操作不可恢复。`, success: '任务已删除',
    },
  }[action]
  try {
    try {
      await ElMessageBox.confirm(options.message, options.title, {
        confirmButtonText: options.confirm, cancelButtonText: '再想想',
        type: action === 'delete' ? 'error' : 'warning',
      })
    } catch {
      return
    }
    const result = await options.submit(id)
    if (!result?.success) {
      ElMessage.error(result?.message || `${options.title}未完成，请重试`)
      return
    }
    await loadList()
    const latest = list.value.find(item => item.task_id === id)
    if (action === 'cancel' && (loadError.value || (latest && getTaskState(latest) !== 'cancelled'))) {
      ElMessage.info('取消请求已提交，当前状态待确认')
    } else {
      ElMessage.success(options.success)
    }
  } catch (error: unknown) {
    if (getErrorStatus(error) === 409) {
      await loadList()
      ElMessage.warning('任务状态已变化，请查看最新进度')
    } else {
      ElMessage.error((error as Error)?.message || `${options.title}失败`)
    }
  } finally {
    finishTaskAction(id)
  }
}

// 导出所选任务
const exportSelected = () => {
  try {
    const data = JSON.stringify(selectedRows.value, null, 2)
    const blob = new Blob([data], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `tasks_selected_${Date.now()}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    ElMessage.success('导出成功')
  } catch {
    ElMessage.error('导出失败')
  }
}

onMounted(() => {
  // 根据路由 query 初始化标签页
  const tab = String(route.query?.tab ?? '').toLowerCase()
  const validTabs = ['running', 'completed', 'failed', 'all'] as const
  if ((validTabs as readonly string[]).includes(tab)) {
    activeTab.value = tab as typeof activeTab.value
  }
  loadList(); setupPolling()
})

// 监听路由 query 的 tab 变化，动态切换标签页
watch(() => route.query?.tab, (newVal) => {
  const tab = String(newVal ?? '').toLowerCase()
  const validTabs = ['running', 'completed', 'failed', 'all'] as const
  if ((validTabs as readonly string[]).includes(tab)) {
    activeTab.value = tab as typeof activeTab.value
    currentPage.value = 1
    loadList()
    setupPolling()
  }
})
onUnmounted(() => {
  if (timer !== null) {
    clearInterval(timer)
    timer = null
  }
})

const formatTime = (t:string) => t ? formatDateTime(t) : '-'

</script>

<style scoped lang="scss">
.task-center {
  .page-header { margin-bottom: 24px; }
  .page-title { display:flex; align-items:center; gap:8px; font-size:24px; font-weight:600; margin:0 0 8px 0; }
  .page-description { color: var(--el-text-color-regular); margin:0; }
  .tabs-card { margin-bottom: 16px; }
  .filter-card { max-width: 100%; }
  .filter-toggle-row { display: flex; align-items: center; }
  .filter-toggle { margin-left: 0; justify-content: flex-start; }
  .filter-count {
    margin-left: 6px;
    padding: 0 6px;
    border-radius: 10px;
    font-size: 12px;
    line-height: 18px;
    white-space: nowrap;
    background: var(--el-fill-color);
    color: var(--el-text-color-secondary);
  }
  .filter-count.has-value { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
  .filter-arrow { margin-left: 4px; transition: transform 0.2s ease; }
  .filter-arrow.is-open { transform: rotate(180deg); }
  .filter-form { max-width: 100%; }
  .stats-panel { margin-top: 12px; }
  .stats-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    margin-bottom: 6px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
  .stats-total { color: var(--el-text-color-regular); font-weight: 500; white-space: nowrap; }
  .stat-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
  .stat-item {
    min-width: 0;
    padding: 8px 10px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 6px;
    background: var(--el-fill-color-lighter);
  }
  .stat-item .value { font-size: 20px; line-height: 1.2; font-weight: 600; }
  .stat-item .label {
    margin-top: 2px;
    font-size: 12px;
    line-height: 1.3;
    color: var(--el-text-color-regular);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .list-card { max-width: 100%; }
  .list-header { display:flex; justify-content: space-between; align-items: center; margin-bottom: 12px; gap:8px; }
  .list-header .left { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 0; }
  .list-header .right { display: flex; align-items: center; flex-shrink: 0; }
  .keyword-input { width: 220px; }
  .list-error { margin-bottom: 12px; }
  .task-actions { display:flex; flex-wrap: wrap; align-items: center; gap: 2px 12px; width: 100%; }
  .task-actions :deep(.el-button) { margin-left: 0; }
  .mobile-task-actions { gap: 4px 10px; }
  .pagination-wrapper { display:flex; justify-content:center; margin-top: 16px; }
}

@media (max-width: 768px) {
  .task-center {
    .filter-card :deep(.el-card__body) { padding: 8px 10px !important; }
    .filter-toggle { width: 100%; }
    .filter-form :deep(.el-form-item) { margin-bottom: 10px; max-width: 100%; }
    .filter-form :deep(.el-form-item:last-child) { margin-bottom: 0; }
    .filter-form :deep(.el-date-editor),
    .filter-form :deep(.el-input),
    .filter-form :deep(.el-select) { max-width: 100%; }
    .filter-actions :deep(.el-form-item__content) { flex-wrap: wrap; gap: 8px; min-width: 0; }
    .filter-actions :deep(.el-button + .el-button) { margin-left: 0; }
    .stats-panel { margin-top: 8px; }
    .stats-head { margin-bottom: 4px; }
    .stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
    .stat-item { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; padding: 6px 8px; }
    .stat-item .value { font-size: 16px; }
    .stat-item .label { margin-top: 0; }
    .list-card :deep(.el-card__body) { padding: 12px 10px !important; }
    .list-header { flex-wrap: wrap; align-items: stretch; gap: 8px; margin-bottom: 10px; }
    .list-header .left { flex: 1 1 100%; min-width: 0; }
    .list-header .right { margin-left: auto; }
    .keyword-input { flex: 1 1 auto; width: auto; min-width: 0; }
  }
}
</style>

