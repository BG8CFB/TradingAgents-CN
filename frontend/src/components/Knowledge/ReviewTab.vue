<template>
  <div class="review-tab">
    <el-card shadow="never">
      <template #header>
        <div class="bar">
          <span class="bar-title">复盘记录与改进动作</span>
          <div class="bar-actions">
            <el-input v-model="filters.symbol" placeholder="股票代码" clearable style="width: 120px" @keyup.enter="load" />
            <el-select v-model="filters.status" placeholder="全部状态" clearable style="width: 120px" @change="load">
              <el-option v-for="(label, key) in STATUS_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
            <el-select v-model="filters.verdict" placeholder="全部结论" clearable style="width: 120px" @change="load">
              <el-option v-for="(label, key) in VERDICT_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
            <el-button @click="load">刷新</el-button>
            <el-button type="primary" @click="createFromVerificationVisible = true">从验证任务生成</el-button>
          </div>
        </div>
      </template>

      <el-table :data="items" v-loading="loading" stripe>
        <el-table-column label="标的 / 时点" width="180">
          <template #default="{ row }">
            <div>{{ row.symbol || '—' }} <span class="muted">{{ row.market || '' }}</span></div>
            <div class="muted">{{ row.as_of_date || '' }} {{ row.horizon || '' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="结论" width="90">
          <template #default="{ row }">
            <el-tag :type="verdictTagType(row.verdict)" size="small">{{ VERDICT_LABELS[row.verdict] || row.verdict }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="复盘摘要" min-width="260">
          <template #default="{ row }">
            <div class="clamp">{{ row.summary || row.why_right || row.why_wrong || '—' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">{{ STATUS_LABELS[row.status] || row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="关联" width="140">
          <template #default="{ row }">
            <span class="muted">知识 {{ (row.knowledge_entry_ids || []).length }} · 动作 {{ (row.improvement_action_ids || []).length }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openDetail(row.record_id)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-if="!loading && items.length === 0" description="暂无复盘记录" :image-size="56" />
      <div v-if="total > 0" class="pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next"
          @size-change="load"
          @current-change="load"
        />
      </div>
    </el-card>

    <!-- 从验证任务生成草稿 -->
    <el-dialog v-model="createFromVerificationVisible" title="从验证任务生成复盘草稿" width="min(480px, 92vw)">
      <el-form label-width="110px">
        <el-form-item label="验证任务 ID" required>
          <el-input v-model="verifyIdInput" placeholder="verification_id" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createFromVerificationVisible = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="createFromVerification">生成草稿</el-button>
      </template>
    </el-dialog>

    <!-- 详情 -->
    <el-dialog v-model="detailVisible" title="复盘详情" width="min(820px, 92vw)" destroy-on-close>
      <template v-if="detail">
        <el-descriptions :column="width < 640 ? 1 : 3" border size="small" class="mb-12 detail-desc">
          <el-descriptions-item label="标的">{{ detail.symbol || '—' }} {{ detail.market || '' }}</el-descriptions-item>
          <el-descriptions-item label="时点">{{ detail.as_of_date || '—' }} {{ detail.horizon || '' }}</el-descriptions-item>
          <el-descriptions-item label="状态">{{ STATUS_LABELS[detail.status || ''] || detail.status }}</el-descriptions-item>
        </el-descriptions>

        <el-form :model="form" label-width="100px" :disabled="detail.status === 'approved'">
          <el-form-item label="结论">
            <el-radio-group v-model="form.verdict">
              <el-radio-button value="accurate">准确</el-radio-button>
              <el-radio-button value="partial">部分准确</el-radio-button>
              <el-radio-button value="inaccurate">不准确</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="做对的地方">
            <el-input v-model="form.why_right" type="textarea" :rows="3" />
          </el-form-item>
          <el-form-item label="做错的地方">
            <el-input v-model="form.why_wrong" type="textarea" :rows="3" />
          </el-form-item>
          <el-row :gutter="12">
            <el-col :xs="24" :sm="12">
              <el-form-item label="可控因素">
                <el-select v-model="form.controllable_factors" multiple style="width: 100%">
                  <el-option v-for="(label, key) in CONTROLLABLE_LABELS" :key="key" :label="label" :value="key" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="12">
              <el-form-item label="不可控因素">
                <el-select v-model="form.uncontrollable_factors" multiple style="width: 100%">
                  <el-option v-for="(label, key) in UNCONTROLLABLE_LABELS" :key="key" :label="label" :value="key" />
                </el-select>
              </el-form-item>
            </el-col>
          </el-row>
          <el-form-item label="总结">
            <el-input v-model="form.summary" type="textarea" :rows="3" />
          </el-form-item>
        </el-form>

        <div class="detail-actions">
          <el-button v-if="detail.status !== 'approved'" type="primary" :loading="busy" @click="saveDetail">保存</el-button>
          <el-button v-if="detail.status === 'draft'" type="warning" :loading="busy" @click="submitDetail">提交审核</el-button>
          <el-button v-if="detail.status === 'submitted'" type="success" :loading="busy" @click="approveDetail">通过</el-button>
          <el-button v-if="detail.status === 'approved'" type="primary" plain :loading="busy" @click="promoteDetail">晋升为知识条目</el-button>
          <span v-if="(detail.knowledge_entry_ids || []).length" class="muted">已关联知识条目：{{ (detail.knowledge_entry_ids || []).join(', ') }}</span>
        </div>

        <el-divider content-position="left">改进动作</el-divider>
        <el-table :data="detail.actions || []" size="small" border :show-header="false" empty-text="暂无改进动作">
          <el-table-column label="改进动作与证据">
            <template #default="{ row }">
              <div class="action-record">
                <div class="action-overview">
                  <strong>{{ ACTION_TYPE_LABELS[row.type] || row.type }} · {{ row.target || '未指定对象' }}</strong>
                  <div>{{ row.description }}</div>
                  <el-select
                    :model-value="row.status"
                    aria-label="改进动作状态"
                    size="small"
                    :disabled="!!statusSaving || !!saving"
                    @change="(v: string) => changeActionStatus(row, v)"
                  >
                    <el-option v-for="(label, key) in ACTION_STATUS_LABELS" :key="key" :label="label" :value="key" />
                  </el-select>
                </div>
                <div v-if="editingActionId !== row.action_id" class="evidence-view">
                  <div class="evidence-line"><span class="muted">验收标准：</span>{{ row.acceptance || '未填写' }}</div>
                  <div class="evidence-line"><span class="muted">关联提交：</span><span class="path-text">{{ row.linked_commit || '未记录' }}</span></div>
                  <div class="evidence-line"><span class="muted">关联文件：</span><span class="path-text">{{ row.linked_file || '未记录' }}</span></div>
                  <div class="evidence-line"><span class="muted">验证时间：</span>{{ formatVerifiedAt(row.verified_at) }}</div>
                  <el-button link type="primary" size="small" :disabled="!!saving" @click="startEditAction(row)">补录验收与证据</el-button>
                </div>
                <div v-else class="action-editor">
                  <el-input v-model="draft.acceptance" size="small" type="textarea" :rows="2" maxlength="4000" aria-label="验收标准" placeholder="验收标准" />
                  <el-input v-model="draft.linked_commit" size="small" maxlength="100" aria-label="关联提交" placeholder="关联 commit（如 abc1234）" />
                  <el-input v-model="draft.linked_file" size="small" maxlength="500" aria-label="关联文件" placeholder="关联文件（仓库路径）" />
                  <div class="action-editor-actions">
                    <el-button
                      type="primary"
                      size="small"
                      :loading="saving?.actionId === row.action_id && saving?.kind === 'save'"
                      :disabled="!!saving"
                      @click="saveActionEvidence(row)"
                    >保存</el-button>
                    <el-button
                      size="small"
                      :loading="saving?.actionId === row.action_id && saving?.kind === 'verify'"
                      :disabled="!!saving"
                      @click="recordActionVerification(row)"
                    >记录本次验证时间</el-button>
                    <el-button size="small" text :disabled="!!saving" @click="resetActionEditor">取消</el-button>
                  </div>
                </div>
              </div>
            </template>
          </el-table-column>
        </el-table>
        <div class="add-action">
          <el-select v-model="newAction.type" placeholder="类型" size="small" style="width: 110px">
            <el-option v-for="(label, key) in ACTION_TYPE_LABELS" :key="key" :label="label" :value="key" />
          </el-select>
          <el-input v-model="newAction.target" placeholder="对象（如 role:bull）" size="small" style="width: 140px" />
          <el-input v-model="newAction.description" placeholder="动作描述（必填）" size="small" style="flex: 1" />
          <el-input v-model="newAction.acceptance" placeholder="验收标准" size="small" style="width: 160px" />
          <el-button type="primary" size="small" :loading="busy" @click="addAction">添加</el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useWindowSize } from '@vueuse/core'
import { ElMessage } from 'element-plus'
import {
  approveReviewRecord,
  createImprovementAction,
  createReviewFromVerification,
  getReviewRecord,
  listReviewRecords,
  promoteReviewRecord,
  submitReviewRecord,
  updateImprovementAction,
  updateReviewRecord,
  type ImprovementAction,
  type ReviewRecord
} from '@/api/review'

const { width } = useWindowSize()
const STATUS_LABELS: Record<string, string> = { draft: '草稿', submitted: '已提交', approved: '已通过' }
const VERDICT_LABELS: Record<string, string> = { accurate: '准确', partial: '部分准确', inaccurate: '不准确' }
const CONTROLLABLE_LABELS: Record<string, string> = {
  data: '数据',
  prompt: '提示词',
  role: '角色',
  rule: '规则',
  flow: '流程',
  screening: '筛选',
  other: '其他'
}
const UNCONTROLLABLE_LABELS: Record<string, string> = {
  external_event: '外部事件',
  market_regime: '市场环境',
  other: '其他'
}
const ACTION_TYPE_LABELS: Record<string, string> = {
  data_gap: '数据缺口',
  prompt: '提示词',
  role: '角色',
  rule: '规则',
  flow: '流程',
  screening: '筛选',
  other: '其他'
}
const ACTION_STATUS_LABELS: Record<string, string> = {
  open: '待处理',
  in_progress: '进行中',
  done: '已完成',
  rejected: '已拒绝'
}

const items = ref<ReviewRecord[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const busy = ref(false)
const filters = reactive({ symbol: '', status: '', verdict: '' })

const load = async () => {
  loading.value = true
  try {
    const res = await listReviewRecords({
      symbol: filters.symbol.trim() || undefined,
      status: filters.status || undefined,
      verdict: filters.verdict || undefined,
      page: page.value,
      page_size: pageSize.value
    })
    items.value = res.data?.items || []
    total.value = res.data?.total || 0
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载复盘记录失败')
  } finally {
    loading.value = false
  }
}

// ── 从验证任务生成 ──
const route = useRoute()
const router = useRouter()
const createFromVerificationVisible = ref(false)
const verifyIdInput = ref('')

// 只预填，必须由用户点击生成草稿。读后移除来源编号，避免刷新时再次弹出。
watch(
  () => route.query.verification_id,
  (value) => {
    if (typeof value !== 'string' || !value.trim()) return
    verifyIdInput.value = value.trim()
    createFromVerificationVisible.value = true
    const nextQuery = { ...route.query }
    delete nextQuery.verification_id
    void router.replace({ query: nextQuery })
  },
  { immediate: true },
)

const createFromVerification = async () => {
  if (!verifyIdInput.value.trim()) {
    ElMessage.warning('请输入验证任务 ID')
    return
  }
  busy.value = true
  try {
    const res = await createReviewFromVerification(verifyIdInput.value.trim())
    ElMessage.success('复盘草稿已生成')
    createFromVerificationVisible.value = false
    verifyIdInput.value = ''
    await load()
    if (res.data?.record_id) await openDetail(res.data.record_id)
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '生成失败')
  } finally {
    busy.value = false
  }
}

// ── 详情 ──
const detailVisible = ref(false)
const detail = ref<ReviewRecord | null>(null)
const form = reactive({
  verdict: 'partial' as 'accurate' | 'partial' | 'inaccurate',
  why_right: '',
  why_wrong: '',
  controllable_factors: [] as string[],
  uncontrollable_factors: [] as string[],
  summary: ''
})
const newAction = reactive({ type: 'rule', target: '', description: '', acceptance: '' })

interface ActionDraft {
  acceptance: string
  linked_commit: string
  linked_file: string
}
const editingActionId = ref<string | null>(null)
const draft = reactive<ActionDraft>({ acceptance: '', linked_commit: '', linked_file: '' })
const saving = ref<{ recordId: string; actionId: string; kind: 'save' | 'verify' } | null>(null)
const statusSaving = ref<string | null>(null)

const resetActionEditor = () => {
  editingActionId.value = null
  draft.acceptance = ''
  draft.linked_commit = ''
  draft.linked_file = ''
}

const startEditAction = (row: ImprovementAction) => {
  if (saving.value) return
  editingActionId.value = row.action_id
  draft.acceptance = row.acceptance || ''
  draft.linked_commit = row.linked_commit || ''
  draft.linked_file = row.linked_file || ''
}

const evidencePayload = () => ({
  acceptance: draft.acceptance.trim(),
  linked_commit: draft.linked_commit.trim(),
  linked_file: draft.linked_file.trim()
})

// 验证时间和关联字段均以服务端确认的值为准。
const submitActionEvidence = async (
  row: ImprovementAction,
  kind: 'save' | 'verify',
  payload: Record<string, unknown>,
  successMsg: string
) => {
  const current = detail.value
  if (!current || saving.value) return
  const recordId = current.record_id
  const actionId = row.action_id
  saving.value = { recordId, actionId, kind }
  try {
    const { data } = await updateImprovementAction(actionId, payload)
    if (detail.value?.record_id !== recordId || data.action_id !== actionId) return
    const saved = detail.value.actions?.find(item => item.action_id === actionId)
    if (saved) Object.assign(saved, data)
    if (editingActionId.value === actionId) resetActionEditor()
    ElMessage.success(successMsg)
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '保存失败，输入已保留')
  } finally {
    saving.value = null
  }
}

const saveActionEvidence = (row: ImprovementAction) => {
  if (editingActionId.value !== row.action_id) return
  return submitActionEvidence(row, 'save', evidencePayload(), '验收与证据已保存')
}

// 验证时间只在用户显式点击时写入，不随状态变更自动推断。
const recordActionVerification = (row: ImprovementAction) => {
  if (editingActionId.value !== row.action_id) return
  return submitActionEvidence(
    row,
    'verify',
    { ...evidencePayload(), verified_at: new Date().toISOString() },
    '已记录本次验证时间'
  )
}

const formatVerifiedAt = (value?: string | null) => {
  if (!value) return '未记录'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

const openDetail = async (recordId: string) => {
  resetActionEditor()
  statusSaving.value = null
  try {
    const res = await getReviewRecord(recordId)
    const d = res.data
    detail.value = d
    resetActionEditor()
    form.verdict = d.verdict || 'partial'
    form.why_right = d.why_right || ''
    form.why_wrong = d.why_wrong || ''
    form.controllable_factors = [...(d.controllable_factors || [])]
    form.uncontrollable_factors = [...(d.uncontrollable_factors || [])]
    form.summary = d.summary || ''
    detailVisible.value = true
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载详情失败')
  }
}

const saveDetail = async () => {
  if (!detail.value) return
  busy.value = true
  try {
    const res = await updateReviewRecord(detail.value.record_id, { ...form })
    detail.value = { ...detail.value, ...res.data }
    ElMessage.success('已保存')
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '保存失败')
  } finally {
    busy.value = false
  }
}

const submitDetail = async () => {
  if (!detail.value) return
  busy.value = true
  try {
    const res = await submitReviewRecord(detail.value.record_id)
    detail.value = { ...detail.value, ...res.data }
    ElMessage.success('已提交')
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '提交失败')
  } finally {
    busy.value = false
  }
}

const approveDetail = async () => {
  if (!detail.value) return
  busy.value = true
  try {
    const res = await approveReviewRecord(detail.value.record_id)
    detail.value = { ...detail.value, ...res.data }
    ElMessage.success('已通过')
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '操作失败')
  } finally {
    busy.value = false
  }
}

const promoteDetail = async () => {
  if (!detail.value) return
  busy.value = true
  try {
    const id = detail.value.record_id
    const { data } = await promoteReviewRecord(id)
    if (detail.value?.record_id === id) {
      detail.value = { ...detail.value, ...data.review_record }
    }
    ElMessage.success(data.entry.review_status === 'pending_review' ? '已关联知识条目，等待审核' : '已关联现有知识条目')
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '晋升失败')
  } finally {
    busy.value = false
  }
}

const addAction = async () => {
  if (!detail.value) return
  if (!newAction.description.trim()) {
    ElMessage.warning('请填写动作描述')
    return
  }
  busy.value = true
  try {
    await createImprovementAction(detail.value.record_id, {
      type: newAction.type,
      target: newAction.target.trim() || undefined,
      description: newAction.description.trim(),
      acceptance: newAction.acceptance.trim() || undefined
    })
    newAction.target = ''
    newAction.description = ''
    newAction.acceptance = ''
    ElMessage.success('改进动作已添加')
    await Promise.all([reloadDetail(), load()])
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '添加失败')
  } finally {
    busy.value = false
  }
}

