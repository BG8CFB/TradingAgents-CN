<template>
  <div class="run-history">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>运行历史（共 {{ total }} 条）</span>
          <el-button link :loading="listLoading" @click="loadRuns">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
      </template>

      <el-alert
        v-if="listError"
        type="error"
        :closable="false"
        show-icon
        :title="`加载运行记录失败：${listError}`"
        class="block-gap"
      >
        <el-button size="small" @click="loadRuns">重试</el-button>
      </el-alert>

      <el-table v-loading="listLoading" :data="runs" stripe>
        <el-table-column label="运行时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="类型" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.kind === 'strategy' ? 'primary' : 'info'" effect="plain">
              {{ row.kind === 'strategy' ? '策略选股' : '自定义筛选' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="策略" width="150">
          <template #default="{ row }">
            {{ row.strategy_name || row.strategy_id || '-' }}
          </template>
        </el-table-column>
        <el-table-column label="条件摘要" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">{{ row.conditions_summary || '-' }}</template>
        </el-table-column>
        <el-table-column label="命中总数" width="95" align="right">
          <template #default="{ row }">{{ row.total ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="运行 ID" width="130">
          <template #default="{ row }">
            <el-tooltip :content="row.run_id" placement="top">
              <span class="mono">{{ String(row.run_id || '').slice(0, 10) }}…</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <el-button link size="small" type="primary" @click="openDetail(row)">
              查看详情
            </el-button>
            <el-button
              link
              size="small"
              :loading="exportingKey === `${row.run_id}_csv`"
              @click="exportRun(row.run_id, 'csv')"
            >
              导出 CSV
            </el-button>
            <el-button
              link
              size="small"
              :loading="exportingKey === `${row.run_id}_json`"
              @click="exportRun(row.run_id, 'json')"
            >
              导出 JSON
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty :image-size="120" description="暂无运行记录，去「自定义条件」或「策略选股」运行一次筛选即可在此查看" />
        </template>
      </el-table>

      <div class="pagination-wrapper">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="onSizeChange"
          @current-change="onPageChange"
        />
      </div>
    </el-card>

    <el-drawer
      v-model="detailVisible"
      size="78%"
      :close-on-click-modal="false"
      destroy-on-close
    >
      <template #header>
        <div class="drawer-header">
          <span class="drawer-title">运行详情</span>
          <div v-if="detail" class="drawer-actions">
            <el-button
              size="small"
              :loading="exportingKey === `${detail.run_id}_csv`"
              @click="exportRun(detail.run_id, 'csv')"
            >
              导出 CSV
            </el-button>
            <el-button
              size="small"
              :loading="exportingKey === `${detail.run_id}_json`"
              @click="exportRun(detail.run_id, 'json')"
            >
              导出 JSON
            </el-button>
          </div>
        </div>
      </template>

      <div v-loading="detailLoading">
        <el-alert
          v-if="detailError"
          type="error"
          :closable="false"
          show-icon
          :title="`加载运行详情失败：${detailError}`"
          class="block-gap"
        >
          <el-button size="small" @click="loadDetail">重试</el-button>
        </el-alert>

        <template v-if="detail">
          <el-descriptions :column="2" border size="small" class="detail-desc">
            <el-descriptions-item label="运行 ID" :span="2">
              <span class="mono">{{ detail.run_id }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="运行时间">
              {{ formatDateTime(detail.created_at) }}
            </el-descriptions-item>
            <el-descriptions-item label="类型">
              {{ detail.kind === 'strategy' ? '策略选股' : '自定义筛选' }}
            </el-descriptions-item>
            <el-descriptions-item label="策略">
              {{ detail.strategy_name || detail.strategy_id || '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="数据截至">
              {{ detail.as_of || detail.date || '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="命中总数">{{ detail.total ?? 0 }}</el-descriptions-item>
            <el-descriptions-item label="记录条数">{{ detail.items?.length ?? 0 }}</el-descriptions-item>
            <el-descriptions-item label="条件摘要" :span="2">
              {{ detail.conditions_summary || '-' }}
            </el-descriptions-item>
            <el-descriptions-item label="排序">
              {{ orderByText }}
            </el-descriptions-item>
            <el-descriptions-item label="耗时 / 优化方式">
              {{ detail.took_ms != null ? `${detail.took_ms} ms` : '-' }}
              / {{ optimizationText }}
            </el-descriptions-item>
            <el-descriptions-item label="条件表达式" :span="2">
              <span v-if="conditionsText">{{ conditionsText }}</span>
              <span v-else class="text-gray">无附加条件（全市场）</span>
            </el-descriptions-item>
          </el-descriptions>

          <el-collapse v-if="detail.conditions" class="detail-collapse">
            <el-collapse-item title="原始条件 JSON" name="raw">
              <pre class="condition-json">{{ JSON.stringify(detail.conditions, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>

          <ScreeningResultMeta
            :exclusions="detail.exclusions"
            :data-status="detail.data_status"
            :rule-flags="detail.rule_flags"
          />

          <el-table :data="detail.items || []" stripe size="small" max-height="520">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="expand-content">
                  <div class="expand-section">
                    <span class="expand-label">命中解释：</span>
                    <template v-if="row.hits && row.hits.length">
                      <el-tag
                        v-for="(h, i) in formatHits(row.hits, fields)"
                        :key="i"
                        size="small"
                        type="success"
                        effect="plain"
                        class="hit-tag"
                      >
                        {{ h }}
                      </el-tag>
                    </template>
                    <span v-else class="text-gray">无命中解释（策略条件或未附加筛选条件）</span>
                  </div>
                  <div class="expand-section">
                    <span class="expand-label">缺失字段：</span>
                    <template v-if="row.missing_fields && row.missing_fields.length">
                      <el-tag
                        v-for="f in row.missing_fields"
                        :key="f"
                        size="small"
                        type="warning"
                        effect="plain"
                        class="hit-tag"
                      >
                        {{ fieldLabel(f, fields) }}
                      </el-tag>
                    </template>
                    <span v-else class="text-gray">无</span>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="代码" width="90">
              <template #default="{ row }">{{ text(row.symbol || row.code) }}</template>
            </el-table-column>
            <el-table-column label="名称" width="110">
              <template #default="{ row }">{{ text(row.name) }}</template>
            </el-table-column>
            <el-table-column label="行业" width="120">
              <template #default="{ row }">{{ text(row.industry) }}</template>
            </el-table-column>
            <el-table-column v-if="hasScore" label="策略得分" width="100" align="right">
              <template #default="{ row }">{{ scoreText(row.score) }}</template>
            </el-table-column>
            <el-table-column label="收盘价" width="90" align="right">
              <template #default="{ row }">{{ numText(row.close) }}</template>
            </el-table-column>
            <el-table-column label="涨跌幅" width="95" align="right">
              <template #default="{ row }">{{ pctText(row.pct_chg) }}</template>
            </el-table-column>
            <el-table-column label="命中/缺失" width="110">
              <template #default="{ row }">
                <el-tag size="small" type="success" effect="plain" class="hit-tag">
                  {{ row.hits?.length || 0 }} 条
                </el-tag>
                <el-tag
                  v-if="row.missing_fields?.length"
                  size="small"
                  type="warning"
                  effect="plain"
                  class="hit-tag"
                >
                  缺失 {{ row.missing_fields.length }}
                </el-tag>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty :image-size="100" description="该次运行未记录结果明细" />
            </template>
          </el-table>
        </template>

        <el-empty
          v-else-if="!detailLoading && !detailError"
          :image-size="120"
          description="请选择一条运行记录查看详情"
        />
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
// 运行历史：分页列表 + 详情抽屉（条件/排除/数据状态/结果表）+ JSON/CSV 导出
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import {
  extractApiErrorMessage,
  screeningApi,
  unwrapScreeningData,
  type FieldInfo,
  type ScreeningRunDetail,
  type ScreeningRunSummary
} from '@/api/screening'
import {
  downloadCsvBlob,
  downloadJsonFile,
  fieldLabel,
  formatDateTime,
  formatHits,
  describeConditionNode
} from '@/constants/screening'
import ScreeningResultMeta from './ScreeningResultMeta.vue'

defineOptions({ name: 'ScreeningRunHistory' })

const runs = ref<ScreeningRunSummary[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const listLoading = ref(false)
const listError = ref('')

const fields = ref<Record<string, FieldInfo>>({})

const detailVisible = ref(false)
const detailLoading = ref(false)
const detailError = ref('')
const detail = ref<ScreeningRunDetail | null>(null)
const activeRunId = ref('')

const exportingKey = ref('')

const loadFields = async () => {
  try {
    const res = await screeningApi.getFields()
    const data = unwrapScreeningData<{ fields?: Record<string, FieldInfo> }>(res)
    fields.value = data?.fields || {}
  } catch {
    fields.value = {}
  }
}

const loadRuns = async () => {
  listLoading.value = true
  listError.value = ''
  try {
    const res = await screeningApi.listRuns((page.value - 1) * pageSize.value, pageSize.value)
    const data = unwrapScreeningData<{ total?: number; items?: ScreeningRunSummary[] }>(res)
    total.value = data?.total || 0
    runs.value = data?.items || []
  } catch (e) {
    runs.value = []
    total.value = 0
    listError.value = extractApiErrorMessage(e)
  } finally {
    listLoading.value = false
  }
}

const onPageChange = (next: number) => {
  page.value = next
  loadRuns()
}

const onSizeChange = (size: number) => {
  pageSize.value = size
  page.value = 1
  loadRuns()
}

const loadDetail = async () => {
  if (!activeRunId.value) return
  detailLoading.value = true
  detailError.value = ''
  try {
    const res = await screeningApi.getRun(activeRunId.value)
    detail.value = unwrapScreeningData<ScreeningRunDetail>(res)
  } catch (e) {
    detail.value = null
    detailError.value = extractApiErrorMessage(e)
  } finally {
    detailLoading.value = false
  }
}

const openDetail = (row: ScreeningRunSummary) => {
  activeRunId.value = row.run_id
  detail.value = null
  detailError.value = ''
  detailVisible.value = true
  loadDetail()
}

const exportRun = async (runId: string, format: 'csv' | 'json') => {
  const key = `${runId}_${format}`
  if (exportingKey.value === key) return
  exportingKey.value = key
  try {
    if (format === 'csv') {
      const blob = await screeningApi.exportRunCsv(runId)
      await downloadCsvBlob(blob, `screening_${runId}.csv`)
    } else {
      const data = await screeningApi.exportRunJson(runId)
      downloadJsonFile(data, `screening_${runId}.json`)
    }
    ElMessage.success(`导出 ${format.toUpperCase()} 成功`)
  } catch (e) {
    ElMessage.error(`导出失败：${extractApiErrorMessage(e)}`)
  } finally {
    if (exportingKey.value === key) exportingKey.value = ''
  }
}

const hasScore = computed(() =>
  (detail.value?.items || []).some(it => typeof it.score === 'number'))

const orderByText = computed(() => {
  const list = detail.value?.order_by || []
  if (!list.length) return '默认排序'
  return list
    .map(o => `${fieldLabel(o.field, fields.value)} ${o.direction === 'asc' ? '升序' : '降序'}`)
    .join('；')
})

const optimizationText = computed(() => {
  const mode = detail.value?.optimization_used
  if (mode === 'database') return '数据库优化'
  if (mode === 'traditional') return '传统筛选'
  if (mode === 'strategy') return '策略因子'
  return mode || '-'
})

const conditionsText = computed(() =>
  describeConditionNode(detail.value?.conditions, fields.value))

const text = (v: unknown): string =>
  v === null || v === undefined || v === '' ? '-' : String(v)

const numText = (v: unknown, digits = 2): string => {
  if (v === null || v === undefined || v === '') return '-'
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n.toFixed(digits) : '-'
}

const scoreText = (v: unknown) => numText(v, 1)

const pctText = (v: unknown): string => {
  if (v === null || v === undefined || v === '') return '-'
  const n = typeof v === 'number' ? v : Number(v)
  if (!Number.isFinite(n)) return '-'
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

onMounted(() => {
  loadFields()
  loadRuns()
})
</script>

<style scoped>
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.block-gap {
  margin-bottom: 12px;
}

.pagination-wrapper {
  display: flex;
  justify-content: center;
  margin-top: 16px;
}

.mono {
  font-family: monospace;
  font-size: 12px;
}

.drawer-header {
  display: flex;
  align-items: center;
  gap: 12px;
}

.drawer-title {
  font-weight: 600;
}

.drawer-actions {
  display: flex;
  gap: 8px;
}

.detail-desc {
  margin-bottom: 12px;
}

.detail-collapse {
  margin-bottom: 12px;
}

.condition-json {
  margin: 0;
  padding: 8px;
  background: var(--el-fill-color-light);
  border-radius: 4px;
  font-size: 12px;
  max-height: 200px;
  overflow: auto;
}

.expand-content {
  padding: 8px 16px;
}

.expand-section {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
  font-size: 13px;
}

.expand-label {
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}

.hit-tag {
  margin: 0 4px 4px 0;
}

.text-gray {
  color: var(--el-text-color-secondary);
}
</style>
