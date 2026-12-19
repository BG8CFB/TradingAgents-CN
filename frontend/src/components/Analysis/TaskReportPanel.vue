<template>
  <div class="task-report-panel">
    <!-- 加载中 -->
    <div v-if="loading" v-loading="true" class="panel-loading" element-loading-text="报告加载中…">
      <el-skeleton :rows="6" animated />
    </div>

    <!-- 加载失败 -->
    <div v-else-if="loadError" class="panel-error">
      <el-alert type="error" :title="loadError" :closable="false" show-icon>
        <el-button size="small" @click="load">重试</el-button>
      </el-alert>
    </div>

    <!-- 空态：无报告（cancelled 中断 / 结果缺失） -->
    <div v-else-if="isEmpty" class="panel-empty">
      <el-empty :description="emptyDescription">
        <el-button v-if="status === 'cancelled'" type="primary" plain @click="emit('restart')">
          重新发起分析
        </el-button>
      </el-empty>
    </div>

    <!-- 报告内容 -->
    <template v-else>
      <!-- 风险提示 -->
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        class="risk-disclaimer"
      >
        <template #title>
          <span style="font-weight: bold;">报告由 AI 基于历史数据自动生成，仅供学习研究，不构成任何投资建议。市场有风险，投资需谨慎。</span>
        </template>
      </el-alert>

      <el-alert
        v-if="integrity.notice"
        type="warning"
        class="analysis-integrity"
        :title="integrity.notice"
        :closable="false"
        show-icon
      />
      <!-- 最终决策卡（structured_summary 优先，decision 兜底） -->
      <el-alert
        v-if="!hasDecision"
        class="decision-missing"
        title="本次未生成交易决策，请查看下方分析报告。"
        type="info"
        :closable="false"
        show-icon
      />
      <div v-else class="decision-section">
        <h4 class="section-title">🎯 分析参考</h4>
        <div class="decision-card">
          <div class="decision-main">
            <div class="decision-action">
              <span class="label">分析倾向:</span>
              <el-tag :type="actionTagType" size="large">{{ finalSignal || '暂无' }}</el-tag>
              <el-tag type="info" size="small" style="margin-left: 8px;">仅供参考</el-tag>
              <SettlementBadge :task-id="taskId" style="margin-left: 8px;" />
            </div>

            <div class="decision-metrics">
              <div class="metric-item">
                <span class="label">参考价格:</span>
                <span class="value">{{ (!integrity.fallback && structured?.key_indicators?.target_price) || decision?.target_price || '暂无' }}</span>
              </div>
              <div class="metric-item">
                <span class="label">模型置信度:</span>
                <span class="value">{{ confidenceText }}</span>
              </div>
              <div class="metric-item">
                <span class="label">风险评分:</span>
                <span class="value">{{ riskText }}</span>
              </div>
              <div v-if="structured?.data_cutoff" class="metric-item">
                <span class="label">数据截止:</span>
                <span class="value">{{ structured.data_cutoff }}</span>
              </div>
            </div>
          </div>

          <div class="decision-reasoning">
            <h5>分析依据:</h5>
            <p v-if="structured?.risk_assessment?.description">
              {{ readableReport(structured.risk_assessment.description) }}
            </p>
            <p v-else>{{ decision?.reasoning || decision?.reason || '暂无分析依据' }}</p>

            <!-- 关键指标 -->
            <div v-if="!integrity.fallback && structured?.key_indicators" class="key-indicators">
              <h5 class="key-indicators-title">🔑 关键点位参考:</h5>
              <div class="key-indicators-grid">
                <div class="key-indicator-item">
                  <span class="key-indicator-label">入场:</span>
                  <strong class="key-indicator-value">{{ structured.key_indicators.entry_price ?? '暂无' }}</strong>
                </div>
                <div class="key-indicator-item">
                  <span class="key-indicator-label">止损:</span>
                  <strong class="key-indicator-value">{{ structured.key_indicators.stop_loss ?? '暂无' }}</strong>
                </div>
                <div class="key-indicator-item">
                  <span class="key-indicator-label">支撑:</span>
                  <strong class="key-indicator-value">{{ structured.key_indicators.support_level ?? '暂无' }}</strong>
                </div>
                <div class="key-indicator-item">
                  <span class="key-indicator-label">阻力:</span>
                  <strong class="key-indicator-value">{{ structured.key_indicators.resistance_level ?? '暂无' }}</strong>
                </div>
              </div>
            </div>

            <el-alert type="info" :closable="false" style="margin-top: 12px;">
              <template #default>
                <span style="font-size: 13px;">💡 以上内容由 AI 基于历史数据自动生成，仅供学习研究，不构成任何投资建议。投资有风险，入市需谨慎。</span>
              </template>
            </el-alert>
          </div>
        </div>
      </div>

      <!-- 分析概览 -->
      <div v-if="structured?.analysis_summary || result?.summary" class="overview-section">
        <h4 class="section-title">📊 分析概览</h4>
        <div class="overview-card">
          <div v-if="structured?.analysis_summary || result?.summary" class="overview-summary">
            <h5>分析摘要:</h5>
            <div class="markdown-body" v-html="formatReportContent(readableReport(structured?.analysis_summary || result?.summary))"></div>
          </div>
          <div v-if="hasDecision && (usableSummary?.investment_recommendation || result?.recommendation)" class="overview-recommendation">
            <h5>投资建议:</h5>
            <p style="white-space: pre-wrap;">{{ readableReport(usableSummary?.investment_recommendation || result?.recommendation) }}</p>
          </div>
          <div v-if="structured?.uncertainty" class="overview-summary">
            <h5>不确定性说明:</h5>
            <p style="white-space: pre-wrap;">{{ structured.uncertainty }}</p>
          </div>
        </div>
      </div>

      <!-- 数据来源与参考（analysis_reference 兼容对象数组与旧版字符串数组） -->
      <div
        v-if="references.length || freshnessEntries.length || dataSourceList.length || experiences.injected.length || experiences.model.length || dataEvidence.length"
        class="overview-section"
      >
        <h4 class="section-title">📚 数据来源与参考</h4>
        <div class="overview-card">
          <div v-if="freshnessEntries.length" class="overview-summary">
            <h5>数据新鲜度:</h5>
            <ul>
              <li v-for="entry in freshnessEntries" :key="entry.key">
                <strong>{{ entry.key }}:</strong> {{ entry.value }}
              </li>
            </ul>
          </div>
          <div v-if="dataSourceList.length" class="overview-summary">
            <h5>数据来源清单:</h5>
            <ul>
              <li v-for="(src, idx) in dataSourceList" :key="idx">
                {{ src.domain }}<span v-if="src.source">（{{ src.source }}）</span>
                <span v-if="src.as_of"> · 截止 {{ src.as_of }}</span>
              </li>
            </ul>
          </div>
          <ReportExperiences :items="experiences" />
          <ReportDataEvidence :items="dataEvidence" :report-titles="reportTitleMap" />
          <div v-if="references.length" class="overview-summary">
            <h5>参考来源:</h5>
            <ul>
              <li v-for="(ref, idx) in references" :key="idx">
                <a
                  v-if="ref.url"
                  :href="ref.url"
                  target="_blank"
                  rel="noopener noreferrer"
                >{{ ref.title || ref.url }}</a>
                <strong v-else>{{ ref.title || ref.summary }}</strong>
                <p
                  v-if="ref.summary && ref.summary !== ref.title"
                  style="white-space: pre-wrap;"
                >{{ ref.summary }}</p>
              </li>
            </ul>
          </div>
        </div>
      </div>

      <!-- 详细分析报告（标题 report_titles 驱动，缺失时 agentDisplayNames 兜底） -->
      <div v-if="reportEntries.length" class="reports-section">
        <h4 class="section-title">📋 详细分析报告</h4>
        <el-tabs v-model="activeReportTab" type="card" class="report-tabs">
          <el-tab-pane
            v-for="(entry, idx) in reportEntries"
            :key="entry.key"
            :name="String(idx)"
            :label="entry.title"
            class="report-tab-pane"
          >
            <div class="report-header">
              <div class="report-title">
                <span class="report-icon">{{ entry.icon }}</span>
                <span class="report-name">{{ entry.title }}</span>
              </div>
              <div class="report-description">{{ entry.description }}</div>
            </div>
            <div class="report-content-wrapper">
              <div
                v-if="entry.html"
                class="report-content markdown-body"
                v-html="entry.html"
              ></div>
              <div v-else class="no-content">
                <el-empty description="暂无内容" />
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { analysisApi } from '@/api/analysis'
import { downloadReportFile, getReportFormatName } from '@/utils/reportDownload'
import SettlementBadge from '@/components/Settlement/SettlementBadge.vue'
import { renderMarkdown } from '@/utils/markdown'
import { loadAgentDisplayNames } from '@/utils/agentDisplayNames'
import { analysisIntegrity, readableReport } from '@/utils/analysisIntegrity'
import { analysisPoints, confidenceLabel, hasSummary, riskDisplay } from '@/utils/analysisScores'
import { resolveReportExperiences } from '@/utils/reportExperiences'
import ReportExperiences from '@/components/Analysis/ReportExperiences.vue'
import { resolveReportDataEvidence } from '@/utils/reportDataEvidence'
import ReportDataEvidence from '@/components/Analysis/ReportDataEvidence.vue'

