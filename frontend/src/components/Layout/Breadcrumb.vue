<template>
  <el-breadcrumb separator="/" class="breadcrumb">
    <el-breadcrumb-item
      v-for="item in breadcrumbList"
      :key="item.path"
      :to="item.path"
    >
      {{ item.title }}
    </el-breadcrumb-item>
  </el-breadcrumb>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()

const breadcrumbList = computed(() => {
  const matched = route.matched.filter(item => item.meta && item.meta.title)
  
  const breadcrumbs = matched.map(item => ({
    path: item.path,
    title: item.meta.title as string
  }))

  return breadcrumbs
})
</script>

<style lang="scss" scoped>
.breadcrumb {
  font-size: 14px;
  min-width: 0;
}

@media (max-width: 768px) {
  .breadcrumb {
    flex: 1;
    min-width: 0;
    overflow: hidden;

    :deep(.el-breadcrumb__item) {
      display: none;
      float: none;

      &:last-child {
        display: flex;
        align-items: center;
        min-width: 0;
        max-width: 100%;
      }
    }

    :deep(.el-breadcrumb__separator) {
      display: none;
    }

    :deep(.el-breadcrumb__inner) {
      display: block;
      min-width: 0;
      max-width: 100%;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  }
}
</style>
