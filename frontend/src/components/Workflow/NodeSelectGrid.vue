<template>
  <div class="node-select-grid">
    <el-alert
      v-if="(validationErrors || []).length"
      type="error"
      :closable="false"
      show-icon
      class="grid-alert"
      title="当前选择无法执行"
    >
      <div v-for="err in validationErrors" :key="err" class="err-line">{{ err }}</div>
    </el-alert>
    <el-alert
      v-if="warningSummary"
      type="warning"
      :closable="false"
      show-icon
      class="grid-alert"
      title="提示：部分步骤所需的报告未覆盖（可继续提交，缺失部分按占位降级）"
    >
      <div class="err-line">{{ warningSummary }}</div>
    </el-alert>

    <div
      v-for="stage in selectableStages"
      :key="stage.id"
      class="stage-section"
      :class="{ skipped: isStageSkipped(stage) }"
    >
      <div class="stage-bar">
        <div class="stage-heading">
          <span class="stage-no">{{ stageNo(stage) }}</span>
          <span class="stage-name">{{ stageDisplayLabel(stage) }}</span>
          <el-tag size="small" effect="plain" class="stage-mode-tag">
            {{ MODE_LABEL[stage.mode] || stage.mode }}
          </el-tag>
          <el-tag v-if="isStageSkipped(stage)" size="small" type="info" effect="plain">已跳过</el-tag>
        </div>
        <div class="stage-actions">
          <span class="stage-count">已选 {{ selectedCountIn(stage) }} / {{ batchMembers(stage).length }} 位</span>
          <el-button size="small" text type="primary" @click="selectAll(stage)">全选</el-button>
          <el-button size="small" text :disabled="selectedCountIn(stage) === 0" @click="clearStage(stage)">
            清空
          </el-button>
        </div>
      </div>

      <div class="node-grid">
        <div
          v-for="node in batchMembers(stage)"
          :key="node.slug"
          class="node-card"
          :class="{ active: selected.includes(node.slug) }"
          role="button"
          tabindex="0"
          :aria-pressed="selected.includes(node.slug)"
          @click="toggleNode(node.slug, stage)"
          @keydown.enter.prevent="toggleNode(node.slug, stage)"
          @keydown.space.prevent="toggleNode(node.slug, stage)"
        >
          <div class="node-avatar">
            <el-icon><component :is="resolveIcon(node.icon)" /></el-icon>
          </div>
          <div class="node-content">
            <div class="node-name">{{ node.name }}</div>
            <div class="node-desc" :title="node.description">{{ node.description }}</div>
          </div>
          <div class="node-check" :class="{ checked: selected.includes(node.slug) }">
            <el-icon v-if="selected.includes(node.slug)" class="check-icon"><Check /></el-icon>
          </div>
        </div>
        <el-empty
          v-if="!batchMembers(stage).length"
          description="该阶段无可选节点（智能体库为空）"
          :image-size="48"
        />
      </div>
    </div>
    <el-empty
      v-if="!selectableStages.length"
      description="当前工作流没有可勾选的并行智能体阶段"
      :image-size="48"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  Check,
  Document,
  TrendCharts,
  Histogram,
  ChatDotRound,
  DataAnalysis,
  Wallet,
  InfoFilled,
} from '@element-plus/icons-vue'
import type { StageSpecDto, WorkflowSpecDto } from '@/api/workflows'
import { stageDisplayLabel } from '@/utils/workflowStageLabels'
import { summarizeWorkflowWarnings } from '@/utils/workflowWarnings'

/**
 * 可勾选的并行智能体网格：
 * - 只渲染 parallel_batch 阶段（其成员可逐个勾选，selected 由父级持有）；
 * - 辩论/单智能体阶段不重复展示，统一由 StageSwitches 显示开关与轮次；
 * - 缺失输入契约以合并后的单条警告提示，非阻断。
 */

interface BatchNode {
  slug: string
  name: string
  description: string
  icon: string
}

const props = defineProps<{
  spec: WorkflowSpecDto
  selected: string[]
  /** phase1 分析师元数据（pool 批阶段的成员来源），由父级从智能体库拉取 */
  agents: BatchNode[]
  /** slug → 显示名（警告摘要与节点展示用） */
  displayNames?: Record<string, string>
  validationErrors?: string[]
  /** 输入契约提示（非阻断）：缺少的报告键由下游 missing_policy/占位降级 */
  validationWarnings?: string[]
  /** 已被阶段开关跳过的组 id：整组灰显禁点（已勾选保留不清除，裁剪由 stage_overrides 在编译期完成） */
  disabledStageIds?: string[]
}>()

const emit = defineEmits<{
  (e: 'update:selected', slugs: string[]): void
}>()

const MODE_LABEL: Record<string, string> = {
  parallel_batch: '并行批',
  debate: '辩论',
  single: '单智能体',
}

