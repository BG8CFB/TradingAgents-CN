import assert from 'node:assert/strict'
import test from 'node:test'
import { formatDate } from '../src/utils/datetime.ts'
import { dashboardDay, executionStats, recentTask } from '../src/utils/dashboardTasks.ts'

test('上海零点切换创建日，查询两端均为同一自然日', () => {
  const midnight = Date.parse('2025-12-31T16:00:00Z')
  assert.deepEqual(dashboardDay(formatDate(midnight - 1)), {
    start_date: '2025-12-31', end_date: '2025-12-31', nextMidnight: midnight
  })
  assert.deepEqual(dashboardDay(formatDate(midnight)), {
    start_date: '2026-01-01', end_date: '2026-01-01', nextMidnight: Date.parse('2026-01-01T16:00:00Z')
  })
})

test('执行成功率排除等待、运行和取消，区分暂无结论、全失败与缺失数据', () => {
  const counts = { total_analyses: 6, successful_analyses: 2, failed_analyses: 1 }
  assert.deepEqual(executionStats(counts), { total: 6, rate: '66.7%' })
  assert.equal(executionStats({ ...counts, successful_analyses: 0 })?.rate, '0%')
  assert.equal(executionStats({ ...counts, failed_analyses: 0 })?.rate, '100%')
  for (const total of [0, 3]) {
    assert.deepEqual(executionStats({ total_analyses: total, successful_analyses: 0, failed_analyses: 0 }), {
      total, rate: '—'
    })
  }
  assert.equal(executionStats(), null)
  assert.equal(executionStats({ ...counts, failed_analyses: undefined }), null)
  assert.equal(executionStats({ ...counts, total_analyses: 1 }), null)
})

test('仅完成任务可进入报告，其他状态进入对应编号的执行详情和回放', () => {
  const task_id = 'task-42'
  assert.deepEqual(recentTask({ task_id, status: 'completed' }).to, {
    name: 'ReportDetail', params: { id: task_id }
  })
  for (const status of ['pending', 'queued', 'running', 'processing', 'failed', 'cancelled', 'canceled']) {
    assert.deepEqual(recentTask({ task_id, status }).to, { name: 'AnalysisTaskDetail', params: { taskId: task_id } })
  }
  assert.equal(recentTask({ task_id, status: 'processing', current_step: 'saving' }).text, '保存中')
  assert.equal(recentTask({ task_id, status: 'failed', current_step: 'saving' }).text, '失败')
  assert.equal(recentTask({ task_id, status: 'canceled' }).text, '已取消')
  assert.equal(recentTask({ task_id: '', status: 'completed' }).to, null)
})
