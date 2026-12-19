import assert from 'node:assert/strict'
import test from 'node:test'
import type { AgentEvent } from '../src/api/analysis.ts'
import {
  buildChatMessages,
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
