<template>
  <div class="stage-switches">
    <div class="stage-toolbar">
      <div class="toolbar-info">
        <span class="toolbar-title">阶段编排</span>
        <span class="toolbar-count">已启用 {{ enabledCount }} / {{ specStages.length }} 个阶段</span>
      </div>
      <el-button
        v-if="enabledCount < specStages.length"
        size="small"
        text
        type="primary"
        @click="enableAll"
      >
        全部启用
      </el-button>
    </div>

    <div
      v-for="(stage, idx) in specStages"
      :key="stage.id"
      class="stage-row"
      :class="{ enabled: isStageEnabled(stage), skipped: !isStageEnabled(stage) }"
    >
      <div class="stage-body">
        <div class="stage-title">
          <span class="stage-no">{{ idx + 1 }}</span>
          <span class="stage-name">{{ stageLabel(stage) }}</span>
          <el-tag size="small" effect="plain" class="stage-mode-tag">
            {{ MODE_LABEL[stage.mode] || stage.mode }}
          </el-tag>
          <el-tag v-if="hasTerminalMember(stage)" size="small" type="warning" effect="plain">
            含终点
          </el-tag>
        </div>
        <div class="stage-desc">{{ stageDesc(stage) }}</div>
        <div v-if="stage.mode === 'debate'" class="stage-rounds">
          <template v-if="isStageEnabled(stage)">
            <span class="label">辩论轮次</span>
            <el-input-number
              :model-value="states[stage.id]?.rounds ?? stage.rounds ?? 1"
              :min="0"
              :max="10"
              size="small"
              controls-position="right"
              @update:model-value="(v) => setRounds(stage.id, v)"
            />
            <span class="rounds-hint">总发言轮 = 轮次 + 1</span>
          </template>
        </div>
      </div>

      <div class="stage-side">
        <template v-if="stage.mode === 'parallel_batch'">
          <span class="auto-badge">
            <el-icon><User /></el-icon>
            由上方勾选决定
          </span>
        </template>
        <template v-else>
          <span class="switch-label">{{ isStageEnabled(stage) ? '已启用' : '已跳过' }}</span>
          <el-switch
            :model-value="isStageEnabled(stage)"
            :aria-label="`开关阶段 ${stage.id}`"
            @update:model-value="(v) => toggle(stage.id, v)"
          />
        </template>
      </div>
    </div>

    <div class="stage-footnote">
      <el-icon><InfoFilled /></el-icon>
      <span>关闭阶段会跳过该组报告，下游缺失内容自动按占位降级，不会中断分析；分析师阶段至少选择 1 位。</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { InfoFilled, User } from '@element-plus/icons-vue'
import type { NodeSpecDto, StageSpecDto } from '@/api/workflows'
import { stageDisplayLabelWithMode, stageMemberName } from '@/utils/workflowStageLabels'

/** spec 驱动的阶段开关（用户可自由启停任意阶段并调整辩论轮次）：
 * 除 parallel_batch 分析师阶段（由分析师勾选决定）外，其余阶段均可开关；
 * states 覆盖全部阶段，缺省启用；关闭阶段由编译期跳过、下游缺失输入按占位降级。 */

export interface StageState {
  enabled: boolean
  rounds: number
}

const props = defineProps<{
  specStages: StageSpecDto[]
  states: Record<string, StageState>
  /** 节点定义（终点检测：含 terminal 成员的组跳过警示） */
  specNodes?: NodeSpecDto[]
  /** 节点 slug → 中文显示名（辩论成员与单智能体展示用） */
  displayNames?: Record<string, string>
}>()

const emit = defineEmits<{
  (e: 'update:states', states: Record<string, StageState>): void
}>()

const MODE_LABEL: Record<string, string> = {
  parallel_batch: '并行批',
  debate: '辩论',
  single: '单智能体',
}

const stageLabel = (stage: StageSpecDto) => stageDisplayLabelWithMode(stage)
const isStageEnabled = (stage: StageSpecDto) =>
  stage.mode === 'parallel_batch' ? true : props.states[stage.id]?.enabled !== false

const enabledCount = computed(() => props.specStages.filter((stage) => isStageEnabled(stage)).length)

