<template>
  <div v-if="exclusions || (dataStatus && dataStatus.length)" class="result-meta">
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
      <span class="meta-label">数据新鲜度</span>
      <el-tooltip
        v-for="d in dataStatus"
        :key="d.domain"
        placement="top"
        :content="`${d.domain}：${d.freshness || '无时效说明'}`"
      >
        <el-tag
          size="small"
          effect="plain"
          :type="d.latest_date ? 'success' : 'warning'"
        >
          {{ domainLabel(d.domain) }} {{ d.latest_date || '无数据' }}
        </el-tag>
      </el-tooltip>
    </div>
  </div>
</template>

<script setup lang="ts">
// 筛选结果统一说明条：排除规则计数（ST/停牌/新股/缺失字段）+ 各数据域新鲜度/最新日期
import { computed } from 'vue'
import { QuestionFilled } from '@element-plus/icons-vue'
import type { DataStatusEntry, ScreeningExclusions } from '@/api/screening'
import { domainLabel } from '@/constants/screening'

const props = defineProps<{
  exclusions?: ScreeningExclusions | null
  dataStatus?: DataStatusEntry[] | null
  ruleFlags?: {
    exclude_st?: boolean
    exclude_suspended?: boolean
    exclude_new_days?: number
  } | null
}>()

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

.meta-help {
  color: var(--el-text-color-secondary);
  cursor: help;
}

.meta-rule {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
