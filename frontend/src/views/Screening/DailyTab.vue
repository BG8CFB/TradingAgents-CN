<template>
  <div class="daily-tab" v-loading="loading">
    <div class="daily-toolbar">
      <span v-if="tradeDate" class="trade-date">交易日 {{ tradeDate }}</span>
      <div class="toolbar-actions">
        <el-button link @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button
          size="small"
          :disabled="strategies.length === 0"
          :loading="exporting === 'all_csv'"
          @click="exportDaily(undefined, 'csv')"
        >
          导出全部 CSV
        </el-button>
        <el-button
          size="small"
          :disabled="strategies.length === 0"
          :loading="exporting === 'all_json'"
          @click="exportDaily(undefined, 'json')"
        >
          导出全部 JSON
        </el-button>
      </div>
    </div>

    <el-empty
      v-if="!loading && strategies.length === 0"
      :image-size="160"
    >
      <template #description>
        <p class="empty-title">暂无每日推荐</p>
        <p class="empty-desc">
          因子批算与推荐生成依赖财务/资金流等数据同步（每交易日 20:15 起自动执行），若持续为空请检查数据同步
        </p>
      </template>
      <el-button type="primary" @click="goDataCenter">前往数据中心</el-button>
    </el-empty>

    <el-collapse v-else v-model="activeNames">
      <el-collapse-item
        v-for="s in strategies"
        :key="s.strategy_id"
        :name="s.strategy_id"
      >
        <template #title>
          <div class="collapse-title">
            <span class="name">{{ s.strategy_name || s.strategy_id }}</span>
            <el-tag v-if="s.style" :type="styleTagType(s.style)" size="small" effect="plain">
              {{ styleLabel(s.style) }}
            </el-tag>
            <el-tag size="small" type="info" effect="plain">{{ s.total || 0 }} 只</el-tag>
            <el-tag
              v-if="s.insight_status === 'done'"
              size="small"
              type="success"
              effect="plain"
            >
              AI 已研判
            </el-tag>
            <el-tag
              v-else-if="s.insight_status === 'failed'"
              size="small"
              type="danger"
              effect="plain"
            >
              AI 研判失败
            </el-tag>
            <span class="collapse-actions">
              <el-button
                link
                size="small"
                :loading="exporting === `${s.strategy_id}_csv`"
                @click.stop="exportDaily(s.strategy_id, 'csv')"
              >
                导出 CSV
              </el-button>
              <el-button
                link
                size="small"
                :loading="exporting === `${s.strategy_id}_json`"
                @click.stop="exportDaily(s.strategy_id, 'json')"
              >
                导出 JSON
              </el-button>
            </span>
          </div>
        </template>

        <el-table :data="s.items" stripe size="small">
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="expand-content">
                <div v-if="row.hits && row.hits.length" class="expand-line">
                  <span class="expand-label">命中解释：</span>
                  <el-tag
                    v-for="(h, i) in formatHits(row.hits)"
                    :key="i"
                    size="small"
                    type="success"
                    effect="plain"
                    class="hit-tag"
                  >
                    {{ h }}
                  </el-tag>
                </div>
                <div v-if="row.missing_fields && row.missing_fields.length" class="expand-line">
                  <span class="expand-label">缺失字段：</span>
                  <el-tag
                    v-for="f in row.missing_fields"
                    :key="f"
                    size="small"
                    type="warning"
                    effect="plain"
                    class="hit-tag"
                  >
                    {{ f }}
                  </el-tag>
                </div>
                <div v-if="!row.hits?.length && !row.missing_fields?.length" class="expand-line">
                  <span class="text-gray">无命中解释与缺失字段记录</span>
                </div>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="symbol" label="代码" width="100">
            <template #default="{ row }">
              <el-link type="primary" @click="viewDetail(row)">{{ row.symbol }}</el-link>
            </template>
          </el-table-column>
          <el-table-column prop="name" label="名称" width="110" />
          <el-table-column prop="industry" label="行业" width="130">
            <template #default="{ row }">{{ row.industry || '-' }}</template>
          </el-table-column>
          <el-table-column prop="score" label="策略得分" width="100" align="right">
            <template #default="{ row }">
              <span v-if="row.score !== null && row.score !== undefined" class="score-value">
                {{ row.score.toFixed(1) }}
              </span>
              <span v-else class="text-gray-400">-</span>
            </template>
          </el-table-column>
          <el-table-column label="入选信号" min-width="220">
            <template #default="{ row }">
              <span class="signals-cell">{{ formatSignals(row.signal_items, row.signals) || '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="AI 研判" min-width="260">
            <template #default="{ row }">
              <span v-if="row.insight" class="insight-cell">{{ row.insight }}</span>
              <span v-else class="text-gray-400">-</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="analyze(row)">分析</el-button>
              <el-button link size="small" @click="viewDetail(row)">详情</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<script setup lang="ts">
// 今日精选 Tab：读每日推荐落库结果（0 token，含可选的自动 AI 研判文本）与 JSON/CSV 导出
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import {
  extractApiErrorMessage,
  screeningApi,
  unwrapScreeningData,
  type DailyResp,
  type DailyStrategyEntry,
  type StrategyRunItem
} from '@/api/screening'
import { normalizeMarketForAnalysis } from '@/utils/market'
import {
  downloadCsvBlob,
  downloadJsonFile,
  formatHits,
  formatSignals,
  styleLabel
} from '@/constants/screening'

defineOptions({ name: 'ScreeningDailyTab' })

const router = useRouter()

const loading = ref(false)
const tradeDate = ref<string | null>(null)
const strategies = ref<DailyStrategyEntry[]>([])
const activeNames = ref<string[]>([])
const exporting = ref('')

const styleTagType = (style: string) =>
  style === 'short_term' ? 'danger' : style === 'value' ? 'success' : 'warning'

const load = async () => {
  loading.value = true
  try {
    const res = await screeningApi.getDaily()
    const data = unwrapScreeningData<DailyResp>(res)
    tradeDate.value = data?.trade_date || null
    strategies.value = data?.strategies || []
    if (strategies.value.length && activeNames.value.length === 0) {
      activeNames.value = [strategies.value[0].strategy_id]
    }
  } catch (e) {
    ElMessage.error(`获取每日推荐失败：${extractApiErrorMessage(e)}`)
  } finally {
    loading.value = false
  }
}

const exportDaily = async (strategyId: string | undefined, format: 'csv' | 'json') => {
  const key = `${strategyId || 'all'}_${format}`
  if (exporting.value) return
  exporting.value = key
  try {
    const suffix = strategyId ? `_${strategyId}` : ''
    const filename = `daily_${tradeDate.value || 'none'}${suffix}.${format}`
    if (format === 'csv') {
      const blob = await screeningApi.exportDailyCsv(strategyId)
      await downloadCsvBlob(blob, filename)
    } else {
      const data = await screeningApi.exportDailyJson(strategyId)
      downloadJsonFile(data, filename)
    }
    ElMessage.success(`导出 ${format.toUpperCase()} 成功`)
  } catch (e) {
    ElMessage.error(`导出失败：${extractApiErrorMessage(e)}`)
  } finally {
    if (exporting.value === key) exporting.value = ''
  }
}

const analyze = (row: StrategyRunItem) => {
  router.push({
    name: 'SingleAnalysis',
    query: {
      stock: row.symbol,
      market: normalizeMarketForAnalysis('A股')
    }
  })
}

const viewDetail = (row: StrategyRunItem) => {
  router.push({ name: 'StockDetail', params: { code: row.symbol } })
}

/** 空态时引导去数据中心检查/补同步因子依赖的数据 */
const goDataCenter = () => {
  router.push('/data')
}

onMounted(load)
</script>

<style scoped>
.daily-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.trade-date {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.empty-title {
  margin: 0;
}

.empty-desc {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  line-height: 1.5;
}

.collapse-title {
  display: flex;
  align-items: center;
  flex: 1;
  gap: 8px;
}

.collapse-title .name {
  font-weight: 600;
}

.collapse-actions {
  margin-left: auto;
  display: inline-flex;
  gap: 8px;
  padding-right: 12px;
}

.score-value {
  font-weight: 600;
  color: var(--el-color-primary);
}

.signals-cell,
.insight-cell {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 13px;
  line-height: 1.5;
}

.expand-content {
  padding: 6px 16px;
}

.expand-line {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 4px;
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
