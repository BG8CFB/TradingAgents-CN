/** 单个节点的实时流式正文与思考残片 */
export interface StreamFragments {
  text: string
  thinking: string
}

/** 参与流式残片规则的帧（字段宽松，由拼接器校验） */
export interface StreamFrameLike {
  agent_key?: unknown
  event_type?: unknown
  seq?: unknown
  payload?: unknown
}

/** 帧应用后发生变化的残片字段；未包含的字段表示无变化 */
export interface StreamApplyResult {
  agentKey: string
  text?: string
  thinking?: string
}

interface AgentStreamState {
  text: string
  thinking: string
  textSeq: number
  thinkingSeq: number
}

const STREAM_EVENT_TYPES = new Set<string>([
  'text_delta',
  'thinking_delta',
  'llm_response',
  'thinking',
  'agent_end',
])

/** 创建对 __proto__ 等特殊 agent_key 安全的空记录 */
export function createFragmentRecord(): Record<string, string> {
  return Object.create(null) as Record<string, string>
}

function frameText(payload: unknown): string {
  if (payload === null || typeof payload !== 'object') return ''
  const value = (payload as Record<string, unknown>).text
  return value === undefined || value === null ? '' : String(value)
}

function isValidSeq(seq: unknown): seq is number {
  return typeof seq === 'number' && Number.isSafeInteger(seq) && seq >= 0
}

/**
 * 按节点与任务内全局递增 seq 拼接流式正文/思考。
 * 正文与思考各自维护游标：较新的终止帧清对应残片，旧帧不复活已清片段。
 */
export class AnalysisStreamAccumulator {
  private agents = new Map<string, AgentStreamState>()

  /** 应用一帧；非法序号、重复或过序帧返回 null */
  apply(frame: StreamFrameLike | null | undefined): StreamApplyResult | null {
    if (!frame || typeof frame !== 'object') return null
    const eventType = frame.event_type
    if (typeof eventType !== 'string' || !STREAM_EVENT_TYPES.has(eventType)) return null
    const agentKey = frame.agent_key
    if (typeof agentKey !== 'string' || agentKey.length === 0) return null
    const seq = frame.seq
    if (!isValidSeq(seq)) return null

    let state = this.agents.get(agentKey)
    if (!state) {
      state = { text: '', thinking: '', textSeq: -1, thinkingSeq: -1 }
      this.agents.set(agentKey, state)
    }

    if (eventType === 'text_delta') {
      if (seq <= state.textSeq) return null
      state.textSeq = seq
      const delta = frameText(frame.payload)
      if (!delta) return { agentKey }
      state.text += delta
      return { agentKey, text: state.text }
    }

    if (eventType === 'llm_response') {
      if (seq <= state.textSeq) return null
      state.textSeq = seq
      if (!state.text) return { agentKey }
      state.text = ''
      return { agentKey, text: '' }
    }

    if (eventType === 'thinking_delta') {
      if (seq <= state.thinkingSeq) return null
      state.thinkingSeq = seq
      const delta = frameText(frame.payload)
      if (!delta) return { agentKey }
      state.thinking += delta
      return { agentKey, thinking: state.thinking }
    }

    if (eventType === 'thinking') {
      if (seq <= state.thinkingSeq) return null
      state.thinkingSeq = seq
      if (!state.thinking) return { agentKey }
      state.thinking = ''
      return { agentKey, thinking: '' }
    }

    // agent_end：分别与两个通道比较，旧终止事件不清更晚一轮输出
    if (seq <= state.textSeq && seq <= state.thinkingSeq) return null
    const result: StreamApplyResult = { agentKey }
    if (seq > state.textSeq) {
      state.textSeq = seq
      if (state.text) {
        state.text = ''
        result.text = ''
      }
    }
    if (seq > state.thinkingSeq) {
      state.thinkingSeq = seq
      if (state.thinking) {
        state.thinking = ''
        result.thinking = ''
      }
    }
    return result
  }

  /** 读取节点当前残片（不存在的节点返回空串） */
  getFragments(agentKey: string): StreamFragments {
    const state = this.agents.get(agentKey)
    return state ? { text: state.text, thinking: state.thinking } : { text: '', thinking: '' }
  }

  /** 断线/停止：清空全部残片，保留各节点 seq 游标以拦截过期片段 */
  clearFragments(): void {
    for (const state of this.agents.values()) {
      state.text = ''
      state.thinking = ''
    }
  }

  /** 切换任务：清空残片与全部 seq 游标 */
  reset(): void {
    this.agents.clear()
  }
}
