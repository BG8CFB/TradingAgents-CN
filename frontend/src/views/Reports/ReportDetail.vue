<template>
  <div class="report-detail">
    <!-- 加载状态 -->
    <div v-if="loading" class="loading-container">
      <el-skeleton :rows="10" animated />
    </div>

    <!-- 报告内容 -->
    <div v-else-if="report" class="report-content">
      <!-- 报告头部 -->
      <el-card class="report-header" shadow="never">
        <div class="header-content">
          <div class="title-section">
            <h1 class="report-title">
              <el-icon><Document /></el-icon>
              {{ report.stock_name || report.stock_symbol }} 分析报告
            </h1>
            <div class="report-meta">
              <el-tag type="primary">{{ report.stock_symbol }}</el-tag>
              <el-tag v-if="report.stock_name && report.stock_name !== report.stock_symbol" type="info">{{ report.stock_name }}</el-tag>
              <el-tag type="success">{{ getStatusText(report.status) }}</el-tag>
              <SettlementBadge v-if="report.task_id" :key="report.task_id" :task-id="report.task_id" style="margin-left: 8px;" />
              <span class="meta-item">
                <el-icon><Calendar /></el-icon>
                {{ formatTime(report.created_at) }}
              </span>
              <span class="meta-item">
                <el-icon><User /></el-icon>
                <span>{{ analystBasisLabel }} {{ formatAnalysts(report.analysts) || '无记录' }}</span>
              </span>
              <span v-if="report.model_info && report.model_info !== 'Unknown'" class="meta-item">
                <el-icon><Cpu /></el-icon>
                <el-tooltip :content="getModelDescription(report.model_info)" placement="top">
                  <el-tag type="info" style="cursor: help;">{{ report.model_info }}</el-tag>
                </el-tooltip>
              </span>
              <span v-if="report.tokens_used" class="meta-item">
                <el-icon><Coin /></el-icon>
                Token 用量 {{ formatTokenUsage(report) }}
              </span>
            </div>
          </div>
          
          <div class="action-section">
            <el-dropdown trigger="click" @command="downloadReport">
              <el-button type="primary" :loading="downloading" :disabled="downloading">
                <el-icon><Download /></el-icon>
                下载报告
                <el-icon class="el-icon--right"><arrow-down /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="markdown">
                    <el-icon><document /></el-icon> Markdown
                  </el-dropdown-item>
                  <el-dropdown-item command="docx">
                    <el-icon><document /></el-icon> Word 文档
                  </el-dropdown-item>
                  <el-dropdown-item command="pdf">
                    <el-icon><document /></el-icon> PDF
                  </el-dropdown-item>
                  <el-dropdown-item command="json" divided>
                    <el-icon><document /></el-icon> JSON (原始数据)
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <el-button @click="goBack">
              <el-icon><Back /></el-icon>
              返回
            </el-button>
          </div>
        </div>
      </el-card>

      <!-- 风险提示 -->
      <div class="risk-disclaimer">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
        >
          <template #title>
            <div class="disclaimer-content">
              <div class="disclaimer-text">
                <p style="margin: 0 0 8px 0;"><strong>重要风险提示与免责声明</strong></p>
                <ul style="margin: 0; padding-left: 20px; line-height: 1.8;">
                  <li><strong>学习工具：</strong>本系统为股票分析学习研究工具，使用AI技术对公开市场数据进行分析，不具备证券投资咨询资质，不提供证券投资顾问服务。</li>
                  <li><strong>非投资建议：</strong>所有分析结果、评分、建议均由 AI 自动生成，仅供学习研究与技术交流，不构成任何买卖建议或投资决策依据。</li>
                  <li><strong>数据局限性：</strong>分析基于历史数据和公开信息，可能存在延迟、不完整或不准确的情况，无法预测未来市场走势。</li>
                  <li><strong>投资风险：</strong>股票投资存在市场风险、流动性风险、政策风险等多种风险，可能导致本金损失。</li>
                  <li><strong>独立决策：</strong>投资者应基于自身风险承受能力、投资目标和财务状况独立做出投资决策。</li>
                  <li><strong>专业咨询：</strong>重大投资决策建议咨询具有合法资质的专业投资顾问或金融机构。</li>
                  <li><strong>责任声明：</strong>使用本工具产生的任何投资决策及其后果由投资者自行承担，本系统不承担任何责任。</li>
                </ul>
              </div>
            </div>
          </template>
        </el-alert>
      </div>

      <!-- 关键指标 -->
      <el-card class="metrics-card" shadow="never">
        <template #header>
          <div class="card-header">
            <el-icon><TrendCharts /></el-icon>
            <span>关键指标</span>
          </div>
        </template>
        <el-alert
          v-if="integrity.notice"
          class="analysis-integrity"
          type="warning"
          :title="integrity.notice"
          :closable="false"
          show-icon
        />
        <div class="metrics-content">
          <el-row :gutter="24">
            <!-- 分析参考 -->
            <el-col :span="8">
              <div class="metric-item">
                <div class="metric-label">
                  <el-icon><TrendCharts /></el-icon>
                  分析参考
                  <el-tooltip content="基于AI模型的分析倾向，仅供参考，不构成投资建议" placement="top">
                    <el-icon style="margin-left: 4px; cursor: help; font-size: 14px;"><QuestionFilled /></el-icon>
                  </el-tooltip>
                </div>
                <div class="recommendation-value markdown-content" v-html="renderSafeMarkdown(integrity.fallback ? '暂无汇总结论' : readableReport(report.recommendation || '暂无'))"></div>
                <div style="margin-top: 8px;">
                  <el-tag type="info" size="small">仅供参考</el-tag>
                </div>
              </div>
            </el-col>

            <!-- 风险评估 -->
            <el-col :span="8">
              <div class="metric-item risk-item">
                <div class="metric-label">
                  <el-icon><Warning /></el-icon>
                  风险评估
                  <el-tooltip content="基于历史数据的风险评估，实际风险可能更高" placement="top">
                    <el-icon style="margin-left: 4px; cursor: help; font-size: 14px;"><QuestionFilled /></el-icon>
                  </el-tooltip>
                </div>
                <div class="risk-display">
                  <div class="risk-stars">
                    <el-icon
                      v-for="star in 5"
                      :key="star"
                      class="star-icon"
                      :class="{ active: star <= getRiskStars(report.risk_level || '中等') }"
                    >
                      <StarFilled />
                    </el-icon>
                  </div>
                  <div class="risk-label" :style="{ color: getRiskColor(report.risk_level || '中等') }">
                    {{ report.risk_level || '中等' }}风险
                  </div>
                  <!-- 风险评估详情（原独立区块合并入卡片） -->
                  <div v-if="report.structured_summary?.risk_assessment" class="risk-detail">
                    <div v-if="report.structured_summary.risk_assessment.score != null" class="risk-score-row">
                      <span class="risk-score-label">评分 {{ report.structured_summary.risk_assessment.score }}/10</span>
                      <el-progress
                        class="risk-progress-bar"
                        :percentage="(report.structured_summary.risk_assessment.score || 0) * 10"
                        :stroke-width="8"
                        :color="getRiskProgressColor(report.structured_summary.risk_assessment.score || 0)"
                      />
                    </div>
                    <p v-if="report.structured_summary.risk_assessment.description" class="risk-detail-desc">
                      {{ readableReport(report.structured_summary.risk_assessment.description) }}
                    </p>
                  </div>
                </div>
              </div>
            </el-col>

            <!-- 模型置信度 -->
            <el-col :span="8">
              <div class="metric-item confidence-item">
                <div class="metric-label">
                  <el-icon><DataAnalysis /></el-icon>
                  模型置信度
                  <el-tooltip content="基于AI模型计算的置信度，不代表实际投资成功率" placement="top">
                    <el-icon style="margin-left: 4px; cursor: help; font-size: 14px;"><QuestionFilled /></el-icon>
                  </el-tooltip>
                </div>
                <div v-if="integrity.fallback" class="metric-value">暂无</div>
                <div v-else class="confidence-display">
                  <el-progress
                    type="circle"
                    :percentage="normalizeConfidenceScore(report.confidence_score || 0)"
                    :width="120"
                    :stroke-width="10"
                    :color="getConfidenceColor(normalizeConfidenceScore(report.confidence_score || 0))"
                  >
                    <template #default="{ percentage }">
                      <span class="confidence-text">
                        <span class="confidence-number">{{ percentage }}</span>
                        <span class="confidence-unit">分</span>
                      </span>
                    </template>
                  </el-progress>
                  <div class="confidence-label">{{ getConfidenceLabel(normalizeConfidenceScore(report.confidence_score || 0)) }}</div>
                </div>
              </div>
            </el-col>
          </el-row>

          <!-- 关键要点 -->
          <div v-if="report.key_points && report.key_points.length > 0" class="key-points">
            <h4>
              <el-icon><List /></el-icon>
              关键要点
            </h4>
            <ul>
              <li v-for="(point, index) in report.key_points" :key="index">
                <el-icon class="point-icon"><Check /></el-icon>
                {{ point }}
              </li>
            </ul>
          </div>

          <!-- 🔥 关键点位参考（来自结构化总结） -->
          <div v-if="!integrity.fallback && report.structured_summary?.key_indicators" class="key-indicators-section">
            <h4>
              <el-icon><TrendCharts /></el-icon>
              关键点位参考
              <el-tooltip content="基于AI模型分析的参考点位，仅供参考，不构成投资建议" placement="top">
                <el-icon style="margin-left: 4px; cursor: help; font-size: 14px;"><QuestionFilled /></el-icon>
              </el-tooltip>
            </h4>
            <div class="key-indicators-grid">
              <div class="indicator-item">
                <span class="indicator-label">入场价格:</span>
                <span class="indicator-value">{{ report.structured_summary.key_indicators.entry_price || 'N/A' }}</span>
              </div>
              <div class="indicator-item">
                <span class="indicator-label">目标价格:</span>
                <span class="indicator-value">{{ report.structured_summary.key_indicators.target_price || 'N/A' }}</span>
              </div>
              <div class="indicator-item">
                <span class="indicator-label">止损价格:</span>
                <span class="indicator-value">{{ report.structured_summary.key_indicators.stop_loss || 'N/A' }}</span>
              </div>
              <div class="indicator-item">
                <span class="indicator-label">支撑位:</span>
                <span class="indicator-value">{{ report.structured_summary.key_indicators.support_level || 'N/A' }}</span>
              </div>
              <div class="indicator-item">
                <span class="indicator-label">阻力位:</span>
                <span class="indicator-value">{{ report.structured_summary.key_indicators.resistance_level || 'N/A' }}</span>
              </div>
            </div>
            <el-tag type="info" size="small" style="margin-top: 8px;">仅供参考，不构成投资建议</el-tag>
          </div>
        </div>
      </el-card>

      <!-- 分析前数据刷新状态（仅呈现固定文案、状态与记录数） -->
      <el-card
        v-if="prefetchView"
        class="prefetch-card"
        shadow="never"
      >
        <template #header>
          <div class="card-header">
            <el-icon><InfoFilled /></el-icon>
            <span>分析前数据刷新</span>
            <span v-if="report.prefetch_status?.checked_at" class="prefetch-time">
              {{ formatTime(report.prefetch_status.checked_at) }}
            </span>
          </div>
        </template>
        <div class="prefetch-content">
          <el-alert
            :type="prefetchView.type"
            :title="prefetchView.title"
            :closable="false"
            show-icon
          >
            <div class="prefetch-message">{{ prefetchView.message }}</div>
          </el-alert>
          <details v-if="prefetchView.domains.length" class="prefetch-details">
            <summary>查看 {{ prefetchView.domains.length }} 个数据域的刷新结果</summary>
            <ul class="prefetch-domains">
              <li v-for="domain in prefetchView.domains" :key="domain.domain">
                <span class="prefetch-domain-name">{{ domain.label }}</span>
                <span class="prefetch-domain-status" :data-status="domain.status">{{ domain.statusText }}</span>
                <span v-if="domain.recordCountText" class="prefetch-domain-count">{{ domain.recordCountText }}</span>
                <span v-if="domain.note" class="prefetch-domain-note">{{ domain.note }}</span>
              </li>
            </ul>
          </details>
        </div>
      </el-card>

      <!-- 数据来源与不确定性（新契约字段 + analysis_reference 对象/字符串兼容） -->
      <el-card
        v-if="hasStructuredMeta"
        class="summary-card"
        shadow="never"
      >
        <template #header>
          <div class="card-header">
            <el-icon><InfoFilled /></el-icon>
            <span>数据来源与不确定性</span>
          </div>
        </template>
        <div class="summary-content">
          <p v-if="structuredSummary?.data_cutoff">
            <strong>数据截止时间：</strong>{{ structuredSummary.data_cutoff }}
          </p>
          <p v-if="structuredSummary?.uncertainty">
            <strong>不确定性说明：</strong>{{ structuredSummary.uncertainty }}
          </p>
          <ReportExperiences :items="experiences" />
          <ReportDataEvidence :items="reportDataEvidence" :report-titles="reportTitleMap" />
          <div v-if="reportFreshnessEntries.length" style="margin-top: 12px;">
            <strong>数据新鲜度：</strong>
            <ul>
              <li v-for="entry in reportFreshnessEntries" :key="entry.key">
                {{ entry.key }}: {{ entry.value }}
              </li>
            </ul>
          </div>
          <div v-if="reportDataSources.length" style="margin-top: 12px;">
            <strong>数据来源清单：</strong>
            <ul>
              <li v-for="(src, idx) in reportDataSources" :key="idx">
                {{ src.domain }}<span v-if="src.source">（{{ src.source }}）</span>
                <span v-if="src.as_of"> · 截止 {{ src.as_of }}</span>
              </li>
            </ul>
          </div>
          <div v-if="reportReferences.length" style="margin-top: 12px;">
            <strong>参考来源：</strong>
            <ul>
              <li v-for="(ref, idx) in reportReferences" :key="idx">
                <a
                  v-if="ref.url"
                  :href="ref.url"
                  target="_blank"
                  rel="noopener noreferrer"
                >{{ ref.title || ref.url }}</a>
                <span v-else style="font-weight: 600;">{{ ref.title || ref.summary }}</span>
                <span v-if="ref.summary && ref.summary !== ref.title"> — {{ ref.summary }}</span>
              </li>
            </ul>
          </div>
        </div>
      </el-card>

      <!-- 报告摘要 -->
      <el-card v-if="report.summary" class="summary-card" shadow="never">
        <template #header>
          <div class="card-header">
            <el-icon><InfoFilled /></el-icon>
            <span>执行摘要</span>
          </div>
        </template>
        <div class="summary-content markdown-content" v-html="renderSafeMarkdown(readableReport(report.summary))"></div>
      </el-card>

      <!-- 报告模块 -->
      <el-card class="modules-card" shadow="never">
        <template #header>
          <div class="card-header">
            <el-icon><Files /></el-icon>
            <span>分析报告</span>
          </div>
        </template>
        
        <el-tabs v-model="activeModule" type="border-card">
          <el-tab-pane
            v-for="moduleName in sortedReportKeys"
            :key="moduleName"
            :label="getModuleDisplayName(moduleName)"
            :name="moduleName"
          >
            <div class="module-content">
              <div v-if="typeof report.reports?.[moduleName] === 'string'" class="markdown-content">
                <div v-html="renderSafeMarkdown(readableReport(report.reports?.[moduleName] ?? ''))"></div>
              </div>
              <div v-else class="json-content">
                <pre>{{ JSON.stringify(report.reports?.[moduleName], null, 2) }}</pre>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </el-card>
    </div>

    <!-- 错误状态 -->
    <div v-else class="error-container">
      <el-result
        icon="error"
        title="报告加载失败"
        sub-title="请检查报告ID是否正确或稍后重试"
      >
        <template #extra>
          <el-button type="primary" @click="goBack">返回列表</el-button>
        </template>
      </el-result>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { configApi, type LLMConfig } from '@/api/config'