const changeActionStatus = async (row: ImprovementAction, status: string) => {
  if (statusSaving.value === row.action_id) return
  statusSaving.value = row.action_id
  try {
    const res = await updateImprovementAction(row.action_id, { status })
    row.status = (res.data?.status || status) as ImprovementAction['status']
    ElMessage.success('状态已更新')
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '更新失败')
  } finally {
    if (statusSaving.value === row.action_id) statusSaving.value = null
  }
}

const reloadDetail = async () => {
  if (!detail.value) return
  const id = detail.value.record_id
  const res = await getReviewRecord(id)
  if (detail.value?.record_id !== id) return
  detail.value = { ...detail.value, ...res.data }
  if (
    editingActionId.value &&
    !(detail.value.actions || []).some((a) => a.action_id === editingActionId.value)
  ) {
    resetActionEditor()
  }
}

const verdictTagType = (v?: string): 'success' | 'warning' | 'danger' | 'info' => {
  if (v === 'accurate') return 'success'
  if (v === 'partial') return 'warning'
  if (v === 'inaccurate') return 'danger'
  return 'info'
}
const statusTagType = (s?: string): 'success' | 'warning' | 'info' => {
  if (s === 'approved') return 'success'
  if (s === 'submitted') return 'warning'
  return 'info'
}

