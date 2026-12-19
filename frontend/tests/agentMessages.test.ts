import assert from 'node:assert/strict'
import test from 'node:test'
import { computed, reactive } from 'vue'
import type { AgentEvent } from '../src/api/analysis.ts'
import {
  buildChatMessages,
  createToolEventTracker,
  type ToolChatMessage,
  type UserChatMessage,
} from '../src/components/Analysis/ChatTimeline/buildChatMessages.ts'

function ev(
  seq: number,
  event_type: AgentEvent['event_type'],
  payload: Record<string, unknown>,
  agent_key = 'market',
): AgentEvent {
  return { task_id: 'task-1', seq, agent_key, event_type, payload }
}

function userMessages(events: AgentEvent[]): UserChatMessage[] {
  return buildChatMessages(events).filter((m): m is UserChatMessage => m.kind === 'user')
}

test('本地排队气泡区分发送中与已排队', () => {
  const users = userMessages([
    ev(1, 'user_message_queued', { message_id: 'm1', text: '稍等', local: true }),
    ev(2, 'user_message_queued', { message_id: 'm2', text: '补一句', local: true, queued: true }),
    ev(3, 'user_message_queued', { message_id: 'm3', text: '服务端回执' }),
  ])
  assert.deepEqual(users.map((m) => [m.text, m.local, m.status]), [
    ['稍等', true, 'sending'], ['补一句', true, 'queued'], ['服务端回执', false, 'queued'],
  ])
})

test('真实注入解包原文，旧无 ID 注入保持回放', () => {
  const wrapped = 'while you were working:\n  核对成交量\n\nIMPORTANT: 继续分析'
  const users = userMessages([
    ev(1, 'user_message_injected', { message_id: 'real', text: wrapped }),
    ev(2, 'user_message_injected', { text: '旧版无 ID 注入' }),
  ])
  assert.deepEqual(users.map((m) => [m.text, m.local, m.status]), [
    ['核对成交量', false, 'injected'], ['旧版无 ID 注入', false, 'injected'],
  ])
})

test('未投递事件只展示原因，不回显排队时原文', () => {
  const msgs = buildChatMessages([
    ev(1, 'user_message_queued', { message_id: 'drop', text: '不应回显的原文' }),
    ev(2, 'user_message_dropped', { message_id: 'drop', reason: '  任务已提交，消息未送达  ' }),
  ])
  const user = msgs.find((m): m is UserChatMessage => m.kind === 'user')
  assert.ok(user)
  assert.equal(user.status, 'dropped')
  assert.equal(user.text, '')
  assert.equal(user.dropReason, '任务已提交，消息未送达')
  assert.doesNotMatch(JSON.stringify(msgs), /不应回显的原文/)
})

test('交错事件按消息 ID 去重并保留未决排队', () => {
  const users = userMessages([
    ev(1, 'user_message_queued', { message_id: 'm1', text: '第一句' }),
    ev(2, 'user_message_queued', { message_id: 'm2', text: '第二句' }),
    ev(3, 'user_message_queued', { message_id: 'm3', text: '仍在排队' }),
    ev(4, 'user_message_injected', { message_id: 'm1', text: '第一句' }),
    ev(5, 'user_message_dropped', { message_id: 'm2', reason: '任务已结束' }),
  ])
  assert.deepEqual(users.map((m) => [m.text, m.status]), [
    ['仍在排队', 'queued'], ['第一句', 'injected'], ['', 'dropped'],
  ])
})

test('不同节点使用相同消息 ID 时不互相吞掉气泡', () => {
  const users = userMessages([
    ev(1, 'user_message_queued', { message_id: 'shared', text: '市场节点排队' }, 'market'),
    ev(2, 'user_message_injected', { message_id: 'shared', text: '技术节点已加入' }, 'technical'),
  ])
  assert.deepEqual(users.map((m) => [m.text, m.status]), [
    ['市场节点排队', 'queued'], ['技术节点已加入', 'injected'],
  ])
})

