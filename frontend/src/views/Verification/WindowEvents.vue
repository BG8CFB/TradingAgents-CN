<template>
  <section class="we">
    <div class="we-head">
      <span class="we-title">区间事件 <span class="we-count">{{ countText }}</span></span>
      <el-button
        v-if="items.length > 0"
        link
        size="small"
        type="primary"
        :aria-expanded="expanded ? 'true' : 'false'"
        @click="expanded = !expanded"
      >{{ expanded ? '收起区间事件' : '展开区间事件' }}</el-button>
    </div>
    <p v-if="asOfDate || exitDate" class="we-note">
      事件窗口：分析日 {{ asOfDate || '—' }} 至 出场日 {{ exitDate || '—' }}（含首尾），事件仅来自标准库已公开资料。
    </p>
    <el-alert v-if="errorText" type="warning" show-icon :closable="false" :title="errorText" class="we-alert" />
    <p v-if="truncated" class="we-note">
      已截取：仅保存前 {{ items.length }} 条，区间内可见事件共 {{ declaredTotal }} 条；截取优先公司行为、公告、新闻。
    </p>
    <p v-if="legacyNote" class="we-note">{{ legacyNote }}</p>

    <template v-if="items.length > 0">
      <p v-if="!expanded" class="we-note">事件默认收起，展开查看日期、来源与实施明细。</p>
      <div v-else class="we-list">
        <article v-for="ev in items" :key="ev.key" class="we-item">
          <div class="we-row">
            <el-tag size="small" effect="plain" :type="ev.tagType">{{ ev.typeLabel }}</el-tag>
            <span class="we-date">{{ ev.dateText }}</span>
            <span v-if="ev.source" class="we-meta">来源：{{ ev.source }}</span>
          </div>
          <template v-if="ev.isAction">
            <div v-if="ev.components.length" class="we-comps">
              <div class="we-strong">分项明细（{{ ev.components.length }} 项）</div>
              <div v-for="(c, i) in ev.components" :key="i" class="we-comp">
                <div class="we-row">
                  <strong>{{ c.distribution }}</strong>
                  <span class="we-meta">报告期 {{ c.reportPeriod }}</span>
                </div>
                <div>{{ c.perShareText }}</div>
                <div v-if="c.dates" class="we-meta">{{ c.dates }}</div>
              </div>
            </div>
            <div v-if="ev.summaryText" :class="ev.components.length ? 'we-meta' : 'we-strong'">{{ ev.summaryText }}</div>
            <div v-if="ev.fields.length" class="we-fields">
              <span v-for="f in ev.fields" :key="f.label" class="we-meta">{{ f.label }}：{{ f.value }}</span>
            </div>
            <p v-if="ev.unitNote" class="we-note">{{ ev.unitNote }}</p>
          </template>
          <template v-else>
            <div class="we-strong">{{ ev.title }}</div>
            <p v-if="ev.summaryText" class="we-summary">{{ ev.summaryText }}</p>
          </template>
        </article>
      </div>
    </template>
    <div v-else class="we-empty">{{ emptyText }}</div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import type { VerificationWindowEvent } from '@/api/verification'
import {
  SHARE_ACTION_LABELS,
  corporateActionSummary,
  formatComponentPerShare,
  formatDecimal,
  isCnMarket,
  isCnyCurrency,
  isShareActionType,
  perShareNewShares
} from '@/utils/corporateActions'

type TagType = 'success' | 'warning' | 'info' | 'danger' | 'primary'
interface ComponentView { distribution: string; reportPeriod: string; perShareText: string; dates: string }
interface EventView {
  key: string; isAction: boolean; typeLabel: string; tagType: TagType; dateText: string; source: string
  title: string; summaryText: string; components: ComponentView[]; fields: { label: string; value: string }[]; unitNote: string
}

const props = defineProps<{
  events?: readonly VerificationWindowEvent[] | null
  total?: number | null
  errors?: readonly string[] | null
  market?: string | null
  asOfDate?: string | null
  exitDate?: string | null
}>()

const expanded = ref(false)
const ERROR_LABELS: Record<string, string> = { corporate_actions: '公司行为', news: '公告/新闻' }
const ACTION_META: Record<string, { label: string; tag: TagType }> = {
  cash_dividend: { label: '现金分红', tag: 'success' },
  bonus_issue: { label: '送股', tag: 'warning' },
  capital_transfer: { label: '转增', tag: 'info' }
}
const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const asRecord = (v: unknown): Record<string, unknown> => (isRecord(v) ? v : {})
const text = (v: unknown): string =>
  typeof v === 'string' ? v.trim() : typeof v === 'number' && Number.isFinite(v) ? String(v) : ''
