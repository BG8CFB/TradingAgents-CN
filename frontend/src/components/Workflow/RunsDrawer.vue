<template>
  <el-drawer
    :model-value="modelValue"
    :title="`运行记录 · ${workflowName || slug}`"
    direction="rtl"
    size="820px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="onOpen"
  >
    <div class="runs-drawer">
      <div class="summary-row">
        <div class="summary-item">
          <span class="summary-num">{{ summary.total }}</span>
          <span class="summary-label">总运行</span>
        </div>
        <div class="summary-item is-running">
          <span class="summary-num">{{ summary.running }}</span>
          <span class="summary-label">运行中</span>
        </div>
        <div class="summary-item is-completed">
          <span class="summary-num">{{ summary.completed }}</span>
          <span class="summary-label">已完成</span>
        </div>
        <div class="summary-item is-failed">
          <span class="summary-num">{{ summary.failed }}</span>
          <span class="summary-label">失败</span>
        </div>
        <div class="summary-item is-cancelled">
          <span class="summary-num">{{ summary.cancelled }}</span>
          <span class="summary-label">已取消</span>
        </div>
      </div>

      <div class="toolbar">
        <el-select v-model="statusFilter" size="small" style="width: 150px" @change="onFilterChange">
          <el-option v-for="opt in STATUS_OPTIONS" :key="opt.value" :value="opt.value" :label="opt.label" />
        </el-select>
        <span class="toolbar-spacer" />
        <span class="hint">按工作流统计，筛选仅影响列表与分页</span>
        <el-button size="small" :loading="loading" @click="fetchRuns">刷新</el-button>
      </div>

      <div v-loading="loading" class="body">
        <el-empty
          v-if="!loading && !runs.length"
          :description="statusFilter ? '该状态下暂无运行记录' : '暂无运行记录'"
          :image-size="70"
        />
        <template v-else>
          <el-table :data="runs" size="small" style="width: 100%">
            <el-table-column label="任务 ID" min-width="150">
              <template #default="{ row }">
                <span class="mono-text" :title="row.task_id">{{ row.task_id || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="股票" width="90">
              <template #default="{ row }">
                <span>{{ row.symbol || row.stock_code || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="96">
              <template #default="{ row }">
                <el-tag size="small" :type="runStatusTagType(row.status)" effect="plain">
                  {{ runStatusLabel(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="创建时间" width="150">
              <template #default="{ row }">
                <span class="cell-text">{{ formatTime(row.created_at) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="耗时" width="86">
              <template #default="{ row }">
                <span class="cell-text">{{ formatDuration(row.duration_ms) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="错误" min-width="140" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="error-text">{{ row.error || row.status_message || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>

          <div class="pager">
            <el-pagination
              v-model:current-page="page"
              :page-size="pageSize"
              :total="pagination.total"
              layout="total, prev, pager, next"
              :disabled="loading"
              small
              @current-change="fetchRuns"
            />
          </div>
        </template>
      </div>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { workflowApi, type WorkflowRunItem, type WorkflowRunsSummary } from '@/api/workflows'
import {
  extractApiError,
  formatDuration,
  formatTime,
  runStatusLabel,
  runStatusTagType,
} from './workflowFeedback'

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'running', label: '运行中' },
  { value: 'pending', label: '排队中' },
  { value: 'completed', label: '已完成' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
]

const props = defineProps<{
  modelValue: boolean
  slug: string
  workflowName?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
}>()

const loading = ref(false)
const statusFilter = ref('')
const page = ref(1)
const pageSize = ref(20)
const runs = ref<WorkflowRunItem[]>([])
const summary = reactive<WorkflowRunsSummary>({ total: 0, running: 0, completed: 0, failed: 0, cancelled: 0 })
const pagination = reactive({ page: 1, page_size: 20, total: 0, total_pages: 0 })

const fetchRuns = async () => {
  if (!props.slug) return
  loading.value = true
  try {
    const res = await workflowApi.listRuns(props.slug, {
      status: statusFilter.value || undefined,
      page: page.value,
      page_size: pageSize.value,
    })
    const data = res.data
    runs.value = data?.runs || []
    const s = data?.summary
    summary.total = s?.total ?? 0
    summary.running = s?.running ?? 0
    summary.completed = s?.completed ?? 0
    summary.failed = s?.failed ?? 0
    summary.cancelled = s?.cancelled ?? 0
    const pag = data?.pagination
    pagination.page = pag?.page ?? page.value
    pagination.page_size = pag?.page_size ?? pageSize.value
    pagination.total = pag?.total ?? 0
    pagination.total_pages = pag?.total_pages ?? 0
  } catch (error) {
    console.error('获取运行记录失败', error)
    runs.value = []
    ElMessage.error(extractApiError(error, '获取运行记录失败'))
  } finally {
    loading.value = false
  }
}

const onOpen = () => {
  statusFilter.value = ''
  page.value = 1
  Object.assign(summary, { total: 0, running: 0, completed: 0, failed: 0, cancelled: 0 })
  runs.value = []
  fetchRuns()
}

const onFilterChange = () => {
  page.value = 1
  fetchRuns()
}
</script>

<style lang="scss" scoped>
.runs-drawer {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
}

.summary-row {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 8px;
}

.summary-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: 8px 6px;
  border-radius: 6px;
  background-color: var(--el-fill-color-light);

  .summary-num {
    font-size: 18px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }

  .summary-label {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }

  &.is-running .summary-num {
    color: var(--el-color-primary);
  }

  &.is-completed .summary-num {
    color: var(--el-color-success);
  }

  &.is-failed .summary-num {
    color: var(--el-color-danger);
  }

  &.is-cancelled .summary-num {
    color: var(--el-color-warning);
  }
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-spacer {
  flex: 1;
}

.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.body {
  flex: 1;
  min-height: 140px;
}

.mono-text {
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}

.cell-text {
  font-size: 12px;
}

.error-text {
  font-size: 12px;
  color: var(--el-color-danger);
}

.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
}
</style>