import { normalizeAnalystId } from '@/constants/analysts'
import { DOMAIN_LABELS } from '@/api/marketData'
import { loadAgentDisplayNames } from '@/utils/agentDisplayNames'
import {
  Document,
  Calendar,
  User,
  Download,
  Back,
  InfoFilled,
  TrendCharts,
  Files,
  DataAnalysis,
  Warning,
  StarFilled,
  List,
  Check,
  Cpu,
  Coin,
  QuestionFilled,
  ArrowDown
} from '@element-plus/icons-vue'
import { reportsApi } from '@/api/reports'
import { downloadReportFile, getReportFormatName } from '@/utils/reportDownload'
import SettlementBadge from '@/components/Settlement/SettlementBadge.vue'
import { renderMarkdown } from '@/utils/markdown'
import { analysisIntegrity, readableReport } from '@/utils/analysisIntegrity'
import { resolveReportExperiences } from '@/utils/reportExperiences'
import ReportExperiences from '@/components/Analysis/ReportExperiences.vue'
import { resolveReportDataEvidence } from '@/utils/reportDataEvidence'
import ReportDataEvidence from '@/components/Analysis/ReportDataEvidence.vue'


// 路由
const route = useRoute()
const router = useRouter()

// 报告数据类型
interface ReportData {
  success?: boolean
  data?: any
  stock_name?: string
  stock_symbol?: string
  status?: string
  created_at?: string
  task_id?: string
  analysts?: string | string[]
  analysts_basis?: 'executed' | 'planned' | 'selected'
  model_info?: string
  recommendation?: string
  summary?: string
  structured_summary?: any
  prefetch_status?: {
    enabled?: boolean
    status?: string
    reason?: string
    error?: string | null
    checked_at?: string
    domains?: Record<string, {
      status?: string
      reason?: string
      record_count?: number
      error?: string | null
    }>
    degraded_domains?: string[]
  } | null
  reports?: Record<string, any>
  risk_level?: string
  confidence_score?: number | string
  key_points?: string[]
  key_indicators?: any
  risk_assessment?: any
  [key: string]: any
}

