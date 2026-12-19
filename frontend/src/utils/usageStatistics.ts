import type { UsageGroup, UsageStatistics } from '@/api/usage'

const amountFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 10 })
const percentFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 })

/** 输入已包含缓存读写，缺少任一项时没有可展示的总量。 */
export function tokenCount(input: number, output: number): number | null {
  return Number.isFinite(input) && Number.isFinite(output) ? input + output : null
}

/** 保留原币种和零金额，缺失币种、非有限金额均不参与折算。 */
export function usageCost(cost: number, currency?: string): string {
  if (!currency?.trim() || !Number.isFinite(cost)) return '—'
  const amount = cost !== 0 && Math.abs(cost) < 1e-10 ? cost.toExponential(2) : amountFormat.format(cost)
  return `${amount} ${currency}`
}

/** ISO 时间与服务端 UTC 滚动窗口对齐，明细请求和导出复用同一范围。 */
export function usagePeriod(days: number, end: number) {
  const utc = (ms: number) => new Date(ms).toISOString().replace('Z', '+00:00')
  return { start_date: utc(end - days * 86400000), end_date: utc(end) }
}

/** 明细接口在匹配任务 ID 后最多返回 1000 条。 */
export const recordLimit = 1000

/** 一次刷新固定供应商与滚动窗口。任务 ID 只用于查询明细，不进入汇总或导出。 */
export function usageQuery(days: number, provider: string, end: number) {
  const period = usagePeriod(days, end)
  const statistics = { days, provider: provider || undefined, end_date: period.end_date }
  return {
    statistics,
    filters: { ...statistics, start_date: period.start_date },
    records: (taskId: string) => ({
      ...period, provider: statistics.provider, task_id: taskId.trim() || undefined, limit: recordLimit
    })
  }
}

function currencyCodes(costs: Record<string, number>) {
  return Object.keys(costs ?? {}).filter(code => code.trim()).sort()
}

function costsByCurrency(costs: Record<string, number>) {
  return currencyCodes(costs).map(code => usageCost(costs[code], code)).join(' · ') || '—'
}

function rankedGroups(groups: Record<string, UsageGroup>) {
  return Object.entries(groups ?? {}).map(([name, group]) => ({ name, ...group }))
    .sort((a, b) => b.requests - a.requests || a.name.localeCompare(b.name))
}

/** 仅从同一次筛选的统计结果派生卡片、趋势、供应商和模型排行。 */
export function usageSummary(stats: UsageStatistics) {
  const { total_input_tokens: input, total_cache_read_tokens: read, total_cache_creation_tokens: write = 0 } = stats
  const incompatible = (stats.total_cache_inconsistent_requests ?? 0) > 0 ||
    (read != null && (write < 0 || read < 0 || read + write > input))
  const taskGroups = stats.by_task ? Object.keys(stats.by_task).length : null
  const currencies = currencyCodes(stats.cost_by_currency)
  const currency = currencies[0]
  const average = currencies.length === 1 && stats.total_requests > 0 && Number.isFinite(stats.cost_by_currency[currency])
    ? usageCost(stats.cost_by_currency[currency] / stats.total_requests, currency)
    : '—'
  return {
    incompatible,
    cacheReadShare: !incompatible && Number.isFinite(input) && input > 0 && read != null && Number.isFinite(read)
      ? percentFormat.format(read / input) : '—',
    // 服务端只返回最近 200 个有任务 ID 的分组，达到上限时只能确定下界。
    taskCount: taskGroups == null ? '—' : taskGroups >= 200 ? '至少 ' + taskGroups : String(taskGroups),
    tokens: tokenCount(stats.total_input_tokens, stats.total_output_tokens),
    costs: costsByCurrency(stats.cost_by_currency),
    currencies,
    average,
    dates: Object.entries(stats.by_date ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    providers: rankedGroups(stats.by_provider),
    models: rankedGroups(stats.by_model).map(group => ({
      name: group.name,
      requests: group.requests,
      tokens: tokenCount(group.input_tokens, group.output_tokens),
      costs: costsByCurrency(group.cost_by_currency)
    }))
  }
}
