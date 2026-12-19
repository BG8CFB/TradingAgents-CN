<template>
  <div class="workflow-page">
    <!-- 顶栏 -->
    <div class="page-header">
      <div class="page-title">
        <h2 class="title">工作流管理</h2>
        <span class="subtitle">内置工作流只读。可克隆后编辑，也可新建空白流程。</span>
      </div>
      <div class="page-actions">
        <el-button size="small" :loading="loading" @click="fetchList">
          <el-icon><Refresh /></el-icon>&nbsp;刷新
        </el-button>
        <el-button size="small" type="primary" :disabled="loading" @click="openCreate">
          <el-icon><Plus /></el-icon>&nbsp;新建工作流
        </el-button>
      </div>
    </div>

    <el-alert v-if="listError" class="list-error" type="error" :closable="false" show-icon :title="listError">
      <el-button size="small" @click="fetchList">重试</el-button>
    </el-alert>

    <!-- 列表 -->
    <div v-loading="loading" class="workflow-grid">
      <el-empty v-if="!loading && !listError && !items.length" description="暂无工作流" class="page-empty" />
      <el-card
        v-for="item in items"
        :key="item.slug"
        shadow="never"
        class="workflow-card"
        :class="{ 'is-invalid': !item.valid }"
      >
        <template #header>
          <div class="card-head">
            <div class="card-title-wrap">
              <span class="card-title" :title="item.slug">{{ item.name || item.slug }}</span>
              <div class="card-badges">
                <el-tag v-if="item.builtin" size="small" type="info" effect="plain">内置</el-tag>
                <el-tag v-if="item.service_only" size="small" type="info" effect="plain">业务流程</el-tag>
                <el-tag v-if="item.is_default" size="small" type="success" effect="plain">默认</el-tag>
                <el-tag v-if="!item.valid" size="small" type="danger" effect="plain">校验失败</el-tag>
                <el-tag v-if="!item.enabled" size="small" type="warning" effect="plain">已停用</el-tag>
              </div>
            </div>
            <span class="card-slug">{{ item.slug }}</span>
          </div>
        </template>

        <p class="card-desc" :title="item.description">{{ item.description || '暂无描述' }}</p>

        <div class="card-stages">
          <span v-for="(stage, idx) in item.stages" :key="stage.id" class="stage-chip">
            <span class="stage-idx">{{ idx + 1 }}</span>{{ stageDisplayLabel(stage) }}
          </span>
        </div>

        <div v-if="!item.valid" class="card-errors">
          <div v-for="err in item.validation_errors.slice(0, 2)" :key="err" class="err-line">⚠ {{ err }}</div>
          <div v-if="item.validation_errors.length > 2" class="err-more">
            …共 {{ item.validation_errors.length }} 条，进入编辑器查看
          </div>
        </div>

        <div class="card-footer">
          <span class="card-meta">更新于 {{ formatTime(item.updated_at) }}</span>
          <div class="card-ops">
            <el-button
              v-if="!item.builtin && item.valid"
              size="small"
              text
              type="primary"
              @click="goEdit(item.slug)"
            >
              编辑
            </el-button>
            <el-button v-else size="small" text type="primary" @click="goView(item.slug)">查看</el-button>
            <el-button
              v-if="item.service_only && item.valid && item.enabled"
              size="small"
              text
              type="primary"
              @click="openServiceRun(item)"
            >
              业务执行
            </el-button>
            <el-button
              v-else-if="!item.service_only && item.valid && item.enabled"
              size="small"
              text
              type="primary"
              @click="goAnalysis(item.slug)"
            >
              去分析
            </el-button>
            <el-button
              v-if="!item.service_only && !item.is_default && item.valid && item.enabled"
              size="small"
              text
              :loading="defaultPending === item.slug"
              @click="setDefault(item.slug)"
            >
              设为默认
            </el-button>
            <el-button size="small" text @click="openClone(item)">克隆</el-button>
            <el-button
              v-if="!item.builtin"
              size="small"
              text
              :type="item.enabled ? 'warning' : 'success'"
              :loading="enabledPending === item.slug"
              @click="toggleEnabled(item)"
            >
              {{ item.enabled ? '停用' : '启用' }}
            </el-button>
            <el-button size="small" text @click="openHistory(item)">版本历史</el-button>
            <el-button size="small" text @click="openDryRun(item)">试运行</el-button>
            <el-button size="small" text @click="openRuns(item)">运行记录</el-button>
            <el-button
              v-if="!item.builtin"
              size="small"
              text
              type="danger"
              :loading="deletePending === item.slug"
              @click="removeWorkflow(item)"
            >
              删除
            </el-button>
          </div>
        </div>
      </el-card>
    </div>

    <!-- 新建对话框：从内置复制（默认，可跑示例）或空白画布（自由搭建） -->
    <el-dialog v-model="dialogVisible" title="新建工作流" width="min(520px, 94vw)" :close-on-click-modal="false">
      <el-form label-width="90px" label-position="left">
        <el-form-item label="来源">
          <el-radio-group v-model="createForm.source">
            <el-radio value="copy" :disabled="!copyableItems.length">复制现有工作流</el-radio>
            <el-radio value="blank">空白画布</el-radio>
          </el-radio-group>
          <div v-if="createForm.source === 'blank'" class="blank-hint">
            空画布自由搭建：预置 trader / 风控裁决（终点）/ 总结 三个节点定义与终端契约，画布为空，可随时保存
          </div>
        </el-form-item>
        <el-form-item v-if="createForm.source === 'copy'" label="复制自">
          <el-select v-model="createForm.fromSlug" style="width: 100%">
            <el-option
              v-for="item in copyableItems"
              :key="item.slug"
              :value="item.slug"
              :label="`${item.name}（${item.slug}）`"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="slug" required>
          <el-input v-model="createForm.slug" placeholder="唯一标识，如 my-workflow" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="createForm.name" placeholder="显示名称" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="createWorkflow">创建</el-button>
      </template>
    </el-dialog>

    <!-- 克隆对话框 -->
    <el-dialog v-model="cloneVisible" title="克隆工作流" width="min(480px, 94vw)" :close-on-click-modal="false">
      <el-form label-width="90px" label-position="left">
        <el-form-item label="源工作流">
          <span class="clone-source">{{ cloneForm.sourceName }}（{{ cloneForm.sourceSlug }}）</span>
        </el-form-item>
        <el-form-item label="新 slug" required>
          <el-input v-model="cloneForm.slug" placeholder="小写字母/数字开头，可含 - 和 _" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="cloneForm.name" placeholder="显示名称" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="cloning" @click="cloneVisible = false">取消</el-button>
        <el-button type="primary" :loading="cloning" @click="submitClone">克隆</el-button>
      </template>
    </el-dialog>

    <!-- 版本历史 / 试运行 / 运行记录 -->
    <RevisionDrawer
      v-model="historyVisible"
      :slug="historySlug"
      :workflow-name="historyName"
      :builtin="historyBuiltin"
      @rolled-back="onRolledBack"
    />
    <DryRunDialog v-model="dryRunVisible" :slug="dryRunSlug" :workflow-name="dryRunName" />
    <ServiceRunDialog
      v-model="serviceVisible"
      :slug="serviceSlug"
      :workflow-name="serviceName"
      @view-runs="onServiceViewRuns"
    />
    <RunsDrawer v-model="runsVisible" :slug="runsSlug" :workflow-name="runsName" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Plus } from '@element-plus/icons-vue'
