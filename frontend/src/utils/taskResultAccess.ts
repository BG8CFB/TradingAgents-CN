import type { TaskOverview } from '@/api/analysis'

/** 详情页保留过程与节点报告，最终报告的读取和下载使用相同状态条件。 */
export type TaskDetailTab = 'process' | 'live_report' | 'report'

/** 已归一化的终态停止轮询。只有 completed 代表最终报告可读。 */
export function isTerminalStatus(status: string): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled'
}

/**
 * 根据已归一化的任务状态、当前标签和初次概览状态，确定结果权限与终态切换动作。
 * 归档报告也由服务端返回 completed。仅轮询先于概览进入终态时需要补读执行计划。
 */
export function taskResultAccess(status: string, selected: TaskDetailTab, overviewStatus: string) {
  const available = status === 'completed'
  const terminalTab: TaskDetailTab = available ? 'report' : selected === 'report' ? 'process' : selected
  return { available, terminalTab, refreshOverview: isTerminalStatus(status) && status !== overviewStatus }
}

/**
 * 仅补录同一任务、同一执行轮次和终态的时间与非空快照，原进度和错误保持不变。
 * 旧任务可缺少启动时间，有两个明确的启动时刻时才据此排除不同轮次。
 */
export function mergeTerminalTask(
  current: TaskOverview['task'],
  latest: TaskOverview['task'],
  status: string,
): TaskOverview['task'] {
  if (!isTerminalStatus(status) || latest.status !== status || current.task_id !== latest.task_id) return current
  if (current.started_at && latest.started_at && current.started_at !== latest.started_at) return current
  const snapshot = latest.workflow_snapshot
  return {
    ...current,
    status,
    started_at: latest.started_at ?? current.started_at,
    completed_at: latest.completed_at ?? current.completed_at,
    workflow_snapshot: snapshot && Object.keys(snapshot).length ? snapshot : current.workflow_snapshot,
  }
}
