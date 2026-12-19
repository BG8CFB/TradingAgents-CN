/**
 * 事件流 → Claude Code 式对话消息序列（纯函数，无 Vue/Pinia 依赖，可单测）。
 *
 * 消息类型：
 * - prompt    llm_request：messages_full=true 时携带完整 messages 原文；否则仅条数摘要
 * - thinking  thinking 事件（独立于 llm_response 的思考文本）
 * - assistant llm_response 的最终文本（markdown）
 * - tool      tool_call ↔ tool_result 配对（tool_use_id 优先，缺失按相邻顺序+工具名兜底）
 * - tool_group 连续同名 tool 消息折叠组（渲染层展开）
 * - user      用户消息（排队/已加入上下文/未送达，含本地乐观消息）
 * - boundary  系统边界（compact 等提示条）
 *
 * 降级契约（存量旧事件，新字段缺失）：
 * - llm_request 无 messages / messages_full → count 摘要行；无 count → 记录缺失
 * - llm_response 无 text/summary 字段 → 旧事件占位；text 为空串（纯工具轮）→ 不产生 assistant 消息
 * - 无 tool_use_id → 顺序+名配对（与旧 ProcessPanel 行为一致）
 */
import type { AgentEvent } from '@/api/analysis'

export interface PromptChatMessage {
  kind: 'prompt'
  id: string
  /** 完整消息原文（仅 agent 首轮 messages_full=true 时存在） */
  messages: Array<{ role: string; content: string }> | null
  /** 消息条数（messages_full=false 的后续轮次；旧事件可能缺失 → null） */
  messagesCount: number | null
  messagesFull: boolean
}

export interface ThinkingChatMessage {
  kind: 'thinking'
  id: string
  text: string
}

export interface AssistantChatMessage {
  kind: 'assistant'
  id: string
  text: string
  /** 旧事件无 text 字段：回放态显示"早于过程录制增强"占位 */
  missing: boolean
}

export interface ToolChatMessage {
  kind: 'tool'
  id: string
  name: string
  input: string
  output: string
  durationMs: number | null
  isError: boolean
  /** 仅接受批算的显式部分失败标记，全败优先。缺失或互相矛盾的计数成对留空。 */
  isPartial: boolean
  failedCount: number | null
  totalCount: number | null
  toolUseId: string | null
  hasResult: boolean
  /** submit_report 提交卡（P3 §5.2⑥）：专属「提交报告」卡渲染 */
  isSubmission: boolean
  /** 提交的报告正文（input.content；非提交卡为空串） */
  submissionContent: string
}

export interface ToolGroupChatMessage {
  kind: 'tool_group'
  id: string
  name: string
  items: ToolChatMessage[]
}

/** 用户消息投递状态：sending 待回执，queued 已入队未加入上下文，injected 已加入上下文，dropped 未送达 */
export type UserMessageStatus = 'sending' | 'queued' | 'injected' | 'dropped'

export interface UserChatMessage {
  kind: 'user'
  id: string
  text: string
  /** 本地乐观消息（未收到服务器回显） */
  local: boolean
  /** 投递状态；可选：旧调用方构造的消息缺省按历史用户消息展示 */
  status?: UserMessageStatus
  /** 未送达原因（仅 dropped 事件携带） */
  dropReason?: string
}

export interface BoundaryChatMessage {
  kind: 'boundary'
  id: string
  /** boundary 子类型：compact / info */
  subtype: string
  text: string
}

export type ChatMessage =
  | PromptChatMessage
  | ThinkingChatMessage
  | AssistantChatMessage
  | ToolChatMessage
  | ToolGroupChatMessage
  | UserChatMessage
  | BoundaryChatMessage

/** 连续同名工具折叠组的最少成员数（2 个起才折叠） */
const TOOL_GROUP_MIN = 2

/** 提交工具名（P3 submit_report 协议，专属卡渲染） */
const SUBMIT_TOOL_NAME = 'submit_report'

/** 解析 submit_report 提交参数：返回 [报告正文, 结构化参数文本] */
function parseSubmissionInput(p: Record<string, unknown>): { content: string; fields: string } {
  const raw = p.input ?? p.arguments ?? p.parameters
  if (raw !== null && typeof raw === 'object' && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>
    const content = typeof obj.content === 'string' ? obj.content : ''
    const fields = { ...obj }
    delete fields.content
    return { content, fields: truncateText(fields) }
  }
  return { content: '', fields: '' }
}

function payload(ev: AgentEvent): Record<string, unknown> {
  return ev.payload ?? {}
}

/** 截断超长文本用于折叠展示 */
export function truncateText(value: unknown, max = 800): string {
  let text: string
  if (typeof value === 'string') {
    text = value
  } else {
    try {
      text = JSON.stringify(value, null, 2)
    } catch {
      text = String(value)
    }
  }
  if (!text) return ''
  return text.length > max ? `${text.slice(0, max)}…(已截断)` : text
}

type ToolEventType = 'tool_call' | 'tool_result'

interface ToolFrame {
  scope: string
  name: string
  toolUseId: string | null
  payload: Record<string, unknown>
  index: number
  id: string
}

