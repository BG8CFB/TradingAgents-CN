<template>
  <div class="leaf-row">
    <div class="leaf-main">
      <el-select
        :model-value="modelValue.field"
        filterable
        placeholder="选择字段"
        size="default"
        class="field-select"
        :disabled="disabled"
        @update:model-value="onFieldChange"
      >
        <el-option-group
          v-for="group in fieldGroups"
          :key="group.key"
          :label="group.label"
        >
          <el-option
            v-for="f in group.fields"
            :key="f.name"
            :label="fieldOptionLabel(f.name, fields)"
            :value="f.name"
          >
            <div class="field-option">
              <span>{{ f.label || f.display_name || f.name }}</span>
              <span class="field-option-meta">
                {{ f.unit ? `单位 ${f.unit}` : '' }}
                <template v-if="f.data_domain">
                  {{ f.unit ? ' · ' : '' }}{{ domainLabel(f.data_domain) }}
                </template>
              </span>
            </div>
          </el-option>
        </el-option-group>
      </el-select>

      <el-select
        :model-value="modelValue.operator"
        placeholder="操作符"
        size="default"
        class="op-select"
        :disabled="disabled"
        @update:model-value="onOperatorChange"
      >
        <el-option
          v-for="op in operatorOptions"
          :key="op"
          :label="operatorLabel(op)"
          :value="op"
        />
      </el-select>

      <el-checkbox
        :model-value="modelValue.compare"
        :disabled="disabled || modelValue.operator === 'cross_up' || modelValue.operator === 'cross_down'"
        class="compare-check"
        @update:model-value="onCompareToggle"
      >
        与字段比较
      </el-checkbox>

      <div class="leaf-value">
        <el-select
          v-if="showTargetSelect"
          :model-value="modelValue.target_field"
          filterable
          placeholder="选择目标字段"
          class="value-control"
          :disabled="disabled"
          @update:model-value="onTargetFieldChange"
        >
          <el-option-group
            v-for="group in targetFieldGroups"
            :key="group.key"
            :label="group.label"
          >
            <el-option
              v-for="f in group.fields"
              :key="f.name"
              :label="fieldOptionLabel(f.name, fields)"
              :value="f.name"
            />
          </el-option-group>
        </el-select>

        <template v-else-if="modelValue.operator === 'between'">
          <el-input-number
            :model-value="rangeValue(0)"
            placeholder="下限"
            :controls="false"
            :disabled="disabled"
            class="range-input"
            @update:model-value="(v: number | undefined) => setRangeValue(0, v)"
          />
          <span class="range-sep">~</span>
          <el-input-number
            :model-value="rangeValue(1)"
            placeholder="上限"
            :controls="false"
            :disabled="disabled"
            class="range-input"
            @update:model-value="(v: number | undefined) => setRangeValue(1, v)"
          />
        </template>

        <el-select
          v-else-if="modelValue.operator === 'in' || modelValue.operator === 'not_in'"
          :model-value="multiValue"
          multiple
          filterable
          allow-create
          default-first-option
          collapse-tags
          collapse-tags-tooltip
          :placeholder="isNumericField ? '输入数值后回车，可多值' : '输入后回车，可多值'"
          class="value-control"
          :disabled="disabled"
          @update:model-value="onMultiChange"
        >
          <el-option
            v-for="opt in enumOptions"
            :key="opt"
            :label="opt"
            :value="opt"
          />
        </el-select>

        <el-input
          v-else-if="modelValue.operator === 'contains'"
          :model-value="stringValue"
          placeholder="输入包含的文本"
          class="value-control"
          :disabled="disabled"
          @update:model-value="onStringChange"
        />

        <el-input-number
          v-else-if="isNumericField"
          :model-value="numberValue"
          placeholder="比较值"
          :controls="false"
          :disabled="disabled"
          class="value-control"
          @update:model-value="onNumberChange"
        />

        <el-input
          v-else
          :model-value="stringValue"
          placeholder="比较值"
          class="value-control"
          :disabled="disabled"
          @update:model-value="onStringChange"
        />
      </div>

      <el-button
        link
        type="danger"
        :disabled="disabled"
        class="remove-btn"
        @click="emit('remove')"
      >
        移除
      </el-button>
    </div>

    <div v-if="selectedInfo" class="leaf-meta">
      <span v-if="selectedInfo.description">{{ selectedInfo.description }}</span>
      <el-tag v-if="selectedInfo.unit" size="small" type="info" effect="plain">
        单位：{{ selectedInfo.unit }}
      </el-tag>
      <el-tooltip
        v-if="selectedInfo.freshness"
        placement="top"
        :content="`数据域 ${selectedInfo.data_domain || '-'}：${selectedInfo.freshness}`"
      >
        <el-tag size="small" effect="plain">
          新鲜度：{{ selectedInfo.freshness }}
        </el-tag>
      </el-tooltip>
      <el-tag v-if="selectedInfo.data_domain" size="small" type="warning" effect="plain">
        数据域：{{ domainLabel(selectedInfo.data_domain) }}
      </el-tag>
    </div>
  </div>
