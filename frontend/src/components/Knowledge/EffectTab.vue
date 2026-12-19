<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue'
import { getKnowledgeEval, type KnowledgeEvalResult } from '@/api/knowledgeEntries'
import { effectDifference, effectMetrics, futureEffectDay } from '@/utils/knowledgeEffect'

const asOf = shallowRef<string | null>(null)
const result = shallowRef<KnowledgeEvalResult | null>(null)
const loading = shallowRef(false)
const failed = shallowRef(false)
const page = shallowRef(1)
const pageSize = 10
const disabledEffectDay = (day: Date) => futureEffectDay(day)
let requestVersion = 0

const groups = computed(() => {
  if (!result.value) return []
  const { injected, not_injected: other } = result.value
  return [
    { label: '有注入记录', count: injected.n, ...effectMetrics(injected) },
    { label: '无注入记录', count: other.n, ...effectMetrics(other) }
  ]
})
const difference = computed(() => result.value && effectDifference(result.value))
const entries = computed(() => {
  const first = (page.value - 1) * pageSize
  return result.value?.entries.slice(first, first + pageSize).map(row => ({
    ...row,
    ...effectMetrics(row)
  })) ?? []
})
const guidance = computed(() => {
  const data = result.value
  if (!data) return ''
  if (!data.log_count) return '暂无注入记录，仅展示无记录组的结果。'
  if (!data.injected.n) return '已有经验注入，尚未匹配到可用结果。任务可能未到期、执行失败或缺少结算数据。'
  if (!data.not_injected.n) return '无注入记录组暂无可用结果，暂不能比较。'
  return data.note
})

// 日期快速切换或面板卸载后，旧请求的结果和错误均不得改变当前视图。
async function load() {
  const version = ++requestVersion
  const day = asOf.value || null
  loading.value = true
  failed.value = false
  result.value = null
  page.value = 1
  try {
    const response = await getKnowledgeEval(day ? { as_of: day } : undefined)
    if (version !== requestVersion) return
    const data = response.data
    if (!response.success || !data?.injected || !data.not_injected || !data.lift ||
        !Array.isArray(data.entries) || (data.as_of ?? null) !== day) {
      failed.value = true
      return
    }
    result.value = data
  } catch {
    if (version === requestVersion) failed.value = true
  } finally {
    if (version === requestVersion) loading.value = false
  }
}

function showCurrent() {
  asOf.value = null
  void load()
}

onMounted(load)
onBeforeUnmount(() => { requestVersion++ })
</script>

<template>
  <section class="effect-tab" aria-label="知识注入效果对照" :aria-busy="loading">
    <header class="effect-toolbar">
      <div>
        <h2>经验注入效果对照</h2>
        <p>按分析时是否向智能体提供经验分组。正文是否引用，请查看报告证据。</p>
      </div>
      <div class="controls">
        <label for="knowledge-effect-day">截止日</label>
        <el-date-picker
          id="knowledge-effect-day"
          v-model="asOf"
          type="date"
          format="YYYY-MM-DD"
          value-format="YYYY-MM-DD"
          placeholder="当前可见数据"
          :disabled-date="disabledEffectDay"
          @change="load"
        />
        <div class="actions">
          <el-button type="primary" :loading="loading" @click="load">重新查询</el-button>
          <el-button :disabled="!asOf" @click="showCurrent">查看当前</el-button>
        </div>
      </div>
    </header>

    <div v-if="loading" class="panel" role="status">
      <p>正在核对注入记录与任务结果…</p>
      <el-skeleton animated :rows="3" />
    </div>
    <div v-else-if="failed" class="panel" role="alert">
      <p>未能读取所选日期的效果对照。请重试或更换日期。</p>
      <el-button type="primary" plain @click="load">重试</el-button>
    </div>
    <template v-else-if="result && difference">
      <section class="panel effect-comparison" aria-label="两组结果">
        <div class="section-heading">
          <h3>{{ asOf ? '截至 ' + asOf + '（上海时间）' : '当前可见数据' }}</h3>
          <span>已结算分析与已评分验证</span>
        </div>
        <div class="effect-counts">
          <span>注入记录 <b>{{ result.log_count }}</b></span>
          <span>去重任务编号 <b>{{ result.injected_task_n ?? '—' }}</b></span>
          <span>未匹配结果的编号 <b>{{ result.unmatched_task_n ?? '—' }}</b></span>
        </div>
        <el-empty
          v-if="!result.log_count && !result.injected.n && !result.not_injected.n"
          description="所选时点暂无注入记录或可评估结果"
          :image-size="72"
        />
        <template v-else>
          <el-alert v-if="guidance" :title="guidance" type="info" :closable="false" show-icon />
          <div v-for="group in groups" :key="group.label" class="metric-row">
            <div class="group-name">
              <strong>{{ group.label }}</strong>
              <span>{{ group.count }} 个结果</span>
            </div>
            <div>
              <span>方向命中率</span>
              <strong>{{ group.rate }}</strong>
              <span>{{ group.hits }}</span>
            </div>
            <div>
              <span>标的平均收益</span>
              <strong>{{ group.mean }}</strong>
              <span>{{ group.returns }}</span>
            </div>
          </div>
          <div class="metric-row difference">
            <div class="group-name">
              <strong>观察差值</strong>
              <span>有记录组减无记录组</span>
            </div>
            <div>
              <span>命中率差</span>
              <strong>{{ difference.rate }}</strong>
              <span>{{ difference.rate === '—' ? '暂无可比样本' : '个百分点' }}</span>
            </div>
            <div>
              <span>平均收益差</span>
              <strong>{{ difference.mean }}</strong>
              <span>{{ difference.mean === '—' ? '暂无可比样本' : '个百分点' }}</span>
            </div>
          </div>
          <p>方向命中率只计有明确方向判定的样本。收益按标的在验证窗口内的涨跌计算，两个分母可能不同。</p>
          <p v-if="result.unmatched_task_n && result.injected.n">未匹配的任务可能尚未到期、执行失败或缺少结算数据，均未计入对照。</p>
          <p>无注入记录可能源于未启用、未命中或日志缺失。请结合样本数、标的、期限和模型差异判断，两组差值不能证明经验改善了预测。</p>
        </template>
      </section>

      <section v-if="result.entries.length" class="panel" aria-label="经验条目统计">
        <div class="section-heading">
          <h3>按经验条目核对</h3>
          <span>共 {{ result.entries.length }} 条</span>
        </div>
        <p>同一任务可注入多条经验，各条结果数不宜相加。历史摘要不可用时仅展示编号与统计。</p>
        <article v-for="entry in entries" :key="entry.entry_id" class="effect-entry">
          <div>
            <strong v-if="entry.lesson_preview">{{ entry.lesson_preview }}</strong>
            <code>{{ entry.entry_id }}</code>
          </div>
          <div>
            <span>注入 {{ entry.injection_count }} 次</span>
            <span>{{ entry.task_n }} 个结果</span>
          </div>
          <div>
            <strong>命中率 {{ entry.rate }}</strong>
            <span>{{ entry.hits }}</span>
          </div>
          <div>
            <strong>平均收益 {{ entry.mean }}</strong>
            <span>{{ entry.returns }}</span>
          </div>
        </article>
        <el-pagination
          v-if="result.entries.length > pageSize"
          v-model:current-page="page"
          :total="result.entries.length"
          :page-size="pageSize"
          :pager-count="5"
          size="small"
          layout="prev, pager, next"
        />
      </section>
    </template>
  </section>