test('旧版 local:true 注入回执不得冒称已加入', () => {
  const [user] = userMessages([
    ev(1, 'user_message_injected', { text: '旧即时回执', local: true }),
  ])
  assert.ok(user)
  assert.equal(user.text, '旧即时回执')
  assert.equal(user.local, true)
  assert.equal(user.status, 'sending')
})

function toolMessages(events: AgentEvent[]): ToolChatMessage[] {
  return buildChatMessages(events).flatMap((message) => {
    if (message.kind === 'tool') return [message]
    return message.kind === 'tool_group' ? message.items : []
  })
}

// MACD 复核现场的单项错误。状态须由事件字段提供，文本仅供展开核查。
const failedLine = '[DEA_1027] 错误：样本不足（8 个 < window=9）'
const batch = { tool: 'calc_batch', tool_use_id: 'batch-1' }
const mixed = { ...batch, is_error: false, partial: true, failed_count: 1, total_count: 2 }

test('同轮同名批算按调用 ID 配对，保留全成功、部分失败、全败和原文', () => {
  const output = '[EMA_12] 249.5687\n' + ' '.repeat(810) + failedLine
  const messages = buildChatMessages([
    ev(1, 'tool_call', batch),
    ev(2, 'tool_call', { ...batch, tool_use_id: 'batch-2' }),
    ev(3, 'tool_call', { ...batch, tool_use_id: 'batch-3' }),
    ev(4, 'tool_result', { ...batch, tool_use_id: 'batch-2', is_error: false, failed_count: 0, total_count: 2 }),
    ev(5, 'tool_result', { ...batch, tool_use_id: 'batch-3', is_error: true, failed_count: 2, total_count: 2 }),
    ev(6, 'tool_result', { ...mixed, output }),
  ])
  const group = messages[0]
  assert.equal(group.kind, 'tool_group')
  assert.deepEqual(group.items.map((item) => [item.toolUseId, item.hasResult, item.isPartial, item.isError]), [
    ['batch-1', true, true, false], ['batch-2', true, false, false], ['batch-3', true, false, true],
  ])
  assert.equal(group.items[0].failedCount, 1)
  assert.equal(group.items[0].totalCount, 2)
  assert.equal(group.items[0].output, output)
})

test('混合标记与全败冲突时全败优先，旧回放和其他工具不从正文或计数猜测', () => {
  for (const [fields, isError] of [
    [{ ...mixed, is_error: true }, true],
    [{ ...mixed, partial: undefined }, false],
    [{ ...mixed, partial: 'true' }, false],
    [{ ...mixed, tool: 'moving_average' }, false],
    [{ name: 'calc_batch' }, false],
  ] as const) {
    const [tool] = toolMessages([ev(1, 'tool_result', { ...fields, output: failedLine })])
    assert.equal(tool.isPartial, false)
    assert.equal(tool.isError, isError)
    assert.equal(tool.output, failedLine)
  }
})

test('混合事件缺少可信的失败数或总数时仍显示部分失败，不展示矛盾计数', () => {
  for (const [failed_count, total_count] of [
    [undefined, 2], [1, undefined], [0, 3], [2, 2], [3, 2], [-1, 2], [1.5, 2], ['1', 2], [1, Infinity],
  ]) {
    const [tool] = toolMessages([ev(1, 'tool_result', { ...mixed, failed_count, total_count })])
    assert.equal(tool.hasResult, true)
    assert.equal(tool.isPartial, true)
    assert.equal(tool.failedCount, null)
    assert.equal(tool.totalCount, null)
  }
})

test('结果先到时不抢占其他调用，迟到的参数与结果只显示在同一张卡片', () => {
  const tools = toolMessages([
    ev(1, 'tool_call', { ...batch, tool_use_id: 'other', input: '另一批' }),
    ev(2, 'tool_result', { ...mixed, output: failedLine, duration_ms: 9 }),
    ev(3, 'tool_call', { ...batch, input: '本批' }),
    ev(4, 'tool_result', { ...batch, tool_use_id: 'other', output: '完成' }),
  ])
  assert.deepEqual(tools.map((item) => [item.input, item.output, item.isPartial, item.durationMs]), [
    ['另一批', '完成', false, null], ['本批', failedLine, true, 9],
  ])
})