// 响应式数据
const loading = ref(true)
const downloading = ref(false)
const report = ref<ReportData | null>(null)
const activeModule = ref('')
const llmConfigs = ref<LLMConfig[]>([]) // 存储所有模型配置
const analystNameMap = ref<Record<string, string>>({})

// 模块排序权重：按阶段 1→2→3→4 排列
const MODULE_ORDER: Record<string, number> = {
  // 阶段 1：分析师报告（*_report 后缀，权重 100 档，由动态分析师配置决定子序号）
  // 阶段 2：研究团队
  bull_researcher: 200,
  bear_researcher: 201,
  research_team_decision: 202,
  // 阶段 3：风险管理
  risky_analyst: 300,
  safe_analyst: 301,
  neutral_analyst: 302,
  risk_management_decision: 303,
  risk_manager_decision: 303,
  // 阶段 4：交易员与最终决策
  trader_investment_plan: 400,
  investment_plan: 400,
  final_trade_decision: 401,
}

const getModuleWeight = (key: string): number => {
  if (MODULE_ORDER[key] !== undefined) return MODULE_ORDER[key]
  // 阶段1分析师报告 (*_report 后缀)
  if (key.endsWith('_report')) return 150
  return 999
}

const sortedReportKeys = computed(() => {
  if (!report.value?.reports) return []
  return Object.keys(report.value.reports).sort((a, b) => getModuleWeight(a) - getModuleWeight(b))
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

const structuredSummary = computed<Record<string, any> | null>(() => {
  const s = report.value?.structured_summary
  return s && typeof s === 'object' && Object.keys(s).length ? s : null
})
const reportReferences = computed(() => normalizeReferences(structuredSummary.value?.analysis_reference))
const experiences = computed(() => resolveReportExperiences(structuredSummary.value))
const integrity = computed(() => analysisIntegrity(structuredSummary.value, report.value?.reports, report.value?.summary))
const reportFreshnessEntries = computed(() => {
  const f = structuredSummary.value?.freshness
  if (!f || typeof f !== 'object' || Array.isArray(f)) return []
  return Object.entries(f as Record<string, unknown>).map(([key, value]) => ({
    key,
    value: formatFreshnessValue(value),
  }))
})
interface PrefetchDomainView {
  domain: string
  label: string
  status: string
  statusText: string
  recordCountText: string
  note: string
}

interface PrefetchView {
  type: 'success' | 'warning' | 'error'
  title: string
  message: string
  domains: PrefetchDomainView[]
}

const PREFETCH_DOMAIN_STATUS_TEXT: Record<string, string> = {
  refreshed: '已刷新',
  fresh: '已是最新',
  failed: '上游刷新失败',
  timeout: '刷新超时',
  no_data: '未取得数据',
  skipped: '未执行刷新',
  unknown: '未能确认',
}

const prefetchDomainStatusText = (status: string, reason: string): string => {
  if (reason === 'historical_skip') return '历史模式跳过'
  if (reason === 'in_progress') return '已有刷新任务'
  return PREFETCH_DOMAIN_STATUS_TEXT[status] || '未能确认'
}

const prefetchDomainNote = (status: string, reason: string): string => {
  if (reason === 'historical_skip') return '历史分析不刷新无时点字段的当前快照'
  if (reason === 'in_progress') return '另一刷新正在进行，本轮未等待'
  if (status === 'unknown') return '缺少结果记录，无法确认是否刷新'
  return ''
}

const prefetchView = computed<PrefetchView | null>(() => {
  const st = report.value?.prefetch_status
  if (!st || typeof st !== 'object') return null
  const rawDomains = st.domains && typeof st.domains === 'object' ? st.domains : {}
  const domains: PrefetchDomainView[] = Object.entries(rawDomains)
    .filter(([name, item]) => Boolean(name) && !name.startsWith('_') && Boolean(item) && typeof item === 'object')
    .map(([name, rawItem]) => {
      const item = rawItem as { status?: string; reason?: string; record_count?: number }
      const status = typeof item.status === 'string' ? item.status : 'unknown'
      const reason = typeof item.reason === 'string' ? item.reason : ''
      const count = typeof item.record_count === 'number' && Number.isFinite(item.record_count)
        ? Math.max(0, Math.floor(item.record_count))
        : null
      return {
        domain: name,
        label: DOMAIN_LABELS[name] || name,
        status,
        statusText: prefetchDomainStatusText(status, reason),
        recordCountText: status === 'refreshed' && count !== null ? `写入 ${count} 条` : '',
        note: prefetchDomainNote(status, reason),
      }
    })
  const degradedCount = domains.filter(d => d.status !== 'refreshed' && d.status !== 'fresh').length
  const enabled = st.enabled !== false
  const status = typeof st.status === 'string' ? st.status : 'unknown'
  const reason = typeof st.reason === 'string' ? st.reason : ''

  if (!enabled || status === 'skipped') {
    return {
      type: 'warning',
      title: '分析前未执行数据刷新（使用库内已有数据）',
      message: '分析时只读取标准库中的已有记录。',
      domains,
    }
  }
  if (status === 'failed') {
    if (!domains.length) {
      return {
        type: 'error',
        title: '未能确认分析前数据刷新结果',
        message: '该记录未包含各数据域刷新结果，无法确认刷新是否完成。请结合下方数据来源核对。',
        domains,
      }
    }
    const title = reason === 'all_timeout'
      ? '分析前数据刷新超时'
      : '分析前数据刷新失败'
    return {
      type: 'error',
      title,
      message: '本次刷新未取得可用结果。已有报告可能缺少数据，请核对引用日期。',
      domains,
    }
  }
  if (status === 'completed' && domains.length) {
    if (degradedCount > 0) {
      return {
        type: 'warning',
        title: `${degradedCount} 个数据域未取得新数据`,
        message: '跳过、未取得数据或刷新失败的项目可能沿用库内记录，也可能缺失。请核对报告引用的日期和来源。',
        domains,
      }
    }
    return {
      type: 'success',
      title: '分析前数据刷新已完成',
      message: '各数据域均有刷新结果记录。',
      domains,
    }
  }
  return {
    type: 'warning',
    title: '未能确认分析前数据刷新状态',
    message: '缺少可识别的刷新状态记录，无法确认分析前是否完成刷新。',
    domains,
  }
})

const reportDataSources = computed<DataSourceItem[]>(() => {
  const raw = structuredSummary.value?.data_sources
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
const reportDataEvidence = computed(() => resolveReportDataEvidence(structuredSummary.value))
// 证据按 report_key 显示对应模块标题（复用分析报告标签页的名称规则）
const reportTitleMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {}
  for (const key of sortedReportKeys.value) map[key] = getModuleDisplayName(key)
  for (const item of reportDataEvidence.value) {
    for (const use of item.uses) {
      if (!map[use.report_key]) map[use.report_key] = getModuleDisplayName(use.report_key)
    }
  }
  return map
})
const hasStructuredMeta = computed(() => Boolean(
  structuredSummary.value?.data_cutoff
  || structuredSummary.value?.uncertainty
  || reportReferences.value.length
  || reportFreshnessEntries.value.length
  || reportDataSources.value.length
  || experiences.value.injected.length
  || experiences.value.model.length
  || reportDataEvidence.value.length,
))

// 获取模型配置列表
const fetchLLMConfigs = async () => {
  try {
    const response = await configApi.getSystemConfig()
    if (response.success && response.data?.llm_configs) {
      llmConfigs.value = response.data.llm_configs
    }
  } catch (error) {
    console.error('获取模型配置失败:', error)
  }
}

// 获取智能体显示名映射（阶段 1-3 后端配置统一构建，前端不写死名称）
const loadAnalystNameMap = async () => {
  try {
    analystNameMap.value = await loadAgentDisplayNames()
  } catch (error) {
    console.error('获取智能体配置失败:', error)
    analystNameMap.value = {}
  }
}

// 获取报告详情
const fetchReportDetail = async () => {
  loading.value = true
  try {
    const reportId = route.params.id as string

    const result = await reportsApi.detail(reportId)

    if (result.success) {
      report.value = result.data

      // 设置默认激活的模块（使用排序后的第一个）
      const reports = result.data.reports || {}
      const moduleNames = Object.keys(reports).sort((a, b) => getModuleWeight(a) - getModuleWeight(b))
      if (moduleNames.length > 0) {
        activeModule.value = moduleNames[0]
      }
    } else {
      throw new Error(result.message || '获取报告详情失败')
    }
  } catch (error) {
    console.error('获取报告详情失败:', error)
    ElMessage.error('获取报告详情失败')
  } finally {
    loading.value = false
  }
}

// 下载报告
const downloadReport = async (format: string = 'markdown') => {
  if (!report.value || downloading.value) return
  // 一次性拍下报告标识、代码、日期与格式，避免等待响应期间切换页面导致文件名串用
  const reportId = report.value.id
  const code = report.value.stock_symbol || 'report'
  const analysisDate = report.value.analysis_date
  const formatName = getReportFormatName(format)
  downloading.value = true
  const loadingMsg = ElMessage({
    message: `正在生成${formatName}格式报告...`,
    type: 'info',
    duration: 0
  })
  try {
    await downloadReportFile({ reportId, code, analysisDate, format })
    ElMessage.success(`${formatName}报告下载成功`)
  } catch (error: any) {
    console.error('下载报告失败:', error)
    // reportsApi.download 已把后端返回的文案（如缺少哪个导出依赖）解析进 error.message
    ElMessage.error(`下载报告失败: ${error?.message || '未知错误'}`)
  } finally {
    loadingMsg.close()
    downloading.value = false
  }
}

// 返回列表
const goBack = () => {
  router.push('/reports')
}

// 工具函数
const getStatusText = (status: string | undefined) => {
  if (!status) return ''
  const statusMap: Record<string, string> = {
    completed: '已完成',
    processing: '生成中',
    failed: '失败'
  }
  return statusMap[status] || status
}

// Token 用量展示：优先明细（输入/输出/缓存命中），缺省只显示总数
const formatTokenUsage = (r: ReportData) => {
  const d = r.token_usage_detail
  if (d && (d.input_tokens || d.output_tokens)) {
    const cache = d.cache_read_tokens ? `，缓存命中 ${Number(d.cache_read_tokens).toLocaleString()}` : ''
    return `输入 ${Number(d.input_tokens).toLocaleString()} / 输出 ${Number(d.output_tokens).toLocaleString()}${cache}`
  }
  return Number(r.tokens_used || 0).toLocaleString()
}

const formatTime = (time: string | undefined) => {
  if (!time) return ''
  return new Date(time).toLocaleString('zh-CN')
}

// 旧报告只能证明当时的计划或选择，不能据此声称节点实际执行。
const analystBasisLabel = computed(() => {
  if (report.value?.analysts_basis === 'executed') return '实际执行的分析师'
  if (report.value?.analysts_basis === 'planned') return '计划分析师'
  return '候选分析师'
})

// 将分析师英文名称转换为中文（使用统一的映射）
const formatAnalysts = (analysts: string | string[] | undefined) => {
  if (!analysts) return ''
  const arr = Array.isArray(analysts) ? analysts : [analysts]
  if (arr.length === 0) return ''
  return arr
    .map(analyst => {
      const normalized = normalizeAnalystId(analyst)
      return analystNameMap.value[analyst] ||
        (normalized ? analystNameMap.value[normalized] : undefined) ||
        analyst
    })
    .join('、')
}

// 获取模型的详细描述（从后端配置中获取）
const getModelDescription = (modelInfo: string) => {
  if (!modelInfo || modelInfo === 'Unknown') {
    return '未知模型'
  }

  // 1. 优先从后端配置中查找精确匹配
  const config = llmConfigs.value.find(c => c.model_name === modelInfo)
  if (config?.description) {
    return config.description
  }

  // 2. 尝试模糊匹配（处理版本号等变化）
  const fuzzyConfig = llmConfigs.value.find(c =>
    modelInfo.toLowerCase().includes(c.model_name.toLowerCase()) ||
    c.model_name.toLowerCase().includes(modelInfo.toLowerCase())
  )
  if (fuzzyConfig?.description) {
    return fuzzyConfig.description
  }

  // 3. 根据模型名称前缀提供通用描述
  const modelLower = modelInfo.toLowerCase()
  if (modelLower.includes('gpt')) {
    return `OpenAI ${modelInfo} - 强大的语言模型`
  } else if (modelLower.includes('claude')) {
    return `Anthropic ${modelInfo} - 高性能推理模型`
  } else if (modelLower.includes('qwen')) {
    return `阿里通义千问 ${modelInfo} - 中文优化模型`
  } else if (modelLower.includes('glm')) {
    return `智谱 ${modelInfo} - 综合性能优秀`
  } else if (modelLower.includes('deepseek')) {
    return `DeepSeek ${modelInfo} - 高性价比模型`
  } else if (modelLower.includes('ernie')) {
    return `百度文心 ${modelInfo} - 中文能力强`
  } else if (modelLower.includes('spark')) {
    return `讯飞星火 ${modelInfo} - 专业模型`
  } else if (modelLower.includes('moonshot')) {
    return `Moonshot ${modelInfo} - 长上下文模型`
  } else if (modelLower.includes('yi')) {
    return `零一万物 ${modelInfo} - 高性能模型`
  }

  // 4. 默认返回
  return `${modelInfo} - AI 大语言模型`
}

const getModuleDisplayName = (moduleName: string) => {
  // 优先使用后端配置映射（阶段 1-3 智能体，含报告 key 别名）
  if (analystNameMap.value && analystNameMap.value[moduleName]) {
    return analystNameMap.value[moduleName]
  }

  // 非智能体产出的固定文档段落标题（决策汇总类，不属于任何智能体名称）
  const fixedNameMap: Record<string, string> = {
    final_trade_decision: '最终交易决策',
    investment_plan: '投资建议',
    investment_debate_state: '研究团队决策（旧）',
    risk_debate_state: '风险管理团队（旧）',
    detailed_analysis: '详细分析'
  }

  if (fixedNameMap[moduleName]) {
    return fixedNameMap[moduleName]
  }

  // 对于第1阶段分析师报告，尝试按 base key 匹配配置
  if (moduleName.endsWith('_report')) {
    const base = moduleName.replace('_report', '')
    if (analystNameMap.value && analystNameMap.value[base]) {
      return analystNameMap.value[base]
    }
  }

  // 未匹配到时回退为原始 key（下划线转空格）
  return moduleName.replace(/_/g, ' ')
}

const renderSafeMarkdown = (content: string): string => {
  if (!content) return ''
  try {
    return renderMarkdown(content)
  } catch (e) {
    // catch 路径 content 未经 DOMPurify 消毒，需手动转义 HTML 特殊字符防 XSS
    const escaped = content.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    return `<pre style="white-space: pre-wrap; font-family: inherit;">${escaped}</pre>`
  }
}

// 置信度评分相关函数
// 将后端返回的 0-1 小数转换为 0-100 的百分制
const normalizeConfidenceScore = (score: number | string): number => {
  const num = typeof score === 'string' ? parseFloat(score) : score
  if (isNaN(num)) return 0
  // 如果已经是 0-100 的范围，直接返回
  if (num > 1) {
    return Math.round(num)
  }
  // 如果是 0-1 的小数，转换为百分制
  return Math.round(num * 100)
}

const getConfidenceColor = (score: number) => {
  if (score >= 80) return 'var(--el-color-success)' // 较高 - 绿色
  if (score >= 60) return 'var(--el-color-primary)' // 中上 - 金色
  if (score >= 40) return 'var(--el-color-warning)' // 中等 - 琥珀色
  return 'var(--el-color-danger)' // 较低 - 红色
}

const getConfidenceLabel = (score: number) => {
  if (score >= 80) return '较高'
  if (score >= 60) return '中上'
  if (score >= 40) return '中等'
  return '较低'
}

// 风险等级相关函数
const getRiskStars = (riskLevel: string) => {
  const riskMap: Record<string, number> = {
    '低': 1,
    '中低': 2,
    '中等': 3,
    '中高': 4,
    '高': 5
  }
  return riskMap[riskLevel] || 3
}

const getRiskColor = (riskLevel: string) => {
  const colorMap: Record<string, string> = {
    '低': 'var(--el-color-success)',      // 绿色
    '中低': 'var(--el-color-success)',    // 浅绿色
    '中等': 'var(--el-color-warning)',    // 琥珀色
    '中高': 'var(--el-color-danger)',     // 红色
    '高': 'var(--el-color-danger)'        // 深红色
  }
  return colorMap[riskLevel] || 'var(--el-color-warning)'
}

// 🔥 风险评分进度条颜色
const getRiskProgressColor = (score: number) => {
  if (score <= 3) return 'var(--el-color-success)'  // 低风险 - 绿色
  if (score <= 5) return 'var(--el-color-warning)'  // 中等风险 - 琥珀色
  if (score <= 7) return 'var(--el-color-danger)'   // 较高风险 - 红色
  return 'var(--el-color-danger)'                    // 高风险 - 深红色
}

// 生命周期
onMounted(() => {
  loadAnalystNameMap() // 先加载分析师映射，确保显示友好名称
  fetchLLMConfigs() // 先加载模型配置
  fetchReportDetail() // 再加载报告详情
})
</script>

<style lang="scss" scoped>
.report-detail {
  .loading-container {
    padding: 24px;
  }

  .report-content {
    .report-header {
      margin-bottom: 24px;

      .header-content {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;

        .title-section {
          flex: 1;
          min-width: 0;

          .report-title {
            display: flex;
            align-items: center;
            gap: 8px;
            font-size: 24px;
            font-weight: 600;
            color: var(--el-text-color-primary);
            margin: 0 0 12px 0;
            overflow-wrap: anywhere;
          }

          .report-meta {
            display: flex;
            align-items: center;
            gap: 16px;
            flex-wrap: wrap;

            .meta-item {
              display: flex;
              min-width: 0;
              overflow-wrap: anywhere;
              align-items: center;
              gap: 4px;
              color: var(--el-text-color-regular);
              font-size: 14px;
            }
          }
        }

        .action-section {
          display: flex;
          flex-shrink: 0;
          gap: 8px;
        }
      }
    }

    /* 风险提示样式 */
    .analysis-integrity {
      margin-bottom: 16px;
    }

    .risk-disclaimer {
      margin-bottom: 24px;
      animation: fadeInDown 0.5s ease-out;
    }

    .risk-disclaimer :deep(.el-alert) {
      background: linear-gradient(135deg, #fff3cd 0%, #ffe69c 100%);
      border: 2px solid #ffc107;
      border-radius: 12px;
      padding: 16px 20px;
      box-shadow: 0 4px 12px rgba(255, 193, 7, 0.2);
    }

    .risk-disclaimer :deep(.el-alert__icon) {
      font-size: 24px;
      color: #ff6b00;
    }

    .disclaimer-content {
      display: flex;
      align-items: center;
      gap: 12px;
      font-size: 15px;
      line-height: 1.6;
    }

    .disclaimer-text {
      color: #856404;
      flex: 1;
    }

    .disclaimer-text strong {
      color: #d63031;
      font-size: 16px;
      font-weight: 700;
    }

    @keyframes fadeInDown {
      from {
        opacity: 0;
        transform: translateY(-20px);
      }
      to {
        opacity: 1;
        transform: translateY(0);
      }
    }

    .summary-card,
    .metrics-card,
    .modules-card,
    .prefetch-card {
      margin-bottom: 24px;

      .card-header {
        display: flex;
        align-items: center;
        gap: 8px;
        font-weight: 600;
      }
    }

    .prefetch-card {
      .prefetch-time {
        color: var(--el-text-color-secondary);
        font-size: 12px;
      }

      .card-header {
        flex-wrap: wrap;
      }

      .prefetch-details summary {
        cursor: pointer;
        font-weight: 600;
        padding: 12px 0;
        color: var(--el-color-primary);
      }

      .prefetch-message {
        line-height: 1.6;
        overflow-wrap: anywhere;
      }

      .prefetch-domains {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr));
        gap: 0 24px;
        margin: 0;
        padding: 0;

        li {
          display: flex;
          flex-wrap: wrap;
          align-items: baseline;
          gap: 4px 8px;
          min-width: 0;
          padding: 9px 0;
          border-top: 1px solid var(--el-border-color-lighter);
          font-size: 14px;
          line-height: 1.5;
          overflow-wrap: anywhere;
        }
      }

      .prefetch-domain-name {
        font-weight: 600;
        margin-right: auto;
      }

      .prefetch-domain-status {
        color: var(--el-text-color-regular);

        &[data-status='failed'],
        &[data-status='timeout'] {
          color: var(--el-color-danger);
          font-weight: 600;
        }
      }

      .prefetch-domain-note {
        flex-basis: 100%;
      }

      .prefetch-domain-count,
      .prefetch-domain-note {
        color: var(--el-text-color-regular);
        font-size: 13px;
      }
    }

    .summary-content {
      line-height: 1.6;
      color: var(--el-text-color-primary);
    }

    .metrics-content {
      .el-row:first-child {
        display: flex;
        flex-wrap: wrap;

        .el-col {
          display: flex;
          margin-bottom: 16px;
        }
      }

      .metric-item {
        text-align: center;
        padding: 24px 24px 20px;
        border: 1px solid var(--el-border-color-lighter);
        border-radius: 16px;
        background: var(--el-fill-color-blank);
        transition: box-shadow 0.25s ease, transform 0.25s ease, border-color 0.25s ease;
        height: 100%;
        min-height: 240px;
        width: 100%;
        display: flex;
        flex-direction: column;
        position: relative;
        overflow: hidden;

        // 顶部主题色饰条（按卡片类型在各自的 item 类中覆色）
        &::before {
          content: '';
          position: absolute;
          top: 0;
          left: 0;
          right: 0;
          height: 3px;
          background: linear-gradient(90deg, var(--el-color-primary) 0%, var(--el-color-primary-light-5) 100%);
          opacity: 0.85;
        }

        &:hover {
          border-color: var(--el-color-primary-light-7);
          box-shadow:
            0 4px 6px -1px rgba(0, 0, 0, 0.05),
            0 10px 24px -4px rgba(64, 158, 255, 0.18);
          transform: translateY(-3px);
        }

        .metric-label {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          align-self: center;
          gap: 6px;
          font-size: 14px;
          font-weight: 600;
          color: var(--el-text-color-regular);
          margin-bottom: 16px;
          padding: 6px 16px;
          border-radius: 999px;
          background: var(--el-color-primary-light-9);
          flex-shrink: 0;

          .el-icon {
            font-size: 16px;
            color: var(--el-color-primary);
          }
        }

        .metric-value {
          font-size: 18px;
          font-weight: 600;
          color: var(--el-color-primary);
        }

        .recommendation-value {
          font-size: 16px;
          font-weight: 500;
          line-height: 1.6;
          color: var(--el-text-color-primary);
          flex: 1;
          text-align: left;
          min-width: 0;
          overflow-wrap: anywhere;
        }
      }

      // 置信度评分样式
      .confidence-item {
        &::before {
          background: linear-gradient(90deg, var(--el-color-success) 0%, var(--el-color-success-light-5) 100%);
        }

        .metric-label {
          background: var(--el-color-success-light-9);

          .el-icon {
            color: var(--el-color-success);
          }
        }

        .confidence-display {
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 12px;
          flex: 1;

          .el-progress {
            margin-bottom: 8px;
          }

          .confidence-text {
            display: flex;
            flex-direction: column;
            align-items: center;
            line-height: 1;

            .confidence-number {
              font-size: 32px;
              font-weight: 700;
            }

            .confidence-unit {
              font-size: 14px;
              margin-top: 4px;
              opacity: 0.8;
            }
          }

          .confidence-label {
            font-size: 16px;
            font-weight: 600;
            color: var(--el-text-color-primary);
          }
        }
      }

      // 风险等级样式
      .risk-item {
        &::before {
          background: linear-gradient(90deg, var(--el-color-warning) 0%, var(--el-color-warning-light-5) 100%);
        }

        .metric-label {
          background: var(--el-color-warning-light-9);

          .el-icon {
            color: var(--el-color-warning);
          }
        }

        .risk-display {
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 12px;
          flex: 1;

          .risk-stars {
            display: flex;
            gap: 8px;
            font-size: 28px;

            .star-icon {
              color: var(--el-fill-color-darker);
              transition: color 0.3s ease, filter 0.3s ease, transform 0.3s ease;

              &.active {
                color: #F7BA2A;
                filter: drop-shadow(0 2px 4px rgba(247, 186, 42, 0.45));
                animation: starPulse 0.6s ease-in-out;
              }
            }
          }

          .risk-label {
            font-size: 18px;
            font-weight: 700;
            margin-top: 4px;
          }

          .risk-description {
            font-size: 13px;
            color: var(--el-text-color-secondary);
            text-align: center;
            line-height: 1.4;
            max-width: 200px;
          }
        }
      }

      .key-points {
        margin-top: 32px;
        padding-top: 24px;
        border-top: 1px solid var(--el-border-color-lighter);

        h4 {
          display: flex;
          align-items: center;
          gap: 8px;
          margin: 0 0 16px 0;
          font-size: 16px;
          font-weight: 600;
          color: var(--el-text-color-primary);

          .el-icon {
            font-size: 18px;
            color: var(--el-color-primary);
          }
        }

        ul {
          margin: 0;
          padding: 0;
          list-style: none;

          li {
            display: flex;
            align-items: flex-start;
            gap: 8px;
            margin-bottom: 12px;
            padding: 12px;
            background: var(--el-fill-color-light);
            border-radius: 8px;
            line-height: 1.6;
            transition: all 0.2s ease;

            &:hover {
              background: var(--el-fill-color);
            }

            .point-icon {
              flex-shrink: 0;
              margin-top: 2px;
              font-size: 16px;
              color: var(--el-color-success);
            }
          }
        }
      }

      // 🔥 关键点位参考样式
      .key-indicators-section {
        margin-top: 32px;
        padding-top: 24px;
        border-top: 1px solid var(--el-border-color-lighter);

        h4 {
          display: flex;
          align-items: center;
          gap: 8px;
          margin: 0 0 16px 0;
          font-size: 15px;
          font-weight: 600;
          color: var(--el-text-color-primary);

          .el-icon {
            font-size: 18px;
            color: var(--el-color-primary);
          }

          // 标题右侧延伸的细装饰线
          &::after {
            content: '';
            flex: 1;
            height: 1px;
            margin-left: 8px;
            background: linear-gradient(90deg, var(--el-border-color-lighter), transparent);
          }
        }

        .key-indicators-grid {
          display: grid;
          // 点位值可能是短数字也可能是 LLM 生成的长句，用 auto-fit 自适应列数，防止内容撑破容器
          grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
          gap: 12px;
          margin-bottom: 12px;
          max-width: 100%;

          .indicator-item {
            display: flex;
            flex-direction: column;
            align-items: flex-start;
            justify-content: center;
            gap: 6px;
            padding: 14px 16px;
            background: var(--el-fill-color-lighter);
            border-radius: 10px;
            border: 1px solid var(--el-border-color-lighter);
            border-left: 3px solid var(--el-color-primary);
            transition: box-shadow 0.2s ease, transform 0.2s ease, border-color 0.2s ease;
            text-align: left;
            min-width: 0;

            &:hover {
              border-left-color: var(--el-color-primary-dark-2);
              box-shadow: 0 4px 12px rgba(64, 158, 255, 0.12);
              transform: translateY(-2px);
            }

            .indicator-label {
              font-size: 12px;
              letter-spacing: 0.5px;
              color: var(--el-text-color-secondary);
              white-space: nowrap;
            }

            .indicator-value {
              font-size: 14px;
              font-weight: 600;
              color: var(--el-color-primary);
              // 允许长句换行，禁止 nowrap 撑破 grid 列（历史 bug：长点位句把卡片撑到 1978px）
              white-space: normal;
              word-break: break-word;
              overflow-wrap: anywhere;
              line-height: 1.6;
            }
          }
        }
      }

      // 🔥 风险评估详情（合并入风险评估卡片内）
      .risk-item {
        .risk-detail {
          margin-top: 12px;
          padding-top: 12px;
          border-top: 1px dashed var(--el-border-color-lighter);
          width: 100%;
          min-width: 0;

          .risk-score-row {
            display: flex;
            align-items: center;
            gap: 8px;
            width: 100%;

            .risk-score-label {
              font-size: 13px;
              color: var(--el-text-color-secondary);
              white-space: nowrap;
              flex-shrink: 0;
            }

            .risk-progress-bar {
              flex: 1;
              min-width: 0;

              :deep(.el-progress-bar__outer),
              :deep(.el-progress-bar__inner) {
                border-radius: 999px;
              }
            }
          }

          .risk-detail-desc {
            margin: 8px 0 0;
            font-size: 13px;
            line-height: 1.6;
            color: var(--el-text-color-regular);
            text-align: left;
            word-break: break-word;
            overflow-wrap: anywhere;
          }
        }
      }
    }

    // 星星脉冲动画
    @keyframes starPulse {
      0%, 100% {
        transform: scale(1);
      }
      50% {
        transform: scale(1.2);
      }
    }

    .module-content {
      .markdown-content {
        line-height: 1.6;
        
        :deep(h1), :deep(h2), :deep(h3) {
          margin: 16px 0 8px 0;
          color: var(--el-text-color-primary);
        }

        :deep(h1) { font-size: 24px; }
        :deep(h2) { font-size: 20px; }
        :deep(h3) { font-size: 16px; }
      }

      .json-content {
        pre {
          background: var(--el-fill-color-light);
          padding: 16px;
          border-radius: 8px;
          overflow-x: auto;
          font-size: 14px;
          line-height: 1.4;
        }
      }
    }
  }

  .error-container {
    padding: 48px 24px;
  }

  /* 窄屏：标题与元数据占满整行，下载与返回另起一行同排，留在视口内 */
  @media (max-width: 768px) {
    .report-content {
      .report-header {
        margin-bottom: 16px;

        :deep(.el-card__body) {
          padding: 14px;
        }

        .header-content {
          flex-direction: column;
          align-items: stretch;
          gap: 12px;
        }

        .header-content .title-section {
          min-width: 0;
          width: 100%;

          .report-title {
            flex-wrap: wrap;
            margin-bottom: 8px;
            font-size: 20px;
            line-height: 1.4;
          }

          .report-meta {
            gap: 8px 10px;

            .meta-item {
              max-width: 100%;
              line-height: 1.5;

              > span {
                min-width: 0;
                max-width: 100%;
              }
            }

            :deep(.el-tag) {
              max-width: 100%;
              height: auto;
              min-height: 24px;
              padding-top: 2px;
              padding-bottom: 2px;
              line-height: 1.4;
              white-space: normal;
              overflow-wrap: anywhere;
              word-break: break-word;
            }
          }
        }

        .header-content .action-section {
          flex-wrap: wrap;
          width: 100%;
          justify-content: flex-start;

          :deep(.el-button) {
            margin-left: 0;
            white-space: nowrap;
          }
        }
      }
    }
  }
}
</style>
