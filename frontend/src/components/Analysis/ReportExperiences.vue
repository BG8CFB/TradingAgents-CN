<template>
  <section v-if="items.injected.length || items.model.length" class="report-experiences">
    <strong>历史经验与规则</strong>
    <div v-if="items.injected.length">
      <h5>分析时实际提供的知识</h5>
      <ul>
        <li v-for="(item, index) in items.injected" :key="index">
          <code v-if="item.entry_id">{{ item.entry_id }}</code>
          <span v-if="item.version != null">（版本 v{{ item.version }}）</span>
          <span v-if="item.entry_id && item.text">：</span>
          <span v-if="item.text">{{ item.text }}</span>
          <span v-else class="missing">未保留当时的摘要</span>
          <ul v-if="item.modelStatements?.length" class="model-statements">
            <li v-for="(statement, sIndex) in item.modelStatements" :key="sIndex">
              <span class="statement-label">模型表述，内容未核实：</span>
              <span>{{ statement }}</span>
            </li>
          </ul>
        </li>
      </ul>
    </div>
    <div v-if="items.model.length">
      <h5>报告中提到的其他经验（未核实来源）</h5>
      <ul>
        <li v-for="(item, index) in items.model" :key="index">
          <code v-if="item.entry_id">{{ item.entry_id }}</code>
          <span v-if="item.version != null" class="statement-label">（声明版本 v{{ item.version }}）</span>
          <span v-if="item.entry_id && item.text">：</span>
          <span>{{ item.text }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>

<script setup lang="ts">
import type { resolveReportExperiences } from '@/utils/reportExperiences'

/** 两个报告入口共用来源分组。有注入记录只能证明知识被提供过。 */
defineProps<{ items: ReturnType<typeof resolveReportExperiences> }>()
</script>

<style scoped>
.report-experiences {
  margin-top: 12px;
  overflow-wrap: anywhere;
}
h5 {
  margin: 8px 0 4px;
  font-size: inherit;
  font-weight: 500;
}
ul {
  margin: 0;
  padding-inline-start: 1.25em;
}
li {
  line-height: 1.65;
  white-space: pre-wrap;
}
.missing,
.statement-label {
  color: var(--el-text-color-secondary);
}
.missing {
  margin-inline-start: 4px;
}
.model-statements {
  margin-block: 2px;
  padding-inline-start: 1em;
}
@media (max-width: 640px) {
  .report-experiences {
    margin-top: 8px;
    font-size: 13px;
  }
  li {
    line-height: 1.55;
  }
  .model-statements {
    margin-block: 1px;
    padding-inline-start: 0.75em;
  }
}
</style>
