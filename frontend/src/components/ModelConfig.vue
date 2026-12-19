<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { Cpu } from '@element-plus/icons-vue'
import { getAnalysisModelOptions, type AnalysisModelOptions } from '@/api/modelCapabilities'
import RoleModelSelect from './RoleModelSelect.vue'

const analyst = defineModel<string>('analystModel', { required: true })
const debate = defineModel<string>('debateModel', { required: true })
const options = shallowRef<AnalysisModelOptions | null>(null)
const loading = ref(true)
const warning = computed(() => {
  if (loading.value) return ''
  if (!options.value) return '模型列表加载失败，请重试。'
  const missing = [
    !options.value.analyst.length && '分析师',
    !options.value.debate.length && '辩论推理'
  ].filter(Boolean)
  return missing.length ? `请联系管理员为${missing.join('和')}启用对话模型。` : ''
})

async function loadModels() {
  loading.value = true
  try {
    options.value = await getAnalysisModelOptions()
  } catch {
    options.value = null
  } finally {
    loading.value = false
  }
}

onMounted(loadModels)
</script>

<template>
  <section class="config-section" :aria-busy="loading">
    <h4 class="config-title"><el-icon><Cpu /></el-icon>AI 模型配置</h4>
    <div v-if="loading" role="status">正在加载模型…</div>
    <el-alert v-if="warning" :title="warning" type="warning" :closable="false" show-icon>
      <el-button size="small" link type="primary" @click="loadModels">重试</el-button>
    </el-alert>
    <template v-if="options">
      <div class="model-label">分析师模型</div>
      <RoleModelSelect v-model="analyst" :options="options" role="analyst" label="分析师模型"
        :automatic="options.analyst_model" :disabled="loading" />
      <div class="model-label">辩论推理模型</div>
      <RoleModelSelect v-model="debate" :options="options" role="debate" label="辩论推理模型"
        :automatic="options.debate_model" :disabled="loading" />
      <p class="model-hint">自动选择会使用提交任务时的系统设置。</p>
    </template>
  </section>
</template>

<style scoped>
.config-section { min-width: 0; }
.config-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 12px;
  font-size: 14px;
}
.model-label, .model-hint {
  margin: 12px 0 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
}
</style>