test('实时问答复用响应式结果卡，轮次隔离且清空后不再配对旧帧', () => {
  const messages = reactive<ToolChatMessage[]>([])
  const tracker = createToolEventTracker('chat')
  const cards = computed(() => messages.map((m) => [m.id, m.input, m.hasResult, m.isPartial, m.failedCount]))
  tracker.apply(messages, 'tool_result', { ...mixed, output: failedLine }, 'r1', 'turn-1')
  assert.deepEqual(cards.value, [['r1', '', true, true, 1]])
  tracker.apply(messages, 'tool_call', { ...batch, input: '另一轮' }, 'c2', 'turn-2')
  tracker.apply(messages, 'tool_call', { ...batch, input: '迟到的参数' }, 'c1', 'turn-1')
  assert.deepEqual(cards.value, [
    ['r1', '迟到的参数', true, true, 1],
    ['c2', '另一轮', false, false, null],
  ])
  tracker.apply(messages, 'tool_result', { ...mixed, is_error: true }, 'r2', 'turn-2')
  assert.equal(messages[1].isError, true)
  assert.equal(messages[1].isPartial, false)
  assert.equal(messages[0].output, failedLine)
  tracker.apply(messages, 'tool_call', batch, 'c3', 'turn-3')
  tracker.clear()
  tracker.apply(messages, 'tool_result', mixed, 'r3', 'turn-3')
  assert.equal(messages.length, 4)
  assert.equal(messages[2].hasResult, false)
  assert.equal(messages[3].isPartial, true)
})

test('旧版无 ID 按同名先后顺序回放，提交报告仍独立展示正文与参数', () => {
  const tools = toolMessages([
    ev(1, 'tool_call', { name: 'calc_batch', arguments: '第一批' }),
    ev(2, 'tool_call', { name: 'calc_batch', parameters: '第二批' }),
    ev(3, 'tool_result', { name: 'calc_batch', result: failedLine }),
    ev(4, 'tool_result', { name: 'calc_batch', result: '第二批返回', is_error: true }),
    ev(5, 'tool_call', { tool: 'submit_report', input: { content: '报告原文', final_signal: 'Hold' } }),
    ev(6, 'tool_result', { tool: 'submit_report', partial: true, output: '已提交' }),
  ])
  assert.deepEqual(tools.map((t) => [t.output, t.isPartial, t.isError]), [
    [failedLine, false, false], ['第二批返回', false, true], ['已提交', false, false],
  ])
  assert.equal(tools[0].input, '第一批')
  assert.equal(tools[1].input, '第二批')
  assert.equal(tools[2].isSubmission, true)
  assert.equal(tools[2].submissionContent, '报告原文')
  assert.deepEqual(JSON.parse(tools[2].input), { final_signal: 'Hold' })
})

test('不同节点复用调用 ID 时不互相配对，结果缺少工具名时沿用调用名', () => {
  const tools = toolMessages([
    ev(1, 'tool_call', { ...batch, input: '市场' }),
    ev(2, 'tool_call', { ...batch, input: '技术' }, 'technical'),
    ev(3, 'tool_result', { ...mixed, tool: undefined, output: failedLine }),
    ev(4, 'tool_result', { ...batch, output: '已完成' }, 'technical'),
  ])
  assert.deepEqual(tools.map((t) => [t.input, t.output, t.isPartial]), [
    ['市场', failedLine, true], ['技术', '已完成', false],
  ])
})

test('早到的结果明确了批算工具名，迟到的无名调用不覆盖原状态', () => {
  const tools = toolMessages([
    ev(1, 'tool_result', { ...mixed, output: failedLine }),
    ev(2, 'tool_call', { tool_use_id: batch.tool_use_id, input: '参数' }),
  ])
  assert.equal(tools.length, 1)
  assert.equal(tools[0].name, 'calc_batch')
  assert.equal(tools[0].isPartial, true)
  assert.equal(tools[0].input, '参数')
})
