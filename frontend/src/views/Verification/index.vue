<template>
  <div class="verification-page">
    <div class="page-header">
      <h1 class="page-title">
        <el-icon><Aim /></el-icon>
        预测验证
      </h1>
      <p class="page-description">
        选一个历史时点 → AI 只用该时点之前已公开的数据完成分析 → 对照真实走势 → 人工审核与统计
      </p>
    </div>

    <el-tabs v-model="activeTab" class="verification-tabs" @tab-change="onTabChange">
      <!-- ── 验证任务 ── -->
      <el-tab-pane label="验证任务" name="tasks">
        <el-card shadow="never" class="create-card">
          <template #header>
            <div class="card-header">
              <span>发起历史时点验证</span>
            </div>
          </template>
          <el-form :model="createForm" label-width="96px" class="create-form">
            <div class="task-grid">
              <el-form-item label="股票代码" required>
                <el-input
                  v-model="createForm.symbol"
                  placeholder="如 000001 / 600519"
                  clearable
                />
              </el-form-item>
              <el-form-item label="市场">
                <el-select v-model="createForm.market" style="width: 100%">
                  <el-option label="A股" value="CN" />
                  <el-option label="港股" value="HK" />
                  <el-option label="美股" value="US" />
                </el-select>
              </el-form-item>
              <el-form-item label="历史截止日" required>
                <el-date-picker
                  v-model="createForm.as_of_date"
                  type="date"
                  value-format="YYYY-MM-DD"
                  format="YYYY-MM-DD"
                  :disabled-date="disabledFutureDate"
                  placeholder="选择历史日期"
                  style="width: 100%"
                />
              </el-form-item>
              <el-form-item label="投资期限">
                <el-radio-group v-model="createForm.horizon">
                  <el-radio-button value="short">短线·7日</el-radio-button>
                  <el-radio-button value="mid">中线·20日</el-radio-button>
                  <el-radio-button value="long">长线·60日</el-radio-button>
                </el-radio-group>
              </el-form-item>
              <el-form-item label="区间判定">
                <el-select v-model="createForm.range_mode" style="width: 100%">
                  <el-option label="触及目标价或止损价" value="target_based" />
                  <el-option label="收益区间" value="return_band" />
                </el-select>
              </el-form-item>
              <el-form-item v-if="createForm.range_mode === 'return_band'" label="区间±%">
                <el-input-number v-model="createForm.return_band_pct" :min="0.5" :max="100" :step="1" style="width: 100%" />
              </el-form-item>
            </div>
            <VerificationWorkflow :horizon="createForm.horizon" @change="workflowParams = $event" />
            <div class="start-verification">
              <el-button type="primary" :loading="creating" :disabled="!workflowParams" @click="createTask">
                开始验证
              </el-button>
              <span v-if="!workflowParams" class="muted">工作流校验通过后可开始验证</span>
            </div>
            <el-alert
              type="info"
              :closable="false"
              show-icon
              title="系统将只使用截止日当天（北京时间日终）之前已公开的数据进行分析，不会读取未来行情/财报/新闻。"
            />
          </el-form>
        </el-card>

        <el-card shadow="never" class="list-card">
          <template #header>
            <div class="card-header">
              <span>任务列表</span>
              <div class="header-actions">
                <el-select v-model="filters.status" placeholder="状态" clearable style="width: 130px" @change="applyFilter">
                  <el-option v-for="(label, key) in STATUS_LABELS" :key="key" :label="label" :value="key" />
                </el-select>
                <el-input
                  v-model="filters.symbol"
                  placeholder="按股票过滤"
                  clearable
                  style="width: 150px"
                  @keyup.enter="applyFilter"
                  @clear="applyFilter"
                />
                <el-button @click="loadTasks" :loading="loadingTasks">
                  <el-icon><Refresh /></el-icon>
                  刷新
                </el-button>
              </div>
            </div>
          </template>

          <el-table :data="tasks" v-loading="loadingTasks" row-key="task_id" stripe>
            <el-table-column label="股票" min-width="100">
              <template #default="{ row }">
                <span class="mono">{{ row.symbol }}</span>
                <el-tag size="small" type="info" class="market-tag">{{ marketLabel(row.market) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="as_of_date" label="历史截止日" width="120" />
            <el-table-column label="期限" width="86">
              <template #default="{ row }">{{ HORIZON_LABELS[row.horizon] || row.horizon }}</template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag :type="statusTagType(row.status)" size="small">{{ STATUS_LABELS[row.status] || row.status }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="当时结论" min-width="150">
              <template #default="{ row }">
                <template v-if="row.decision">
                  <el-tag :type="signalTagType(row.decision.signal)" size="small">{{ SIGNAL_LABELS[row.decision.signal || ''] || row.decision.signal || '无信号' }}</el-tag>
                  <span v-if="row.decision.confidence != null" class="muted"> 置信度 {{ row.decision.confidence }}</span>
                  <el-tag
                    v-if="row.decision.degraded || row.decision.summary_fallback"
                    type="warning"
                    size="small"
                    :title="analysisIntegrity(row.decision).notice"
                  >{{ row.decision.summary_fallback ? (row.decision.signal ? '交易员结论' : '汇总失败') : '分析不完整' }}</el-tag>
                </template>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="初步评分" min-width="180">
              <template #default="{ row }">
                <template v-if="row.prelim_score">
                  <el-tag :type="boolTag(row.prelim_score.direction_hit)" size="small" effect="plain">
                    方向{{ boolText(row.prelim_score.direction_hit) }}
                  </el-tag>
                  <el-tag :type="boolTag(row.prelim_score.range_hit)" size="small" effect="plain" class="ml-4">
                    区间{{ boolText(row.prelim_score.range_hit) }}
                  </el-tag>
                  <span v-if="row.outcome?.return_pct != null" class="muted ml-4">
                    收益 {{ formatPct(row.outcome.return_pct) }}
                  </span>
                </template>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="人工审核" width="110">
              <template #default="{ row }">
                <el-tag v-if="row.review?.verdict" :type="verdictTagType(row.review.verdict)" size="small">
                  {{ VERDICT_LABELS[row.review.verdict] || row.review.verdict }}
                </el-tag>
                <span v-else class="muted">未审核</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="230" fixed="right">
              <template #default="{ row }">
                <el-button link size="small" type="primary" @click="openDetail(row)">详情/审核</el-button>
                <el-button
                  link
                  size="small"
                  :disabled="!canScoreRow(row) || scoringId !== ''"
                  :loading="scoringId === row.task_id"
                  @click="scoreTask(row)"
                >对照评分</el-button>
                <el-dropdown trigger="click" @command="(fmt: string) => exportTask(row, fmt)">
                  <el-button link size="small">导出</el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="md">Markdown</el-dropdown-item>
                      <el-dropdown-item command="csv">CSV</el-dropdown-item>
                      <el-dropdown-item command="json">JSON</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </template>
            </el-table-column>
          </el-table>

          <el-empty v-if="!loadingTasks && tasks.length === 0" description="暂无验证任务" :image-size="64" />

          <div class="pagination-bar" v-if="total > 0">
            <el-pagination
              v-model:current-page="page"
              v-model:page-size="pageSize"
              :total="total"
              :page-sizes="[10, 20, 50]"
              layout="total, sizes, prev, pager, next"
              @size-change="loadTasks"
              @current-change="loadTasks"
            />
          </div>
        </el-card>
      </el-tab-pane>

      <!-- ── 统计看板 ── -->
      <el-tab-pane label="统计看板" name="stats">
        <el-card shadow="never">
          <template #header>
            <div class="card-header">
              <span>验证统计</span>
              <div class="header-actions">
                <el-select v-model="statFilters.horizon" placeholder="全部期限" clearable style="width: 120px">
                  <el-option label="短线" value="short" />
                  <el-option label="中线" value="mid" />
                  <el-option label="长线" value="long" />
                </el-select>
                <el-select v-model="statFilters.market" placeholder="全部市场" clearable style="width: 110px">
                  <el-option label="A股" value="CN" />
                  <el-option label="港股" value="HK" />
                  <el-option label="美股" value="US" />
                </el-select>
                <el-button @click="loadStats" :loading="loadingStats">查询</el-button>
              </div>
            </div>
          </template>

          <div v-if="stats" class="stat-grid">
            <div class="stat-tile">
              <div class="tile-label">样本总数</div>
              <div class="tile-value">{{ stats.total }}</div>
              <div class="tile-sub">已结算 {{ stats.settled_count }} · 未到期 {{ stats.not_due_count }} · 待执行 {{ stats.pending_count }}</div>
            </div>
            <div class="stat-tile">
              <div class="tile-label">方向命中率</div>
              <div class="tile-value">{{ formatRate(stats.hit_rate) }}</div>
              <div class="tile-sub">样本 {{ stats.hit_n }}<span v-if="stats.hit_ci"> · 95% CI [{{ formatRate(stats.hit_ci.low) }}, {{ formatRate(stats.hit_ci.high) }}]</span></div>
            </div>
            <div class="stat-tile">
              <div class="tile-label">超额方向命中</div>
              <div class="tile-value">{{ formatRate(stats.benchmark_hit_rate) }}</div>
              <div class="tile-sub">样本 {{ stats.benchmark_hit_n }}</div>
            </div>
            <div class="stat-tile">
              <div class="tile-label">区间命中率</div>
              <div class="tile-value">{{ formatRate(stats.range_hit_rate) }}</div>
              <div class="tile-sub">样本 {{ stats.range_n }}</div>
            </div>
            <div class="stat-tile">
              <div class="tile-label">平均收益 / 中位</div>
              <div class="tile-value">{{ formatPct(stats.avg_return_pct) }} / {{ formatPct(stats.median_return_pct) }}</div>
              <div class="tile-sub">平均超额 {{ formatPct(stats.avg_alpha_pct) }}（{{ stats.alpha_n }}）</div>
            </div>
            <div class="stat-tile">
              <div class="tile-label">置信度校准</div>
              <div class="tile-value">Brier {{ stats.brier_score != null ? stats.brier_score.toFixed(4) : '—' }} · ECE {{ stats.ece != null ? stats.ece.toFixed(3) : '—' }}</div>
              <div class="tile-sub">Hold {{ stats.hold_count }} · 不可成交 {{ stats.unfillable_count }} · 已审核 {{ stats.reviewed_count }}</div>
            </div>
          </div>

          <el-row :gutter="16" class="stat-tables">
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">置信度分桶校准</h4>
              <el-table :data="stats?.calibration || []" size="small" border>
                <el-table-column prop="bucket" label="置信度桶" />
                <el-table-column prop="count" label="样本数" />
                <el-table-column label="平均置信度">
                  <template #default="{ row }">{{ row.avg_confidence != null ? row.avg_confidence.toFixed(1) : '—' }}</template>
                </el-table-column>
                <el-table-column label="实际命中率">
                  <template #default="{ row }">{{ formatRate(row.hit_rate) }}</template>
                </el-table-column>
              </el-table>
            </el-col>
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">按期限分组</h4>
              <el-table :data="stats?.by_horizon || []" size="small" border>
                <el-table-column prop="horizon" label="期限" />
                <el-table-column prop="total" label="总数" />
                <el-table-column prop="settled" label="已结算" />
                <el-table-column label="命中率">
                  <template #default="{ row }">{{ formatRate(row.hit_rate) }}</template>
                </el-table-column>
                <el-table-column label="平均收益">
                  <template #default="{ row }">{{ formatPct(row.avg_return_pct) }}</template>
                </el-table-column>
              </el-table>
            </el-col>
          </el-row>

          <el-row :gutter="16" class="stat-tables">
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">按市场分组</h4>
              <el-table :data="stats?.by_market || []" size="small" border>
                <el-table-column prop="market" label="市场" />
                <el-table-column prop="total" label="总数" />
                <el-table-column label="命中率">
                  <template #default="{ row }">{{ formatRate(row.hit_rate) }}</template>
                </el-table-column>
                <el-table-column prop="avg_return_pct" label="平均收益%" />
              </el-table>
            </el-col>
            <el-col :xs="24" :md="12">
              <h4 class="sub-title">按人工判定分组</h4>
              <el-table :data="stats?.by_verdict || []" size="small" border>
                <el-table-column prop="verdict" label="判定" />
                <el-table-column prop="count" label="数量" />
                <el-table-column label="命中率">
                  <template #default="{ row }">{{ formatRate(row.hit_rate) }}</template>
                </el-table-column>
              </el-table>
            </el-col>
          </el-row>
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- 详情与审核抽屉 -->
    <el-drawer
      v-model="detailVisible"
      title="验证详情与人工审核"
      size="min(640px, 100%)"
      destroy-on-close
      @closed="handleDetailClosed"
    >
      <div v-loading="loadingDetail" class="detail-body">
        <template v-if="detailLoadError">
          <el-alert :title="detailLoadError" type="error" show-icon :closable="false" />
          <el-button class="mt-12" :loading="loadingDetail" @click="retryDetail">重试</el-button>
        </template>
        <template v-else-if="detail">
        <el-descriptions :column="detailColumns" border size="small">
          <el-descriptions-item label="股票">{{ detail.symbol }}（{{ marketLabel(detail.market) }}）</el-descriptions-item>
          <el-descriptions-item label="历史截止日">{{ detail.as_of_date }}</el-descriptions-item>
          <el-descriptions-item label="投资期限">{{ HORIZON_LABELS[detail.horizon] || detail.horizon }}（{{ detail.horizon_days ?? '—' }} 交易日）</el-descriptions-item>
          <el-descriptions-item label="状态">{{ STATUS_LABELS[detail.status] || detail.status }}</el-descriptions-item>
          <el-descriptions-item label="数据截止时间">{{ detail.data_cutoff || '—' }}</el-descriptions-item>
          <el-descriptions-item label="关联任务">{{ detail.analysis_task_id || '—' }}</el-descriptions-item>
        </el-descriptions>

        <el-alert v-if="detail.error" :title="detail.error" type="error" show-icon :closable="false" class="mt-12" />

        <h4 class="sub-title">当时视角结论</h4>
        <el-alert
          v-if="detailNotice"
          type="warning"
          show-icon
          :closable="false"
          :title="detailNotice"
          class="mt-12"
        />
        <el-descriptions v-if="detail.decision" :column="detailColumns" border size="small" class="mt-12">
          <el-descriptions-item label="信号">
            <el-tag :type="signalTagType(detail.decision.signal)" size="small" class="value-nowrap">
              {{ SIGNAL_LABELS[detail.decision.signal || ''] || detail.decision.signal || '无信号' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="置信度">
            <span class="value-nowrap">{{ detail.decision.confidence ?? '—' }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="目标价">{{ detail.decision.summary_fallback ? '—' : (detail.decision.target_price ?? '—') }}</el-descriptions-item>
          <el-descriptions-item label="止损价">{{ detail.decision.summary_fallback ? '—' : (detail.decision.stop_loss ?? '—') }}</el-descriptions-item>
          <el-descriptions-item label="摘要" :span="detailColumns">{{ detail.decision.summary || (detail.decision.summary_fallback ? '无完整摘要' : '—') }}</el-descriptions-item>
        </el-descriptions>
        <el-empty v-else description="分析尚未完成" :image-size="48" />

        <h4 class="sub-title">真实结果对照</h4>
        <template v-if="detail.outcome">
          <el-descriptions :column="detailColumns" border size="small">
            <el-descriptions-item label="结算状态">{{ SETTLEMENT_LABELS[detail.outcome.settlement_status || ''] || detail.outcome.settlement_status || '—' }}</el-descriptions-item>
            <el-descriptions-item label="实际方向">{{ DIRECTION_LABELS[detail.outcome.actual_direction || ''] || detail.outcome.actual_direction || '—' }}</el-descriptions-item>
            <el-descriptions-item label="入场">{{ detail.outcome.entry_date || '—' }} @ {{ detail.outcome.entry_price ?? '—' }}</el-descriptions-item>
            <el-descriptions-item label="出场">{{ detail.outcome.exit_date || '—' }} @ {{ detail.outcome.exit_price ?? '—' }}</el-descriptions-item>
            <el-descriptions-item label="区间收益">{{ formatPct(detail.outcome.return_pct) }}</el-descriptions-item>
            <el-descriptions-item label="基准/超额">{{ formatPct(detail.outcome.benchmark_return_pct) }} / {{ formatPct(detail.outcome.alpha_pct) }}</el-descriptions-item>
            <el-descriptions-item label="最大回撤">{{ formatPct(detail.outcome.max_drawdown_pct) }}</el-descriptions-item>
            <el-descriptions-item label="区间事件">{{ outcomeEventCount(detail.outcome) }}</el-descriptions-item>
          </el-descriptions>
          <WindowQuotesChart
            v-if="detail.outcome.settlement_status === 'settled'"
            :quotes="detail.outcome.window_quotes ?? []"
            :entry-date="detail.outcome.entry_date"
            :exit-date="detail.outcome.exit_date"
          />
          <WindowEvents
            v-if="shouldShowEvents(detail.outcome)"
            :key="detail.task_id"
            :events="detail.outcome.events"
            :total="detail.outcome.events_total"
            :errors="detail.outcome.event_errors"
            :market="detail.market"
            :as-of-date="detail.as_of_date"
            :exit-date="detail.outcome.exit_date"
          />
        </template>
        <div v-else class="muted mt-12">尚未到期结算或未执行对照评分。</div>

        <h4 class="sub-title">自动初步评分</h4>
        <div v-if="detail.prelim_score" class="score-tags">
          <el-tag :type="boolTag(detail.prelim_score.direction_hit)" effect="plain">方向命中：{{ boolText(detail.prelim_score.direction_hit) }}</el-tag>
          <el-tag :type="boolTag(detail.prelim_score.direction_hit_vs_benchmark)" effect="plain">超额方向：{{ boolText(detail.prelim_score.direction_hit_vs_benchmark) }}</el-tag>
          <el-tag :type="boolTag(detail.prelim_score.range_hit)" effect="plain">区间命中：{{ boolText(detail.prelim_score.range_hit) }}</el-tag>
          <el-tag type="info" effect="plain">口径：{{ detail.prelim_score.range_mode === 'return_band' ? '收益区间' : '目标价与止损价' }}</el-tag>
        </div>
        <div v-else class="muted mt-12">暂无评分。</div>

        <h4 class="sub-title">人工审核</h4>
        <template v-if="canReviewDetail">
          <div class="review-toolbar">
            <el-button
              v-if="isConfirmedReview && !reEditingReview"
              size="small"
              type="primary"
              :disabled="!canGenerateReview"
              @click="goGenerateReview"
            >生成复盘</el-button>
            <el-button
              v-if="isConfirmedReview && !reEditingReview"
              size="small"
              :disabled="loadingDetail || submittingReview || confirmingReview"
              @click="startReviewEdit"
            >重新编辑</el-button>
            <span v-if="reEditingReview" class="muted">重新编辑并保存后，任务将回到待复核状态，需再次确认复核</span>
            <span v-else-if="isConfirmedReview" class="muted">审核已确认，内容已锁定，点击「重新编辑」可修改</span>
          </div>
          <el-form :model="reviewForm" label-width="96px" class="review-form" :disabled="reviewFormDisabled">
            <el-form-item label="判定" required>
              <el-radio-group v-model="reviewForm.verdict">
                <el-radio-button value="accurate">准确</el-radio-button>
                <el-radio-button value="partial">部分准确</el-radio-button>
                <el-radio-button value="inaccurate">不准确</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item label="理由" required>
              <el-input
                v-model="reviewForm.reason"
                type="textarea"
                :rows="3"
                placeholder="简述准确/不准确的原因与证据"
              />
            </el-form-item>
            <el-form-item label="可控因素">
              <el-select v-model="reviewForm.controllable_factors" multiple placeholder="可多选" style="width: 100%">
                <el-option
                  v-for="opt in CONTROLLABLE_FACTOR_OPTIONS"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="不可控因素">
              <el-select
                v-model="reviewForm.uncontrollable_factors"
                multiple
                filterable
                allow-create
                default-first-option
                placeholder="输入后回车添加，如：突发政策、行业黑天鹅"
                style="width: 100%"
              />
            </el-form-item>
            <el-form-item>
              <el-button
                type="primary"
                :loading="submittingReview"
                :disabled="saveReviewDisabled"
                @click="submitReview"
              >保存待复核</el-button>
              <el-button
                :disabled="confirmReviewDisabled"
                :loading="confirmingReview"
                @click="confirmReview"
              >确认复核</el-button>
              <span v-if="isReviewDirty" class="muted ml-8">有未保存修改，请先保存</span>
              <span v-else-if="hasPendingReview" class="muted ml-8">待确认复核</span>
              <span v-if="detail.review?.reviewer" class="muted ml-8">
                审核人：{{ detail.review.reviewer }} {{ detail.review.reviewed_at || '' }}
              </span>
            </el-form-item>
          </el-form>
        </template>
        <el-alert
          v-else
          :title="reviewUnavailableHint"
          type="info"
          show-icon
          :closable="false"
          class="mt-12"
        />
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { marketLabel } from '@/constants/market'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Aim, Refresh } from '@element-plus/icons-vue'
import { formatLocalDate } from '@/utils/datetime'
import {
  CONTROLLABLE_FACTOR_OPTIONS,
  confirmVerificationReview,
  createVerificationTask,
  exportVerificationTask,
  getVerificationStatistics,
  getVerificationTask,
  listVerificationTasks,
  reviewVerificationTask,
  scoreVerificationTask,
  type VerificationOutcome,
  type VerificationParameters,
  type VerificationStatistics,
  type VerificationTask
} from '@/api/verification'
import { analysisIntegrity } from '@/utils/analysisIntegrity'
import WindowEvents from './WindowEvents.vue'
import WindowQuotesChart from './WindowQuotesChart.vue'
import VerificationWorkflow from './VerificationWorkflow.vue'

const STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  running: '分析中',
  analyzed: '已分析',
  scored: '已评分',
  reviewed: '已审核',
  failed: '失败'
}
const SETTLEMENT_LABELS: Record<string, string> = { pending: '待结算', settled: '已结算', unfillable: '无法成交' }
const DIRECTION_LABELS: Record<string, string> = { up: '上涨', down: '下跌', flat: '持平' }
const SIGNAL_LABELS: Record<string, string> = { Buy: '买入', Sell: '卖出', Hold: '持有或观望' }
const HORIZON_LABELS: Record<string, string> = { short: '短线', mid: '中线', long: '长线' }
const VERDICT_LABELS: Record<string, string> = { accurate: '准确', partial: '部分准确', inaccurate: '不准确' }

const activeTab = ref<'tasks' | 'stats'>('tasks')

// ── 创建表单 ──
const yesterday = () => formatLocalDate(new Date(Date.now() - 86400000))
const createForm = reactive({
  symbol: '',
  market: 'CN' as 'CN' | 'HK' | 'US',
  as_of_date: yesterday(),
  horizon: 'short' as 'short' | 'mid' | 'long',
  range_mode: 'target_based' as 'target_based' | 'return_band',
  return_band_pct: 5
})
type WorkflowSelection = Pick<VerificationParameters, 'workflow_slug' | 'selected_nodes' | 'stage_overrides'>
const workflowParams = ref<WorkflowSelection | null>(null)
const creating = ref(false)

const disabledFutureDate = (d: Date) => d.getTime() > Date.now()

// ── 任务列表 ──
const tasks = ref<VerificationTask[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loadingTasks = ref(false)
const scoringId = ref('')
const filters = reactive({ status: '', symbol: '' })

const loadTasks = async () => {
  loadingTasks.value = true
  try {
    const res = await listVerificationTasks({
      status: filters.status || undefined,
      symbol: filters.symbol || undefined,
      page: page.value,
      page_size: pageSize.value
    })
    const data = res.data
    tasks.value = data?.items || []
    total.value = data?.total || 0
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载验证任务失败')
  } finally {
    loadingTasks.value = false
  }
}

const applyFilter = () => {
  page.value = 1
  loadTasks()
}

const createTask = async () => {
  if (creating.value || !workflowParams.value) return
  if (!createForm.symbol.trim()) {
    ElMessage.warning('请填写股票代码')
    return
  }
  if (!createForm.as_of_date) {
    ElMessage.warning('请选择历史截止日')
    return
  }
  creating.value = true
  try {
    await createVerificationTask({
      symbol: createForm.symbol.trim(),
      market: createForm.market,
      as_of_date: createForm.as_of_date,
      horizon: createForm.horizon,
      parameters: {
        horizon: createForm.horizon,
        range_mode: createForm.range_mode,
        return_band_pct: createForm.return_band_pct,
        ...workflowParams.value
      }
    })
    ElMessage.success('验证任务已创建，开始历史时点分析')
    page.value = 1
    await loadTasks()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '创建验证任务失败')
  } finally {
    creating.value = false
  }
}

const canScoreRow = (row: VerificationTask) =>
  (row.status === 'analyzed' || row.status === 'scored') && !row.review?.verdict && !!row.decision?.signal

const scoreTask = async (row: VerificationTask) => {
  if (scoringId.value || !canScoreRow(row)) return
  scoringId.value = row.task_id
  try {
    const res = await scoreVerificationTask(row.task_id)
    const data = res.data || {}
    if (data.scored === false) {
      const reason = String(data.reason || '')
      if (reason === 'not_due') {
        ElMessage.info('尚未到期，暂不能评分')
      } else if (reason === 'no_signal') {
        ElMessage.info('本次分析没有有效交易信号，无法评分')
      } else if (reason === 'already_reviewed') {
        ElMessage.info('该任务已有人工审核，未重新评分，已返回已存结果')
      } else if (reason === 'concurrent_update') {
        ElMessage.info('任务状态已被其他操作更新，未重新评分，请刷新列表后重试')
      } else {
        ElMessage.info(reason ? `暂不能评分：${reason}` : '暂不能评分')
      }
    } else {
      ElMessage.success('对照评分完成')
    }
    await loadTasks()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '对照评分失败')
  } finally {
    scoringId.value = ''
  }
}

const exportTask = async (row: VerificationTask, fmt: string) => {
  try {
    const blob = (await exportVerificationTask(row.task_id, fmt as 'md' | 'csv' | 'json')) as unknown as Blob
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `verification_${row.symbol}_${row.as_of_date}.${fmt}`
    document.body.appendChild(a)
    a.click()
    window.URL.revokeObjectURL(url)
    document.body.removeChild(a)
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '导出失败')
  }
}

// ── 详情与审核 ──
const detailVisible = ref(false)
const detail = ref<VerificationTask | null>(null)
const loadingDetail = ref(false)
const detailLoadError = ref('')
const lastDetailRow = ref<VerificationTask | null>(null)
let detailRequestSeq = 0
const submittingReview = ref(false)
const confirmingReview = ref(false)
const reEditingReview = ref(false)
const reviewForm = reactive({
  verdict: 'accurate' as 'accurate' | 'partial' | 'inaccurate',
  reason: '',
  controllable_factors: [] as string[],
  uncontrollable_factors: [] as string[]
})

const applyReviewToForm = (rv: VerificationTask['review']) => {
  reviewForm.verdict = (rv?.verdict as 'accurate' | 'partial' | 'inaccurate') || 'accurate'
  reviewForm.reason = rv?.reason || ''
  reviewForm.controllable_factors = [...(rv?.controllable_factors || [])]
  reviewForm.uncontrollable_factors = [...(rv?.uncontrollable_factors || [])]
}

const sameFactorSet = (a: string[], b: string[]) => {
  if (a.length !== b.length) return false
  const sortedA = [...a].sort()
  const sortedB = [...b].sort()
  return sortedA.every((v, i) => v === sortedB[i])
}

const isConfirmedReview = computed(() => {
  const d = detail.value
  return !!d && (d.status === 'reviewed' || d.review?.review_status === 'reviewed')
})

const canGenerateReview = computed(() => {
  const d = detail.value
  return (
    !!d &&
    isConfirmedReview.value &&
    !reEditingReview.value &&
    !loadingDetail.value &&
    !detailLoadError.value &&
    typeof d.task_id === 'string' &&
    d.task_id.trim() !== ''
  )
})

const goGenerateReview = () => {
  if (!canGenerateReview.value || !detail.value) return
  const id = String(detail.value.task_id).trim()
  if (!id) return
  router.push({ path: '/knowledge', query: { tab: 'review', verification_id: id } })
}

const reviewLocked = computed(() => isConfirmedReview.value && !reEditingReview.value)

const canReviewDetail = computed(() => {
  const d = detail.value
  return !!d && !!d.prelim_score && (d.status === 'scored' || d.status === 'reviewed')
})

const reviewUnavailableHint = computed(() => {
  const d = detail.value
  if (!d) return ''
  if (!d.prelim_score) return '暂无自动初步评分，完成对照评分后才可人工审核'
  return '当前状态暂不可人工审核，需先完成对照评分'
})

const hasPendingReview = computed(
  () => !!detail.value?.review?.verdict && detail.value?.review?.review_status === 'pending'
)

const isReviewDirty = computed(() => {
  const rv = detail.value?.review
  return (
    reviewForm.verdict !== (rv?.verdict || 'accurate') ||
    reviewForm.reason.trim() !== (rv?.reason || '').trim() ||
    !sameFactorSet(reviewForm.controllable_factors, rv?.controllable_factors || []) ||
    !sameFactorSet(reviewForm.uncontrollable_factors, rv?.uncontrollable_factors || [])
  )
})

const reviewFormDisabled = computed(
  () => loadingDetail.value || submittingReview.value || confirmingReview.value || reviewLocked.value
)

const saveReviewDisabled = computed(
  () =>
    loadingDetail.value ||
    !detail.value ||
    !canReviewDetail.value ||
    submittingReview.value ||
    confirmingReview.value ||
    reviewLocked.value
)

const confirmReviewDisabled = computed(
  () =>
    loadingDetail.value ||
    !detail.value ||
    !canReviewDetail.value ||
    submittingReview.value ||
    confirmingReview.value ||
    reviewLocked.value ||
    !hasPendingReview.value ||
    isReviewDirty.value
)

const narrowMedia = window.matchMedia('(max-width: 600px)')
const detailColumns = ref(narrowMedia.matches ? 1 : 2)
const syncDetailColumns = () => {
  detailColumns.value = narrowMedia.matches ? 1 : 2
}
narrowMedia.addEventListener('change', syncDetailColumns)
onBeforeUnmount(() => narrowMedia.removeEventListener('change', syncDetailColumns))

const resetReviewForm = () => {
  reviewForm.verdict = 'accurate'
  reviewForm.reason = ''
  reviewForm.controllable_factors = []
  reviewForm.uncontrollable_factors = []
  reEditingReview.value = false
}

const startReviewEdit = () => {
  if (!isConfirmedReview.value || loadingDetail.value || submittingReview.value || confirmingReview.value) return
  reEditingReview.value = true
}

const openDetail = async (row: VerificationTask) => {
  const seq = ++detailRequestSeq
  lastDetailRow.value = row
  detailVisible.value = true
  detail.value = null
  detailLoadError.value = ''
  resetReviewForm()
  loadingDetail.value = true
  try {
    const res = await getVerificationTask(row.task_id)
    if (seq !== detailRequestSeq) return
    if (!res.data) throw new Error('未获取到验证详情')
    detail.value = res.data
    applyReviewToForm(res.data.review)
  } catch (e: unknown) {
    if (seq !== detailRequestSeq) return
    detail.value = null
    resetReviewForm()
    detailLoadError.value = (e as Error)?.message || '加载验证详情失败'
    ElMessage.error(detailLoadError.value)
  } finally {
    if (seq === detailRequestSeq) loadingDetail.value = false
  }
}

const retryDetail = () => {
  if (!lastDetailRow.value || loadingDetail.value) return
  void openDetail(lastDetailRow.value)
}

const handleDetailClosed = () => {
  detailRequestSeq += 1
  detail.value = null
  detailLoadError.value = ''
  loadingDetail.value = false
  lastDetailRow.value = null
  resetReviewForm()
}

const submitReview = async () => {
  if (
    !detail.value ||
    loadingDetail.value ||
    detailLoadError.value ||
    !canReviewDetail.value ||
    submittingReview.value ||
    confirmingReview.value ||
    reviewLocked.value
  ) return
  const taskId = detail.value.task_id
  const seq = detailRequestSeq
  const wasReEditing = reEditingReview.value
  const reason = reviewForm.reason.trim()
  if (!reason) {
    ElMessage.warning('请填写审核理由')
    return
  }
  submittingReview.value = true
  try {
    const res = await reviewVerificationTask(taskId, {
      verdict: reviewForm.verdict,
      reason,
      controllable_factors: [...reviewForm.controllable_factors],
      uncontrollable_factors: [...reviewForm.uncontrollable_factors],
      review_status: 'pending'
    })
    if (seq === detailRequestSeq && detail.value?.task_id === taskId && res.data) {
      detail.value = res.data
      applyReviewToForm(res.data.review)
      reEditingReview.value = false
    }
    ElMessage.success(wasReEditing ? '已重新保存为待复核，请重新确认复核' : '审核已保存，待确认复核')
    await loadTasks()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '保存审核失败')
  } finally {
    submittingReview.value = false
  }
}

