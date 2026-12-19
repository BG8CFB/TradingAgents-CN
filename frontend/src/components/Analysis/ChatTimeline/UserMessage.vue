<template>
  <div class="chat-item user-item">
    <div class="user-bubble" :class="[`is-${status}`, { 'is-local': msg.local }]">
      <span class="user-badge">{{ badgeText }}</span>
      <span v-if="msg.text" class="user-text">{{ msg.text }}</span>
      <span v-if="status === 'dropped' && msg.dropReason" class="user-reason">
        {{ msg.dropReason }}
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { UserChatMessage } from './buildChatMessages'

const props = defineProps<{ msg: UserChatMessage }>()

/** 旧调用方未提供 status 时：本地乐观消息按发送中，其余按历史用户消息展示 */
const status = computed(() => props.msg.status ?? (props.msg.local ? 'sending' : 'history'))

const badgeText = computed(() => {
  switch (status.value) {
    case 'sending': return '发送中'
    case 'queued': return '已排队，等待加入上下文'
    case 'injected': return '已加入上下文'
    case 'dropped': return '未送达'
    default: return '用户消息'
  }
})
</script>

<style scoped>
.user-item { display: flex; min-width: 0; }

.user-bubble {
  background: var(--el-color-primary-light-9);
  border: 1px solid var(--el-color-primary-light-7);
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 13px;
  line-height: 1.6;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
  word-break: break-word;
  white-space: pre-wrap;
}

.user-bubble.is-local { opacity: 0.75; }
.user-bubble.is-queued { border-style: dashed; opacity: 0.9; }
.user-bubble.is-dropped {
  background: var(--el-color-danger-light-9);
  border-color: var(--el-color-danger-light-5);
  opacity: 1;
}

.user-badge {
  font-size: 11px;
  color: var(--el-color-primary);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.user-bubble.is-dropped .user-badge { color: var(--el-text-color-primary); }

.user-text {
  color: var(--el-text-color-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.user-reason {
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-text-color-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

@media (max-width: 1200px) {
  .user-bubble { font-size: 12px; }
}

@media (max-width: 480px) {
  .user-bubble { padding: 6px 8px; }
}
</style>
