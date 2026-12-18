<template>
  <section class="daily-gaps panel">
    <div class="panel-header">
      <div class="panel-title">
        <div class="title-icon">
          <el-icon :size="18"><Search /></el-icon>
        </div>
        <div>
          <div class="title-text">A 股日线缺口检查与补采</div>
          <p class="title-hint">
            对照交易日历查找缺失日线。补采只新增缺失记录，保留已有行情。
          </p>
        </div>
      </div>
    </div>

    <div class="panel-body">
      <el-form class="gap-form" label-position="top" @submit.prevent="handleCheck">
        <div class="form-grid">
          <el-form-item label="股票代码" :error="fieldErrors.symbol">
            <el-input
              v-model="symbol"
              placeholder="6 位数字，如 600000"
              maxlength="6"
              inputmode="numeric"
              clearable
              :disabled="isLoading"
            />
          </el-form-item>

          <el-form-item label="开始日期" :error="fieldErrors.startDate">
            <el-date-picker
              v-model="startDate"
              class="date-picker"
              type="date"
              value-format="YYYY-MM-DD"
              format="YYYY-MM-DD"
              placeholder="选择开始日期"
              :disabled="isLoading"
              :disabled-date="isDisabledDate"
            />
          </el-form-item>

          <el-form-item label="结束日期" :error="fieldErrors.endDate">
            <el-date-picker
              v-model="endDate"
              class="date-picker"
              type="date"
              value-format="YYYY-MM-DD"
              format="YYYY-MM-DD"
              placeholder="选择结束日期"
              :disabled="isLoading"
              :disabled-date="isDisabledDate"
            />
          </el-form-item>
        </div>

        <div class="form-actions">
          <el-button type="primary" :loading="checking" :disabled="repairing" @click="handleCheck">
            {{ checking ? '正在检查...' : '检查缺口' }}
          </el-button>
          <el-button
            v-if="canRepair"
            type="warning"
            plain
            :loading="repairing"
            :disabled="checking"
            @click="handleRepair"
          >
            {{ repairing ? '正在补采...' : '补采缺失日线' }}
          </el-button>
          <span v-if="isLoading" class="loading-hint">
            {{ checking ? '正在读取日线和交易日历，请稍候…' : '正在补采并复查，请耐心等待…' }}
          </span>
        </div>
      </el-form>

      <p class="form-hint">
        起止日期均计入，最多 366 天。按北京时间，最晚可查到昨天。
      </p>

      <div v-if="errorMessage" class="error-box" role="alert">
        <el-alert :title="errorMessage" type="error" :closable="false" show-icon />
        <div v-if="lastAction" class="error-actions">
          <el-button size="small" :disabled="isLoading" @click="retryLastAction">
            <el-icon><Refresh /></el-icon>
            重试
          </el-button>
        </div>
      </div>

      <div v-if="result && statusMeta" class="result-area">
        <el-alert
          :title="`检查结果：${statusMeta.label}`"
          :description="statusMeta.description"
          :type="statusMeta.type"
          :closable="false"
          show-icon
        />

        <div v-if="result.status === 'calendar_incomplete'" class="calendar-tip">
          <el-icon><InfoFilled /></el-icon>
          <span>请在下方同步<strong>交易日历</strong>，完成后再检查缺口。</span>
        </div>

        <div class="result-metrics">
          <span>股票：<strong>{{ result.symbol }}</strong></span>
          <span>区间：<strong>{{ result.start_date }} 至 {{ result.end_date }}</strong></span>
          <span>已知开市日：<strong>{{ result.open_days }}</strong> 天</span>
          <span>缺失候选：<strong>{{ result.missing_dates.length }}</strong> 天</span>
          <span>日历未覆盖：<strong>{{ result.unknown_dates.length }}</strong> 天</span>
          <span>本次补入：<strong>{{ result.inserted }}</strong> 条</span>
          <span>数据源：<strong>{{ result.data_source || '—' }}</strong></span>
        </div>

        <div v-if="canRecheck" class="recheck-actions">
          <el-button size="small" :loading="checking" :disabled="repairing" @click="handleCheck">
            <el-icon><Refresh /></el-icon>
            重新检查
          </el-button>
        </div>

        <el-collapse v-if="hasExpandableDates" class="date-collapse">
          <el-collapse-item
            v-if="result.missing_dates.length > 0"
            :title="`缺失候选日期（${result.missing_dates.length} 天）`"
            name="missing"
          >
            <p class="collapse-hint">
              这些开市日没有日线，可能是因为股票尚未上市、停牌或没有成交。
            </p>
            <div class="date-tags">
              <el-tag v-for="date in result.missing_dates" :key="date" type="warning" effect="light" size="small">
                {{ date }}
              </el-tag>
            </div>
          </el-collapse-item>

          <el-collapse-item
            v-if="result.unknown_dates.length > 0"
            :title="`日历未覆盖日期（${result.unknown_dates.length} 天）`"
            name="unknown"
          >
            <p class="collapse-hint">这些自然日不在库内交易日历覆盖范围内，无法判断是否开市。</p>
            <div class="date-tags">
              <el-tag v-for="date in result.unknown_dates" :key="date" type="info" effect="light" size="small">
                {{ date }}
              </el-tag>
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Search, InfoFilled, Refresh } from '@element-plus/icons-vue'
import {
  checkDailyGaps,
  type DailyGapsPayload,
  type DailyGapsResult,
  type DailyGapsStatus,
} from '@/api/marketData'