/** 组成员 slug（终点检测用；pool 动态成员不含 terminal 节点，跳过不误判） */
const memberSlugsOf = (stage: StageSpecDto): string[] => {
  if (stage.mode === 'debate') {
    return [...(stage.sides || []), stage.judge].filter((s): s is string => Boolean(s))
  }
  if (stage.mode === 'single' && stage.node) return [stage.node]
  return (stage.nodes || []).map((n) => n.ref)
}

const hasTerminalMember = (stage: StageSpecDto) =>
  memberSlugsOf(stage).some((slug) => props.specNodes?.find((n) => n.slug === slug)?.terminal === true)

const stageDesc = (stage: StageSpecDto) => {
  if (stage.mode === 'debate') {
    const sides = (stage.sides || []).map((slug) => stageMemberName(slug, props.displayNames)).join('、')
    const judge = stage.judge ? stageMemberName(stage.judge, props.displayNames) : ''
    const base = `辩手：${sides || '（待补）'}${judge ? `；裁决：${judge}` : ''}`
    if (!isStageEnabled(stage)) {
      return hasTerminalMember(stage)
        ? `${base}（已跳过，最终决策回退到交易员计划/默认观望）`
        : `${base}（已跳过）`
    }
    return base
  }
  if (stage.mode === 'parallel_batch') {
    return '由上方勾选的分析师执行，点击卡片随时增减'
  }
  if (stage.mode === 'single') {
    const node = stage.node ? stageMemberName(stage.node, props.displayNames) : ''
    const base = `执行节点：${node || '（待补）'}`
    return isStageEnabled(stage) ? base : `${base}（已跳过）`
  }
  return isStageEnabled(stage) ? '' : '已跳过'
}

const patch = (stageId: string, update: Partial<StageState>) => {
  const base = props.states[stageId] || { enabled: true, rounds: 1 }
  emit('update:states', { ...props.states, [stageId]: { ...base, ...update } })
}

const toggle = (stageId: string, on: string | number | boolean) => {
  patch(stageId, { enabled: on === true })
}

const setRounds = (stageId: string, v: number | undefined) => {
  patch(stageId, { rounds: typeof v === 'number' ? v : 1 })
}

const enableAll = () => {
  const next: Record<string, StageState> = { ...props.states }
  for (const stage of props.specStages) {
    const base = next[stage.id] || { enabled: true, rounds: stage.rounds ?? 1 }
    next[stage.id] = { ...base, enabled: true }
  }
  emit('update:states', next)
}
</script>

<style lang="scss" scoped>
.stage-switches {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.stage-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
}

.toolbar-info {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.toolbar-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.toolbar-count {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.stage-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 16px;
  border: 1px solid var(--el-border-color-lighter);
  border-left: 3px solid var(--el-border-color);
  border-radius: 12px;
  background: var(--el-bg-color);
  transition: border-color 0.15s ease, background-color 0.15s ease;

  &.enabled {
    border-color: var(--el-color-primary-light-7);
    border-left-color: var(--el-color-primary);
    background: var(--el-color-primary-light-9);
  }

  &.skipped {
    border-style: dashed;
    border-left-style: solid;
    background: var(--el-fill-color-lighter);

    .stage-name,
    .stage-desc {
      color: var(--el-text-color-secondary);
    }
  }
}

.stage-body {
  flex: 1;
  min-width: 0;
}

.stage-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.stage-no {
  flex-shrink: 0;
  width: 20px;
  height: 20px;
  line-height: 20px;
  text-align: center;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 700;
  color: var(--app-on-gold, #1a1714);
  background: var(--el-color-primary);
}

.stage-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.stage-desc {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
  overflow-wrap: anywhere;
}

.stage-rounds {
  margin-top: 10px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;

  .label {
    font-size: 13px;
    color: var(--el-text-color-regular);
  }
}

.rounds-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.stage-side {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-shrink: 0;
  min-width: 118px;
  padding-top: 2px;
}

.switch-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}

.auto-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: 12px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 12px;
  white-space: nowrap;
}

.stage-footnote {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 2px 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);

  .el-icon {
    margin-top: 2px;
    flex-shrink: 0;
  }
}

@media (max-width: 768px) {
  .stage-row {
    flex-direction: column;
    gap: 10px;
  }

  .stage-side {
    width: 100%;
    justify-content: space-between;
    padding-top: 0;
  }
}
</style>