import { workflowApi, type WorkflowListItem, type WorkflowSpecDto } from '@/api/workflows'
import RevisionDrawer from '@/components/Workflow/RevisionDrawer.vue'
import DryRunDialog from '@/components/Workflow/DryRunDialog.vue'
import ServiceRunDialog from '@/components/Workflow/ServiceRunDialog.vue'
import RunsDrawer from '@/components/Workflow/RunsDrawer.vue'
import { extractApiError, formatTime } from '@/components/Workflow/workflowFeedback'

import { stageDisplayLabel } from '@/utils/workflowStageLabels'

const router = useRouter()
const loading = ref(false)
const listError = ref('')
const items = ref<WorkflowListItem[]>([])
const defaultPending = ref('')
const deletePending = ref('')
const enabledPending = ref('')

const dialogVisible = ref(false)
const creating = ref(false)
const createForm = reactive({ source: 'copy' as 'copy' | 'blank', fromSlug: '', slug: '', name: '' })

const cloneVisible = ref(false)
const cloning = ref(false)
const cloneForm = reactive({ sourceSlug: '', sourceName: '', slug: '', name: '' })
const CLONE_SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/

const historyVisible = ref(false)
const historySlug = ref('')
const historyName = ref('')
const historyBuiltin = ref(false)

const dryRunVisible = ref(false)
const dryRunSlug = ref('')
const dryRunName = ref('')

