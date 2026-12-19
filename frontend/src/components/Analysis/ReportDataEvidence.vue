<template>
  <section v-if="rows.length" class="report-data-evidence">
    <h5>本地数据快照与引用</h5>
    <p class="hint">
      展开可查看分析时提供的行情片段。编号用于定位快照，报告中的计算和结论仍需核对。
    </p>
    <ul class="evidence-list">
      <li v-for="row in rows" :key="`${row.item.ref}-${row.item.sha256}`" class="evidence-item">
        <details>
          <summary>
            <code class="ref">[{{ row.item.ref }}]</code>
            <span class="tool">{{ row.item.label || row.item.tool_id || '未知工具' }}</span>
            <span v-if="row.item.symbol" class="meta">{{ row.item.symbol }}</span>
            <span v-if="row.item.as_of" class="meta">截至 {{ row.item.as_of }}</span>
            <span :class="['usage', row.usage.cited ? 'cited' : 'uncited']">{{ row.usage.text }}</span>
          </summary>
          <div class="detail">
            <dl class="facts">
              <div>
                <dt>工具</dt>
                <dd>
                  {{ row.item.label || '—' }}<span v-if="row.item.tool_id">（{{ row.item.tool_id }}）</span>
                </dd>
              </div>
              <div>
                <dt>标的</dt>
                <dd>{{ row.item.symbol || '—' }}</dd>
              </div>
              <div>
                <dt>截止日</dt>
                <dd>{{ row.item.as_of || '—' }}</dd>
              </div>
              <div>
                <dt>完整指纹 (SHA-256)</dt>
                <dd class="digest"><code>{{ row.item.sha256 }}</code></dd>
              </div>
            </dl>
            <div v-if="row.item.daily_stats?.length" class="stats">
              <strong>日线量价复核</strong>
              <p class="hint">
                均值包含末日。相对倍数为末日成交量除以日均量，均量为零时留空。
                N 期涨跌幅从窗口前一根日线收盘算起，按原价计算，不含分红。
              </p>
              <dl v-for="stat in row.item.daily_stats" :key="stat.days" class="stat-window">
                <div class="stat-days">
                  <dt>{{ stat.days }} 日均值窗口</dt>
                  <dd>{{ stat.start_date }} 至 {{ stat.end_date }}</dd>
                </div>
                <div><dt>平均收盘价</dt><dd>{{ numberText(stat.mean_close) }}</dd></div>
                <div><dt>日均量</dt><dd>{{ numberText(stat.mean_volume) }}</dd></div>
                <div><dt>末日成交量</dt><dd>{{ numberText(stat.latest_volume) }}</dd></div>
                <div>
                  <dt>相对倍数</dt>
                  <dd>{{ stat.latest_volume_ratio === null ? '—' : stat.latest_volume_ratio.toFixed(4) + ' 倍' }}</dd>
                </div>
                <template v-if="stat.price_change">
                  <div class="stat-days">
                    <dt>{{ stat.days }} 期涨跌幅</dt>
                    <dd>{{ stat.price_change.base_date }} 至 {{ stat.end_date }}</dd>
                  </div>
                  <div><dt>基期收盘价</dt><dd>{{ numberText(stat.price_change.base_close) }}</dd></div>
                  <div><dt>末日收盘价</dt><dd>{{ numberText(stat.price_change.end_close) }}</dd></div>
                  <div><dt>原价涨跌幅</dt><dd>{{ stat.price_change.pct.toFixed(4) }}%</dd></div>
                </template>
              </dl>
            </div>
            <div v-if="row.rsi" class="stats">
              <strong>RSI(14) 复核</strong>
              <p class="hint">
                根据 15 根原始收盘价计算 14 次变动。RSI = 100 × 上涨合计 ÷（上涨合计 + 下跌绝对额合计）。
              </p>
              <dl class="stat-window">
                <div class="stat-days">
                  <dt>RSI(14) 变动区间</dt>
                  <dd>{{ row.rsi.start_date }} 至 {{ row.rsi.end_date }}</dd>
                </div>
                <div>
                  <dt>计算方法</dt>
                  <dd>原始收盘 · 简单平均法（SMA，{{ row.rsi.periods }} 期）</dd>
                </div>
                <div><dt>基日</dt><dd>{{ row.rsi.base_date }}</dd></div>
                <div>
                  <dt>上涨合计</dt>
                  <dd>{{ rsiAmountText(row.rsi.gain_sum) }}</dd>
                </div>
                <div>
                  <dt>下跌绝对额合计</dt>
                  <dd>{{ rsiAmountText(row.rsi.loss_sum) }}</dd>
                </div>
                <div><dt>RSI 结果</dt><dd>{{ row.rsi.value.toFixed(4) }}</dd></div>
              </dl>
            </div>
            <div v-if="row.macd" class="stats">
              <strong>MACD(12, 26, 9) 复核</strong>
              <p class="hint">
                从 {{ row.macd.start_date }} 至 {{ row.macd.latest.date }}，取 {{ row.macd.samples }} 根收盘价。
                各 EMA 均用首段均值初始化，计算中不舍入。
              </p>
              <dl class="stat-window macd-row macd-periods">
                <div>
                  <dt>DIF = EMA12 − EMA26</dt>
                  <dd>{{ row.macd.dif_start_date }} 起，共 35 个值</dd>
                </div>
                <div>
                  <dt>DEA = DIF 的 EMA9</dt>
                  <dd>{{ row.macd.signal_start_date }} 起</dd>
                </div>
              </dl>
              <dl
                v-for="(point, index) in [row.macd.previous, row.macd.latest]"
                :key="point.date"
                class="stat-window macd-row"
              >
                <div class="stat-days">
                  <dt>{{ index === 0 ? '前一交易日' : '末个交易日' }}</dt>
                  <dd>{{ point.date }}</dd>
                </div>
                <div><dt>DIF</dt><dd>{{ point.dif.toFixed(4) }}</dd></div>
                <div><dt>DEA</dt><dd>{{ point.dea.toFixed(4) }}</dd></div>
                <div><dt>双倍柱</dt><dd>{{ point.histogram.toFixed(4) }}</dd></div>
              </dl>
              <p class="hint macd-formula">双倍柱 = 2 × (DIF − DEA)。各值使用价格单位，保留 4 位小数。</p>
              <dl v-if="row.macd.last_cross" class="stat-window macd-row macd-periods">
                <div class="stat-days">
                  <dt>最近一次{{ row.macd.last_cross.direction === 'up' ? '上穿' : '下穿' }}</dt>
                  <dd>{{ row.macd.last_cross.previous_date }} 至 {{ row.macd.last_cross.date }}</dd>
                </div>
                <div>
                  <dt>交叉前后柱值</dt>
                  <dd>
                    {{ row.macd.last_cross.previous_histogram.toFixed(4) }} →
                    {{ row.macd.last_cross.histogram.toFixed(4) }}
                  </dd>
                </div>
              </dl>
              <p v-else class="hint">窗口内未记录可核实的交叉。</p>
            </div>
            <div v-if="row.item.index_stats?.length" class="stats">
              <strong>指数窗口涨跌复核</strong>
              <p class="hint">
                基期取窗口前一条指数收盘点位，涨跌幅按原始收盘点位复算；不含均量、均价或成交量。
              </p>
              <dl v-for="stat in row.item.index_stats" :key="stat.days" class="stat-window">
                <div class="stat-days">
                  <dt>{{ stat.days }} 期涨跌幅窗口</dt>
                  <dd>{{ stat.start_date }} 至 {{ stat.end_date }}</dd>
                </div>
                <div><dt>基期日期</dt><dd>{{ stat.price_change.base_date }}</dd></div>
                <div><dt>基期收盘点位</dt><dd>{{ numberText(stat.price_change.base_close) }}</dd></div>
                <div><dt>末期收盘点位</dt><dd>{{ numberText(stat.price_change.end_close) }}</dd></div>
                <div><dt>指数涨跌幅</dt><dd>{{ stat.price_change.pct.toFixed(4) }}%</dd></div>
              </dl>
            </div>
            <div v-if="row.indexRows.length" class="index-evidence stats">
              <strong>指数收盘快照</strong>
              <p class="hint">
                按原始指数快照字段重排，数值与日期保留原文；此展示不代表正文引用了该快照。
              </p>
              <dl
                v-for="snap in row.indexRows"
                :key="snap.symbol"
                class="facts index-evidence-row"
              >
                <div class="index-evidence-field index-evidence-symbol">
                  <dt>指数代码</dt>
                  <dd>{{ snap.symbol }}<span class="index-evidence-name">（{{ snap.name }}）</span></dd>
                </div>
                <div class="index-evidence-field index-evidence-trade-date">
                  <dt>交易日</dt>
                  <dd>{{ snap.trade_date }}</dd>
                </div>
                <div class="index-evidence-field index-evidence-close">
                  <dt>收盘点位</dt>
                  <dd>{{ snap.close }}</dd>
                </div>
                <div class="index-evidence-field index-evidence-source">
                  <dt>数据来源</dt>
                  <dd>{{ snap.data_source }}</dd>
                </div>
              </dl>
              <details class="index-evidence-raw">
                <summary>查看原始指数表格</summary>
                <div class="excerpt" tabindex="0" role="region" aria-label="指数证据原文">
                  <div
                    v-for="(line, index) in row.lines"
                    :key="index"
                    :class="['line', isTableExcerptLine(line) ? 'line-table' : 'line-text']"
                  >{{ line || ' ' }}</div>
                </div>
              </details>
            </div>
            <div v-else-if="row.lines.length" class="excerpt-block">
              <div class="excerpt-title">截至当时的数据文本</div>
              <div class="excerpt" tabindex="0" role="region" aria-label="数据证据原文">
                <div
                  v-for="(line, index) in row.lines"
                  :key="index"
                  :class="['line', isTableExcerptLine(line) ? 'line-table' : 'line-text']"
                >{{ line || ' ' }}</div>
              </div>
            </div>
            <p v-else class="missing">未保留数据片段</p>
          </div>
        </details>
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  formatEvidenceUsage,
  isTableExcerptLine,
  parseIndexEvidenceRows,
  type ReportDataEvidenceItem,
} from '@/utils/reportDataEvidence'