/** 批算状态来自事件元数据。事件输出已受服务端预算限制，保留末尾的失败项供展开核对。 */
function readToolResult(name: string, result?: ToolFrame) {
  const p = result?.payload ?? {}
  const output = p.output ?? p.result ?? ''
  const isError = p.is_error === true
  const isPartial = name === 'calc_batch' && !isError && p.partial === true
  const failed = p.failed_count
  const total = p.total_count
  const validCounts = isPartial && typeof failed === 'number' && typeof total === 'number'
    && Number.isSafeInteger(failed) && Number.isSafeInteger(total) && failed > 0 && failed < total
  return {
    hasResult: !!result,
    output: name === 'calc_batch' && typeof output === 'string' ? output : truncateText(output),
    durationMs: typeof p.duration_ms === 'number' ? p.duration_ms : null,
    isError,
    isPartial,
    failedCount: validCounts ? failed : null,
    totalCount: validCounts ? total : null,
  }
}

/**
 * 实时问答和分析回放共用的工具事件配对。逐帧更新传入的消息列表，允许结果先到。
 * scope 隔离任务和节点或问答轮次。只追踪尚未配对的帧，切换会话或结束轮次时清空。
 */
export function createToolEventTracker(mode: 'analysis' | 'chat') {
  const calls: ToolFrame[] = []
  const results: ToolFrame[] = []

  function apply(
    messages: Array<{ kind: string }>,
    type: ToolEventType,
    payload: Record<string, unknown>,
    id: string,
    scope: string,
  ) {
    const name = typeof payload.tool === 'string' ? payload.tool
      : typeof payload.name === 'string' ? payload.name : ''
    const toolUseId = typeof payload.tool_use_id === 'string' && payload.tool_use_id ? payload.tool_use_id : null
    const frame: ToolFrame = { scope, name, toolUseId, payload, index: messages.length, id }
    const isCall = type === 'tool_call'
    const waiting = isCall ? results : calls
    let index = toolUseId
      ? waiting.findIndex((item) => item.scope === scope && item.toolUseId === toolUseId)
      : -1
    if (index < 0) {
      // 两个明确且不同的调用 ID 不能靠同名兜底，否则并发批次的失败会串到另一张卡。
      index = waiting.findIndex((item) =>
        item.scope === scope && item.name === name && (!toolUseId || !item.toolUseId))
    }
    const paired = index >= 0 ? waiting.splice(index, 1)[0] : undefined
    const call = isCall ? frame : paired
    const result = isCall ? paired : frame
    const toolName = call?.name || result?.name || 'unknown_tool'
    const input = call?.payload ?? {}
    const isSubmission = mode === 'analysis' && toolName === SUBMIT_TOOL_NAME
    const submission = isSubmission ? parseSubmissionInput(input) : null
    const message: ToolChatMessage = {
      kind: 'tool',
      id: paired?.id ?? id,
      name: toolName,
      input: submission?.fields ?? truncateText(input.input ?? input.arguments ?? input.parameters ?? ''),
      toolUseId: toolUseId ?? paired?.toolUseId ?? null,
      isSubmission,
      submissionContent: submission?.content ?? '',
      ...readToolResult(toolName, result),
    }
    if (paired) {
      Object.assign(messages[paired.index], message)
    } else {
      messages.push(message)
      const pending = isCall ? calls : results
      // 沿用旧无 ID 事件顺序：分析按先调用先返回，问答按最近调用优先。
      if (mode === 'chat') pending.unshift(frame)
      else pending.push(frame)
    }
  }

  function clear() {
    calls.length = 0
    results.length = 0
  }

  return { apply, clear }
}

/** 从 system-reminder 包装中提取用户原文（服务器落库全文） */
export function extractUserText(raw: string): string {
  const m = raw.match(/while you were working:\s*([\s\S]*?)\s*\n\s*IMPORTANT:/)
  return m ? m[1].trim() : raw
}

/** compact 提示文案：事件真实字段 level/messages，token 收缩字段可选 */
function compactBoundaryText(p: Record<string, unknown>): string {
  const level = typeof p.level === 'string' ? p.level : ''
  const messages = typeof p.messages === 'number' ? p.messages : null
  const before = p.before_tokens ?? p.tokens_before
  const after = p.after_tokens ?? p.tokens_after
  let text = '上下文压缩'
  if (level) text += `（${level}）`
  if (typeof before === 'number' && typeof after === 'number') {
    text += ` ${before} → ${after} tokens`
  } else if (messages != null) {
    text += ` · ${messages} 条消息`
  }
  return text
}

/**
 * 由单个 agent 的事件流（seq 升序）构建消息序列。
 * tool_call/tool_result 配对：优先 tool_use_id；缺失时按"工具名 + 到达顺序"队列兜底。
 * 连续同名 tool 消息折叠为 tool_group。
 */