const serviceVisible = ref(false)
const serviceSlug = ref('')
const serviceName = ref('')

const runsVisible = ref(false)
const runsSlug = ref('')
const runsName = ref('')

const copyableItems = computed(() => items.value.filter((i) => i.valid))

const fetchList = async () => {
  loading.value = true
  listError.value = ''
  try {
    const res = await workflowApi.list()
    items.value = res.data?.workflows || []
    if (!createForm.fromSlug && copyableItems.value.length) {
      createForm.fromSlug = copyableItems.value[0].slug
    }
  } catch (error) {
    console.error('获取工作流列表失败', error)
    listError.value = extractApiError(error, '获取工作流列表失败')
    ElMessage.error(listError.value)
  } finally {
    loading.value = false
  }
}

const goEdit = (slug: string) => router.push(`/settings/workflows/${slug}/edit`)
const goView = (slug: string) => router.push(`/settings/workflows/${slug}/edit`)
/** 分析流程引导到单股分析页，通过 query 的 workflow_slug 预选工作流 */
const goAnalysis = (slug: string) => router.push({ path: '/analysis/single', query: { workflow_slug: slug } })

const setDefault = async (slug: string) => {
  defaultPending.value = slug
  try {
    await workflowApi.setDefault(slug)
    ElMessage.success(`已设为默认工作流：${slug}`)
    await fetchList()
  } catch (error) {
    console.error('设为默认失败', error)
    ElMessage.error(extractApiError(error, '设为默认失败'))
  } finally {
    defaultPending.value = ''
  }
}

const toggleEnabled = async (item: WorkflowListItem) => {
  const disabling = item.enabled
  enabledPending.value = item.slug
  try {
    if (disabling) await workflowApi.disable(item.slug)
    else await workflowApi.enable(item.slug)
    await fetchList()
    const updated = items.value.find((i) => i.slug === item.slug)
    let message = disabling ? `已停用工作流：${item.slug}` : `已启用工作流：${item.slug}`
    if (disabling && item.is_default && updated && !updated.is_default) {
      message += '（原为默认工作流，默认已回落内置工作流）'
    }
    ElMessage.success(message)
  } catch (error) {
    console.error(disabling ? '停用工作流失败' : '启用工作流失败', error)
    ElMessage.error(extractApiError(error, disabling ? '停用工作流失败' : '启用工作流失败'))
  } finally {
    enabledPending.value = ''
  }
}

const openClone = (item: WorkflowListItem) => {
  const suffix = '-clone'
  const base = item.slug.slice(0, 64 - suffix.length)
  cloneForm.sourceSlug = item.slug
  cloneForm.sourceName = item.name || item.slug
  cloneForm.slug = `${base}${suffix}`
  cloneForm.name = `${item.name || item.slug}（副本）`
  cloneVisible.value = true
}

