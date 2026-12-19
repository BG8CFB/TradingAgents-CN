import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { analysisApi, type AgentEvent } from '@/api/analysis'
import { useAuthStore } from '@/stores/auth'
import { AnalysisStreamAccumulator, createFragmentRecord } from '@/stores/analysisStream'
import { buildChatMessages, type ChatMessage } from '@/components/Analysis/ChatTimeline/buildChatMessages'
import { applyReportEvent, type ReportEntry } from '@/utils/analysisIntegrity'

export { buildChatMessages }
export type { ChatMessage }

/** 实时报告条目（report_ready / report_failed 归并结果，按首次到达序） */
export type AgentReport = ReportEntry

/** 计数式实时进度（来自 agent_event 流中的 progress 事件，完成驱动） */
export interface ProgressInfo {
  completed: number
  total: number
  percent: number
  stepText: string
}

/** agent 执行状态 */
export type AgentRunStatus = 'running' | 'completed'

/** sendAgentMessage 的回执：ok 只表示消息已成功入队 */
export interface AgentMessageReceipt {
  ok: boolean
  reason?: string
  runningAgents?: string[]
}

/** 等待回执的在途用户消息 */
interface PendingUserMessage {
  messageId: string
  agentKey: string
  resolve: (receipt: AgentMessageReceipt) => void
  timer: ReturnType<typeof setTimeout>
}

/** 面板整体模式 */
export type ProcessMode = 'idle' | 'live' | 'replay'

/** WS 下行消息（宽松解析） */
interface TaskWSMessage {
  type: string
  task_id?: string
  seq?: number
  ts?: number | string
  phase?: string
  agent_key?: string
  event_type?: string
  payload?: Record<string, unknown>
  reason?: string
  running_agents?: string[]
  message_id?: string
  [key: string]: unknown
}

/** 本地乐观添加的用户消息 seq 固定为负数，避免与服务器 seq 冲突 */
let localSeq = -1
/** 用户消息关联 ID 的单调序号：与时间戳组合生成 1-64 位 ASCII 字母/数字/下划线/短横线 ID */
let messageIdSeq = 0
/** 等待入队回执的超时时间 */
const MESSAGE_RECEIPT_TIMEOUT_MS = 30000

function createMessageId(): string {
  messageIdSeq = (messageIdSeq + 1) % 1_000_000
  return `um_${Date.now().toString(36)}_${messageIdSeq.toString(36)}`
}

