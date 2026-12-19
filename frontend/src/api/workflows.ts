import { request, type ApiResponse } from './request'

/**
 * 工作流通用化前端契约（设计文档 §5.5）：
 * - workflows 半区：列表（内置+自定义，带校验/默认标记）/ 详情 / 新建 / 更新 / 软删除 /
 *   设默认 / validate（保存前）/ validate-run（分析页裁剪可行性）/
 *   修订历史 / 回滚 / 克隆 / 启停 / 试运行 / 按工作流运行记录
 * - agents 半区：智能体库列表（builtin/引用计数）/ 单条 CRUD / fork（内置定制唯一路径）
 *
 * 两层模型：agent_specs = prompt/契约层；执行属性（type/execution/memory）在
 * workflow spec 的 nodes 段，由工作流编辑器编辑。
 */

// ── workflows ───────────────────────────────────────────────────────────────

export interface StageSummary {
  id: string
  mode: 'parallel_batch' | 'debate' | 'single'
  optional: boolean
}

export interface WorkflowListItem {
  slug: string
  name: string
  description: string
  enabled: boolean
  builtin: boolean
  updated_at?: string
  stages: StageSummary[]
  valid: boolean
  validation_errors: string[]
  /** 纯业务流程需要专用的运行参数，不作为股票分析模板。 */
  service_only?: boolean
  is_default: boolean
}

/** 槽连线值：str = 单来源（report 键 / 点路径 / all_upstream）；数组 = 报告键集合（后端 InputBinding） */
export type InputBinding = string | string[]

export interface NodeSpecDto {
  slug: string
  type?: string
  execution?: string
  memory?: string | null
  terminal?: boolean
  report_keys?: string[]
  node_name?: string
  event_key?: string
  default_selected?: boolean
}

export interface StageSpecDto {
  id: string
  mode: 'parallel_batch' | 'debate' | 'single'
  optional?: boolean
  rounds?: number
  concurrency?: number
  event_phase?: string
  state_key?: string
  report_view?: string
  report_key?: string
  pool?: string
  nodes?: { ref: string; inputs?: Record<string, InputBinding>; disabled?: boolean }[]
  /** debate 组输入 / single 节点输入：槽 → 上游连线 */
  inputs?: Record<string, InputBinding>
  sides?: string[]
  judge?: string
  node?: string
}

export interface WorkflowSpecDto {
  slug: string
  name: string
  description?: string
  version?: number
  enabled?: boolean
  builtin?: boolean
  revision?: number
  nodes: NodeSpecDto[]
  stages: StageSpecDto[]
  /** 仅显式声明最终决策写入者的工作流需要终端契约。 */
  terminal?: { decision_field: string; signal_fallback?: string[]; summary_node: string } | null
}

export interface WorkflowDetail {
  spec_hash: string
  workflow: WorkflowSpecDto
  builtin: boolean
  updated_at?: string
  created_at?: string
}

export interface ValidateRunPayload {
  workflow_slug: string
  selected_nodes?: string[]
  stage_overrides?: Record<string, { enabled?: boolean; rounds?: number; concurrency?: number }>
}

export interface ValidateRunResult {
  valid: boolean
  errors: string[]
  /** 输入契约提示（非阻断）：缺少的必需报告键将在下游按缺失占位降级 */
  warnings?: string[]
  plan?: {
    stages: { stage_id: string; kind: string; nodes: string[] }[]
    total_units: number
  }
}

export interface WorkflowRevision {
  slug: string
  revision: number
  spec: WorkflowSpecDto
  actor?: string | null
  created_by?: string | null
  created_at?: string | null
  note: string
}

export interface CloneWorkflowPayload {
  slug: string
  name: string
}

export interface DryRunPayload {
  selected_nodes?: string[]
  stage_overrides?: Record<string, { enabled?: boolean; rounds?: number; concurrency?: number }>
  /** legacy 配置映射（selected_analysts / phaseN_enabled 等） */
  params?: Record<string, unknown>
}

