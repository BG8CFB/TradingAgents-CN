<template>
  <div class="stage-switches">
    <div
      v-for="(stage, idx) in specStages"
      :key="stage.id"
      class="stage-card"
      :class="{ enabled: isStageEnabled(stage), locked: stage.mode === 'parallel_batch' }"
    >
      <div class="stage-head">
        <div class="stage-title">
          <span class="stage-no">{{ idx + 1 }}</span>
          {{ stageLabel(stage) }}
          <el-tag size="small" effect="plain">{{ MODE_LABEL[stage.mode] || stage.mode }}</el-tag>
          <el-tag v-if="hasTerminalMember(stage)" size="small" type="warning" effect="plain">含终点</el-tag>
        </div>
        <el-tooltip
          v-if="stage.mode === 'parallel_batch'"
          content="分析师阶段由上方勾选的分析师决定（至少 1 位）"
          placement="top"
        >
          <span class="stage-lock" aria-label="分析师阶段由上方勾选决定">ℹ️</span>
        </el-tooltip>
        <el-switch
          :model-value="isStageEnabled(stage)"
          :disabled="stage.mode === 'parallel_batch'"
          :aria-label="`开关阶段 ${stage.id}`"
          @update:model-value="(v) => toggle(stage.id, v)"
        />
      </div>
      <div class="stage-desc">{{ stageDesc(stage) }}</div>
      <div v-if="stage.mode === 'debate'" class="stage-rounds">
        <template v-if="isStageEnabled(stage)">
          <span class="label">辩论轮次：</span>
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
        <span v-else class="rounds-hint">开启阶段后可调整辩论轮次</span>
      </div>
    </div>
    <el-alert
      class="stage-behavior-note"
      type="info"
      :closable="false"
      title="阶段开关说明"
      description="除分析师阶段外，每个阶段都可按需开启或关闭；关闭后不产出该组报告，下游引用处自动降级为缺失占位（如缺少研究辩论裁决时交易员输入显示「暂无研究部主管裁决」），不会拦截提交。分析师阶段由上方勾选的分析师决定（至少选 1 位）；辩论阶段开启后可调整辩论轮次。"
    />
  </div>
</template>

<script setup lang="ts">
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
  /** 节点定义（终点检测：含 terminal 成员的组锁定原因/跳过警示） */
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
    const members = memberSlugsOf(stage).map((slug) => stageMemberName(slug, props.displayNames)).join('、')
    const base = `辩手：${members || '（待补）'}；开启后可设置辩论轮次，关闭后跳过本阶段`
    return hasTerminalMember(stage) ? `${base}；跳过后最终决策将回退到交易员计划/默认观望` : base
  }
  if (stage.mode === 'parallel_batch') {
    return '分析师阶段：由上方勾选的分析师决定（至少 1 位）'
  }
  if (stage.mode === 'single') {
    const node = stage.node ? stageMemberName(stage.node, props.displayNames) : ''
    return `单智能体${node ? `：${node}` : ''}；关闭后跳过本阶段`
  }
  return '关闭后跳过本阶段'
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
</script>

<style lang="scss" scoped>
.stage-switches {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}

.stage-card {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  padding: 12px 14px;
  transition: border-color 0.15s ease;

  &.enabled {
    border-color: var(--el-color-success-light-5);
    background-color: var(--el-color-success-light-9);
  }

  &.locked {
    border-style: dashed;
  }
}

.stage-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.stage-title {
  font-size: 14px;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}

.stage-no {
  flex-shrink: 0;
  min-width: 18px;
  height: 18px;
  line-height: 18px;
  text-align: center;
  border-radius: 9px;
  font-size: 11px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color);
}

.stage-lock {
  flex-shrink: 0;
  font-size: 12px;
  cursor: help;
}

.stage-desc {
  margin-top: 6px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.6;
  word-break: break-all;
}

.stage-rounds {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;

  .label {
    font-size: 13px;
  }
}

.rounds-hint {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

.stage-behavior-note {
  grid-column: 1 / -1;
}

@media (max-width: 768px) {
  .stage-switches {
    grid-template-columns: 1fr;
  }
}
</style>