export const useAnalysisProcessStore = defineStore('analysisProcess', () => {
  // ── state ──
  const taskId = ref('')
  const mode = ref<ProcessMode>('idle')
  const connected = ref(false)
  const events = ref<AgentEvent[]>([])
  const agentOrder = ref<string[]>([])
  const agentStatus = ref<Record<string, AgentRunStatus>>({})
  /** agent_key → 是否显式声明可接收用户消息（仅 agent_start payload.accepts_messages === true 开启） */
  const agentAcceptsMessages = ref<Record<string, boolean>>({})
  const lastError = ref('')
  const loadingReplay = ref(false)
  /** 计数式实时进度（WS progress 事件驱动；5s 轮询值在 TaskDetail 侧兜底） */
  const progressInfo = ref<ProgressInfo | null>(null)
  /** report_ready / report_failed 归并后的实时报告（按首次到达序） */
  const reports = ref<AgentReport[]>([])

  // ── 渲染窗口 state ──
  /** 渲染窗口大小：store.events 全量保存，每个 agent 各取最近 RENDER_WINDOW 条（per-agent 窗口，
   * 避免全局窗口把事件少的 agent 历史整段切掉） */
  const RENDER_WINDOW = 500
  /** agent_key → 实时流式文本（按节点与递增 seq 累积，收到较新的 llm_response 清空） */
  const streamingText = ref<Record<string, string>>(createFragmentRecord())
  /** agent_key → 实时流式思考（按节点与递增 seq 累积，收到较新的 thinking 清空） */
  const streamingThinking = ref<Record<string, string>>(createFragmentRecord())
  /** 流式残片游标与拼接状态：断线清内容，任务重置清游标 */
  const streamAccumulator = new AnalysisStreamAccumulator()
  /** 是否还有更早的事件可加载（loadEarlier 向前分页拉取） */
  const hasMoreEarlier = ref(false)
  /**
   * 乐观用户消息（seq<0）单独存放，不混入 events：
   * 避免被渲染窗口 slice 切掉；visibleEvents 计算时合并到窗口尾部。
   * 收到服务器 user_message_injected 真实回显后移除对应乐观消息。
   */
  const pendingMessages = ref<AgentEvent[]>([])
  /** 已入库事件去重键（`agent_key:seq`），重连重放时 O(1) 判重 */
  const seenEventKeys = new Set<string>()

  // ── WS 内部状态 ──
  let ws: WebSocket | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectAttempts = 0
  const maxReconnectAttempts = 10
  let intentionalClose = false
  /** 等待回执的在途消息，按 message_id 精确关联；旧版无 ID 回执按 agent_key 回退 */
  const pendingUserMessages = new Map<string, PendingUserMessage>()
  // 区分旧页面的异步回填，节点状态只听最新一条生命周期事件。
  let viewVersion = 0
  const latestLifecycleSeq = new Map<string, number>()
  /** 最后一次由 REST 响应确认的持久事件游标；不采纳内存事件最大序或流式序号 */
  let restCursor = 0
  /** loadLatestAndConnect 首拉在途：握手追补等首拉确认游标后再执行，避免并发重复拉取 */
  let initialFetchPending = false
  // 一次只允许一组增量请求。首拉或补页期间重连时，合并为下一次追补。
  let catchUpRunning = false
  let catchUpQueued = false

  // ── getters ──
  /** agent_key → 显示名（来自 agent_start 事件的 payload.name，缺省用 key） */
  const agentLabels = ref<Record<string, string>>({})

  /** 按执行顺序聚合的 agent 列表 */
  const agents = computed(() =>
    agentOrder.value.map(key => ({
      key,
      label: agentLabels.value[key] ?? key,
      status: agentStatus.value[key] ?? 'running',
      events: events.value.filter(e => e.agent_key === key),
    })),
  )

  /** 是否有任一 agent 还在运行 */
  const anyRunning = computed(() =>
    agentOrder.value.some(key => (agentStatus.value[key] ?? 'running') === 'running'),
  )

  /**
   * per-agent 渲染窗口：每个 agent 各取最近 RENDER_WINDOW 条（events 已按 seq 升序）；
   * 乐观消息（pendingMessages，seq<0）不参与窗口裁剪，合并到对应 agent 窗口尾部。
   */
  const visibleEventsByAgent = computed(() => {
    const byAgent = new Map<string, AgentEvent[]>()
    for (const ev of events.value) {
      const list = byAgent.get(ev.agent_key)
      if (list) list.push(ev)
      else byAgent.set(ev.agent_key, [ev])
    }
    const windowed = new Map<string, AgentEvent[]>()
    for (const [key, list] of byAgent) {
      const cut = list.length > RENDER_WINDOW ? list.slice(list.length - RENDER_WINDOW) : list
      windowed.set(key, cut)
    }
    for (const p of pendingMessages.value) {
      const list = windowed.get(p.agent_key) ?? []
      list.push(p)
      windowed.set(p.agent_key, list)
    }
    return windowed
  })

  /** 是否还有更早的事件可加载（per-agent 判断：全局游标未拉完，或该 agent 自身窗口被裁剪） */
  function hasMoreEarlierFor(agentKey: string): boolean {
    if (hasMoreEarlier.value) return true
    const list = visibleEventsByAgent.value.get(agentKey)
    return !!list && list.length >= RENDER_WINDOW
  }

  /** 各 agent 对话消息序列（事件流 → ChatMessage[]，纯函数 buildChatMessages 的 computed 缓存） */
  const chatTimelines = computed(() => {
    const map = new Map<string, ChatMessage[]>()
    for (const [key, evs] of visibleEventsByAgent.value) map.set(key, buildChatMessages(evs))
    return map
  })

  // ── 内部工具 ──
  function ensureAgent(key: string) {
    if (!agentOrder.value.includes(key)) {
      agentOrder.value.push(key)
      agentStatus.value[key] = 'running'
    }
  }

  /** 二分插入：events 全部为服务器事件（seq>=0）且按 seq 升序，避免每次整体 sort 的 O(n log n) */
  function insertEvent(ev: AgentEvent) {
    if (ev.seq >= 0) {
      const key = `${ev.agent_key}:${ev.seq}`
      if (seenEventKeys.has(key)) return
      seenEventKeys.add(key)
    }
    const evs = events.value
    let lo = 0
    let hi = evs.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (evs[mid].seq <= ev.seq) lo = mid + 1
      else hi = mid
    }
    evs.splice(lo, 0, ev)
  }

  /** 批量插入（loadReplay / loadEarlier）：Set 判重后整批 concat 一次排序，代替逐条二分 splice */
  function insertEvents(batch: AgentEvent[]) {
    if (batch.length === 0) return
    const fresh = batch.filter(ev => {
      if (ev.seq < 0) return true
      const key = `${ev.agent_key}:${ev.seq}`
      if (seenEventKeys.has(key)) return false
      seenEventKeys.add(key)
      return true
    })
    if (fresh.length === 0) return
    events.value = [...events.value, ...fresh].sort((a, b) => a.seq - b.seq)
  }

  /** 按 message_id 移除本地乐观消息 */
  function removeLocalPending(messageId: string) {
    const idx = pendingMessages.value.findIndex(p =>
      (p.payload as Record<string, unknown> | undefined)?.message_id === messageId,
    )
    if (idx >= 0) pendingMessages.value.splice(idx, 1)
  }

  /** 将本地乐观消息标记为已入队（queued: true） */
  function markLocalQueued(messageId: string) {
    const item = pendingMessages.value.find(p =>
      (p.payload as Record<string, unknown> | undefined)?.message_id === messageId,
    )
    if (!item) return
    const payload = (item.payload ?? {}) as Record<string, unknown>
    item.payload = { ...payload, queued: true }
  }

  /** 取出指定 message_id 的在途请求并清理其独立定时器 */
  function takePendingUserMessage(messageId: string): PendingUserMessage | undefined {
    const pending = pendingUserMessages.get(messageId)
    if (!pending) return undefined
    pendingUserMessages.delete(messageId)
    clearTimeout(pending.timer)
    return pending
  }

  /** 旧版回执无 ID：只匹配同一 agent 的最早一条在途请求 */
  function takePendingUserMessageByAgent(agentKey: string): PendingUserMessage | undefined {
    for (const pending of pendingUserMessages.values()) {
      if (pending.agentKey !== agentKey) continue
      return takePendingUserMessage(pending.messageId)
    }
    return undefined
  }

  /** 清理全部在途消息、独立定时器与本地乐观条目 */
  function clearPendingUserMessages(reason: string) {
    const entries = Array.from(pendingUserMessages.values())
    pendingUserMessages.clear()
    for (const pending of entries) {
      clearTimeout(pending.timer)
      pending.resolve({ ok: false, reason })
    }
    pendingMessages.value = []
  }

  function isForeignTaskMessage(msg: TaskWSMessage): boolean {
    return typeof msg.task_id === 'string' && !!msg.task_id && !!taskId.value && msg.task_id !== taskId.value
  }

  /** 将流式帧交给拼接器并同步当前节点的正文/思考残片 */
  function applyStreamFrame(agentKey: string, eventType: string, seq: number, payload?: Record<string, unknown>) {
    const result = streamAccumulator.apply({ agent_key: agentKey, event_type: eventType, seq, payload })
    if (!result) return
    if (result.text !== undefined) {
      if (result.text) streamingText.value[result.agentKey] = result.text
      else delete streamingText.value[result.agentKey]
    }
    if (result.thinking !== undefined) {
      if (result.thinking) streamingThinking.value[result.agentKey] = result.thinking
      else delete streamingThinking.value[result.agentKey]
    }
  }

  /** 断线/停止时清空流式正文与思考，保留 seq 游标防止旧片段复活 */
  function clearStreamFragments() {
    streamAccumulator.clearFragments()
    streamingText.value = createFragmentRecord()
    streamingThinking.value = createFragmentRecord()
  }

  /**
   * 应用一条 agent 事件的副作用（状态/标签/乐观消息回执清理）。
   * 历史记录已批量插入，不能证明当前连接对应的服务仍有投递入口。
   */
  function applyAgentEvent(ev: AgentEvent, source: 'stream' | 'history' | 'snapshot' = 'stream') {
    // progress 事件只更新 progressInfo，不建 agent tab（防御：正常路径已在 handleWSMessage 提前返回）
    if (ev.event_type === 'progress') return
    const isLifecycle = ev.event_type === 'agent_start' || ev.event_type === 'agent_end'
    if (isLifecycle) {
      // 生命周期事件只接受本任务的有效持久 seq；乱序/重复由 latestLifecycleSeq 拦截
      if (!Number.isSafeInteger(ev.seq) || ev.seq < 0 || !ev.agent_key || ev.task_id !== taskId.value) return
    }
    applyStreamFrame(ev.agent_key, ev.event_type, ev.seq, ev.payload)
    ensureAgent(ev.agent_key)
    if (source === 'stream') insertEvent(ev)
    if (isLifecycle) {
      const last = latestLifecycleSeq.get(ev.agent_key) ?? -1
      if (ev.seq < last) return
      // 重连至同一运行节点时，快照沿用原始开始序号。只准服务端实时状态恢复发送能力。
      if (ev.seq === last && (source === 'history' || agentStatus.value[ev.agent_key] === 'completed')) return
      latestLifecycleSeq.set(ev.agent_key, ev.seq)
      const payload = (ev.payload ?? {}) as Record<string, unknown>
      const name = payload.name
      if (typeof name === 'string' && name) agentLabels.value[ev.agent_key] = name
    }
    if (ev.event_type === 'agent_end') {
      agentStatus.value[ev.agent_key] = 'completed'
      agentAcceptsMessages.value[ev.agent_key] = false
    } else if (ev.event_type === 'agent_start') {
      // 重连回放场景下 agent 可能重新开始
      agentStatus.value[ev.agent_key] = 'running'
      const payload = (ev.payload ?? {}) as Record<string, unknown>
      // 仅显式声明可收时才开放；未携带能力标记的旧任务回放保持只读
      agentAcceptsMessages.value[ev.agent_key] = source !== 'history' && payload.accepts_messages === true
    } else if (ev.event_type === 'user_message_injected' || ev.event_type === 'user_message_dropped') {
      const payload = (ev.payload ?? {}) as Record<string, unknown>
      const messageId = typeof payload.message_id === 'string' ? payload.message_id : ''
      // 无 ID 的旧事件只匹配同一节点的完整回显，避免短文本误命中另一条留言。
      const idx = pendingMessages.value.findIndex(p => {
        if (p.agent_key !== ev.agent_key) return false
        if (messageId) return p.payload?.message_id === messageId
        return ev.event_type === 'user_message_injected' && p.payload?.text === payload.text
      })
      if (idx >= 0) {
        const [local] = pendingMessages.value.splice(idx, 1)
        const pending = takePendingUserMessage(String(local.payload?.message_id ?? ''))
        pending?.resolve(ev.event_type === 'user_message_dropped'
          ? { ok: false, reason: String(payload.reason || '消息未送达') }
          : { ok: true })
      }
    } else if (ev.event_type === 'report_ready' || ev.event_type === 'report_failed') {
      // 报告事件归并：同 report_key 按序号接受最新（WS 实时、断线回放、完整回放共用此路径）
      reports.value = applyReportEvent(reports.value, {
        event_type: ev.event_type,
        agent_key: ev.agent_key,
        seq: ev.seq,
        payload: (ev.payload ?? {}) as Record<string, unknown>,
      })
    }
  }

  /** 应用握手附带的生命周期快照：只更新节点状态/名称，不入事件列表、不改翻页锚点 */
  function applyLifecycleSnapshot(rawLifecycle: unknown) {
    if (!Array.isArray(rawLifecycle)) return
    for (const raw of rawLifecycle) {
      if (raw === null || typeof raw !== 'object') continue
      const item = raw as AgentEvent
      if (item.event_type !== 'agent_start' && item.event_type !== 'agent_end') continue
      if (typeof item.agent_key !== 'string' || item.task_id !== taskId.value) continue
      applyAgentEvent(item, 'snapshot')
    }
  }

  /** 取一批事件中的最大有效 seq；空批次返回 fallback */
  function maxEventSeq(list: AgentEvent[], fallback = 0): number {
    let maxSeq = fallback
    for (const ev of list) {
      const seq = ev.seq
      if (typeof seq === 'number' && Number.isFinite(seq) && seq > maxSeq) maxSeq = seq
    }
    return maxSeq
  }

  /** 应用一页 REST 事件：先按去重入库，再按返回顺序应用副作用 */
  function applyRestEvents(list: AgentEvent[]) {
    if (list.length === 0) return
    insertEvents(list)
    for (const ev of list) applyAgentEvent(ev, 'history')
  }

  /** 安排握手后的持久事件追补：首拉在途则延后；同连接已有追补在途则合并，不并发分页 */
  function requestCatchUp() {
    if (!connected.value || !taskId.value || mode.value !== 'live') return
    if (initialFetchPending || catchUpRunning) {
      catchUpQueued = true
      return
    }
    catchUpQueued = false
    void catchUpFromRestCursor(taskId.value, viewVersion)
  }

  /**
   * 从最后 REST 已确认游标起按 after_seq 逐页追补（每页 500，直到不足一页）。
   * 只推进 REST 确认的游标；失败、断连、无进展或视图切换均终止，不阻塞 WS 消息处理。
   */
  async function catchUpFromRestCursor(targetTaskId: string, version: number) {
    catchUpRunning = true
    try {
      while (version === viewVersion && taskId.value === targetTaskId) {
        const res = await analysisApi.getTaskEvents(targetTaskId, { after_seq: restCursor, limit: 500 })
        if (version !== viewVersion || taskId.value !== targetTaskId) return
        const list: AgentEvent[] = res?.data ?? []
        const pageMax = maxEventSeq(list, -1)
        applyRestEvents(list)
        // 空页、重复页或游标未前进时立即终止，避免分页死循环
        if (list.length === 0 || pageMax <= restCursor) break
        restCursor = pageMax
        if (list.length < 500 || !connected.value) break
      }
    } catch (error) {
      if (version !== viewVersion || taskId.value !== targetTaskId) return
      console.error('[AnalysisProcess] 追补历史事件失败:', error)
      lastError.value = '加载历史事件失败'
    } finally {
      if (version === viewVersion) {
        catchUpRunning = false
        if (catchUpQueued) {
          catchUpQueued = false
          requestCatchUp()
        }
      }
    }
  }

  function handleWSMessage(raw: unknown) {
    if (raw === null || typeof raw !== 'object') return
    const msg = raw as TaskWSMessage
    if (isForeignTaskMessage(msg)) return
    switch (msg.type) {
      case 'connection_established':
        connected.value = true
        applyLifecycleSnapshot(msg.lifecycle)
        requestCatchUp()
        break
      case 'agent_event': {
        if (!msg.agent_key || typeof msg.seq !== 'number') return
        // 流式增量不落库也不入 events，只按节点与递增 seq 拼接供实时渲染
        if (msg.event_type === 'text_delta' || msg.event_type === 'thinking_delta') {
          applyStreamFrame(msg.agent_key, msg.event_type, msg.seq, msg.payload)
          return
        }
        // status 阶段提示（如"正在生成最终交易信号..."）：只更新进度文案，
        // 不入 events、不建 agent tab
        if (msg.event_type === 'status') {
          const text = String((msg.payload as Record<string, unknown> | undefined)?.text ?? '')
          if (text && progressInfo.value) progressInfo.value = { ...progressInfo.value, stepText: text }
          return
        }
        // 计数式进度（完成驱动）：只更新 progressInfo，不入 events、不建 agent tab
        if (msg.event_type === 'progress') {
          const p = (msg.payload ?? {}) as Record<string, unknown>
          const percent = Number(p.percent ?? 0)
          progressInfo.value = {
            completed: Number(p.completed ?? 0),
            total: Number(p.total ?? 0),
            // 单调保护：乱序回退不下降
            percent: Math.max(progressInfo.value?.percent ?? 0, percent),
            stepText: typeof p.step_text === 'string' ? p.step_text : '',
          }
          return
        }
        const frame: AgentEvent = {
          task_id: typeof msg.task_id === 'string' ? msg.task_id : taskId.value,
          seq: msg.seq,
          ts: msg.ts,
          phase: typeof msg.phase === 'string' ? msg.phase : undefined,
          agent_key: msg.agent_key,
          event_type: msg.event_type ?? '',
          payload: msg.payload,
        }
        if (msg.pending_replay === true) {
          // 握手补发的是历史帧，不能开启投递入口；流式残片仍按 seq 新旧规则处理。
          applyRestEvents([frame])
          return
        }
        applyAgentEvent(frame)
        break
      }
      case 'user_message_queued':
      case 'user_message_injected': // 兼容旧版即时回执，仍只视作已入队
      case 'user_message_rejected': {
        const messageId = typeof msg.message_id === 'string' ? msg.message_id : ''
        const pending = messageId
          ? takePendingUserMessage(messageId)
          : (msg.agent_key ? takePendingUserMessageByAgent(msg.agent_key) : undefined)
        if (!pending) break
        if (msg.type === 'user_message_rejected') {
          removeLocalPending(pending.messageId)
          pending.resolve({
            ok: false,
            reason: typeof msg.reason === 'string' ? msg.reason : '消息被拒绝',
            runningAgents: Array.isArray(msg.running_agents) ? msg.running_agents : [],
          })
        } else {
          markLocalQueued(pending.messageId)
          pending.resolve({ ok: true })
        }
        break
      }
      case 'progress_update':
        // 原有进度消息，忽略
        break
      default:
        break
    }
  }

  function clearReconnectTimer() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  function connectWS() {
    if (!taskId.value) return
    const authStore = useAuthStore()
    const token = authStore.token || localStorage.getItem('auth-token') || ''
    if (!token) {
      lastError.value = '未找到认证 token，无法连接分析过程'
      return
    }

    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${wsProtocol}//${window.location.host}/api/analysis/ws/task/${taskId.value}`
    try {
      // 优先通过 Sec-WebSocket-Protocol 子协议传递 token；失败时回退 ?token=
      ws = new WebSocket(wsUrl, ['bearer', token])
    } catch {
      ws = new WebSocket(`${wsUrl}?token=${encodeURIComponent(token)}`)
    }

    const socket = ws
    socket.onopen = () => {
      if (ws !== socket) return
      // 收到服务端握手后再开放发送，由握手快照恢复节点状态。
      reconnectAttempts = 0
    }
    socket.onmessage = (event) => {
      if (ws !== socket) return
      try {
        handleWSMessage(JSON.parse(event.data))
      } catch (error) {
        console.error('[AnalysisProcess] 解析消息失败:', error)
      }
    }
    socket.onerror = () => {
      if (ws !== socket) return
      connected.value = false
    }
    socket.onclose = () => {
      if (ws !== socket) return
      connected.value = false
      ws = null
      // 断线后旧视图的发送能力失效；重连只由新快照与后续事件重新确认
      agentAcceptsMessages.value = {}
      clearPendingUserMessages('连接已断开')
      clearStreamFragments()
      if (intentionalClose || mode.value !== 'live') return
      // 指数退避重连，最多 10 次
      if (reconnectAttempts < maxReconnectAttempts) {
        const delay = Math.min(1000 * Math.pow(2, reconnectAttempts), 30000)
        reconnectAttempts += 1
        reconnectTimer = setTimeout(() => connectWS(), delay)
      } else {
        lastError.value = '连接已断开且重连失败，请刷新或稍后重试'
      }
    }
  }

  // ── actions ──

  /** 连接任务 WS，实时跟踪分析过程 */
  function start(id: string) {
    stop()
    reset()
    taskId.value = id
    mode.value = 'live'
    intentionalClose = false
    reconnectAttempts = 0
    connectWS()
  }

  /** 断开 WS 并停止跟踪（保留已收到的事件供查看） */
  function stop() {
    viewVersion++
    loadingReplay.value = false
    intentionalClose = true
    clearReconnectTimer()
    reconnectAttempts = 0
    if (ws) {
      try { ws.close() } catch { /* 忽略关闭错误 */ }
      ws = null
    }
    connected.value = false
    // 掉线：清理全部独立定时器、在途请求与本地乐观条目
    clearPendingUserMessages('连接已断开')
    clearStreamFragments()
    if (mode.value === 'live') mode.value = 'idle'
  }

  /** 向正在运行且显式可收的 agent 发送用户消息（ok 仅表示已入队） */
  function sendAgentMessage(agentKey: string, text: string): Promise<AgentMessageReceipt> {
    const trimmed = text.trim()
    if (!trimmed) {
      return Promise.resolve({ ok: false, reason: '消息不能为空' })
    }
    if (!connected.value || !ws || ws.readyState !== WebSocket.OPEN) {
      return Promise.resolve({ ok: false, reason: '连接未就绪，无法发送消息' })
    }
    if ((agentStatus.value[agentKey] ?? 'running') !== 'running') {
      return Promise.resolve({ ok: false, reason: '该智能体已完成，无法接收消息' })
    }
    if (agentAcceptsMessages.value[agentKey] !== true) {
      return Promise.resolve({ ok: false, reason: '该智能体当前不接收消息' })
    }
    const socket = ws
    return new Promise<AgentMessageReceipt>((resolve) => {
      const messageId = createMessageId()
      // 本地乐观添加排队消息：存 pendingMessages（seq<0），收到回执置 queued，真实注入/丢弃事件到达后移除
      localSeq -= 1
      pendingMessages.value.push({
        task_id: taskId.value,
        seq: localSeq,
        ts: new Date().toISOString(),
        agent_key: agentKey,
        event_type: 'user_message_queued',
        payload: { message_id: messageId, text: trimmed, local: true, queued: false },
      })
      // 每条消息独立计时；定时器只结算自己的 message_id，避免旧的计时器污染新请求
      const timer = setTimeout(() => {
        const pending = pendingUserMessages.get(messageId)
        if (!pending) return
        pendingUserMessages.delete(messageId)
        removeLocalPending(messageId)
        pending.resolve({ ok: false, reason: '等待回执超时' })
      }, MESSAGE_RECEIPT_TIMEOUT_MS)
      pendingUserMessages.set(messageId, { messageId, agentKey, resolve, timer })
      try {
        socket.send(JSON.stringify({ type: 'user_message', agent_key: agentKey, text: trimmed, message_id: messageId }))
      } catch {
        const pending = pendingUserMessages.get(messageId)
        if (pending) {
          pendingUserMessages.delete(messageId)
          clearTimeout(pending.timer)
        }
        removeLocalPending(messageId)
        resolve({ ok: false, reason: '消息发送失败' })
      }
    })
  }

  /** 回放模式：从 HTTP 拉取全量事件填充（不连 WS） */
  async function loadReplay(id: string) {
    stop()
    reset()
    const version = viewVersion
    taskId.value = id
    mode.value = 'replay'
    loadingReplay.value = true
    lastError.value = ''
    let afterSeq: number | undefined
    try {
      // 分页拉全量：先整批收集，再一次 insertEvents 排序入库（避免逐条插入的重复 splice）
      const all: AgentEvent[] = []
      // eslint-disable-next-line no-constant-condition
      while (true) {
        const res = await analysisApi.getTaskEvents(id, { after_seq: afterSeq, limit: 500 })
        if (version !== viewVersion) return
        const list: AgentEvent[] = res?.data ?? []
        all.push(...list)
        if (list.length < 500) break
        afterSeq = list[list.length - 1].seq
      }
      insertEvents(all)
      for (const ev of all) applyAgentEvent(ev, 'history')
      // 回放时所有 agent 均已结束
      for (const key of agentOrder.value) agentStatus.value[key] = 'completed'
      agentAcceptsMessages.value = {}
      // 回放拉全量：总数超出渲染窗口即可"加载更早"
      hasMoreEarlier.value = events.value.length > RENDER_WINDOW
    } catch (error) {
      if (version !== viewVersion) return
      console.error('[AnalysisProcess] 加载回放事件失败:', error)
      lastError.value = '加载分析过程失败'
    } finally {
      if (version === viewVersion) loadingReplay.value = false
    }
  }

  /**
   * 详情页 running 主入口：先连 WS 再 desc 首拉回填历史。
   * 顺序约束：start() 内部会 stop()+reset() 清空 events，因此回放填充必须放在 start() 之后；
   * WS 与回填并发到达时由 insertEvent/insertEvents 的 seenEventKeys 去重无缝拼接。
   */
  async function loadLatestAndConnect(id: string) {
    lastError.value = '' // 必须在 start() 之前清空：start 连接失败会写入 WS 错误，不能被覆盖
    start(id) // 连 WS（此后 WS 增量事件正常进入）
    const version = viewVersion
    // 首拉在途期间握手到达时，等 REST 确认游标后再追补，避免与首拉并发重复拉取
    initialFetchPending = true
    loadingReplay.value = true
    try {
      // desc 首拉最近 500 条，reverse 为升序后入库（副作用需按时间正序应用）
      const res = await analysisApi.getTaskEvents(id, { order: 'desc', limit: 500 })
      if (version !== viewVersion) return
      const list: AgentEvent[] = res?.data ?? []
      applyRestEvents(list.slice().reverse())
      hasMoreEarlier.value = list.length >= 500
      // 只用持久化页面确定起点，后续补页由握手触发。WS 流式片段的 seq 可能更大。
      restCursor = maxEventSeq(list)
    } catch (error) {
      if (version !== viewVersion) return
      console.error('[AnalysisProcess] 加载最新事件失败:', error)
      lastError.value = '加载历史事件失败'
    } finally {
      if (version === viewVersion) {
        initialFetchPending = false
        loadingReplay.value = false
        if (catchUpQueued) requestCatchUp()
      }
    }
  }

  /** 加载更早的事件：以当前 events 最小 seq 为锚，向前分页拉取（desc → reverse 升序） */
  async function loadEarlier() {
    const evs = events.value
    const version = viewVersion
    if (!taskId.value || evs.length === 0) {
      hasMoreEarlier.value = false
      return
    }
    try {
      const res = await analysisApi.getTaskEvents(taskId.value, {
        order: 'desc',
        before_seq: evs[0].seq,
        limit: 500,
      })
      if (version !== viewVersion) return
      const list: AgentEvent[] = res?.data ?? []
      applyRestEvents(list.slice().reverse())
      if (list.length < 500) hasMoreEarlier.value = false
    } catch (error) {
      if (version !== viewVersion) return
      console.error('[AnalysisProcess] 加载更早事件失败:', error)
      lastError.value = '加载更早事件失败'
    }
  }

  /** 重置全部状态 */
  function reset() {
    viewVersion++
    loadingReplay.value = false
    latestLifecycleSeq.clear()
    restCursor = 0
    initialFetchPending = false
    catchUpRunning = false
    catchUpQueued = false
    taskId.value = ''
    mode.value = 'idle'
    connected.value = false
    events.value = []
    agentOrder.value = []
    agentStatus.value = {}
    agentAcceptsMessages.value = {}
    agentLabels.value = {}
    lastError.value = ''
    localSeq = -1
    streamAccumulator.reset()
    streamingText.value = createFragmentRecord()
    streamingThinking.value = createFragmentRecord()
    hasMoreEarlier.value = false
    clearPendingUserMessages('任务已重置')
    reports.value = []
    progressInfo.value = null
    seenEventKeys.clear()
  }

  return {
    taskId,
    mode,
    connected,
    events,
    agentOrder,
    agentStatus,
    agentAcceptsMessages,
    agentLabels,
    lastError,
    loadingReplay,
    streamingText,
    streamingThinking,
    hasMoreEarlier,
    pendingMessages,
    reports,
    progressInfo,
    agents,
    anyRunning,
    visibleEventsByAgent,
    chatTimelines,
    hasMoreEarlierFor,
    start,
    stop,
    sendAgentMessage,
    loadLatestAndConnect,
    loadReplay,
    loadEarlier,
    reset,
  }
})