interface FieldErrors {
  symbol: string
  startDate: string
  endDate: string
}

interface StatusMeta {
  label: string
  type: 'success' | 'warning' | 'info' | 'error'
  description: string
}

interface ApiErrorLike {
  response?: {
    status?: number
    data?: {
      detail?: unknown
      message?: unknown
    }
  }
  message?: unknown
}

const STATUS_META: Record<DailyGapsStatus, StatusMeta> = {
  complete: {
    label: '区间完整',
    type: 'success',
    description: '区间内已知开市日都有日线数据。',
  },
  gaps: {
    label: '发现缺口',
    type: 'warning',
    description: '存在缺失候选。可点击“补采缺失日线”，只补缺失记录，已有数据不会被覆盖。',
  },
  calendar_incomplete: {
    label: '交易日历不完整',
    type: 'warning',
    description: '库内交易日历未覆盖所选区间，暂时不能判断完整缺口，也不能补采。',
  },
  partial: {
    label: '补采后仍有缺口',
    type: 'warning',
    description: '部分日期仍没有行情，请核对上市日期、停牌和成交情况。',
  },
  no_data: {
    label: '暂无数据',
    type: 'info',
    description: '区间内没有可检查的日线数据，请确认股票已上市且日期范围正确。',
  },
  failed: {
    label: '处理失败',
    type: 'error',
    description: '检查或补采未成功，已有数据不会被覆盖，请稍后重试。',
  },
  timeout: {
    label: '处理超时',
    type: 'error',
    description: '处理时间超过限制，请缩小日期范围后重试。',
  },
  busy: {
    label: '任务繁忙',
    type: 'error',
    description: '该股票正在处理其他任务，请稍后再试。',
  },
}

const FALLBACK_STATUS_META: StatusMeta = {
  label: '未知状态',
  type: 'info',
  description: '暂无法识别返回状态，请重新检查。',
}

const symbol = ref('')
const startDate = ref('')
const endDate = ref('')
const fieldErrors = reactive<FieldErrors>({ symbol: '', startDate: '', endDate: '' })
const result = ref<DailyGapsResult | null>(null)
const errorMessage = ref('')
const checking = ref(false)
const repairing = ref(false)
const lastAction = ref<'check' | 'repair' | null>(null)

let requestSeq = 0

