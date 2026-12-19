<template>
  <div class="service-run-results">
    <el-alert
      type="success"
      :closable="false"
      show-icon
      :title="`业务执行完成：${workflowName || result.workflow_slug}`"
    />
    <el-descriptions :column="columns" border size="small">
      <el-descriptions-item label="运行编号" :span="columns">
        <span class="mono-text">{{ result.run_id }}</span>
      </el-descriptions-item>
      <el-descriptions-item label="工作流">{{ result.workflow_slug }}</el-descriptions-item>
      <el-descriptions-item label="规格指纹">
        <span class="mono-text">{{ result.spec_hash || '—' }}</span>
      </el-descriptions-item>
    </el-descriptions>

    <details v-if="reportEntries.length" class="raw-details">
      <summary>节点原始报告</summary>
      <div v-for="[key, text] in reportEntries" :key="key" class="report-item">
        <div class="report-key">{{ key }}</div>
        <pre class="report-text">{{ text }}</pre>
      </div>
    </details>

    <div v-for="key in resultNodeKeys" :key="key" class="result-block">
      <div class="result-block-title">
        {{ SERVICE_NODE_LABELS[key] || key }}
        <span class="mono-sub">{{ key }}</span>
      </div>

      <template v-if="key === 'screening-run'">
        <el-descriptions :column="columns" border size="small">
          <el-descriptions-item label="命中总数">{{ formatValue(nodeData(key).total) }}</el-descriptions-item>
          <el-descriptions-item label="筛选类型">{{ nodeData(key).kind === 'strategy' ? '策略模板' : '自定义条件' }}</el-descriptions-item>
          <el-descriptions-item label="截止日">{{ formatValue(nodeData(key).date) }}</el-descriptions-item>
          <el-descriptions-item v-if="nodeData(key).as_of" label="实际因子日">{{ formatValue(nodeData(key).as_of) }}</el-descriptions-item>
          <el-descriptions-item label="行情来源" :span="columns">{{ quoteSources }}</el-descriptions-item>
          <el-descriptions-item label="筛选记录编号" :span="columns">
            <span class="mono-text">{{ formatValue(nodeData(key).run_id) }}</span>
          </el-descriptions-item>
        </el-descriptions>
        <div v-if="!screenItems.length" class="form-hint">当前筛选没有入选股票</div>
        <div v-else-if="columns === 1" class="stock-list">
          <div v-for="(item, i) in screenItems.slice(0, 10)" :key="i">
            <strong>{{ item.symbol }} {{ item.name === item.symbol ? '' : item.name }}</strong>
            <div>行情日 {{ formatValue(item.trade_date) }}</div>
            <div>价格 {{ formatValue(item.close) }} · 评分 {{ formatValue(item.score) }}</div>
          </div>
        </div>
        <el-table
          v-else
          :data="screenItems.slice(0, 10)"
          size="small"
          border
          style="width: 100%; margin-top: 8px"
        >
          <el-table-column label="代码" width="90">
            <template #default="{ row }">{{ formatValue(row.symbol) }}</template>
          </el-table-column>
          <el-table-column label="名称" min-width="90">
            <template #default="{ row }">{{ formatValue(row.name) }}</template>
          </el-table-column>
          <el-table-column label="行业" min-width="90">
            <template #default="{ row }">{{ formatValue(row.industry) }}</template>
          </el-table-column>
          <el-table-column label="行情价" width="90">
            <template #default="{ row }">{{ formatValue(row.close) }}</template>
          </el-table-column>
          <el-table-column label="行情日" width="104">
            <template #default="{ row }">{{ formatValue(row.trade_date) }}</template>
          </el-table-column>
          <el-table-column label="评分" width="70">
            <template #default="{ row }">{{ formatValue(row.score) }}</template>
          </el-table-column>
        </el-table>
        <div v-if="asList(nodeData(key).items).length > 10" class="form-hint">
          仅展示前 10 条，共 {{ asList(nodeData(key).items).length }} 条结果
        </div>
      </template>

      <template v-else-if="key === 'verification-score'">
        <el-descriptions :column="columns" border size="small">
          <el-descriptions-item label="任务">
            <span class="mono-text">{{ formatValue(nodeData(key).task_id) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="任务状态">
            {{ TASK_STATUS_LABELS[String(nodeData(key).task_status || '')] || formatValue(nodeData(key).task_status) }}
          </el-descriptions-item>
          <el-descriptions-item label="本次评分">{{ nodeData(key).scored ? '重新计算' : nodeData(key).reason === 'previewed_score' ? '复用原评分' : '未计算' }}</el-descriptions-item>
          <el-descriptions-item label="原因">
            {{ nodeData(key).reason ? (SCORE_REASON_LABELS[String(nodeData(key).reason)] || nodeData(key).reason) : '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="剩余交易日">{{ formatValue(nodeData(key).days_remaining) }}</el-descriptions-item>
          <el-descriptions-item label="对照结果">
            收益 {{ formatValue(asRecord(asRecord(nodeData(key).task).outcome).return_pct, '%') }} ·
            超额 {{ formatValue(asRecord(asRecord(nodeData(key).task).outcome).alpha_pct, '%') }}
          </el-descriptions-item>
        </el-descriptions>
      </template>

      <template v-else-if="key === 'verification-review'">
        <el-descriptions :column="columns" border size="small">
          <el-descriptions-item label="任务">
            <span class="mono-text">{{ formatValue(nodeData(key).task_id) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="任务状态">
            {{ TASK_STATUS_LABELS[String(nodeData(key).status || '')] || formatValue(nodeData(key).status) }}
          </el-descriptions-item>
          <el-descriptions-item label="判定">
            {{ VERDICT_LABELS[String(asRecord(nodeData(key).review).verdict || '')] || formatValue(asRecord(nodeData(key).review).verdict) }}
          </el-descriptions-item>
          <el-descriptions-item label="复核状态">
            {{ reviewStatus(asRecord(nodeData(key).review).review_status) }}
          </el-descriptions-item>
          <el-descriptions-item label="审核人">{{ formatValue(asRecord(nodeData(key).review).reviewer) }}</el-descriptions-item>
          <el-descriptions-item label="审核时间">{{ formatValue(asRecord(nodeData(key).review).reviewed_at) }}</el-descriptions-item>
          <el-descriptions-item label="理由" :span="columns">
            {{ formatValue(asRecord(nodeData(key).review).reason) }}
          </el-descriptions-item>
          <el-descriptions-item label="可控因素" :span="columns">
            {{ formatValue(asRecord(nodeData(key).review).controllable_factors) }}
          </el-descriptions-item>
          <el-descriptions-item label="不可控因素" :span="columns">
            {{ formatValue(asRecord(nodeData(key).review).uncontrollable_factors) }}
          </el-descriptions-item>
        </el-descriptions>
      </template>

      <template v-else-if="key === 'review-create'">
        <el-descriptions :column="columns" border size="small">
          <el-descriptions-item label="复盘记录 record_id">
            <span class="mono-text">{{ formatValue(nodeData(key).record_id) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="状态">{{ reviewStatus(nodeData(key).status) }}</el-descriptions-item>
          <el-descriptions-item label="验证任务">{{ formatValue(nodeData(key).verification_id) }}</el-descriptions-item>
          <el-descriptions-item label="标的">{{ formatValue(nodeData(key).symbol) }}（{{ formatValue(nodeData(key).market) }}）</el-descriptions-item>
          <el-descriptions-item label="判定">{{ VERDICT_LABELS[String(nodeData(key).verdict || '')] || formatValue(nodeData(key).verdict) }}</el-descriptions-item>
          <el-descriptions-item label="截止日">{{ formatValue(nodeData(key).as_of_date) }}</el-descriptions-item>
          <el-descriptions-item label="摘要" :span="columns">{{ formatValue(nodeData(key).summary) }}</el-descriptions-item>
          <el-descriptions-item label="做对了什么" :span="columns">{{ formatValue(nodeData(key).why_right) }}</el-descriptions-item>
          <el-descriptions-item label="做错了什么" :span="columns">{{ formatValue(nodeData(key).why_wrong) }}</el-descriptions-item>
        </el-descriptions>
      </template>

      <template v-else-if="key === 'review-promote'">
        <el-descriptions :column="columns" border size="small">
          <el-descriptions-item label="知识条目 entry_id">
            <span class="mono-text">{{ formatValue(asRecord(nodeData(key).entry).entry_id) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="知识条目审核状态">
            {{ reviewStatus(asRecord(nodeData(key).entry).review_status) }}
          </el-descriptions-item>
          <el-descriptions-item label="复盘记录 record_id">
            <span class="mono-text">{{ formatValue(asRecord(nodeData(key).review_record).record_id) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="已关联知识 ID">
            {{ formatValue(asRecord(nodeData(key).review_record).knowledge_entry_ids) }}
          </el-descriptions-item>
        </el-descriptions>
      </template>

      <pre v-else class="json-block">{{ JSON.stringify(nodeData(key), null, 2) }}</pre>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useWindowSize } from '@vueuse/core'
import type { ServiceRunResult } from '@/api/workflows'
import {
  REVIEW_STATUS_LABELS,
  SCORE_REASON_LABELS,
  SERVICE_NODE_LABELS,
  TASK_STATUS_LABELS,
  VERDICT_LABELS,
} from './serviceRunParams'

type UnknownRecord = Record<string, unknown>

const { width } = useWindowSize()
const columns = computed(() => width.value < 768 ? 1 : 2)

const props = defineProps<{
  result: ServiceRunResult
  workflowName?: string
}>()

const asRecord = (value: unknown): UnknownRecord =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as UnknownRecord) : {}

const asList = (value: unknown): UnknownRecord[] =>
  Array.isArray(value) ? value.map((item) => asRecord(item)) : []

const nodeResults = computed(() => Object.fromEntries(
  Object.entries(props.result.service_results || {}).map(([slug, value]) => [slug.trim(), value])
))
const nodeData = (slug: string): UnknownRecord => asRecord(nodeResults.value[slug])

const screenItems = computed(() => asList(nodeData('screening-run').items))
const quoteSources = computed(() => {
  const sources = screenItems.value.map(item => item.data_source).filter(Boolean)
  return [...new Set(sources)].join('、') || '未标注'
})

const formatValue = (value: unknown, suffix = ''): string => {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value) && value.every(item => typeof item === 'string')) return value.join('、') || '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return `${String(value)}${suffix}`
}

const reviewStatus = (value: unknown): string => REVIEW_STATUS_LABELS[String(value)] || formatValue(value)

const reportEntries = computed(() => Object.entries(props.result.reports || {}))
const resultNodeKeys = computed(() => Object.keys(nodeResults.value))
</script>

<style lang="scss" scoped>
.service-run-results {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.form-hint {
  width: 100%;
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.json-block,
.report-text {
  margin: 0;
  padding: 8px 10px;
  border-radius: 4px;
  background-color: var(--el-fill-color-light);
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 240px;
  overflow: auto;
}

.mono-text {
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  word-break: break-all;
}

.mono-sub {
  margin-left: 6px;
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 11px;
  font-weight: 400;
  color: var(--el-text-color-secondary);
}

.result-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
}

.result-block-title {
  font-size: 13px;
  font-weight: 600;
}

.stock-list > div {
  padding: 10px 0;
  line-height: 1.5;
  border-top: 1px solid var(--el-border-color-lighter);
}

.raw-details {
  order: 1;
  overflow-wrap: anywhere;
  min-width: 0;
  summary { cursor: pointer; color: var(--el-color-primary); }
}

.report-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.report-key {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