const confirmReview = async () => {
  if (
    !detail.value ||
    loadingDetail.value ||
    detailLoadError.value ||
    !canReviewDetail.value ||
    confirmingReview.value ||
    submittingReview.value ||
    reviewLocked.value
  ) return
  if (!detail.value.review?.verdict) {
    ElMessage.warning('请先保存审核')
    return
  }
  if (isReviewDirty.value) {
    ElMessage.warning('有未保存修改，请先保存审核')
    return
  }
  if (!hasPendingReview.value) {
    ElMessage.warning('当前没有待确认复核的审核记录，请先保存为待复核')
    return
  }
  const taskId = detail.value.task_id
  const seq = detailRequestSeq
  confirmingReview.value = true
  try {
    const res = await confirmVerificationReview(taskId)
    if (seq === detailRequestSeq && detail.value?.task_id === taskId) {
      if (res.data) {
        detail.value = res.data
        applyReviewToForm(res.data.review)
      }
      reEditingReview.value = false
    }
    ElMessage.success('复核已确认')
    await loadTasks()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '复核失败')
  } finally {
    confirmingReview.value = false
  }
}

// ── 统计看板 ──
const stats = ref<VerificationStatistics | null>(null)
const loadingStats = ref(false)
const statFilters = reactive({ horizon: '', market: '' })

