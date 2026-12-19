/**
 * 单股/批量分析页共用的工作流配置逻辑：
 * 工作流与分析师池异步加载、阶段开关记忆、分析师选择裁剪与显式空选择区分、
 * 旧 phaseN_* 参数兼容映射、校验预览防抖与过时响应丢弃。
 * 组件卸载时作废在途请求并清理定时器。
 */

import { ref, computed, watch, onBeforeUnmount, type Ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { workflowApi, type ValidateRunResult, type WorkflowSpecDto } from '@/api/workflows'
import { agentConfigApi } from '@/api/agentConfigs'
import { loadAgentDisplayNames } from '@/utils/agentDisplayNames'
import { loadStageToggles, saveStageToggles } from '@/utils/stageToggleMemory'
import { stageDisplayLabelWithMode } from '@/utils/workflowStageLabels'
import { summarizeWorkflowWarnings } from '@/utils/workflowWarnings'
import type { StageState } from '@/components/Workflow/StageSwitches.vue'

// 投资期限选项（short=7/mid=20/long=60 交易日，与后端 app/core/horizons.py 对齐）
export const HORIZON_OPTIONS = [
  { value: 'short', label: '短线·7日', text: '短线' },
  { value: 'mid', label: '中线·20日', text: '中线' },
  { value: 'long', label: '长线·60日', text: '长线' },
] as const

export interface Analyst {
  id: string
  name: string
  description: string
  icon: string
  slug: string
}

export interface AnalysisWorkflowOptions {
  /** 页面表单中已选分析师的可写引用 */
  selectedAnalysts: Ref<string[]>
  /** 估算总耗时按股票只数放大；缺省按单只计算 */
  stockCount?: () => number
}

type StageOverride = { enabled?: boolean; rounds?: number }

const VALIDATE_DEBOUNCE_MS = 400

const getAnalystIcon = (slug: string) => {
  const map: Record<string, string> = {
    'financial-news-analyst': 'Document',
    'china-market-analyst': 'TrendCharts',
    'market-analyst': 'Histogram',
    'social-media-analyst': 'ChatDotRound',
    'fundamentals-analyst': 'DataAnalysis',
    'short-term-capital-analyst': 'Wallet',
    'bull-researcher': 'TrendCharts',
    'bear-researcher': 'TrendCharts',
  }
  // 简单的启发式映射
  if (slug.includes('news')) return 'Document'
  if (slug.includes('market')) return 'TrendCharts'
  if (slug.includes('social')) return 'ChatDotRound'
  if (slug.includes('fund')) return 'DataAnalysis'
  if (slug.includes('capital')) return 'Wallet'

  return map[slug] || 'User'
}

export function useAnalysisWorkflow(options: AnalysisWorkflowOptions) {
  const selectedAnalysts = options.selectedAnalysts

  // 动态分析师列表与阶段显示名
  const analysts = ref<Analyst[]>([])
  const loadingAnalysts = ref(false)
  const analystLoadError = ref('')
  // 各期限档位推荐分析师池（后端 agent-configs phase=1 下发；null=后端未提供，切档不联动）
  const horizonDefaults = ref<Record<string, string[]> | null>(null)
  // 阶段 2-4 报告显示名映射（后端配置统一构建，前端不写死智能体名称）
  const stageAgentNames = ref<Record<string, string>>({})

  // 工作流选择 + spec 驱动的阶段开关；旧 phaseN_* 字段由 stageStates 映射兼容发送
  const workflowSlug = ref('')
  const workflowSpec = ref<WorkflowSpecDto | null>(null)
  const workflowLoading = ref(false)
  const workflowLoadError = ref('')
  const stageStates = ref<Record<string, StageState>>({})
  const runErrors = ref<string[]>([])
  const runWarnings = ref<string[]>([])
  const warningSummary = computed(() =>
    summarizeWorkflowWarnings(runWarnings.value, stageAgentNames.value),
  )
  const runPlan = ref<ValidateRunResult['plan'] | undefined>(undefined)

  let disposed = false
  let specSeq = 0
  let previewSeq = 0
  let analystSeq = 0
  let previewTimer: ReturnType<typeof setTimeout> | null = null
  // 分析师池是否已成功加载；池未就绪时无法判定 pool 阶段的裁剪集合
  let analystPoolLoaded = false
  // 是否已有明确选择（用户操作/偏好/默认池已应用），防止显式空数组被默认全选覆盖
  let selectionInitialized = false
  // 用户是否已手工改动/清空或确认期限联动；此后到达的初始化偏好不得覆盖
  let userTouchedSelection = false

  const workflowReady = computed(
    () =>
      !!workflowSlug.value &&
      !!workflowSpec.value &&
      workflowSpec.value.slug === workflowSlug.value &&
      !workflowLoading.value &&
      !workflowLoadError.value,
  )

  /** 被跳过的阶段（用户显式关闭）：NodeSelectGrid 灰显其成员选择 */
  const skippedStageIds = computed(() =>
    (workflowSpec.value?.stages || [])
      .filter((s) => s.mode !== 'parallel_batch' && stageStates.value[s.id]?.enabled === false)
      .map((s) => s.id),
  )

  const enabledStageLabels = computed(() =>
    (workflowSpec.value?.stages || [])
      .filter((s) => s.mode === 'parallel_batch' || stageStates.value[s.id]?.enabled !== false)
      .map((s) => stageDisplayLabelWithMode(s))
      .join('、'),
  )

  const skippedStageLabels = computed(() =>
    (workflowSpec.value?.stages || [])
      .filter((s) => s.mode !== 'parallel_batch' && stageStates.value[s.id]?.enabled === false)
      .map((s) => stageDisplayLabelWithMode(s))
      .join('、'),
  )

  /** 可裁剪成员 = 各 parallel_batch 阶段的成员（pool → 全体分析师；显式枚举 → refs） */
  const prunableSlugs = (spec: WorkflowSpecDto): Set<string> => {
    const prunable = new Set<string>()
    for (const stage of spec.stages) {
      if (stage.mode !== 'parallel_batch') continue
      if (stage.pool) {
        for (const a of analysts.value) prunable.add(a.slug)
      } else {
        for (const ref of stage.nodes || []) {
          if (!ref.disabled) prunable.add(ref.ref)
        }
      }
    }
    return prunable
  }

  const hasPoolStage = (spec: WorkflowSpecDto) =>
    spec.stages.some((stage) => stage.mode === 'parallel_batch' && !!stage.pool)

  const pruneSelection = (spec: WorkflowSpecDto) => {
    if (hasPoolStage(spec) && !analystPoolLoaded) return
    const prunable = prunableSlugs(spec)
    selectedAnalysts.value = selectedAnalysts.value.filter((s) => prunable.has(s))
  }

  /** 获取分析师列表：成功时仅在尚未有明确选择时应用默认勾选，随后按工作流裁剪 */
  const fetchAnalysts = async () => {
    const seq = ++analystSeq
    loadingAnalysts.value = true
    analystLoadError.value = ''
    let loaded = false
    try {
      // 并行拉取阶段1列表与全阶段显示名映射
      const [res, names] = await Promise.all([
        agentConfigApi.getPhase(1),
        loadAgentDisplayNames(),
      ])
      if (disposed || seq !== analystSeq) return
      stageAgentNames.value = names
      if (res.success && res.data && res.data.customModes) {
        const modes = res.data.customModes
        horizonDefaults.value = res.data.horizon_defaults || null
        analysts.value = modes.map((mode) => ({
          id: mode.slug, // 使用 slug 作为唯一标识
          name: mode.name,
          description: mode.description || mode.name,
          icon: getAnalystIcon(mode.slug),
          slug: mode.slug,
        }))
        // 默认勾选：取配置中 default_selected 的智能体；配置未声明任何默认值时全选兜底。
        // 用户已保存的偏好或显式选择优先于此默认值。
        if (!selectionInitialized) {
          selectionInitialized = true
          if (selectedAnalysts.value.length === 0) {
            const hasExplicitDefaults = modes.some(
              (mode) => typeof mode.default_selected === 'boolean',
            )
            selectedAnalysts.value = hasExplicitDefaults
              ? modes.filter((mode) => mode.default_selected).map((mode) => mode.slug)
              : analysts.value.map((a) => a.id)
          }
        }
        analystPoolLoaded = true
        loaded = true
      } else {
        analysts.value = []
        selectedAnalysts.value = []
        analystLoadError.value = res.message || '分析师配置加载失败'
        analystPoolLoaded = false
      }
    } catch (error) {
      if (disposed || seq !== analystSeq) return
      console.error('Failed to fetch analysts:', error)
      analysts.value = []
      selectedAnalysts.value = []
      analystLoadError.value = '分析师配置加载失败，请检查网络或后端服务'
      analystPoolLoaded = false
    } finally {
      if (!disposed && seq === analystSeq) {
        loadingAnalysts.value = false
        // 竞态兜底：工作流 spec 先于分析师列表到达时，pool 裁剪在此补跑并重新校验
        // 加载失败也要重跑校验，避免此前因分析师池加载中而跳过的预览停在旧状态
        if (workflowSpec.value) {
          if (loaded) pruneSelection(workflowSpec.value)
          scheduleValidateRun()
        }
      }
    }
  }

  /** 加载工作流 spec：重置阶段开关（全部阶段取用户上次记忆，缺省启用；
   * 轮数取记忆 ?? spec 声明），并把已选分析师裁剪到新工作流的可裁剪集合 */
  const applyWorkflowSpec = (spec: WorkflowSpecDto) => {
    workflowSpec.value = spec
    const remembered = loadStageToggles(spec.slug)
    const nextStates: Record<string, StageState> = {}
    for (const stage of spec.stages) {
      const memo = remembered[stage.id]
      nextStates[stage.id] = {
        enabled: stage.mode === 'parallel_batch' ? true : (memo?.enabled ?? true),
        rounds: memo?.rounds ?? stage.rounds ?? 1,
      }
    }
    stageStates.value = nextStates
    saveStageToggles(
      spec.slug,
      nextStates,
      spec.stages.map((s) => s.id),
    )

    pruneSelection(spec)
    scheduleValidateRun()
  }

  /** 作废在途校验并清空预览输出（旧结果不得决定新参数） */
  const invalidatePreview = () => {
    if (previewTimer) {
      clearTimeout(previewTimer)
      previewTimer = null
    }
    previewSeq += 1
    runErrors.value = []
    runWarnings.value = []
    runPlan.value = undefined
  }

  const fetchWorkflowSpec = async (slug: string) => {
    const seq = ++specSeq
    invalidatePreview()
    workflowSpec.value = null
    stageStates.value = {}
    workflowLoadError.value = ''
    if (!slug) {
      workflowLoading.value = false
      return
    }
    workflowLoading.value = true
    try {
      const res = await workflowApi.get(slug)
      if (disposed || seq !== specSeq) return
      const spec = res.data?.workflow
      if (!spec || !Array.isArray(spec.stages)) throw new Error('工作流定义为空')
      applyWorkflowSpec(spec)
    } catch (error) {
      if (disposed || seq !== specSeq) return
      console.error('获取工作流详情失败', error)
      workflowSpec.value = null
      stageStates.value = {}
      runErrors.value = ['工作流加载失败，请刷新重试']
      runWarnings.value = []
      runPlan.value = undefined
      workflowLoadError.value = '工作流加载失败，请刷新重试'
    } finally {
      if (!disposed && seq === specSeq) workflowLoading.value = false
    }
  }

  const stopWorkflowWatch = watch(workflowSlug, (slug) => {
    void fetchWorkflowSpec(slug)
  })

  // 裁剪可行性校验（轻量编译 validate-run）：勾选/开关变化后防抖触发
  const scheduleValidateRun = () => {
    if (disposed) return
    invalidatePreview()
    const seq = previewSeq
    previewTimer = setTimeout(() => {
      previewTimer = null
      void validateRun(seq)
    }, VALIDATE_DEBOUNCE_MS)
  }

  const validateRun = async (seq = previewSeq) => {
    const slug = workflowSlug.value
    const spec = workflowSpec.value
    if (!slug || !spec) return
    // 分析师池加载中不发起预览校验：池到位后 finally 会重排校验，避免按未就绪选择误报
    if (loadingAnalysts.value) return
    try {
      const res = await workflowApi.validateRun({
        workflow_slug: slug,
        selected_nodes: [...selectedAnalysts.value],
        stage_overrides: buildStageOverrides(),
      })
      if (disposed || seq !== previewSeq || workflowSlug.value !== slug || workflowSpec.value !== spec) {
        return
      }
      runErrors.value = res.data?.valid ? [] : res.data?.errors || []
      runWarnings.value = res.data?.valid ? res.data?.warnings || [] : []
      runPlan.value = res.data?.plan
    } catch (error) {
      if (disposed || seq !== previewSeq) return
      // 校验接口异常不阻塞提交（后端提交时仍会校验）
      console.error('裁剪校验失败', error)
    }
  }

  /** 应用初始化偏好：仅在用户尚未手工改动时生效，并按当前工作流允许的节点取交集 */
  const applyPreferenceAnalysts = (slugs: string[]) => {
    if (userTouchedSelection) return
    const spec = workflowSpec.value
    selectionInitialized = true
    if (spec && !(hasPoolStage(spec) && !analystPoolLoaded)) {
      const allowed = prunableSlugs(spec)
      selectedAnalysts.value = slugs.filter((slug) => allowed.has(slug))
    } else {
      selectedAnalysts.value = [...slugs]
    }
    if (spec) scheduleValidateRun()
  }

  const onSelectedNodesChange = (slugs: string[]) => {
    userTouchedSelection = true
    selectionInitialized = true
    selectedAnalysts.value = slugs
    scheduleValidateRun()
  }

  /** 投资期限切档：推荐池与当前选择不一致时询问是否联动（取消则保留自选，期限本身已生效） */
  const onHorizonChange = async (tier: string | number | boolean | undefined) => {
    if (typeof tier !== 'string') return
    const pool = horizonDefaults.value?.[tier]
    const spec = workflowSpec.value
    if (!pool || !spec) return
    // 只改当前工作流可裁剪的成员，非池内/不可裁剪的固定节点不动
    const prunable = prunableSlugs(spec)
    const next = pool.filter((slug) => prunable.has(slug))
    const current = selectedAnalysts.value
    if (next.length === current.length && next.every((s) => current.includes(s))) return
    const nameOf = (slug: string) => analysts.value.find((a) => a.slug === slug)?.name || slug
    const added = next.filter((s) => !current.includes(s)).map(nameOf)
    const removed = current.filter((s) => !next.includes(s)).map(nameOf)
    const diff = [
      added.length ? `新增 ${added.join('、')}` : '',
      removed.length ? `移除 ${removed.join('、')}` : '',
    ]
      .filter(Boolean)
      .join('，')
    try {
      await ElMessageBox.confirm(
        `是否将分析师池同步为${HORIZON_OPTIONS.find((o) => o.value === tier)?.text}期限推荐组合（${diff}）？`,
        '切换投资期限',
        { confirmButtonText: '同步推荐池', cancelButtonText: '保留自选', type: 'info' },
      )
      if (disposed || workflowSpec.value !== spec) return
      userTouchedSelection = true
      selectionInitialized = true
      selectedAnalysts.value = next
      scheduleValidateRun()
    } catch {
      // 用户选择保留自选
    }
  }

  const onStageStatesChange = (states: Record<string, StageState>) => {
    stageStates.value = states
    if (workflowSpec.value) {
      saveStageToggles(
        workflowSpec.value.slug,
        states,
        workflowSpec.value.stages.map((s) => s.id),
      )
    }
    scheduleValidateRun()
  }

  /** 新参数 stage_overrides：各阶段开关与辩论轮次（优先于旧 phaseN_* 映射） */
  const buildStageOverrides = (): Record<string, StageOverride> => {
    const overrides: Record<string, StageOverride> = {}
    for (const [stageId, state] of Object.entries(stageStates.value)) {
      const stage = workflowSpec.value?.stages.find((s) => s.id === stageId)
      // 分析师阶段由勾选列表决定，不发送 enabled，避免与 selected_nodes 冲突
      const entry: StageOverride =
        stage?.mode === 'parallel_batch' ? {} : { enabled: state.enabled !== false }
      if (stage?.mode === 'debate') entry.rounds = state.rounds
      overrides[stageId] = entry
    }
    return overrides
  }

  /** 旧 API 契约兼容映射：内置 stage id → phaseN_* 字段（自定义 stage 只走 stage_overrides） */
  const buildPhasePayload = () => {
    const research = stageStates.value['research_debate']
    const risk = stageStates.value['risk_debate']
    return {
      phase2_enabled: research?.enabled === true,
      phase2_debate_rounds: research?.enabled ? research.rounds : 0,
      phase3_enabled: risk?.enabled === true,
      phase3_debate_rounds: risk?.enabled ? risk.rounds : 0,
      phase4_enabled: true,
      phase4_debate_rounds: 1,
    }
  }

  // 估算总耗时（分钟）：spec 驱动（批基础 5 + 启用的辩论 3×轮次+1 + 单智能体 2）
  const estimatedPerRunTime = computed(() => {
    const spec = workflowSpec.value
    if (!spec) return 0
    let total = 5
    for (const stage of spec.stages) {
      const state = stageStates.value[stage.id]
      const enabled = stage.mode === 'parallel_batch' ? true : state?.enabled !== false
      if (!enabled) continue
      if (stage.mode === 'debate') total += 3 * (state?.rounds ?? stage.rounds ?? 1) + 1
      else if (stage.mode === 'single') total += 2
    }
    return total
  })

  const estimatedTotalTime = computed(() => {
    if (!workflowSpec.value) return 0
    return estimatedPerRunTime.value * (options.stockCount?.() || 1)
  })

  /** 提交前守卫：工作流切换加载中或失败时禁止按旧参数提交 */
  const ensureWorkflowReady = (): boolean => {
    if (workflowReady.value) return true
    if (workflowLoading.value) ElMessage.warning('工作流加载中，请稍候再提交')
    else ElMessage.warning('工作流尚未就绪，请重新选择工作流')
    return false
  }

  onBeforeUnmount(() => {
    disposed = true
    specSeq += 1
    previewSeq += 1
    analystSeq += 1
    if (previewTimer) {
      clearTimeout(previewTimer)
      previewTimer = null
    }
    stopWorkflowWatch()
  })

  return {
    workflowSlug,
    workflowSpec,
    workflowLoading,
    workflowReady,
    stageStates,
    runErrors,
    runWarnings,
    warningSummary,
    runPlan,
    skippedStageIds,
    enabledStageLabels,
    skippedStageLabels,
    estimatedTotalTime,
    analysts,
    loadingAnalysts,
    analystLoadError,
    stageAgentNames,
    fetchAnalysts,
    fetchWorkflowSpec,
    applyWorkflowSpec,
    scheduleValidateRun,
    validateRun,
    buildStageOverrides,
    buildPhasePayload,
    applyPreferenceAnalysts,
    onSelectedNodesChange,
    onStageStatesChange,
    onHorizonChange,
    ensureWorkflowReady,
  }
}
