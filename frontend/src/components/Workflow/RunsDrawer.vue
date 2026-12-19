<template>
  <el-drawer
    :model-value="modelValue"
    :title="`运行记录 · ${workflowName || slug}`"
    direction="rtl"
    size="min(820px, 100vw)"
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
        <el-select v-model="statusFilter" placeholder="全部状态" size="small" style="width: 150px" @change="onFilterChange">
          <el-option v-for="opt in STATUS_OPTIONS" :key="opt.value" :value="opt.value" :label="opt.label" />
        </el-select>
        <span class="toolbar-spacer" />
        <span class="hint">上方统计包含所有状态，筛选只影响下方记录</span>
        <el-button size="small" :loading="loading" @click="fetchRuns">刷新</el-button>
      </div>

      <div v-loading="loading" class="body">
        <el-alert v-if="errorMsg" type="error" :closable="false" show-icon :title="errorMsg">
          <el-button size="small" @click="fetchRuns">重试</el-button>
        </el-alert>
        <el-empty
          v-else-if="!loading && !runs.length"
          :description="statusFilter ? '该状态下暂无运行记录' : '暂无运行记录'"
          :image-size="70"
        />
        <template v-else-if="runs.length">
          <div v-if="compact" class="run-list">
            <article v-for="row in runs" :key="row.kind + ':' + row.task_id" class="run-entry">
              <header>
                <strong>{{ row.kind === 'service' ? '业务流程' : '分析任务' }} {{ row.symbol || row.stock_code || '' }}</strong>
                <el-tag size="small" :type="runStatusTagType(row.status)" effect="plain">
                  {{ runStatusLabel(row.status) }}
                </el-tag>
              </header>
              <p>{{ formatTime(row.created_at) }} · 耗时 {{ formatDuration(row.duration_ms) }}</p>
              <div>运行编号 <code>{{ row.task_id }}</code></div>
              <details v-if="row.spec_hash">
                <summary>规格指纹</summary>
                <code>{{ row.spec_hash }}</code>
              </details>
              <p v-if="row.error" class="error-text">{{ row.error }}</p>
            </article>
          </div>
          <el-table v-else :data="runs" size="small" style="width: 100%">
            <el-table-column label="类型" width="88">
              <template #default="{ row }">
                <el-tag size="small" :type="row.kind === 'service' ? 'primary' : 'info'" effect="plain">
                  {{ row.kind === 'service' ? '业务流程' : '分析任务' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="运行 ID / 任务 ID" min-width="176">
              <template #default="{ row }">
                <span class="mono-text task-id" :title="row.task_id">{{ row.task_id || '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="规格哈希" min-width="120" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="mono-text" :title="row.spec_hash || ''">{{ row.spec_hash || '—' }}</span>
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
              :layout="compact ? 'total, prev, next' : 'total, prev, pager, next'"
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
import { computed, reactive, ref } from 'vue'
import { useWindowSize } from '@vueuse/core'
import { ElMessage } from 'element-plus'
import { workflowApi, type WorkflowRunItem, type WorkflowRunsSummary } from '@/api/workflows'
import {
  extractApiError,
  formatDuration,
  formatTime,
  runStatusLabel,
  runStatusTagType,
} from './workflowFeedback'

const { width } = useWindowSize()
const compact = computed(() => width.value < 768)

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
const errorMsg = ref('')
const statusFilter = ref('')
const page = ref(1)
const pageSize = ref(20)
const runs = ref<WorkflowRunItem[]>([])
const summary = reactive<WorkflowRunsSummary>({ total: 0, running: 0, completed: 0, failed: 0, cancelled: 0 })
const pagination = reactive({ page: 1, page_size: 20, total: 0, total_pages: 0 })

const fetchRuns = async () => {
  if (!props.slug) return
  loading.value = true
  errorMsg.value = ''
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
    errorMsg.value = extractApiError(error, '获取运行记录失败')
    runs.value = []
    ElMessage.error(errorMsg.value)
  } finally {
    loading.value = false
  }
}

const onOpen = () => {
  statusFilter.value = ''
  page.value = 1
  errorMsg.value = ''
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

.mono-text.task-id {
  white-space: normal;
  overflow-wrap: anywhere;
}

.run-entry {
  padding: 12px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  line-height: 1.6;
  font-size: 14px;
  overflow-wrap: anywhere;

  header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  p { margin: 4px 0; }
  code { user-select: all; font-size: 12px; }
  summary { color: var(--el-color-primary); cursor: pointer; }
}

@media (max-width: 767px) {
  .summary-row {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