/**
 * 两个报告入口共用的本地数据证据区。
 * 仅以纯文本展示快照字段与片段，不渲染 HTML、不生成外链；
 * 引用状态只说明正文是否出现该编号，不代表数字已被独立核验。
 */
const props = defineProps<{
  items: ReportDataEvidenceItem[]
  reportTitles?: Record<string, string>
}>()

const numberText = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 }).format
const rsiAmountText = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 8 }).format

const rows = computed(() =>
  props.items.map((item) => ({
    item,
    usage: formatEvidenceUsage(item, props.reportTitles),
    rsi: item.rsi14,
    macd: item.macd,
    indexRows: parseIndexEvidenceRows(item),
    lines: item.excerpt ? item.excerpt.split(/\r?\n/) : [],
  })),
)
</script>

<style scoped>
.report-data-evidence {
  margin-top: 12px;
  overflow-wrap: anywhere;
  font-size: 13px;
}

h5 {
  margin: 8px 0 4px;
  font-size: inherit;
  font-weight: 500;
}

.hint {
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}

.evidence-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.evidence-item {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: var(--el-fill-color-blank);
}

summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  padding: 8px 10px;
  cursor: pointer;
  line-height: 1.6;
  color: var(--el-text-color-primary);
}

summary::before {
  content: '▸';
  color: var(--el-text-color-secondary);
}