/** 后端 GET /tasks/{id}/result 返回 data 的消费字段（app/routers/analysis.py final_result_data） */
interface TaskResultData {
  analysis_id?: string
  stock_symbol?: string
  stock_code?: string
  analysis_date?: string
  summary?: string
  recommendation?: string
  decision?: {
    action?: string
    decision_fallback?: boolean
    confidence?: number | null
    target_price?: string | number
    risk_score?: number | null
    reasoning?: string
    reason?: string
  } | Record<string, never>
  structured_summary?: {
    final_signal?: string
    model_confidence?: number | null
    degraded?: boolean
    degraded_inputs?: string[]
    summary_fallback?: boolean
    analysis_summary?: string
    investment_recommendation?: string
    risk_assessment?: { level?: string | null; score?: number | null; description?: string }
    key_indicators?: {
      target_price?: string | number
      entry_price?: string | number
      stop_loss?: string | number
      support_level?: string | number
      resistance_level?: string | number
    }
    analysis_reference?: unknown[]
    data_cutoff?: string
    freshness?: Record<string, unknown>
    uncertainty?: string
    non_investment_advice?: boolean
    experience_refs?: unknown[]
    injected_experiences?: unknown[]
    data_sources?: unknown[]
    data_evidence?: unknown
  } | Record<string, never>
  reports?: Record<string, string>
  report_titles?: Record<string, string>
  state?: Record<string, unknown>
  [key: string]: unknown
}