const toNum = (v: unknown): number | null => {
  const n = typeof v === 'number' ? v : typeof v === 'string' && v.trim() !== '' ? Number(v) : NaN
  return Number.isFinite(n) ? n : null
}
const pick = (ev: Record<string, unknown>, d: Record<string, unknown>, k: string): unknown =>
  ev[k] != null && ev[k] !== '' ? ev[k] : d[k]
const formatDateTime = (date: unknown, time: unknown): string => {
  const d = text(date)
  const t = text(time).replace('T', ' ').replace(/Z$/, '')
  if (!d) return t || '日期未提供'
  const clock = t.startsWith(d) ? t.slice(d.length).trim() : t
  return clock ? `${d} ${clock}` : d
}

const items = computed<EventView[]>(() => {
  if (!Array.isArray(props.events)) return []
  const out: EventView[] = []
  for (let idx = 0; idx < props.events.length; idx++) {
    const record = asRecord(props.events[idx])
    const detail = asRecord(record.detail)
    const type = text(record.type)
    const source = text(pick(record, detail, 'data_source')) || text(record.source)
    const publishTime = text(record.publish_time)
    const eventDate = text(record.date)

    if (type === 'corporate_action') {
      const actionType = text(pick(record, detail, 'action_type'))
      const meta = ACTION_META[actionType]
      const rawCurrency = text(pick(record, detail, 'currency'))
      const amount = pick(record, detail, 'amount')
      const ratioFrom = pick(record, detail, 'ratio_from')
      const ratioTo = pick(record, detail, 'ratio_to')
      const exDate = text(pick(record, detail, 'ex_date')) || eventDate
      const actionFields = {
        action_type: actionType,
        amount,
        currency: rawCurrency,
        ratio_from: ratioFrom,
        ratio_to: ratioTo
      }
      const cnMarket = isCnMarket(props.market)
      const cashKnown = cnMarket && actionType === 'cash_dividend' && isCnyCurrency(rawCurrency)
      const shares = perShareNewShares(actionFields, props.market)
      const shareUnitsKnown = cnMarket && isShareActionType(actionType)
      const rawComps = Array.isArray(detail.components)
        ? detail.components
        : Array.isArray(record.components) ? record.components : []
      const components: ComponentView[] = rawComps.filter(isRecord).map((c) => {
        const perShareText = formatComponentPerShare(c.per_share, actionFields, props.market)
        const dates = [
          c.announce_date ? `公告 ${text(c.announce_date)}` : '',
          c.record_date ? `登记 ${text(c.record_date)}` : '',
          c.pay_date ? `派发/到账 ${text(c.pay_date)}` : ''
        ].filter(Boolean).join(' · ')
        return {
          distribution: text(c.distribution) || '未标注分配类型',
          reportPeriod: text(c.report_period) || '未提供',
          perShareText,
          dates
        }
      })
      let summaryText = ''
      if (cashKnown) summaryText = `每股税前 ${formatDecimal(amount, '未提供')} 元（人民币）`
      else if (isShareActionType(actionType) && shares !== null) {
        summaryText = `每股${SHARE_ACTION_LABELS[actionType]} ${shares} 股`
      } else if (amount != null || ratioFrom != null || ratioTo != null) {
        summaryText = corporateActionSummary(actionFields, props.market)
      }
      if (components.length && summaryText) summaryText = `合计：${summaryText}`
      const fields = [
        { label: '实施公告日', value: text(pick(record, detail, 'announce_date')) },
        { label: '登记日', value: text(pick(record, detail, 'record_date')) },
        { label: '派发/到账日', value: text(pick(record, detail, 'pay_date')) }
      ].filter((f) => f.value)
      const unitKnown = cashKnown || shareUnitsKnown
      const unitNote = !unitKnown && (amount != null || ratioFrom != null || ratioTo != null || components.length > 0)
        ? '市场/币种未确认或非 A 股人民币口径，仅展示原始字段，不套用每股税前或新增股数换算。' : ''
      out.push({
        key: `action-${exDate}-${actionType}-${idx}`, isAction: true,
        typeLabel: meta?.label || actionType || '公司行为', tagType: meta?.tag || 'info',
        dateText: exDate ? `除权日 ${exDate}` : '日期未提供', source,
        title: text(record.title), summaryText, components, fields, unitNote
      })
      continue
    }

    const isAnnouncement = type === 'announcement'
    out.push({
      key: `text-${type}-${eventDate}-${publishTime}-${idx}`, isAction: false,
      typeLabel: isAnnouncement ? '公告' : type === 'news' ? '新闻' : type || '事件',
      tagType: isAnnouncement ? 'warning' : 'info',
      dateText: formatDateTime(eventDate || publishTime.slice(0, 10), publishTime),
      source, title: text(record.title) || '（无标题）', summaryText: text(record.summary),
      components: [], fields: [], unitNote: ''
    })
  }
  return out
})