export interface DryRunStageSummary {
  stage_id: string
  kind: string
  nodes: string[]
  concurrency?: number
  rounds?: number
}

export interface DryRunPlan {
  stages: DryRunStageSummary[]
  total_units: number
  workflow_slug: string
  spec_hash: string
  revision: number
}

export interface DryRunResult {
  valid: boolean
  errors: string[]
  plan?: DryRunPlan
}

export interface WorkflowRunItem {
  task_id: string
  user_id?: string | null
  symbol?: string | null
  stock_code?: string | null
  status: string
  /** 记录来源：service=管理页业务运行，analysis=股票分析任务 */
  kind: 'service' | 'analysis'
  /** 运行时的规格哈希（旧数据可能为空） */
  spec_hash?: string | null
  created_at?: string | null
  started_at?: string | null
  completed_at?: string | null
  duration_ms?: number | null
  error?: string | null
  status_message?: string | null
}

export interface WorkflowRunsSummary {
  total: number
  running: number
  completed: number
  failed: number
  cancelled: number
}

export interface WorkflowRunsQuery {
  status?: string
  page?: number
  page_size?: number
}

export interface WorkflowRunsResult {
  slug: string
  runs: WorkflowRunItem[]
  summary: WorkflowRunsSummary
  pagination: {
    page: number
    page_size: number
    total: number
    total_pages: number
  }
}

/** 纯 service 流程执行入参：身份字段由服务端登录上下文派生，前端不提交。 */
export interface ServiceRunPayload {
  expected_spec_hash?: string
  service_params: Record<string, unknown>
  ticker?: string
  trade_date?: string
}

export interface ServiceRunResult {
  workflow_slug: string
  spec_hash: string
  /** 对应运行记录主键 task_id */
  run_id: string
  reports: Record<string, string>
  service_results: Record<string, unknown>
}

export interface ScreeningStrategyOption {
  id: string
  name: string
  description?: string
  style?: string
}

const WF_BASE = '/api/workflows'

/** 业务执行表单用：筛选策略模板选项（只读）。 */
export function listScreeningStrategies(): Promise<ApiResponse<{ strategies: ScreeningStrategyOption[] }>> {
  return request.get('/api/screening/strategies')
}

export const workflowApi = {
  list(): Promise<ApiResponse<{ workflows: WorkflowListItem[]; default_slug: string }>> {
    return request.get(WF_BASE)
  },
  get(slug: string): Promise<ApiResponse<WorkflowDetail>> {
    return request.get(`${WF_BASE}/${slug}`)
  },
  create(spec: WorkflowSpecDto): Promise<ApiResponse<{ workflow: WorkflowSpecDto }>> {
    return request.post(WF_BASE, spec)
  },
  update(slug: string, spec: WorkflowSpecDto): Promise<ApiResponse<{ workflow: WorkflowSpecDto }>> {
    return request.put(`${WF_BASE}/${slug}`, spec)
  },
  remove(slug: string): Promise<ApiResponse<{ slug: string }>> {
    return request.delete(`${WF_BASE}/${slug}`)
  },
  setDefault(slug: string): Promise<ApiResponse<{ default_slug: string }>> {
    return request.post(`${WF_BASE}/${slug}/default`)
  },
  validate(spec: WorkflowSpecDto): Promise<ApiResponse<{ valid: boolean; errors: string[] }>> {
    return request.post(`${WF_BASE}/validate`, spec)
  },
  validateRun(payload: ValidateRunPayload): Promise<ApiResponse<ValidateRunResult>> {
    return request.post(`${WF_BASE}/validate-run`, payload)
  },
  listRevisions(slug: string): Promise<ApiResponse<{ slug: string; revisions: WorkflowRevision[] }>> {
    return request.get(`${WF_BASE}/${slug}/revisions`)
  },
  rollback(slug: string, revision: number): Promise<ApiResponse<{ workflow: WorkflowSpecDto; revision: number }>> {
    return request.post(`${WF_BASE}/${slug}/rollback/${revision}`)
  },
  clone(slug: string, payload: CloneWorkflowPayload): Promise<ApiResponse<{ workflow: WorkflowSpecDto }>> {
    return request.post(`${WF_BASE}/${slug}/clone`, payload)
  },
  enable(slug: string): Promise<ApiResponse<{ workflow: WorkflowSpecDto }>> {
    return request.post(`${WF_BASE}/${slug}/enable`)
  },
  disable(slug: string): Promise<ApiResponse<{ workflow: WorkflowSpecDto }>> {
    return request.post(`${WF_BASE}/${slug}/disable`)
  },
  dryRun(slug: string, payload?: DryRunPayload): Promise<ApiResponse<DryRunResult>> {
    return request.post(`${WF_BASE}/${slug}/dry-run`, payload ?? {})
  },
  /** 显式执行业务（纯 service）工作流；分析流程应跳转单股分析入口。 */
  run(slug: string, payload: ServiceRunPayload): Promise<ApiResponse<ServiceRunResult>> {
    return request.post(`${WF_BASE}/${slug}/run`, payload)
  },
  listRuns(slug: string, query: WorkflowRunsQuery = {}): Promise<ApiResponse<WorkflowRunsResult>> {
    return request.get(`${WF_BASE}/${slug}/runs`, {
      params: {
        status: query.status,
        page: query.page,
        page_size: query.page_size,
      },
    })
  },
}