onMounted(() => {
  load()
})
</script>

<style scoped>
.bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.bar-title {
  font-weight: 600;
}
.bar-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.mb-12 {
  margin-bottom: 12px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.clamp {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  white-space: pre-wrap;
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
.detail-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 4px;
  flex-wrap: wrap;
}
.add-action {
  display: flex;
  gap: 8px;
  margin-top: 10px;
  align-items: center;
  flex-wrap: wrap;
}
.action-record {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 3fr);
  gap: 12px;
  padding: 8px 4px;
  overflow-wrap: anywhere;
}
.action-overview {
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}
.action-overview .el-select {
  max-width: 135px;
}
.evidence-line {
  line-height: 1.5;
  word-break: break-word;
}
.path-text {
  overflow-wrap: anywhere;
  word-break: break-all;
}
.action-editor {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.action-editor-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
@media (max-width: 639px) {
  .action-record {
    grid-template-columns: minmax(0, 1fr);
  }
  .add-action {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
  }
  .add-action :deep(.el-input),
  .add-action :deep(.el-select) {
    width: 100% !important;
  }
  .detail-actions .muted {
    overflow-wrap: anywhere;
  }
  .detail-desc :deep(.el-descriptions__label) {
    white-space: nowrap;
  }
  .detail-desc :deep(.el-descriptions__content) {
    word-break: break-word;
  }
}
</style>