interface ReportEntry {
  key: string
  title: string
  icon: string
  description: string
  html: string
}

const props = withDefaults(defineProps<{
  taskId: string
  visible: boolean
  status?: string
}>(), {
  status: '',
})

const emit = defineEmits<{ restart: [] }>()

const loading = ref(false)
const loadError = ref('')
const loaded = ref(false)
const result = ref<TaskResultData | null>(null)
const activeReportTab = ref('0')

// 首次可见时拉取（详情页切到报告 tab / 完成自动切换时触发）
watch(
  () => props.visible,
  (v) => {
    if (v && !loaded.value && !loading.value) void load()
  },
  { immediate: true },
)
onMounted(() => {
  if (props.visible && !loaded.value && !loading.value) void load()
})

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const res = await analysisApi.getTaskResult(props.taskId)
    result.value = (res.data ?? {}) as TaskResultData
    loaded.value = true
  } catch (e: unknown) {
    loadError.value = `报告加载失败：${e instanceof Error ? e.message : String(e)}`
  } finally {
    loading.value = false
  }
}

const structured = computed(() => {
  const s = result.value?.structured_summary
  return s && Object.keys(s).length ? s : null
})
const decision = computed(() => {
  const d = result.value?.decision
  return d && d.decision_fallback !== true && Object.keys(d).length ? d : null
})
const SIGNAL_LABELS: Record<string, string> = { Buy: '买入', Sell: '卖出', Hold: '持有' }
const integrity = computed(() => analysisIntegrity(structured.value, result.value?.reports, result.value?.summary))
const finalSignal = computed(() => {
  const raw = (!integrity.value.fallback && structured.value?.final_signal) || decision.value?.action || ''
  return SIGNAL_LABELS[raw] || raw
})
const actionTagType = computed((): 'primary' | 'success' | 'warning' | 'info' | 'danger' => {
  const actionTypes: Record<string, 'primary' | 'success' | 'warning' | 'info' | 'danger'> = {
    买入: 'success',
    持有: 'warning',
    卖出: 'danger',
    观望: 'info',
  }
  return actionTypes[finalSignal.value] || 'info'
})
const usableSummary = computed(() => integrity.value.fallback ? null : structured.value)
const hasDecision = computed(() => Boolean(finalSignal.value || hasSummary(usableSummary.value) || decision.value))
const confidenceText = computed(() =>
  confidenceLabel(analysisPoints(usableSummary.value, decision.value?.confidence)),
)
const riskText = computed(() => {
  if (!hasSummary(usableSummary.value)) return confidenceLabel(analysisPoints(null, decision.value?.risk_score))
  const { level, score } = riskDisplay(usableSummary.value)
  return [level ? level + '风险' : null, score != null ? score + '/10' : null].filter(Boolean).join(' · ') || '暂无'
})