// ── agents ──────────────────────────────────────────────────────────────────

export interface AgentSpecDto {
  slug: string
  name: string
  roleDefinition: string
  description?: string
  data_tools?: string[]
  mcp_tools?: string[]
  skills?: string[]
  default_selected?: boolean
  template_inputs?: { slot: string; required_sources?: string[] }[]
}

export interface AgentListItem {
  slug: string
  phase: number
  position?: number
  builtin: boolean
  updated_at?: string
  spec: AgentSpecDto
  referenced_by: string[]
  /** registry 权威报告键（画布输出端口） */
  report_keys?: string[]
  /** registry 权威节点类型（analyst/debater/judge/trader/summarizer；库外按 phase 兜底） */
  kind?: string
  /** registry 权威执行节点名（NodeSpec.node_name 派生锚；库外回退显示名） */
  node_name?: string
  /** registry 权威事件键（NodeSpec.event_key 派生锚；库外回退 slug） */
  event_key?: string
}

export interface AgentDetail {
  spec: AgentSpecDto
  phase: number
  position?: number
  builtin: boolean
  updated_at?: string
  created_at?: string
  referenced_by: string[]
  report_keys?: string[]
  kind?: string
  node_name?: string
  event_key?: string
}

const AG_BASE = '/api/agents'

export const agentApi = {
  list(phase?: number): Promise<ApiResponse<{ agents: AgentListItem[] }>> {
    return request.get(AG_BASE, { params: phase ? { phase } : {} })
  },
  get(slug: string): Promise<ApiResponse<AgentDetail>> {
    return request.get(`${AG_BASE}/${slug}`)
  },
  create(payload: AgentSpecDto & { phase: number }): Promise<ApiResponse<{ spec: AgentSpecDto }>> {
    return request.post(AG_BASE, payload)
  },
  update(
    slug: string,
    payload: AgentSpecDto & { phase: number },
  ): Promise<ApiResponse<{ spec: AgentSpecDto }>> {
    return request.put(`${AG_BASE}/${slug}`, payload)
  },
  remove(slug: string): Promise<ApiResponse<{ slug: string; action: string }>> {
    return request.delete(`${AG_BASE}/${slug}`)
  },
  fork(slug: string, payload: { new_slug: string; name?: string }): Promise<ApiResponse<{ spec: AgentSpecDto }>> {
    return request.post(`${AG_BASE}/${slug}/fork`, payload)
  },
}