const isLoading = computed(() => checking.value || repairing.value)
const canRepair = computed(() => result.value?.status === 'gaps' || result.value?.status === 'partial')
const canRecheck = computed(() => {
  const status = result.value?.status
  return status === 'failed' || status === 'timeout' || status === 'busy'
})
const statusMeta = computed<StatusMeta | null>(() => {
  if (!result.value) return null
  return STATUS_META[result.value.status] ?? FALLBACK_STATUS_META
})
const hasExpandableDates = computed(() => {
  if (!result.value) return false
  return result.value.missing_dates.length > 0 || result.value.unknown_dates.length > 0
})

function parseYmd(value: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const date = new Date(0)
  date.setUTCHours(0, 0, 0, 0)
  date.setUTCFullYear(year, month - 1, day)
  if (
    date.getUTCFullYear() !== year ||
    date.getUTCMonth() !== month - 1 ||
    date.getUTCDate() !== day
  ) {
    return null
  }
  return Math.floor(date.getTime() / 86_400_000)
}

function getShanghaiToday(): string {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date())
  const pick = (type: string) => parts.find(part => part.type === type)?.value ?? ''
  return `${pick('year')}-${pick('month')}-${pick('day')}`
}

function isDisabledDate(date: Date): boolean {
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}` >= getShanghaiToday()
}

function clearFieldErrors() {
  fieldErrors.symbol = ''
  fieldErrors.startDate = ''
  fieldErrors.endDate = ''
}

function validateInput(repair: boolean): DailyGapsPayload | null {
  clearFieldErrors()
  const normalizedSymbol = symbol.value.trim()
  const start = (startDate.value || '').trim()
  const end = (endDate.value || '').trim()

  if (!/^\d{6}$/.test(normalizedSymbol)) {
    fieldErrors.symbol = '请输入 6 位数字股票代码，例如 600000'
  }
  if (!start) {
    fieldErrors.startDate = '请选择开始日期'
  } else if (parseYmd(start) === null) {
    fieldErrors.startDate = '开始日期格式应为 YYYY-MM-DD'
  }
  if (!end) {
    fieldErrors.endDate = '请选择结束日期'
  } else if (parseYmd(end) === null) {
    fieldErrors.endDate = '结束日期格式应为 YYYY-MM-DD'
  }

  const startDay = parseYmd(start)
  const endDay = parseYmd(end)
  if (startDay !== null && endDay !== null) {
    if (startDay > endDay) {
      fieldErrors.endDate = '结束日期不能早于开始日期'
    } else {
      const today = parseYmd(getShanghaiToday())
      if (today !== null && endDay >= today) {
        fieldErrors.endDate = '按北京时间，最晚可查到昨天'
      } else if (endDay - startDay + 1 > 366) {
        fieldErrors.endDate = '日期区间最长 366 个自然日（含首尾）'
      }
    }
  }

  if (fieldErrors.symbol || fieldErrors.startDate || fieldErrors.endDate) return null

  return {
    start_date: start,
    end_date: end,
    repair,
  }
}

function detailToMessage(detail: unknown): string | null {
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  return null
}

function getRequestError(error: unknown, fallback: string): string {
  if (error && typeof error === 'object') {
    const err = error as ApiErrorLike
    const detail = detailToMessage(err.response?.data?.detail)
    if (detail) return detail

    const message = err.response?.data?.message
    if (typeof message === 'string' && message.trim()) return message.trim()

    const status = err.response?.status
    if (status === 422) return '输入有误，请检查股票代码和日期范围后重试'
    if (status === 403) return '权限不足，请使用管理员账号操作'
    if (status === 401) return '登录已过期，请重新登录'
    if (status === 500) return '服务器处理失败，请稍后重试'

    if (typeof err.message === 'string' && err.message.trim()) return err.message.trim()
  }
  return fallback
}

const handleCheck = () => runGapRequest(false)
const handleRepair = () => runGapRequest(true)

async function runGapRequest(repair: boolean) {
  if (isLoading.value || (repair && !canRepair.value)) return
  const payload = validateInput(repair)
  if (!payload) return

  const seq = ++requestSeq
  const pending = repair ? repairing : checking
  const fallback = repair ? '补采失败，请稍后重试' : '检查失败，请稍后重试'
  lastAction.value = repair ? 'repair' : 'check'
  errorMessage.value = ''
  if (!repair) result.value = null
  pending.value = true

  try {
    const res = await checkDailyGaps(symbol.value.trim(), payload)
    if (seq !== requestSeq) return
    if (!res.success || !res.data) {
      errorMessage.value = res.message || fallback
      return
    }
    result.value = res.data
    lastAction.value = null
  } catch (error) {
    if (seq !== requestSeq) return
    errorMessage.value = getRequestError(error, fallback)
  } finally {
    if (seq === requestSeq) pending.value = false
  }
}

function retryLastAction() {
  if (isLoading.value) return
  if (lastAction.value === 'repair') {
    void handleRepair()
  } else if (lastAction.value === 'check') {
    void handleCheck()
  }
}

watch([symbol, startDate, endDate], () => {
  requestSeq += 1
  checking.value = false
  repairing.value = false
  lastAction.value = null
  result.value = null
  errorMessage.value = ''
  clearFieldErrors()
})
</script>

<style scoped lang="scss">
.daily-gaps {
  background: var(--el-bg-color);
  border-radius: 16px;
  border: 1px solid var(--el-border-color-lighter);
  overflow: hidden;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.02);
}

.panel-header {
  padding: 18px 24px 14px;
  border-bottom: 1px solid var(--el-border-color-extra-light);
}

.panel-title {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}

.title-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 9px;
  flex-shrink: 0;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}

.title-text {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--el-text-color-primary);
}

.title-hint {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.panel-body {
  padding: 20px 24px;
}

.gap-form {
  :deep(.el-form-item) {
    margin-bottom: 12px;
  }

  :deep(.el-form-item__error) {
    position: static;
    flex-basis: 100%;
    line-height: 1.45;
    padding-top: 4px;
  }

  :deep(.el-form-item__label) {
    margin-bottom: 6px;
    font-size: 13px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }
}

.form-grid {
  display: grid;
  grid-template-columns: minmax(160px, 1fr) repeat(2, minmax(160px, 1fr));
  gap: 0 16px;
}

.date-picker {
  width: 100%;
}

.form-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 2px;

  :deep(.el-button + .el-button) {
    margin-left: 0;
  }
}

.loading-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.form-hint {
  margin: 10px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.error-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 16px;
}

.error-actions,
.recheck-actions {
  display: flex;
  gap: 8px;
}

.result-area {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 18px;
}

.calendar-tip {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--el-color-warning-light-9);
  color: var(--el-text-color-primary);
  font-size: 13px;
  line-height: 1.6;

  :deep(.el-icon) {
    margin-top: 3px;
    flex-shrink: 0;
    color: var(--el-color-warning);
  }
}

.result-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);

  strong {
    font-weight: 600;
    color: var(--el-text-color-primary);
  }
}

.date-collapse {
  border-top: 1px solid var(--el-border-color-extra-light);
  border-bottom: 0;

  :deep(.el-collapse-item__header) {
    font-size: 13px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }

  :deep(.el-collapse-item__content) {
    padding-bottom: 14px;
  }
}

.collapse-hint {
  margin: 0 0 10px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.date-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 220px;
  overflow-y: auto;
}

@media (max-width: 900px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 480px) {
  .panel-header {
    padding: 16px;
  }

  .panel-body {
    padding: 16px;
  }

  .form-actions {
    flex-direction: column;
    align-items: stretch;

    :deep(.el-button) {
      width: 100%;
    }
  }

  .loading-hint {
    text-align: center;
  }

  .date-picker,
  .gap-form :deep(.el-input) {
    width: 100%;
  }

  .result-metrics {
    gap: 6px 12px;
  }
}
</style>
