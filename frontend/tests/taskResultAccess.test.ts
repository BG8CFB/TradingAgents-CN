import assert from 'node:assert/strict'
import test from 'node:test'
import { mergeTerminalTask, taskResultAccess } from '../src/utils/taskResultAccess.ts'

test('失败或取消任务不得打开结果和下载，保留过程或实时报告', () => {
  for (const status of ['failed', 'cancelled']) {
    for (const tab of ['process', 'live_report', 'report'] as const) {
      const access = taskResultAccess(status, tab, status)
      assert.equal(access.available, false)
      assert.equal(access.terminalTab, tab === 'report' ? 'process' : tab)
      assert.equal(access.refreshOverview, false)
    }
  }
})

test('加载、待处理和执行中的任务禁止请求结果且不补读终态概览', () => {
  for (const status of ['', 'unknown', 'pending', 'queued', 'processing', 'running']) {
    const access = taskResultAccess(status, 'process', 'pending')
    assert.equal(access.available, false)
    assert.equal(access.terminalTab, 'process')
    assert.equal(access.refreshOverview, false)
  }
})

test('已完成和按 completed 恢复的历史档案可打开报告，初次查看无需重复取快照', () => {
  const archive = taskResultAccess('completed', 'process', 'completed')
  assert.equal(archive.available, true)
  assert.equal(archive.terminalTab, 'report')
  assert.equal(archive.refreshOverview, false)
})

test('轮询切入终态时补读概览，只有已完成任务切换到最终报告', () => {
  for (const status of ['completed', 'failed', 'cancelled']) {
    const access = taskResultAccess(status, 'live_report', 'running')
    assert.equal(access.refreshOverview, true)
    assert.equal(access.available, status === 'completed')
    assert.equal(access.terminalTab, status === 'completed' ? 'report' : 'live_report')
  }
})

test('终态补读仅更新同一执行的快照和时间，保留失败原因且不会重复补读', () => {
  const current = { task_id: 'task-1', status: 'running', error_message: '未生成有效分析内容' }
  const latest = {
    task_id: 'task-1',
    status: 'failed',
    error_message: '分析失败',
    started_at: '2026-12-19T09:00:00+08:00',
    completed_at: '2026-12-19T09:01:00+08:00',
    workflow_snapshot: { workflow_slug: 'analyst-only', params: { selected_nodes: ['market'] } },
  }
  const merged = mergeTerminalTask(current, latest, 'failed')
  assert.equal(merged.error_message, current.error_message)
  assert.equal(merged.workflow_snapshot, latest.workflow_snapshot)
  assert.equal(merged.started_at, latest.started_at)
  assert.equal(merged.completed_at, latest.completed_at)
  assert.equal(taskResultAccess('failed', 'process', merged.status).refreshOverview, false)
  assert.equal(current.status, 'running')
  assert.equal(mergeTerminalTask(merged, { ...latest, workflow_snapshot: {} }, 'failed').workflow_snapshot, latest.workflow_snapshot)
})

test('跨任务、执行轮次或状态的旧响应不得替换计划', () => {
  const task = { task_id: 'task-1', status: 'running', started_at: '2026-12-19T09:01:00+08:00' }
  const latest = { ...task, status: 'failed', workflow_snapshot: { workflow_slug: 'other' } }
  for (const stale of [
    { ...latest, task_id: 'task-2' },
    { ...latest, started_at: '2026-12-19T08:59:00+08:00' },
    { ...latest, status: 'running' },
    { ...latest, status: 'completed' },
  ]) {
    assert.equal(mergeTerminalTask(task, stale, 'failed'), task)
  }
})
