/** 知识注入对照的展示规则。只按接口给定的统计量换算单位，不重新推算分母。 */
import type { KnowledgeEffectMetrics, KnowledgeEvalResult } from '@/api/knowledgeEntries'

const numberFormat = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
  useGrouping: false
})
const shanghaiDay = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit'
})

/** 日期控件的日历格代表本地年月日，使用上海当日作上界，避免时区造成错一天。 */
export function futureEffectDay(day: Date, now = new Date()): boolean {
  const date = [day.getFullYear(), day.getMonth() + 1, day.getDate()]
    .map(value => String(value).padStart(2, '0')).join('-')
  return date > shanghaiDay.format(now)
}

function available(value: number | null, denominator?: number): value is number {
  return Number.isFinite(value) && (denominator == null || (Number.isSafeInteger(denominator) && denominator > 0))
}

function hasRate(row: KnowledgeEffectMetrics): row is KnowledgeEffectMetrics & { hit_rate: number } {
  return available(row.hit_rate, row.hit_denominator) && row.hit_rate >= 0 && row.hit_rate <= 1
}

/** 两组和每条经验均按相同口径展示。旧响应仅显示已知数值，分母缺失时明确标注。 */
export function effectMetrics(row: KnowledgeEffectMetrics) {
  return {
    rate: hasRate(row) ? `${numberFormat.format(100 * row.hit_rate)}%` : '—',
    hits: row.hit_denominator == null
      ? '方向样本数未知'
      : row.hit_denominator === 0 ? '无方向样本' : `命中 ${row.hit_n} / ${row.hit_denominator}`,
    mean: available(row.avg_return_pct, row.return_n) ? `${numberFormat.format(row.avg_return_pct)}%` : '—',
    returns: row.return_n == null ? '收益样本数未知' : `收益样本 ${row.return_n}`
  }
}

function points(value: number | null, scale: number): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value > 0 ? '+' : ''}${numberFormat.format(value === 0 ? 0 : value * scale)}`
}

/** 有记录组减无记录组，均返回百分点。缺少任一组的可比样本时不展示差值。 */
export function effectDifference(result: Pick<KnowledgeEvalResult, 'injected' | 'not_injected' | 'lift'>) {
  const groups = [result.injected, result.not_injected]
  return {
    rate: groups.every(hasRate) ? points(result.lift.hit_rate_diff, 100) : '—',
    mean: groups.every(row => available(row.avg_return_pct, row.return_n))
      ? points(result.lift.avg_return_diff, 1)
      : '—'
  }
}
