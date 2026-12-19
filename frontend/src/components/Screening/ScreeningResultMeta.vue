<template>
  <div v-if="historicalDate || exclusions || (dataStatus && dataStatus.length)" class="result-meta">
    <el-alert
      v-if="historicalDate"
      type="warning"
      :closable="false"
      show-icon
      class="history-alert"
      :title="`历史筛选（截止 ${historicalDate}）`"
    >
      <div class="history-note">
        仅限当前标准库可追溯的标的：无法重建历史成分、历史板块与 ST 沿革，可能缺少已退市标的；
        行情使用未复权原价，技术指标按窗口末日对齐，缺少复权因子时相关计算可能有偏差。
      </div>
    </el-alert>
    <div v-if="exclusions" class="meta-row">
      <span class="meta-label">排除统计</span>
      <el-tag size="small" type="info" effect="plain">ST/*ST {{ exclusions.st }}</el-tag>
      <el-tag size="small" type="info" effect="plain">停牌 {{ exclusions.suspended }}</el-tag>
      <el-tag size="small" type="info" effect="plain">
        新股 {{ exclusions.new }}
      </el-tag>
      <el-tag size="small" type="warning" effect="plain">缺失字段 {{ exclusions.missing }}</el-tag>
      <el-tooltip placement="top" :content="ruleTip">
        <el-icon class="meta-help"><QuestionFilled /></el-icon>
      </el-tooltip>
      <span class="meta-rule">{{ ruleSummary }}</span>
    </div>
    <div v-if="dataStatus && dataStatus.length" class="meta-row">
      <span class="meta-label">数据状态</span>
      <span class="meta-note">
        {{ historicalDate
          ? `以下为截至 ${historicalDate} 各数据域可追溯的最近记录（不展示最新基础资料与实时快照，财报按公告日不晚于截止日）；单只股票的日期和来源可能不同。`
          : '以下为筛选时各类数据在本地库的最新记录。单只股票的日期和来源可能不同。' }}
      </span>
      <el-tooltip
        v-for="d in dataStatus"
        :key="d.domain"
        placement="top"
        :content="entryTooltip(d)"
      >
        <el-tag
          size="small"
          effect="plain"
          :type="tagType(d)"
        >
          {{ domainLabel(d.domain) }} {{ statusLabel(d) }}
        </el-tag>
      </el-tooltip>
    </div>
  </div>
</template>

<script setup lang="ts">
// 筛选结果统一说明条：排除规则计数（ST/停牌/新股/缺失字段）+ 各数据域库内最新记录状态
import { computed } from 'vue'
import { QuestionFilled } from '@element-plus/icons-vue'
import type { DataStatusEntry, ScreeningExclusions } from '@/api/screening'
import { domainLabel } from '@/constants/screening'

const props = defineProps<{
  /** 历史筛选的截止日（结果快照日期）；缺省/null 表示最新数据 */
  historicalDate?: string | null
  exclusions?: ScreeningExclusions | null
  dataStatus?: DataStatusEntry[] | null
  ruleFlags?: {
    exclude_st?: boolean
    exclude_suspended?: boolean
    exclude_new_days?: number
  } | null
}>()

type ResolvedStatus = 'available' | 'undated' | 'empty' | 'error' | 'legacy_unknown'

/** 旧运行记录没有 status 字段：有日期按 available，否则标为旧记录未知状态 */
const resolveStatus = (entry: DataStatusEntry): ResolvedStatus => {
  if (entry.status) return entry.status
  return entry.latest_date ? 'available' : 'legacy_unknown'
}

const sourceSuffix = (entry: DataStatusEntry): string =>
  entry.data_source ? `（${entry.data_source}）` : ''

const statusLabel = (entry: DataStatusEntry): string => {
  switch (resolveStatus(entry)) {
    case 'available':
      return `${entry.latest_date || ''}${sourceSuffix(entry)}`
    case 'undated':
      return `有记录但无日期${sourceSuffix(entry)}`
    case 'empty':
      return '无记录'
    case 'error':
      return '读取失败'
    default:
      return '旧记录状态未知'
  }
}

const tagType = (entry: DataStatusEntry): 'info' | 'warning' | 'danger' => {
  const status = resolveStatus(entry)
  if (status === 'error') return 'danger'
  if (status === 'available') return 'info'
  return 'warning'
}

const entryTooltip = (entry: DataStatusEntry): string => {
  const status = resolveStatus(entry)
  const parts = [`${domainLabel(entry.domain)}：${statusLabel(entry)}`]
  if (status === 'legacy_unknown') {
    parts.push('旧运行记录未区分有记录但无日期与空库')
  }
  if (entry.data_source) {
    parts.push(`样本来源为 ${entry.data_source}，仅代表该类数据的最新一条记录`)
  }
  if (entry.freshness) parts.push(`时效说明：${entry.freshness}`)
  return parts.join('。')
}

const ruleSummary = computed(() => {
  const flags = props.ruleFlags
  if (!flags) return '默认剔除 ST、停牌、上市不足 60 交易日股票；缺失字段标的计入排除'
  const parts: string[] = []
  if (flags.exclude_st !== false) parts.push('剔除 ST/*ST')
  else parts.push('包含 ST/*ST')
  if (flags.exclude_suspended !== false) parts.push('剔除停牌')
  else parts.push('包含停牌')
  const newDays = flags.exclude_new_days ?? 60
  if (newDays > 0) parts.push(`剔除上市不足 ${newDays} 交易日新股`)
  else parts.push('不剔除新股')
  return parts.join('、')
})

const ruleTip =
  '排除顺序：ST/*ST → 停牌 → 新股（先命中先归类）；条件字段缺失导致无法判定的标的计入「缺失字段」。'
  + '自定义筛选可在「排除规则」中调整开关。'
</script>

<style scoped>
.result-meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: var(--el-fill-color-lighter);
  border-radius: 6px;
}

.history-alert {
  margin: 0;
}

.history-note {
  font-size: 12px;
  line-height: 1.6;
  word-break: break-word;
}

.meta-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.meta-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  margin-right: 4px;
}

.meta-note {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-right: 4px;
}

.meta-help {
  color: var(--el-text-color-secondary);
  cursor: help;
}

.meta-rule {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