details[open] summary::before {
  transform: rotate(90deg);
}

summary:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: -2px;
  border-radius: 6px;
}

.ref {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  color: var(--el-color-primary);
}

.tool {
  font-weight: 500;
  color: var(--el-text-color-primary);
}

.meta {
  color: var(--el-text-color-secondary);
}

.usage {
  font-size: 12px;
}

.usage.cited {
  color: var(--el-color-success);
}

.usage.uncited {
  color: var(--el-text-color-secondary);
}

.detail {
  padding: 8px 10px 10px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.facts {
  margin: 0 0 8px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 4px;
}

.facts > div {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
}

dt {
  flex: 0 0 auto;
  color: var(--el-text-color-secondary);
}

dd {
  margin: 0;
  min-width: 0;
  color: var(--el-text-color-primary);
}

.digest code {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  white-space: normal;
  word-break: break-all;
}

.stats { container-type: inline-size; margin: 12px 0; }
.stat-window {
  display: grid;
  grid-template-columns: minmax(222px, 1.9fr) repeat(4, minmax(0, 1fr));
  gap: 8px;
  padding: 8px 0;
  margin: 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-variant-numeric: tabular-nums;
}
.stat-window dt { color: var(--el-text-color-secondary); font-size: 12px; }
.stat-window dd { margin: 2px 0 0; }
.stat-days dt { color: var(--el-text-color-primary); font-weight: 600; }
@container (max-width: 750px) {
  .stat-window { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stat-days { grid-column: 1 / -1; }
}

.macd-row { grid-template-columns: minmax(110px, 1.3fr) repeat(3, minmax(0, 1fr)); }
.macd-row > div { min-width: 0; }
.macd-row .stat-days { grid-column: auto; }
.macd-periods { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.macd-formula { margin: 6px 0; }
@container (max-width: 480px) {
  .macd-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .macd-row .stat-days { grid-column: 1 / -1; }
  .macd-periods { grid-template-columns: minmax(0, 1fr); }
  .macd-row .stat-days,
  .macd-periods > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; }
}
@container (max-width: 235px) {
  .macd-row { grid-template-columns: minmax(0, 1fr); }
  .macd-row > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; }
}

.index-evidence-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 12px;
  margin: 6px 0 0;
  padding: 8px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  font-variant-numeric: tabular-nums;
}
.index-evidence-row > div { min-width: 0; }
.index-evidence-field dd { min-width: 0; overflow-wrap: anywhere; }
.index-evidence-name { color: var(--el-text-color-secondary); }
@container (max-width: 420px) {
  .index-evidence-row { grid-template-columns: minmax(0, 1fr); }
}

.index-evidence-raw { margin-top: 8px; }
.index-evidence-raw > summary {
  padding: 4px 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.evidence-item details.index-evidence-raw:not([open]) > summary::before {
  transform: none;
}
.evidence-item details.index-evidence-raw[open] > summary::before {
  transform: rotate(90deg);
}
.index-evidence-raw .excerpt { margin-top: 4px; }

.excerpt-title {
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.excerpt {
  max-width: 100%;
  overflow-x: auto;
  padding: 8px;
  border-radius: 4px;
  background: var(--el-fill-color-light);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  line-height: 1.55;
  color: var(--el-text-color-primary);
}

.excerpt:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: -2px;
}

.line {
  min-height: 1.55em;
}

.line-table {
  white-space: pre;
}

.line-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.missing {
  margin: 0;
  color: var(--el-text-color-secondary);
}
</style>