const declaredTotal = computed(() => {
  const n = toNum(props.total)
  return n !== null && n >= 0 ? n : null
})
const truncated = computed(() => declaredTotal.value !== null && declaredTotal.value > items.value.length)
const countText = computed(() => {
  if (!Array.isArray(props.events)) {
    return declaredTotal.value !== null ? `可见 ${declaredTotal.value} 条 · 未保存明细` : '未保存事件记录'
  }
  return truncated.value ? `显示 ${items.value.length} / 共 ${declaredTotal.value} 条` : `${items.value.length} 条`
})
const errorDomains = computed(() =>
  Array.isArray(props.errors) ? Array.from(new Set(props.errors.map((e) => text(e)).filter(Boolean))) : []
)
const errorText = computed(() => {
  if (!errorDomains.value.length) return ''
  const labels = errorDomains.value.map((d) => ERROR_LABELS[d] || d).join('、')
  return `事件读取失败：${labels}。读取失败不代表区间内没有事件。`
})
const legacyNote = computed(() =>
  Array.isArray(props.events) && (declaredTotal.value === null || !Array.isArray(props.errors))
    ? '旧记录未提供事件总数或读取失败域，无法确认事件是否完整覆盖。' : ''
)
const emptyText = computed(() => {
  if (!Array.isArray(props.events)) return '旧记录未保存区间事件，无法确认区间内是否发生事件。'
  if (errorDomains.value.length) return '暂无可展示事件，且部分事件域读取失败；不能据此视为区间内无事件。'
  if (declaredTotal.value !== null && declaredTotal.value > 0) {
    return `区间内可见事件共 ${declaredTotal.value} 条，但未保存可展示明细。`
  }
  if (declaredTotal.value === 0) {
    return '区间内未记录公司行为、公告或新闻；空窗不代表未发生，读取失败或未覆盖的数据域不能视为无事件。'
  }
  return '未保存区间事件明细或可见总数，无法确认区间内是否有事件。'
})
</script>

<style scoped>
.we { margin-top: 14px; min-width: 0; max-width: 100%; }
.we-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.we-title { font-size: 13px; font-weight: 600; }
.we-count, .we-meta { font-size: 12px; color: var(--el-text-color-secondary); overflow-wrap: anywhere; }
.we-note { margin: 4px 0 0; font-size: 12px; line-height: 1.45; color: var(--el-text-color-secondary); overflow-wrap: anywhere; }
.we-alert { margin-top: 8px; }
.we-list { margin-top: 8px; max-height: 360px; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding-right: 2px; }
.we-item { border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 8px 10px; min-width: 0; }
.we-row { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; margin-bottom: 4px; }
.we-date { font-size: 12px; font-weight: 600; overflow-wrap: anywhere; }
.we-strong { margin-top: 4px; font-size: 13px; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; }
.we-summary { margin: 4px 0 0; font-size: 12px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; }
.we-comps { margin-top: 4px; display: flex; flex-direction: column; gap: 6px; }
.we-comp { padding: 6px 8px; border-radius: 4px; background: var(--el-fill-color-light); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.we-comps .we-meta { display: inline; }
.we-fields { display: flex; flex-wrap: wrap; gap: 2px 10px; margin-top: 4px; }
.we-empty { margin-top: 8px; padding: 12px; border: 1px dashed var(--el-border-color); border-radius: 6px; font-size: 12px; line-height: 1.5; text-align: center; color: var(--el-text-color-secondary); overflow-wrap: anywhere; }
@media (max-width: 640px) { .we-list { max-height: 50vh; } }
</style>