export function buildChatMessages(evs: AgentEvent[]): ChatMessage[] {
  const messages: ChatMessage[] = []
  const tools = createToolEventTracker('analysis')
  // 排队气泡只由同任务、同节点的最终事件替代，兼容旧版的本地临时事件。
  const messageKey = (ev: AgentEvent, id: string) => JSON.stringify([ev.task_id, ev.agent_key, id])
  const resolvedMessageIds = new Set<string>()
  for (const ev of evs) {
    if (ev.event_type !== 'user_message_injected' && ev.event_type !== 'user_message_dropped') continue
    const { message_id: id, local } = payload(ev)
    if (local !== true && typeof id === 'string' && id) resolvedMessageIds.add(messageKey(ev, id))
  }

  for (const ev of evs) {
    const p = payload(ev)
    switch (ev.event_type) {
      case 'llm_request': {
        const rawMsgs = Array.isArray(p.messages) ? p.messages : null
        const full = p.messages_full === true
        let msgs: PromptChatMessage['messages'] = null
        if (full && rawMsgs) {
          msgs = rawMsgs
            .filter((m): m is Record<string, unknown> => m !== null && typeof m === 'object')
            .map((m) => ({
              role: typeof m.role === 'string' ? m.role : 'unknown',
              content: typeof m.content === 'string' ? m.content : JSON.stringify(m.content ?? ''),
            }))
        }
        const count =
          typeof p.messages_count === 'number' ? p.messages_count
          : rawMsgs && rawMsgs.length > 0 ? rawMsgs.length
          : null
        messages.push({
          kind: 'prompt',
          id: `e${ev.seq}`,
          messages: msgs,
          messagesCount: full ? (msgs?.length ?? count) : count,
          messagesFull: full && msgs !== null,
        })
        break
      }
      case 'thinking': {
        const text = typeof p.text === 'string' ? p.text : ''
        if (text) messages.push({ kind: 'thinking', id: `e${ev.seq}`, text })
        break
      }
      case 'llm_response': {
        // 新事件 text 字段恒存在（runner 发射时带 text=resp.text()）；旧事件无 text/summary。
        // 纯工具轮 text 为空串属正常（本轮无正文，工具调用有自己的气泡），不产生 assistant 消息
        const text = typeof p.text === 'string' ? p.text : (typeof p.summary === 'string' ? p.summary : null)
        if (text === null) {
          // 旧事件降级：text/summary 字段均缺失 → 占位提示
          messages.push({ kind: 'assistant', id: `e${ev.seq}`, text: '', missing: true })
        } else if (text) {
          messages.push({ kind: 'assistant', id: `e${ev.seq}`, text, missing: false })
        }
        break
      }
      case 'user_message_queued': {
        const messageId = typeof p.message_id === 'string' ? p.message_id : ''
        if (messageId && resolvedMessageIds.has(messageKey(ev, messageId))) break
        const local = p.local === true
        const queued = p.queued === true
        const raw = typeof p.text === 'string' ? p.text : ''
        messages.push({
          kind: 'user',
          id: `e${ev.seq}`,
          text: raw || '(空消息)',
          local,
          status: local && !queued ? 'sending' : 'queued',
        })
        break
      }
      case 'user_message_injected': {
        const raw = typeof p.text === 'string' ? p.text : ''
        messages.push({
          kind: 'user',
          id: `e${ev.seq}`,
          text: raw ? extractUserText(raw) : '(空消息)',
          local: p.local === true,
          status: p.local === true ? 'sending' : 'injected',
        })
        break
      }
      case 'user_message_dropped': {
        const reason = typeof p.reason === 'string' ? p.reason.trim() : ''
        messages.push({
          kind: 'user',
          id: `e${ev.seq}`,
          text: '',
          local: p.local === true,
          status: 'dropped',
          dropReason: reason || '消息未送达',
        })
        break
      }
      case 'compact': {
        messages.push({
          kind: 'boundary',
          id: `e${ev.seq}`,
          subtype: 'compact',
          text: compactBoundaryText(p),
        })
        break
      }
      case 'tool_call':
      case 'tool_result': {
        tools.apply(messages, ev.event_type, p, `e${ev.seq}`, JSON.stringify([ev.task_id, ev.agent_key]))
        break
      }
      default:
        // agent_start / agent_end / report_ready 等非对话内容事件不进消息流
        break
    }
  }

  return groupConsecutiveTools(messages)
}

/** 连续同名 tool 消息折叠为 tool_group（≥TOOL_GROUP_MIN 个才折叠） */
function groupConsecutiveTools(messages: ChatMessage[]): ChatMessage[] {
  const out: ChatMessage[] = []
  let i = 0
  while (i < messages.length) {
    const msg = messages[i]
    if (msg.kind !== 'tool') {
      out.push(msg)
      i += 1
      continue
    }
    const isSameTool = (m: ChatMessage): m is ToolChatMessage => m.kind === 'tool' && m.name === msg.name
    let j = i
    while (j < messages.length && isSameTool(messages[j])) j += 1
    const run = messages.slice(i, j) as ToolChatMessage[]
    if (run.length >= TOOL_GROUP_MIN) {
      out.push({
        kind: 'tool_group',
        id: `${msg.id}~${run[run.length - 1].id}`,
        name: msg.name,
        items: run,
      })
    } else {
      out.push(...run)
    }
    i = j
  }
  return out
}
