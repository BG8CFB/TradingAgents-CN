<template>
  <el-select
    v-model="localValue"
    :style="{ width }"
    :size="size"
    filterable
    :placeholder="placeholder"
    :loading="loading"
    @change="onChange"
  >
    <el-option
      v-for="model in availableModels"
      :key="model.model_name"
      :label="model.model_display_name || model.model_name"
      :value="model.model_name"
    >
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
        <span style="flex:1;">{{ model.model_display_name || model.model_name }}</span>
        <div style="display:flex;align-items:center;gap:4px;">
          <el-tag
            v-if="model.capability_level"
            :type="getCapabilityTagType(model.capability_level)"
            size="small"
            effect="plain"
          >
            {{ getCapabilityText(model.capability_level) }}
          </el-tag>
          <el-tag
            v-if="type === 'debate' ? isDebateRole(model.suitable_roles) : isAnalystRole(model.suitable_roles)"
            :type="type === 'debate' ? 'warning' : 'success'"
            size="small"
            effect="plain"
          >
            {{ type === 'debate' ? '🧠辩论' : '⚡分析师' }}
          </el-tag>
          <span style="font-size:12px;color:var(--el-text-color-placeholder);">{{ model.provider }}</span>
        </div>
      </div>
    </el-option>
  </el-select>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { getCapabilityText, getCapabilityTagType, isAnalystRole, isDebateRole } from '@/utils/modelCapabilities'

interface Props {
  modelValue: string
  availableModels: any[]
  placeholder?: string
  type?: 'analyst' | 'debate'
  size?: 'large' | 'default' | 'small'
  width?: string
  loading?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  placeholder: '选择模型',
  type: 'debate',
  size: 'default',
  width: '100%',
  loading: false
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
}>()

const localValue = ref(props.modelValue)

watch(() => props.modelValue, (val) => { localValue.value = val })

const onChange = (val: string) => {
  emit('update:modelValue', val)
}
</script>