</template>

<script setup lang="ts">
// 条件叶子行：字段（带分类/单位/新鲜度）→ 操作符 → 值或目标字段（字段比较）
import { computed } from 'vue'
import type { FieldInfo } from '@/api/screening'
import {
  ALL_OPERATORS,
  COMPARE_OPERATORS,
  CROSS_OPERATORS,
  domainLabel,
  fieldOptionLabel,
  groupFieldOptions,
  operatorLabel,
  type BuilderLeaf
} from '@/constants/screening'

const props = defineProps<{
  modelValue: BuilderLeaf
  fields: Record<string, FieldInfo>
  categories?: Record<string, string[]>
  disabled?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: BuilderLeaf): void
  (e: 'remove'): void
}>()

const fieldGroups = computed(() => groupFieldOptions(props.fields, props.categories))
const targetFieldGroups = computed(() => fieldGroups.value)
const selectedInfo = computed<FieldInfo | null>(() => props.fields[props.modelValue.field] || null)
const targetInfo = computed<FieldInfo | null>(() => {
  const target = props.modelValue.target_field
  if (!target) return null
  return props.fields[target] || null
})
const isNumericField = computed(() => {
  const info = props.modelValue.compare && targetInfo.value ? targetInfo.value : selectedInfo.value
  return !info || info.data_type === 'number'
})

const isCrossOperator = (op: string) => CROSS_OPERATORS.includes(op)

const operatorOptions = computed<string[]>(() => {
  const info = selectedInfo.value
  if (props.modelValue.compare || isCrossOperator(props.modelValue.operator)) {
    // 字段比较：数值字段支持大小/相等/穿越，文本字段仅支持相等/不等
    const numeric = !info || info.data_type === 'number'
    return numeric ? [...COMPARE_OPERATORS, ...CROSS_OPERATORS] : ['==', '!=']
  }
  const base = info?.supported_operators?.length ? info.supported_operators : ALL_OPERATORS
  return base.filter(op => !CROSS_OPERATORS.includes(op))
})

const showTargetSelect = computed(() =>
  props.modelValue.compare || isCrossOperator(props.modelValue.operator))

const enumOptions = computed<string[]>(() => {
  const vals = selectedInfo.value?.available_values
  return Array.isArray(vals) ? vals.map(v => String(v)) : []
})

const rangeValue = (index: number): number | undefined => {
  const v = props.modelValue.value
  if (!Array.isArray(v)) return undefined
  const item = v[index]
  return typeof item === 'number' && Number.isFinite(item) ? item : undefined
}

const multiValue = computed<Array<string | number>>(() => {
  const v = props.modelValue.value
  if (!Array.isArray(v)) return []
  return v.filter(item => item !== null && item !== undefined) as Array<string | number>
})

const numberValue = computed<number | undefined>(() => {
  const v = props.modelValue.value
  return typeof v === 'number' && Number.isFinite(v) ? v : undefined
})