</template>

<style scoped lang="scss">
.effect-tab {
  min-width: 0;
  color: var(--el-text-color-regular);
  font-size: 14px;
  line-height: 1.55;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;

  h2, h3, p { margin: 0; }
  h2, h3 { color: var(--el-text-color-primary); font-weight: 600; }
  h2 { font-size: 18px; }
  h3 { font-size: 16px; }
  p { margin-top: 6px; font-size: 13px; }
}

.effect-toolbar, .section-heading, .controls, .effect-counts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
}
.effect-toolbar, .section-heading { justify-content: space-between; }
.controls {
  gap: 8px;
  :deep(.el-date-editor) { width: 164px; max-width: 100%; }
  .actions { display: flex; flex-wrap: wrap; gap: 8px; }
  .el-button + .el-button { margin-left: 0; }
}

.panel {
  padding: 16px 20px;
  margin-top: 16px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  background: var(--el-bg-color);

  > .el-button, .el-skeleton, .el-pagination { margin-top: 12px; }
  .el-pagination { justify-content: center; }
  .section-heading span, .effect-counts { font-size: 13px; }
  .effect-counts { margin: 10px 0 14px; }
  b, strong { color: var(--el-text-color-primary); }
}

.metric-row, .effect-entry {
  display: grid;
  align-items: center;
  gap: 8px 16px;
  padding: 12px 0;
  border-top: 1px solid var(--el-border-color-lighter);

  > div { display: grid; gap: 2px; min-width: 0; }
  span, code { font-size: 13px; }
}
.metric-row {
  grid-template-columns: repeat(3, minmax(0, 1fr));
  padding-inline: 12px;

  strong { font-size: 20px; font-weight: 600; }
  .group-name strong { font-size: 15px; }
}
.difference {
  background: var(--el-color-primary-light-9);
  border-radius: 8px;
  border-top: 0;
  margin-bottom: 12px;

  strong { color: var(--el-color-primary); }
}
.effect-entry {
  grid-template-columns: minmax(0, 2fr) 0.75fr 1fr 1fr;
  margin-top: 8px;
}

@media (max-width: 760px) {
  .panel { padding: 12px; }
  .metric-row, .effect-entry { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; }
  .metric-row {
    padding-inline: 8px;
    strong { font-size: 18px; }
    .group-name { grid-column: 1 / -1; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; }
  }
  .effect-entry > div:nth-child(-n+2) { grid-column: 1 / -1; }
  .effect-entry > div:nth-child(2) { display: flex; flex-wrap: wrap; gap: 8px; }
}
</style>
