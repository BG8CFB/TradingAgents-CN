<template>
  <section class="wqc">
    <div v-if="hasData" class="wqc-head">
      <span class="wqc-title">持有期日 K 线</span>
      <span class="wqc-dates">入场 {{ entryDate || '—' }} · 出场 {{ exitDate || '—' }}</span>
    </div>
    <p v-if="hasData" class="wqc-caliber">
      评分时保存了 {{ normalizedQuotes.length }} 个交易日的不复权行情。红涨绿跌，指向或轻触蜡烛查看当日价格。
    </p>
    <VChart v-if="hasData" class="wqc-chart" :option="chartOption" autoresize />
    <div v-else class="wqc-empty">
      本次评分没有保存可展示的日线，无法绘制持有期走势。
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { use as echartsUse } from 'echarts/core'
import { CandlestickChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkLineComponent
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'
import type { EChartsOption } from 'echarts'
import type { VerificationWindowQuote } from '@/api/verification'

echartsUse([
  CandlestickChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkLineComponent,
  CanvasRenderer
])

interface TooltipParam {
  seriesType?: string
  dataIndex?: number
}

interface QuoteMarkLine {
  name: string
  xAxis: string
  lineStyle: { color: string; type: 'dashed' }
}

const props = defineProps<{
  /** 持有期日线（只读）；缺失或为空时展示提示，不生成假行情 */
  quotes: readonly VerificationWindowQuote[]
  entryDate?: string | null
  exitDate?: string | null
}>()

const isFiniteNumber = (v: unknown): v is number =>
  typeof v === 'number' && Number.isFinite(v)

/** 只保留字段完整的行并按交易日升序排列，不改写价格 */
const normalizedQuotes = computed<VerificationWindowQuote[]>(() => {
  const rows = Array.isArray(props.quotes) ? props.quotes : []
  return rows
    .filter(
      (q) =>
        !!q &&
        typeof q.trade_date === 'string' &&
        q.trade_date.length > 0 &&
        isFiniteNumber(q.open) &&
        isFiniteNumber(q.high) &&
        isFiniteNumber(q.low) &&
        isFiniteNumber(q.close)
    )
    .slice()
    .sort((a, b) => a.trade_date.localeCompare(b.trade_date))
})

const hasData = computed(() => normalizedQuotes.value.length > 0)

const markLines = computed<QuoteMarkLine[]>(() => {
  const dates = new Set(normalizedQuotes.value.map((q) => q.trade_date))
  const lines: QuoteMarkLine[] = []
  if (props.entryDate && dates.has(props.entryDate)) {
    lines.push({
      name: '入场',
      xAxis: props.entryDate,
      lineStyle: { color: '#3b82f6', type: 'dashed' }
    })
  }
  if (props.exitDate && dates.has(props.exitDate)) {
    lines.push({
      name: '出场',
      xAxis: props.exitDate,
      lineStyle: { color: '#f59e0b', type: 'dashed' }
    })
  }
  return lines
})

/** 悬停提示返回纯文本（richText 渲染，不拼 HTML 字符串） */
const buildTooltipText = (params: unknown): string => {
  const list = Array.isArray(params) ? (params as TooltipParam[]) : [params as TooltipParam]
  const candle = list.find((p) => p && p.seriesType === 'candlestick') ?? list[0]
  const idx = candle?.dataIndex
  if (idx == null) return ''
  const row = normalizedQuotes.value[idx]
  if (!row) return ''
  const fixed = (v: number) => v.toFixed(2)
  return [
    row.trade_date,
    `开盘 ${fixed(row.open)}`,
    `最高 ${fixed(row.high)}`,
    `最低 ${fixed(row.low)}`,
    `收盘 ${fixed(row.close)}`
  ].join('\n')
}

const chartOption = computed<EChartsOption>(() => {
  const rows = normalizedQuotes.value
  const values = rows.map((q) => [q.open, q.close, q.low, q.high])
  return {
    animation: false,
    tooltip: {
      trigger: 'axis',
      confine: true,
      renderMode: 'richText',
      axisPointer: { type: 'cross', label: { show: false } },
      backgroundColor: 'rgba(17, 24, 39, 0.92)',
      borderWidth: 0,
      textStyle: { color: '#f9fafb', fontSize: 12 },
      formatter: (params: unknown) => buildTooltipText(params)
    },
    grid: { left: 8, right: 12, top: 28, bottom: 8, containLabel: true },
    xAxis: {
      type: 'category',
      data: rows.map((q) => q.trade_date),
      boundaryGap: true,
      axisLine: { onZero: false },
      axisLabel: { hideOverlap: true, fontSize: 10 }
    },
    yAxis: {
      type: 'value',
      scale: true,
      splitNumber: 3,
      axisLabel: { fontSize: 10 }
    },
    dataZoom: [{ type: 'inside', xAxisIndex: 0, filterMode: 'none', start: 0, end: 100 }],
    series: [
      {
        type: 'candlestick',
        name: '日K',
        data: values,
        itemStyle: {
          color: '#ef4444',
          color0: '#16a34a',
          borderColor: '#ef4444',
          borderColor0: '#16a34a'
        },
        markLine: {
          symbol: ['none', 'none'],
          silent: true,
          data: markLines.value,
          label: { show: true, formatter: '{b}', fontSize: 10, color: '#6b7280' },
          lineStyle: { type: 'dashed', width: 1 }
        }
      }
    ]
  }
})
</script>

<style scoped>
.wqc {
  margin-top: 12px;
  min-width: 0;
  max-width: 100%;
}
.wqc-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 4px 12px;
}
.wqc-title {
  font-size: 13px;
  font-weight: 600;
}
.wqc-dates {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.wqc-caliber {
  margin: 4px 0 6px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--el-text-color-secondary);
}
.wqc-chart {
  width: 100%;
  height: 320px;
  min-width: 0;
}
.wqc-empty {
  padding: 18px 12px;
  border: 1px dashed var(--el-border-color);
  border-radius: 6px;
  font-size: 12px;
  text-align: center;
  color: var(--el-text-color-secondary);
}
@media (max-width: 640px) {
  .wqc-chart {
    height: 260px;
  }
}
</style>