const submitClone = async () => {
  const slug = cloneForm.slug.trim()
  const name = cloneForm.name.trim()
  if (!CLONE_SLUG_PATTERN.test(slug)) {
    ElMessage.warning('slug 须以小写字母/数字开头，仅含小写字母、数字、连字符或下划线，最长 64 字符')
    return
  }
  if (!name) {
    ElMessage.warning('名称为必填')
    return
  }
  cloning.value = true
  try {
    await workflowApi.clone(cloneForm.sourceSlug, { slug, name })
    ElMessage.success(`已克隆为工作流：${slug}`)
    cloneVisible.value = false
    await fetchList()
  } catch (error) {
    console.error('克隆工作流失败', error)
    ElMessage.error(extractApiError(error, '克隆工作流失败'))
  } finally {
    cloning.value = false
  }
}

const openHistory = (item: WorkflowListItem) => {
  historySlug.value = item.slug
  historyName.value = item.name || item.slug
  historyBuiltin.value = item.builtin
  historyVisible.value = true
}

const onRolledBack = async () => {
  await fetchList()
}

const openDryRun = (item: WorkflowListItem) => {
  dryRunSlug.value = item.slug
  dryRunName.value = item.name || item.slug
  dryRunVisible.value = true
}

const openServiceRun = (item: WorkflowListItem) => {
  serviceSlug.value = item.slug
  serviceName.value = item.name || item.slug
  serviceVisible.value = true
}

const onServiceViewRuns = () => {
  serviceVisible.value = false
  runsSlug.value = serviceSlug.value
  runsName.value = serviceName.value
  runsVisible.value = true
}

const openRuns = (item: WorkflowListItem) => {
  runsSlug.value = item.slug
  runsName.value = item.name || item.slug
  runsVisible.value = true
}

