import type { StageSpecDto } from '@/api/workflows'

/** 内置阶段的中文展示名；自定义工作流阶段回退为阶段 id。 */
export const STAGE_LABELS: Record<string, string> = {
  analysts: '分析师团队',
  research_debate: '研究辩论（多空对抗）',
  trader: '交易员决策',
  risk_debate: '风险管理辩论',
  summary: '总结报告',
  screening: '股票筛选',
  'verification-score': '结果对照',
  'verification-review': '保存复核意见',
  'review-create': '生成复盘记录',
  'review-promote': '提交知识审核',
}

export const STAGE_MODE_LABELS: Record<string, string> = {
  parallel_batch: '并行批',
  debate: '辩论',
  single: '单智能体',
}

/** 阶段展示名：内置阶段用中文名；自定义阶段显示 id（附模式由调用方决定）。 */
export function stageDisplayLabel(stage: Pick<StageSpecDto, 'id'>): string {
  return STAGE_LABELS[stage.id] || stage.id
}

/** 阶段展示名（含模式说明），用于阶段卡片标题与跳过摘要。 */
export function stageDisplayLabelWithMode(stage: Pick<StageSpecDto, 'id' | 'mode'>): string {
  const name = stageDisplayLabel(stage)
  if (STAGE_LABELS[stage.id]) return name
  return `${name}（${STAGE_MODE_LABELS[stage.mode] || stage.mode}）`
}

/** 阶段成员的展示名：有显示名映射时优先中文名，否则回退 slug。 */
export function stageMemberName(slug: string, displayNames?: Record<string, string>): string {
  return displayNames?.[slug] || slug
}