const stringValue = computed<string>(() => {
  const v = props.modelValue.value
  if (v === null || v === undefined) return ''
  return String(v)
})

const update = (patch: Partial<BuilderLeaf>) => {
  emit('update:modelValue', { ...props.modelValue, ...patch })
}

const initialValueForOperator = (op: string): unknown => {
  if (op === 'between') return [null, null]
  if (op === 'in' || op === 'not_in') return []
  if (op === 'contains') return ''
  return null
}

const onFieldChange = (value: unknown) => {
  const field = String(value || '')
  const info = field ? props.fields[field] : null
  const ops = (info?.supported_operators?.length ? info.supported_operators : ALL_OPERATORS)
    .filter(op => !CROSS_OPERATORS.includes(op))
  const operator = ops.includes('>') ? '>' : (ops[0] || '>')
  update({
    field,
    operator,
    compare: false,
    target_field: '',
    value: initialValueForOperator(operator)
  })
}

const onOperatorChange = (value: unknown) => {
  const operator = String(value || '')
  if (isCrossOperator(operator)) {
    update({ operator, compare: true })
    return
  }
  if (props.modelValue.compare) {
    update({ operator })
    return
  }
  // 同形状操作符切换时尽量保留已填值
  const prev = props.modelValue.operator
  const sameShape = (prev === 'between' && operator === 'between')
    || ((prev === 'in' || prev === 'not_in') && (operator === 'in' || operator === 'not_in'))
    || (prev === 'contains' && operator === 'contains')
  update({
    operator,
    value: sameShape ? props.modelValue.value : initialValueForOperator(operator)
  })
}

const onCompareToggle = (value: unknown) => {
  const checked = Boolean(value)
  const info = selectedInfo.value
  if (checked) {
    const numeric = !info || info.data_type === 'number'
    const compareOps = numeric ? [...COMPARE_OPERATORS, ...CROSS_OPERATORS] : ['==', '!=']
    const current = props.modelValue.operator
    const nextOp = compareOps.includes(current) ? current : compareOps[0]
    update({ compare: true, operator: nextOp })
    return
  }
  const base = (info?.supported_operators?.length ? info.supported_operators : ALL_OPERATORS)
    .filter(op => !CROSS_OPERATORS.includes(op))
  const nextOp = base.includes(props.modelValue.operator)
    ? props.modelValue.operator
    : (base[0] || '>')
  update({
    compare: false,
    operator: nextOp,
    target_field: '',
    value: initialValueForOperator(nextOp)
  })
}

const onTargetFieldChange = (value: unknown) => {
  update({ target_field: String(value || '') })
}

const onNumberChange = (value: number | undefined) => {
  update({ value: value === undefined || value === null ? null : value })
}

const onStringChange = (value: string | number) => {
  update({ value: value === null || value === undefined ? '' : String(value) })
}

const setRangeValue = (index: number, value: number | undefined) => {
  const current = Array.isArray(props.modelValue.value) ? [...props.modelValue.value] : [null, null]
  while (current.length < 2) current.push(null)
  current[index] = value === undefined || value === null ? null : value
  update({ value: current })
}

const onMultiChange = (values: unknown) => {
  const list = Array.isArray(values) ? values : []
  const normalized = list.map(item => {
    if (!isNumericField.value) return String(item)
    const num = Number(item)
    return Number.isFinite(num) && String(item).trim() !== '' ? num : String(item)
  })
  update({ value: normalized })
}
</script>

<style scoped>
.leaf-row {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 8px 10px;
  background: var(--el-bg-color);
}

.leaf-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.field-select {
  width: 260px;
}

.op-select {
  width: 110px;
}

.compare-check {
  margin-right: 0;
}

.leaf-value {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1;
  min-width: 200px;
}

.value-control {
  width: 100%;
  max-width: 320px;
}

.range-input {
  width: 120px;
}

.range-sep {
  color: var(--el-text-color-secondary);
}

.remove-btn {
  margin-left: auto;
}

.leaf-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.field-option {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.field-option-meta {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
