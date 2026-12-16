<template>
  <el-drawer
    :model-value="modelValue"
    :title="drawerTitle"
    direction="rtl"
    size="680px"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
    @open="fetchRevisions"
  >
    <div class="revision-drawer">
      <el-alert
        v-if="builtin"
        type="info"
        :closable="false"
        show-icon
        class="builtin-alert"
        title="内置工作流只读：可查看历史修订，回滚请先克隆为自定义副本"
      />
      <div class="toolbar">
        <span class="hint">共 {{ revisions.length }} 条修订（倒序，最新在前）</span>
        <el-button size="small" :loading="loading" @click="fetchRevisions">刷新</el-button>
      </div>

      <div v-loading="loading" class="body">
        <el-empty v-if="!loading && !revisions.length" description="暂无修订记录" :image-size="70" />
        <el-table v-else :data="revisions" size="small" style="width: 100%" row-key="revision">
          <el-table-column label="修订" width="86">
            <template #default="{ row, $index }">
              <span class="rev-no">#{{ row.revision }}</span>
              <el-tag v-if="$index === 0" size="small" type="success" effect="plain">最新</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="时间" width="150">
            <template #default="{ row }">
              <span class="cell-text">{{ formatTime(row.created_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作人" width="96">
            <template #default="{ row }">
              <span class="cell-text">{{ row.actor || row.created_by || '—' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="备注" min-width="120">
            <template #default="{ row }">
              <span class="cell-text">{{ row.note || '—' }}</span>
            </template>
          </el-table-column>
          <el-table-column v-if="!builtin" label="操作" width="84" align="right">
            <template #default="{ row }">
              <el-button
                size="small"
                text
                type="primary"
                :loading="rollingBack === row.revision"
                :disabled="rollingBack !== null && rollingBack !== row.revision"
                @click="rollback(row)"
              >
                回滚
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { workflowApi, type WorkflowRevision } from '@/api/workflows'
import { extractApiError, formatTime } from './workflowFeedback'

const props = defineProps<{
  modelValue: boolean
  slug: string
  workflowName?: string
  builtin?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'rolled-back', revision: number): void
}>()

const loading = ref(false)
const revisions = ref<WorkflowRevision[]>([])
const rollingBack = ref<number | null>(null)

const drawerTitle = computed(
  () => `版本历史 · ${props.workflowName || props.slug}`,
)

const fetchRevisions = async () => {
  if (!props.slug) return
  loading.value = true
  try {
    const res = await workflowApi.listRevisions(props.slug)
    revisions.value = res.data?.revisions || []
  } catch (error) {
    console.error('获取版本历史失败', error)
    revisions.value = []
    ElMessage.error(extractApiError(error, '获取版本历史失败'))
  } finally {
    loading.value = false
  }
}

const rollback = async (row: WorkflowRevision) => {
  try {
    await ElMessageBox.confirm(
      `确定将工作流「${props.workflowName || props.slug}」回滚到修订 #${row.revision} 吗？回滚会基于该修订生成一条新修订，历史修订保持不变。`,
      '回滚确认',
      { confirmButtonText: '回滚', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  rollingBack.value = row.revision
  try {
    const res = await workflowApi.rollback(props.slug, row.revision)
    const newRevision = res.data?.revision ?? row.revision
    ElMessage.success(`已回滚到修订 #${row.revision}（生成新修订 #${newRevision}）`)
    emit('rolled-back', newRevision)
    await fetchRevisions()
  } catch (error) {
    console.error('回滚工作流失败', error)
    ElMessage.error(extractApiError(error, '回滚工作流失败'))
  } finally {
    rollingBack.value = null
  }
}
</script>

<style lang="scss" scoped>
.revision-drawer {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
}

.builtin-alert {
  flex-shrink: 0;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.body {
  flex: 1;
  min-height: 120px;
}

.rev-no {
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  margin-right: 4px;
}

.cell-text {
  font-size: 12px;
  color: var(--el-text-color-regular);
  word-break: break-word;
}
</style>
