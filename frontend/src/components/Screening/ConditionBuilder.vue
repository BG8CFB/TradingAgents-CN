<template>
  <div class="condition-builder" :class="{ 'is-nested': depth > 1 }">
    <div class="group-header">
      <el-select
        :model-value="modelValue.logic"
        size="small"
        class="logic-select"
        :disabled="disabled"
        @update:model-value="setLogic"
      >
        <el-option
          v-for="l in LOGIC_OPTIONS"
          :key="l"
          :label="LOGIC_LABELS[l]"
          :value="l"
        />
      </el-select>
      <span class="group-hint">{{ LOGIC_HINTS[modelValue.logic] }}</span>
      <el-tag v-if="!canAddGroup" size="small" type="warning" effect="plain">
        已达 {{ maxDepth }} 层嵌套上限
      </el-tag>
      <div class="group-actions">
        <el-button size="small" :disabled="disabled" @click="addLeaf">添加条件</el-button>
        <el-tooltip
          :disabled="canAddGroup"
          placement="top"
          :content="`组合嵌套最多 ${maxDepth} 层（当前第 ${depth} 层）`"
        >
          <span>
            <el-button size="small" :disabled="disabled || !canAddGroup" @click="addGroup">
              添加条件组
            </el-button>
          </span>
        </el-tooltip>
        <el-button
          v-if="removable"
          size="small"
          type="danger"
          plain
          :disabled="disabled"
          @click="emit('remove')"
        >
          删除组
        </el-button>
      </div>
    </div>

    <div v-if="modelValue.children.length === 0" class="empty-group">
      暂无子条件{{ depth === 1 ? '（不设置条件时筛选全部股票）' : '' }}，点击「添加条件」开始
    </div>

    <div class="group-children">
      <template v-for="(child, idx) in modelValue.children" :key="idx">
        <ConditionBuilder
          v-if="isBuilderGroup(child)"
          :model-value="child"
          :fields="fields"
          :categories="categories"
          :depth="depth + 1"
          :max-depth="maxDepth"
          :disabled="disabled"
          removable
          @update:model-value="onGroupUpdate(idx)"
          @remove="removeChild(idx)"
        />
        <ConditionLeafRow
          v-else
          :model-value="child"
          :fields="fields"
          :categories="categories"
          :disabled="disabled"
          @update:model-value="onLeafUpdate(idx)"
          @remove="removeChild(idx)"
        />
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
// 嵌套条件构造器：组合节点（AND/OR/NOT）递归渲染，叶子行支持字段比较与多值输入
import { computed } from 'vue'
import type { FieldInfo, ScreeningLogic } from '@/api/screening'
import {
  LOGIC_HINTS,
  LOGIC_LABELS,
  MAX_CONDITION_DEPTH,
  createBuilderGroup,
  createBuilderLeaf,
  isBuilderGroup,
  type BuilderGroup,
  type BuilderLeaf,
  type BuilderNode
} from '@/constants/screening'
import ConditionLeafRow from './ConditionLeafRow.vue'

defineOptions({ name: 'ConditionBuilder' })

const LOGIC_OPTIONS: ScreeningLogic[] = ['AND', 'OR', 'NOT']

const props = withDefaults(defineProps<{
  modelValue: BuilderGroup
  fields: Record<string, FieldInfo>
  categories?: Record<string, string[]>
  depth?: number
  maxDepth?: number
  disabled?: boolean
  removable?: boolean
}>(), {
  depth: 1,
  maxDepth: MAX_CONDITION_DEPTH,
  disabled: false,
  removable: false
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: BuilderGroup): void
  (e: 'remove'): void
}>()

const canAddGroup = computed(() => props.depth < props.maxDepth)

const commit = (next: BuilderGroup) => emit('update:modelValue', next)

const setLogic = (value: unknown) => {
  const logic = String(value || 'AND').toUpperCase()
  const next: ScreeningLogic = logic === 'OR' || logic === 'NOT' ? logic : 'AND'
  commit({ ...props.modelValue, logic: next })
}

const addLeaf = () => {
  commit({ ...props.modelValue, children: [...props.modelValue.children, createBuilderLeaf(props.fields)] })
}

const addGroup = () => {
  if (!canAddGroup.value) return
  commit({ ...props.modelValue, children: [...props.modelValue.children, createBuilderGroup('AND')] })
}

const replaceChild = (index: number, node: BuilderNode) => {
  const children = [...props.modelValue.children]
  children[index] = node
  commit({ ...props.modelValue, children })
}

const removeChild = (index: number) => {
  const children = props.modelValue.children.filter((_, i) => i !== index)
  commit({ ...props.modelValue, children })
}

const onGroupUpdate = (index: number) => (value: BuilderGroup) => replaceChild(index, value)
const onLeafUpdate = (index: number) => (value: BuilderLeaf) => replaceChild(index, value)
</script>

<style scoped>
.condition-builder {
  border: 1px solid var(--el-border-color-light);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-lighter);
}

.condition-builder.is-nested {
  background: var(--el-bg-color);
  border-color: var(--el-border-color-lighter);
  border-left: 3px solid var(--el-color-primary-light-5);
}

.group-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

.logic-select {
  width: 150px;
}

.group-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.group-actions {
  display: flex;
  gap: 6px;
  margin-left: auto;
}

.empty-group {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  padding: 8px 0;
}

.group-children {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
</style>