const removeWorkflow = async (item: WorkflowListItem) => {
  try {
    await ElMessageBox.confirm(
      `确定删除工作流「${item.name || item.slug}」吗？删除为软删除，历史任务的回放不受影响。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
    deletePending.value = item.slug
    try {
      await workflowApi.remove(item.slug)
      ElMessage.success('工作流已删除')
      await fetchList()
    } catch (error) {
      console.error('删除工作流失败', error)
      ElMessage.error(extractApiError(error, '删除工作流失败'))
    } finally {
      deletePending.value = ''
    }
  } catch (error) {
    if (error !== 'cancel') console.error('删除工作流失败', error)
  }
}

const openCreate = () => {
  createForm.source = copyableItems.value.length ? 'copy' : 'blank'
  createForm.fromSlug = copyableItems.value[0]?.slug || ''
  createForm.slug = ''
  createForm.name = ''
  dialogVisible.value = true
}

/** 空白画布：stages 为空（画布引导自由搭建），预置 trader/risk-manager/summary
 * 三个节点定义与终端契约——满足 validator 最小可保存结构（≥1 个 terminal:true 的
 * judge 节点 + summary_node 命中），任意时刻可直接保存。node_name/event_key 为
 * 英文执行锚点名（非显示名）；risk-manager 持 terminal:true（终点写入者），
 * 用户拖入裁决组即可引用。 */
const blankSpec = (slug: string, name: string): WorkflowSpecDto => ({
  slug,
  name,
  description: '',
  version: 1,
  enabled: true,
  nodes: [
    {
      slug: 'trader',
      type: 'trader',
      execution: 'single_turn',
      terminal: false,
      memory: 'trader',
      node_name: 'Trader',
      event_key: 'trader',
      report_keys: ['trader_investment_plan', 'investment_plan', 'final_trade_decision'],
    },
    {
      slug: 'risk-manager',
      type: 'judge',
      execution: 'single_turn',
      terminal: true,
      memory: 'risk_manager',
      node_name: 'Risk Judge',
      event_key: 'risk_manager',
      report_keys: ['risk_management_decision', 'risk_manager_decision'],
    },
    {
      slug: 'summary',
      type: 'summarizer',
      execution: 'single_turn',
      terminal: false,
      memory: null,
      node_name: 'Summary Agent',
      event_key: 'summary',
      report_keys: [],
    },
  ],
  stages: [],
  terminal: {
    decision_field: 'final_trade_decision',
    signal_fallback: ['final_trade_decision', 'investment_plan'],
    summary_node: 'summary',
  },
})

const createWorkflow = async () => {
  const slug = createForm.slug.trim()
  if (!CLONE_SLUG_PATTERN.test(slug) || !createForm.name.trim()) {
    ElMessage.warning('请填写名称和有效标识。标识限 64 位，以小写字母或数字开头，可包含连字符和下划线')
    return
  }
  creating.value = true
  try {
    let spec: WorkflowSpecDto
    if (createForm.source === 'copy' && createForm.fromSlug) {
      const res = await workflowApi.get(createForm.fromSlug)
      spec = { ...res.data.workflow, slug, name: createForm.name.trim(), builtin: false }
    } else {
      spec = blankSpec(slug, createForm.name.trim())
    }
    await workflowApi.create(spec)
    ElMessage.success('工作流已创建')
    dialogVisible.value = false
    createForm.slug = ''
    createForm.name = ''
    goEdit(slug)
  } catch (error) {
    ElMessage.error(extractApiError(error, '创建工作流失败，请核对输入后重试'))
  } finally {
    creating.value = false
  }
}

onMounted(fetchList)
</script>

<style lang="scss" scoped>
.blank-hint {
  width: 100%;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
.clone-source {
  font-size: 13px;
  color: var(--el-text-color-regular);
}
.workflow-page {
  padding: 16px;
  height: 100%;
  box-sizing: border-box;
  overflow-y: auto;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.page-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;

  .title {
    margin: 0;
    font-size: 18px;
    font-weight: 600;
  }

  .subtitle {
    color: var(--el-text-color-secondary);
    font-size: 12px;
  }
}

.page-actions {
  display: flex;
  gap: 8px;
}

.list-error {
  margin-top: 12px;
}

.workflow-grid {
  margin-top: 12px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 352px), 1fr));
  gap: 16px;
}

.page-empty {
  grid-column: 1 / -1;
}

.workflow-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  &.is-invalid {
    border-color: var(--el-color-danger-light-5);
  }

  :deep(.el-card__header) {
    padding: 10px 14px;
  }

  :deep(.el-card__body) {
    display: flex;
    flex: 1;
    flex-direction: column;
    padding: 12px 14px;
  }
}

.card-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.card-title-wrap {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-title {
  font-size: 16px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-badges {
  display: flex;
  gap: 4px;
  flex-shrink: 0;
}

.card-slug {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-desc {
  margin: 0 0 12px;
  font-size: 14px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 18px;
}

.card-stages {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 10px;
}

.stage-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 10px;
  background-color: var(--el-fill-color-light);
}

.stage-idx {
  color: var(--el-text-color-secondary);
}


.card-errors {
  margin-bottom: 10px;
  padding: 6px 8px;
  border-radius: 4px;
  background-color: var(--el-color-danger-light-9);

  .err-line {
    font-size: 12px;
    color: var(--el-color-danger);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .err-more {
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}

.card-footer {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  margin-top: auto;
  border-top: 1px solid var(--el-border-color-lighter);
  padding-top: 8px;
  gap: 8px;
}

.card-meta {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  flex-shrink: 0;
}

.card-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;

  .el-button {
    margin: 0;
    padding: 6px 8px;
    height: auto;
    min-height: 32px;
    font-size: 13px;
  }
}

@media (max-width: 768px) {
  .workflow-grid { grid-template-columns: minmax(0, 1fr); }
  .card-title-wrap, .card-badges { flex-wrap: wrap; }
  .card-title { white-space: normal; overflow-wrap: anywhere; }
  .card-ops .el-button { min-height: 40px; font-size: 14px; }
}
</style>