const selectableStages = computed(() => props.spec.stages.filter((stage) => stage.mode === 'parallel_batch'))
const displayNames = computed(() => props.displayNames || {})
const warningSummary = computed(() =>
  summarizeWorkflowWarnings(props.validationWarnings, displayNames.value),
)

const stageNo = (stage: StageSpecDto): number => props.spec.stages.findIndex((s) => s.id === stage.id) + 1

/** 批阶段成员：pool 模式取智能体库 phase1 全集；显式枚举按 NodeRef 顺序取元数据 */
const batchMembers = (stage: StageSpecDto): BatchNode[] => {
  if (stage.pool) return props.agents
  return (stage.nodes || []).filter(ref => !ref.disabled).map((ref) => {
    const meta = props.agents.find((a) => a.slug === ref.ref)
    const nodeDef = props.spec.nodes?.find((n) => n.slug === ref.ref)
    return (
      meta || {
        slug: ref.ref,
        name: nodeDef?.node_name || ref.ref,
        description: '工作流显式枚举节点',
        icon: 'DataAnalysis',
      }
    )
  })
}

const selectedCountIn = (stage: StageSpecDto): number =>
  batchMembers(stage).filter((node) => props.selected.includes(node.slug)).length

const isStageSkipped = (stage: StageSpecDto): boolean => (props.disabledStageIds || []).includes(stage.id)

const toggleNode = (slug: string, stage: StageSpecDto) => {
  // 组被阶段开关跳过时本次不执行，勾选无意义但保留原值（切回开启即恢复）
  if (isStageSkipped(stage)) return
  const next = props.selected.includes(slug)
    ? props.selected.filter((s) => s !== slug)
    : [...props.selected, slug]
  emit('update:selected', next)
}

const selectAll = (stage: StageSpecDto) => {
  if (isStageSkipped(stage)) return
  const current = new Set(props.selected)
  for (const node of batchMembers(stage)) current.add(node.slug)
  emit('update:selected', [...current])
}

const clearStage = (stage: StageSpecDto) => {
  if (isStageSkipped(stage)) return
  const memberSlugs = new Set(batchMembers(stage).map((node) => node.slug))
  emit('update:selected', props.selected.filter((slug) => !memberSlugs.has(slug)))
}

const getAnalystIcon = (slug: string) => {
  if (slug.includes('news')) return 'Document'
  if (slug.includes('market')) return 'TrendCharts'
  if (slug.includes('social')) return 'ChatDotRound'
  if (slug.includes('fund')) return 'DataAnalysis'
  if (slug.includes('capital')) return 'Wallet'
  return 'Histogram'
}

const resolveIcon = (name: string) => {
  const icons: Record<string, unknown> = {
    Document,
    TrendCharts,
    Histogram,
    ChatDotRound,
    DataAnalysis,
    Wallet,
    InfoFilled,
  }
  return icons[name] || icons[getAnalystIcon(name)] || InfoFilled
}
</script>

<style lang="scss" scoped>
.node-select-grid {
  width: 100%;
}

.grid-alert {
  margin-bottom: 12px;

  .err-line {
    font-size: 12px;
    line-height: 1.8;
  }
}

.stage-section {
  margin-bottom: 4px;

  &.skipped {
    .node-card {
      opacity: 0.65;
      cursor: not-allowed;
    }
  }
}

.stage-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.stage-heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.stage-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.stage-count {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-right: 4px;
}

.stage-no {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background-color: var(--el-color-primary);
  color: var(--app-on-gold, #1a1714);
  font-weight: 700;
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.stage-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.node-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}

.node-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  background-color: var(--el-bg-color);
  color: var(--el-text-color-primary);
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--el-color-primary-light-5);
  }

  &:focus-visible {
    outline: 2px solid var(--el-color-primary);
    outline-offset: 1px;
  }

  &.active {
    border-color: var(--el-color-primary);
    background-color: var(--el-color-primary-light-9);
  }
}

.node-avatar {
  width: 36px;
  height: 36px;
  border-radius: 8px;
  background-color: var(--el-fill-color-light);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  color: var(--el-color-primary);
  flex-shrink: 0;
}

.node-content {
  flex: 1;
  min-width: 0;
}

.node-name {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--el-text-color-primary);
  overflow-wrap: anywhere;
}

.node-desc {
  margin-top: 2px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.node-check {
  flex-shrink: 0;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1px solid var(--el-border-color);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: transparent;

  &.checked {
    background-color: var(--el-color-primary);
    border-color: var(--el-color-primary);
  }

  .check-icon {
    color: var(--app-on-gold, #1a1714);
    font-size: 14px;
    font-weight: 700;
  }
}

@media (max-width: 768px) {
  .node-grid {
    grid-template-columns: 1fr;
  }

  .stage-bar {
    align-items: flex-start;
  }
}
</style>
