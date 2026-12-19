<template>
  <div class="network-status" v-if="showStatus">
    <el-alert
      v-if="!appStore.isOnline"
      title="网络连接已断开"
      type="warning"
      :closable="false"
      show-icon
    >
      <template #default>
        <span>请检查您的网络连接</span>
      </template>
    </el-alert>
    
    <el-alert
      v-else-if="!appStore.apiConnected"
      title="后端服务连接失败"
      type="error"
      :closable="false"
      show-icon
    >
      <template #default>
        <span>无法连接到后端服务，请检查服务是否正常运行</span>
        <el-button 
          type="primary" 
          size="small" 
          @click="retryConnection"
          :loading="retrying"
          style="margin-left: 10px;"
        >
          重试连接
        </el-button>
      </template>
    </el-alert>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useAppStore } from '@/stores/app'

const appStore = useAppStore()
const retrying = ref(false)

// 只在有网络问题时显示状态
const showStatus = computed(() => {
  return !appStore.isOnline || !appStore.apiConnected
})

// 重试连接
const retryConnection = async () => {
  retrying.value = true
  try {
    await appStore.checkApiConnection()
    if (appStore.apiConnected) {
      console.log('✅ API连接恢复')
    }
  } catch (error) {
    console.error('❌ 重试连接失败:', error)
  } finally {
    retrying.value = false
  }
}

// 定期检查API连接状态
let checkInterval: number | null = null

onMounted(() => {
  // 每30秒检查一次API连接状态
  checkInterval = window.setInterval(() => {
    if (appStore.isOnline && !appStore.apiConnected) {
      appStore.checkApiConnection()
    }
  }, 30000)
})

onUnmounted(() => {
  if (checkInterval) {
    clearInterval(checkInterval)
  }
})
</script>

<style lang="scss" scoped>
.network-status {
  position: fixed;
  top: 20px;
  right: 20px;
  z-index: 9999;
  max-width: 400px;
}

.network-status :deep(.el-alert) {
  margin-bottom: 10px;
}

.network-status :deep(.el-alert__content) {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

/* 窄屏避开顶部反馈区与底部导航，提示本身仍可点击重试 */
@media (max-width: 768px) {
  .network-status {
    top: auto;
    right: 12px;
    bottom: calc(68px + env(safe-area-inset-bottom, 0px));
    left: 12px;
    max-width: none;
    pointer-events: none;
  }

  .network-status :deep(.el-alert) {
    margin-bottom: 0;
    pointer-events: auto;
  }

  .network-status :deep(.el-alert__content) {
    flex-direction: column;
    align-items: stretch;
    gap: 4px;
  }

  .network-status :deep(.el-alert__description) {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
    line-height: 1.5;
  }

  .network-status :deep(.el-alert__description .el-button) {
    margin-left: 0 !important;
  }
}
</style>