interface AnalysisReferenceItem {
  title: string
  url: string
  summary: string
}

interface DataSourceItem {
  domain: string
  source: string
  as_of: string
}

// analysis_reference 兼容对象 {title, url, summary} 与旧版字符串两种形态
function normalizeReferences(raw: unknown): AnalysisReferenceItem[] {
  if (!Array.isArray(raw)) return []
  const items: AnalysisReferenceItem[] = []
  for (const item of raw) {
    if (typeof item === 'string') {
      items.push({ title: item, url: '', summary: item })
    } else if (item && typeof item === 'object') {
      const obj = item as Record<string, unknown>
      const title = obj.title == null ? '' : String(obj.title)
      const url = obj.url == null ? '' : String(obj.url)
      const summary = obj.summary == null ? title : String(obj.summary)
      items.push({ title, url, summary: summary || title })
    } else if (item != null) {
      const text = String(item)
      items.push({ title: text, url: '', summary: text })
    }
  }
  return items.filter((r) => r.title || r.summary)
}

function formatFreshnessValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : String(v)}`)
      .join(', ')
  }
  return String(value)
}

const references = computed(() => normalizeReferences(structured.value?.analysis_reference))
const freshnessEntries = computed(() => {
  const f = structured.value?.freshness
  if (!f || typeof f !== 'object' || Array.isArray(f)) return []
  return Object.entries(f as Record<string, unknown>).map(([key, value]) => ({
    key,
    value: formatFreshnessValue(value),
  }))
})
const experiences = computed(() => resolveReportExperiences(structured.value))
const dataEvidence = computed(() => resolveReportDataEvidence(structured.value))

const dataSourceList = computed<DataSourceItem[]>(() => {
  const raw = structured.value?.data_sources
  if (!Array.isArray(raw)) return []
  const items: DataSourceItem[] = []
  for (const item of raw) {
    if (typeof item === 'string') {
      items.push({ domain: item, source: '', as_of: '' })
    } else if (item && typeof item === 'object') {
      const obj = item as Record<string, unknown>
      const domain = obj.domain == null ? '' : String(obj.domain)
      const source = obj.source == null ? '' : String(obj.source)
      const asOf = obj.as_of ?? obj.cutoff
      items.push({ domain, source, as_of: asOf == null ? '' : String(asOf) })
    }
  }
  return items.filter((x) => x.domain || x.source)
})

// ── 报告条目（标题 report_titles 驱动；缺失时 loadAgentDisplayNames 兜底；都无则用 key） ──
// 图标/描述是纯装饰映射，不承载智能体中文显示名（名称一律来自后端）
const REPORT_ICON: Record<string, string> = {
  bull_researcher: '🐂',
  bear_researcher: '🐻',
  research_team_decision: '🔬',
  trader_investment_plan: '💼',
  risky_analyst: '⚡',
  safe_analyst: '🛡️',
  neutral_analyst: '⚖️',
  risk_management_decision: '👔',
  final_trade_decision: '🎯',
  investment_plan: '📋',
}
// fallback 名称映射（report_titles 缺失时；含 *_report 键别名）
const agentNames = ref<Record<string, string>>({})
watch(
  loaded,
  (v) => {
    if (!v) return
    // report_titles 未覆盖全部 key 时也要兜底（部分覆盖场景按 key 缺失加载）
    const reportsData = (result.value?.reports ?? result.value?.state ?? {}) as Record<string, unknown>
    const uncovered = Object.keys(reportsData).some(k => !result.value?.report_titles?.[k])
    if (!uncovered) return
    loadAgentDisplayNames()
      .then((m) => {
        agentNames.value = m
      })
      .catch(() => {
        agentNames.value = {}
      })
  },
  { immediate: true },
)

const reportEntries = computed<ReportEntry[]>(() => {
  const r = result.value
  if (!r) return []
  const reportsData: Record<string, unknown> =
    (r.reports && typeof r.reports === 'object' && Object.keys(r.reports).length
      ? r.reports
      : (r.state ?? {})) as Record<string, unknown>
  const titles = r.report_titles ?? {}

  const keys = Object.keys(reportsData).filter((k) => {
    const v = reportsData[k]
    // state 兜底时过滤非报告字段与空值
    return v !== null && v !== undefined && String(v).trim() !== ''
  })

  return keys.map((key) => {
    const title = titles[key] || agentNames.value[key] || key
    return {
      key,
      title,
      icon: REPORT_ICON[key] || '📊',
      description: '详细分析报告',
      html: formatReportContent(readableReport(reportsData[key])),
    }
  })
})

// 证据按 report_key 显示对应的报告标题（与“详细分析报告”标签页同名）
const reportTitleMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {}
  for (const entry of reportEntries.value) map[entry.key] = entry.title
  return map
})

function formatReportContent(content: unknown): string {
  if (!content) return ''
  let text: string
  if (typeof content === 'string') {
    text = content
  } else if (typeof content === 'object' && content !== null && 'judge_decision' in (content as Record<string, unknown>)) {
    text = String((content as Record<string, unknown>).judge_decision ?? '')
  } else if (typeof content === 'object') {
    text = JSON.stringify(content, null, 2)
  } else {
    text = String(content)
  }
  try {
    return renderMarkdown(text)
  } catch {
    const escaped = text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    return `<pre style="white-space: pre-wrap; font-family: inherit;">${escaped}</pre>`
  }
}

const isEmpty = computed(() =>
  loaded.value && !loadError.value && !reportEntries.value.length && !structured.value && !decision.value,
)
const emptyDescription = computed(() =>
  props.status === 'cancelled' ? '任务已取消，未生成分析报告' : '暂无分析报告',
)

// ── 下载（迁移自 SingleAnalysis downloadReport；reportId = taskId，供 TaskDetail 顶栏 dropdown 调用） ──
/** 从错误中提取可展示文案（reportsApi.download 已把后端 detail 解析进 Error.message） */
function errorMessageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err || '未知错误')
}

const downloading = ref(false)
async function download(format: string = 'markdown') {
  // 以 loaded 为准：接口成功但空对象也不应产出空报告文件
  if (!loaded.value || !result.value) {
    ElMessage.error('报告尚未生成，无法下载')
    return
  }
  if (downloading.value) return
  // 一次性拍下任务号、代码、日期与格式，避免等待期间切换任务导致文件名串用
  const reportId = props.taskId
  const code =
    (result.value.stock_symbol as string) ||
    (result.value.stock_code as string) ||
    String(result.value.symbol ?? '') ||
    'stock'
  const analysisDate = result.value.analysis_date
  const formatName = getReportFormatName(format)
  downloading.value = true
  const loadingMsg = ElMessage({
    message: `正在生成${formatName}格式报告...`,
    type: 'info',
    duration: 0,
  })
  try {
    await downloadReportFile({ reportId, code: String(code), analysisDate, format })
    ElMessage.success(`${formatName}报告下载成功`)
  } catch (err: unknown) {
    console.error('下载报告出错:', err)
    ElMessage.error(`下载报告失败: ${errorMessageOf(err)}`)
  } finally {
    loadingMsg.close()
    downloading.value = false
  }
}

defineExpose({ download, reload: load })
</script>

<style scoped>
.task-report-panel {
  padding: 4px 0 12px;
}

.panel-loading {
  min-height: 200px;
  padding: 16px 0;
}

.panel-error {
  padding: 16px 0;
}

.panel-empty {
  padding: 24px 0;
}

.risk-disclaimer {
  margin-bottom: 16px;
}

.section-title {
  margin: 16px 0 8px;
}

/* ── 决策卡（样式迁移自 SingleAnalysis） ── */
.decision-card {
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
  padding: 16px;
}

.decision-action {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-bottom: 12px;
}

.decision-action .label,
.decision-metrics .label,
.key-indicator-label {
  color: var(--el-text-color-secondary);
}

.decision-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 32px;
  margin-bottom: 12px;
}

.metric-item .value {
  font-weight: 600;
}

.decision-reasoning p {
  margin: 4px 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.key-indicators {
  margin-top: 12px;
}

.key-indicators-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 8px;
  margin-top: 8px;
}

.key-indicator-item {
  background: var(--el-fill-color);
  border-radius: 6px;
  padding: 6px 10px;
  display: flex;
  gap: 6px;
  align-items: center;
}

/* ── 概览 / 报告 ── */
.overview-card {
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
  padding: 12px 16px;
}

.overview-card p {
  margin: 4px 0 12px;
  word-break: break-word;
}

.reports-section {
  margin-top: 8px;
}

.report-header {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 4px;
}

.report-title {
  font-weight: 600;
}

.report-icon {
  margin-right: 6px;
}

.report-description {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.report-content-wrapper {
  padding: 8px 4px 16px;
}

.report-content {
  line-height: 1.7;
  word-break: break-word;
}

.report-content :deep(pre) {
  overflow-x: auto;
  max-width: 100%;
}

.report-content :deep(table) {
  max-width: 100%;
}

.no-content {
  padding: 24px 0;
}
</style>
