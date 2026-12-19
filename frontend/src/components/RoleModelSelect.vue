<script setup lang="ts">
import { computed } from 'vue'
import type { AnalysisModelOptions, AnalysisRole } from '@/api/modelCapabilities'

const model = defineModel<string>({ required: true })
const props = defineProps<{
  options: AnalysisModelOptions | null
  role?: AnalysisRole
  label: string
  automatic?: string | null
  disabled?: boolean
}>()

const names = computed(() => {
  if (!props.options) return []
  if (props.role) return props.options[props.role]
  return [...new Set([...props.options.analyst, ...props.options.debate])]
})
const display = (name: string) => props.options?.labels[name]?.model_display_name || name
const automaticLabel = computed(() => {
  if (!props.options) return '模型列表未加载'
  if (props.automatic) return `自动 · ${display(props.automatic)}`
  return names.value.length ? '自动选择' : '暂无可选模型'
})
// 设置页保留失效值供用户辨认，打开页面本身不能覆盖已有偏好。
const stale = computed(() => props.options && model.value && !names.value.includes(model.value))
const levels = ['', '基础', '标准', '高级', '专业', '旗舰']
</script>

<template>
  <el-select
    v-model="model"
    :aria-label="label"
    :disabled="disabled || !options || (!names.length && !model)"
    :empty-values="[null, undefined]"
    :title="model || automaticLabel"
    filterable
  >
    <el-option value="" :label="automaticLabel" />
    <el-option v-if="stale" :value="model" :label="model" disabled />
    <el-option v-for="name in names" :key="name" :value="name" :label="display(name)">
      <span :title="name">{{ display(name) }}</span>
      <span v-if="options?.labels[name]" class="metadata">
        {{ options.labels[name].provider }} {{ levels[options.labels[name].capability_level] }}
      </span>
    </el-option>
  </el-select>
  <div v-if="stale" class="unavailable" role="status">该模型已不可用，可改为自动选择。</div>
</template>

<style scoped>
.metadata {
  margin-left: 12px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.unavailable {
  color: var(--el-color-warning-dark-2);
  font-size: 13px;
  line-height: 1.6;
}
</style>