const loadStats = async () => {
  loadingStats.value = true
  try {
    const res = await getVerificationStatistics({
      horizon: statFilters.horizon || undefined,
      market: statFilters.market || undefined
    })
    stats.value = res.data || null
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载统计失败')
  } finally {
    loadingStats.value = false
  }
}

const onTabChange = (tab: string | number) => {
  if (tab === 'stats' && !stats.value) loadStats()
}

// ── 展示辅助 ──
const formatRate = (v: number | null | undefined) =>
  v == null ? '—' : `${(v * 100).toFixed(1)}%`
const formatPct = (v: number | null | undefined) =>
  v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`
const outcomeEventCount = (outcome: VerificationOutcome) => {
  if (typeof outcome.events_total === 'number' && Number.isFinite(outcome.events_total)) {
    return `${outcome.events_total} 条`
  }
  if (Array.isArray(outcome.events)) return `${outcome.events.length} 条`
  return '—'
}
const shouldShowEvents = (outcome: VerificationOutcome) =>
  outcome.settlement_status === 'settled' ||
  Array.isArray(outcome.events) ||
  typeof outcome.events_total === 'number' ||
  Array.isArray(outcome.event_errors)
const boolText = (v: boolean | null | undefined) => (v == null ? '未判定' : v ? '命中' : '未中')
const detailNotice = computed(() => {
  const decision = detail.value?.decision
  if (!decision) return ''
  const status = analysisIntegrity(decision)
  if (!decision.signal) return status.notice + '没有有效交易信号，无法评分。'
  return status.fallback ? status.notice + '下列信号和置信度取自交易员的独立结论。' : status.notice
})
const boolTag = (v: boolean | null | undefined): 'success' | 'danger' | 'info' =>
  v == null ? 'info' : v ? 'success' : 'danger'
const statusTagType = (status: string): 'success' | 'danger' | 'warning' | 'info' | 'primary' => {
  if (status === 'reviewed' || status === 'scored') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'pending' || status === 'running') return 'warning'
  return 'info'
}
const signalTagType = (signal?: string | null): 'success' | 'danger' | 'info' => {
  if (signal === 'Buy') return 'success'
  if (signal === 'Sell') return 'danger'
  return 'info'
}
const verdictTagType = (verdict: string): 'success' | 'warning' | 'danger' | 'info' => {
  if (verdict === 'accurate') return 'success'
  if (verdict === 'partial') return 'warning'
  if (verdict === 'inaccurate') return 'danger'
  return 'info'
}

const route = useRoute()
const router = useRouter()

onMounted(() => {
  // 显式历史跳转必须沿用结果快照的日期；无效日期置空，不能静默改成昨天。
  const qSymbol = typeof route.query.symbol === 'string' ? route.query.symbol.trim() : ''
  const qMarket = typeof route.query.market === 'string' ? route.query.market.toUpperCase() : ''
  if (qSymbol) createForm.symbol = qSymbol
  if (route.query.as_of_date != null) {
    const day = typeof route.query.as_of_date === 'string' ? route.query.as_of_date : ''
    const parsed = new Date(day + 'T00:00:00')
    if (day && formatLocalDate(parsed) === day && !disabledFutureDate(parsed)) {
      createForm.as_of_date = day
    } else {
      createForm.as_of_date = ''
      ElMessage.warning('筛选截止日无效，请重新选择历史日期')
    }
  }
  if (qMarket === 'CN' || qMarket === 'HK' || qMarket === 'US') createForm.market = qMarket
  loadTasks()
})
</script>

<style scoped>
.verification-page {
  padding: 16px;
}
.page-header {
  margin-bottom: 16px;
}
.page-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 6px;
  font-size: 22px;
}
.page-description {
  margin: 0;
  color: var(--el-text-color-secondary);
}
.create-form {
  container-type: inline-size;
}
.task-grid {
  display: grid;
  grid-template-columns: 1.35fr 1fr 1fr;
  column-gap: 16px;
}
.task-grid > * {
  min-width: 0;
}
@container (max-width: 970px) {
  .task-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .task-grid :deep(.el-form-item__label) { width: auto !important; }
}
@container (max-width: 690px) {
  .task-grid { grid-template-columns: minmax(0, 1fr); }
  .task-grid :deep(.el-form-item) { display: block; }
  .task-grid :deep(.el-form-item__label) { justify-content: start; }
  .task-grid :deep(.el-radio-group) { width: 100%; }
  .task-grid :deep(.el-radio-button) { flex: 1; }
  .task-grid :deep(.el-radio-button__inner) { padding-inline: 4px; width: 100%; }
}
.create-card,
.list-card {
  margin-bottom: 16px;
}
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.header-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.pagination-bar {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.mono {
  font-family: ui-monospace, monospace;
}
.market-tag {
  margin-left: 6px;
}
.ml-4 {
  margin-left: 4px;
}
.ml-8 {
  margin-left: 8px;
}
.start-verification {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  margin: 16px 0;
}
.mt-12 {
  margin-top: 12px;
}
.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
.stat-tile {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 12px 14px;
}
.tile-label {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.tile-value {
  font-size: 20px;
  font-weight: 600;
  margin: 4px 0;
}
.tile-sub {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.stat-tables {
  margin-top: 12px;
}
.sub-title {
  margin: 16px 0 8px;
  font-size: 14px;
}
.detail-body {
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow-wrap: anywhere;
  padding-bottom: 24px;
}
.score-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.review-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-height: 24px;
}
.review-form {
  margin-top: 8px;
}
.value-nowrap {
  white-space: nowrap;
}
@media (max-width: 600px) {
  .detail-body :deep(.el-descriptions__table) {
    table-layout: fixed;
  }
  .detail-body :deep(.el-descriptions__label) {
    width: 88px;
    min-width: 88px;
    white-space: nowrap;
  }
  .detail-body :deep(.el-descriptions__content) {
    min-width: 0;
    word-break: break-word;
  }
  .detail-body :deep(.el-descriptions__cell) {
    padding: 8px 10px;
  }
}
</style>
