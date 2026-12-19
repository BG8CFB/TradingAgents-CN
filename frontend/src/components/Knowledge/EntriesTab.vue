<template>
  <div class="entries-tab">
    <el-card shadow="never">
      <template #header>
        <div class="bar">
          <span class="bar-title">经验知识条目</span>
          <div class="bar-actions">
            <el-input v-model="filters.search" placeholder="语义/关键词检索" clearable style="width: 180px" @keyup.enter="runSearch" />
            <el-input v-model="filters.as_of" placeholder="as_of(YYYY-MM-DD)" clearable style="width: 150px" />
            <el-select v-model="filters.status" placeholder="全部状态" clearable style="width: 130px" @change="load">
              <el-option v-for="(label, key) in STATUS_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
            <el-select v-model="filters.attribution_category" placeholder="归因分类" clearable style="width: 130px" @change="load">
              <el-option v-for="(label, key) in CATEGORY_LABELS" :key="key" :label="label" :value="key" />
            </el-select>
            <el-button type="primary" @click="runSearch">检索</el-button>
            <el-button @click="resetFilters">重置</el-button>
            <el-button type="success" @click="openEdit()">新建条目</el-button>
          </div>
        </div>
      </template>

      <el-alert
        v-if="semanticMode"
        type="info"
        :closable="false"
        show-icon
        :title="`检索模式：${semanticInfo.semantic ? '语义检索' : '关键词/过滤降级'}，命中 ${semanticInfo.count ?? items.length} 条，注入文本 ${semanticInfo.injected_chars ?? 0} 字符（仅包含截至查询日已发布且未过期的审核通过版本）`"
        class="mb-12"
      />

      <el-table :data="items" v-loading="loading" stripe>
        <el-table-column label="教训 / 结论" min-width="320">
          <template #default="{ row }">
            <div class="lesson-text">{{ row.lesson }}</div>
            <div class="sub-line">
              <el-tag v-for="t in (row.tags || [])" :key="t" size="small" effect="plain" class="tag">{{ t }}</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="归因" width="110">
          <template #default="{ row }">{{ CATEGORY_LABELS[row.attribution?.category] || row.attribution?.category || '—' }}</template>
        </el-table-column>
        <el-table-column label="场景" width="140">
          <template #default="{ row }">
            <div>{{ row.scene?.industry || '—' }}</div>
            <div class="muted">{{ row.scene?.horizon || '' }} {{ row.scene?.market_regime || '' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="80">
          <template #default="{ row }">{{ Number(row.confidence ?? 0).toFixed(2) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.review_status)" size="small">{{ STATUS_LABELS[row.review_status] || row.review_status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="version" label="版本" width="64" />
        <el-table-column prop="citation_count" label="注入次数" width="98">
          <template #header>
            <el-tooltip content="提供给智能体的次数。正文是否引用请查看报告证据。" placement="top">
              <span>注入次数</span>
            </el-tooltip>
          </template>
          <template #default="{ row }">{{ row.citation_count ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="300" fixed="right">
          <template #default="{ row }">
            <el-button link size="small" @click="openEdit(row)">编辑</el-button>
            <el-button v-if="['draft', 'rejected', 'expired'].includes(row.review_status)" link size="small" type="primary" @click="doReview(row, 'submit')">提交审核</el-button>
            <el-button v-if="row.review_status === 'pending_review'" link size="small" type="success" @click="doReview(row, 'approve')">通过</el-button>
            <el-button v-if="row.review_status === 'pending_review'" link size="small" type="danger" @click="doReview(row, 'reject')">驳回</el-button>
            <el-button v-if="row.review_status === 'approved'" link size="small" type="warning" @click="doExpire(row)">失效</el-button>
            <el-button link size="small" @click="openRevisions(row)">修订</el-button>
            <el-dropdown trigger="click" @command="(cmd: string) => onMore(cmd, row)">
              <el-button link size="small">更多</el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="merge">合并到…</el-dropdown-item>
                  <el-dropdown-item command="conflict">标记冲突…</el-dropdown-item>
                  <el-dropdown-item command="reopen">重新打开</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-if="!loading && items.length === 0" description="暂无知识条目" :image-size="56" />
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

    <!-- 新建/编辑 -->
    <el-dialog v-model="editVisible" :title="editForm.entry_id ? '编辑知识条目' : '新建知识条目'" width="640px" destroy-on-close>
      <el-form :model="editForm" label-width="96px">
        <el-form-item label="教训/结论" required>
          <el-input v-model="editForm.lesson" type="textarea" :rows="5" placeholder="写下可复用的教训/结论" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="归因分类">
              <el-select v-model="editForm.category" style="width: 100%">
                <el-option v-for="(label, key) in CATEGORY_LABELS" :key="key" :label="label" :value="key" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="置信度">
              <el-input-number v-model="editForm.confidence" :min="0" :max="1" :step="0.05" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="行业">
              <el-input v-model="editForm.industry" placeholder="可选" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="期限">
              <el-select v-model="editForm.horizon" placeholder="可选" clearable style="width: 100%">
                <el-option label="短线" value="short" />
                <el-option label="中线" value="mid" />
                <el-option label="长线" value="long" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="生效日">
              <el-date-picker v-model="editForm.valid_from" type="date" value-format="YYYY-MM-DD" style="width: 100%" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="失效日">
              <el-date-picker v-model="editForm.valid_until" type="date" value-format="YYYY-MM-DD" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="标签">
          <el-select v-model="editForm.tags" multiple filterable allow-create default-first-option placeholder="回车添加标签" style="width: 100%" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveEntry">保存</el-button>
      </template>
    </el-dialog>

    <!-- 修订历史 -->
    <el-dialog v-model="revVisible" title="修订历史" width="720px">
      <el-table :data="revisions" size="small" border max-height="420">
        <el-table-column prop="version" label="版本" width="70" />
        <el-table-column label="时间" width="180">
          <template #default="{ row }">{{ row.created_at || '—' }}</template>
        </el-table-column>
        <el-table-column label="操作人" width="120">
          <template #default="{ row }">{{ row.actor || '—' }}</template>
        </el-table-column>
        <el-table-column label="内容摘要" min-width="280">
          <template #default="{ row }">
            {{ (row.snapshot || row.entry || {}).lesson || JSON.stringify(row.snapshot || row.entry || {}).slice(0, 120) }}
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createKnowledgeEntry,
  expireKnowledgeEntry,
  getKnowledgeEntryRevisions,
  listKnowledgeEntries,
  markKnowledgeEntryConflict,
  mergeKnowledgeEntry,
  reviewKnowledgeEntry,
  updateKnowledgeEntry,
  type KnowledgeEntry
} from '@/api/knowledgeEntries'

const STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  pending_review: '待审核',
  approved: '已通过',
  rejected: '已驳回',
  expired: '已失效',
  merged: '已合并'
}
const CATEGORY_LABELS: Record<string, string> = {
  data_missing: '数据缺失',
  info_lag: '信息滞后',
  reasoning_bias: '推理偏差',
  rule_defect: '规则缺陷',
  external_event: '外部事件',
  model_limitation: '模型局限',
  other: '其他'
}

const items = ref<KnowledgeEntry[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const filters = reactive({
  search: '',
  as_of: '',
  status: '',
  attribution_category: ''
})
const semanticMode = ref(false)
const semanticInfo = reactive<{ semantic?: boolean; count?: number; injected_chars?: number }>({})

const load = async () => {
  loading.value = true
  semanticMode.value = false
  try {
    const res = await listKnowledgeEntries({
      status: filters.status || undefined,
      attribution_category: filters.attribution_category || undefined,
      page: page.value,
      page_size: pageSize.value
    })
    items.value = res.data?.items || []
    total.value = res.data?.total || 0
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载知识条目失败')
  } finally {
    loading.value = false
  }
}

const runSearch = async () => {
  if (!filters.search.trim()) {
    await load()
    return
  }
  loading.value = true
  try {
    const res = await listKnowledgeEntries({
      search: filters.search.trim(),
      as_of: filters.as_of.trim() || undefined,
      status: filters.status || undefined,
      attribution_category: filters.attribution_category || undefined,
      top_k: 10
    })
    const data = res.data as unknown as {
      items?: KnowledgeEntry[]
      total?: number
      semantic?: boolean
      injected_chars?: number
    }
    items.value = (data?.items || []) as KnowledgeEntry[]
    total.value = data?.total || items.value.length
    semanticMode.value = true
    semanticInfo.semantic = data?.semantic
    semanticInfo.count = data?.total
    semanticInfo.injected_chars = data?.injected_chars
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '检索失败')
  } finally {
    loading.value = false
  }
}

const resetFilters = () => {
  filters.search = ''
  filters.as_of = ''
  filters.status = ''
  filters.attribution_category = ''
  page.value = 1
  load()
}

// ── 新建/编辑 ──
const editVisible = ref(false)
const saving = ref(false)
const editForm = reactive({
  entry_id: '',
  lesson: '',
  category: 'other',
  confidence: 0.5,
  industry: '',
  horizon: '',
  valid_from: '',
  valid_until: '',
  tags: [] as string[]
})

const openEdit = (row?: KnowledgeEntry) => {
  if (row) {
    editForm.entry_id = row.entry_id
    editForm.lesson = row.lesson || ''
    editForm.category = row.attribution?.category || 'other'
    editForm.confidence = Number(row.confidence ?? 0.5)
    editForm.industry = String(row.scene?.industry || '')
    editForm.horizon = String(row.scene?.horizon || '')
    editForm.valid_from = row.valid_from || ''
    editForm.valid_until = row.valid_until || ''
    editForm.tags = [...(row.tags || [])]
  } else {
    editForm.entry_id = ''
    editForm.lesson = ''
    editForm.category = 'other'
    editForm.confidence = 0.5
    editForm.industry = ''
    editForm.horizon = ''
    editForm.valid_from = ''
    editForm.valid_until = ''
    editForm.tags = []
  }
  editVisible.value = true
}

const saveEntry = async () => {
  if (!editForm.lesson.trim()) {
    ElMessage.warning('请填写教训/结论')
    return
  }
  saving.value = true
  const payload = {
    lesson: editForm.lesson.trim(),
    attribution: { category: editForm.category },
    scene: {
      industry: editForm.industry.trim() || undefined,
      horizon: editForm.horizon || undefined,
      tags: editForm.tags
    },
    confidence: editForm.confidence,
    tags: editForm.tags,
    valid_from: editForm.valid_from || null,
    valid_until: editForm.valid_until || null
  }
  try {
    if (editForm.entry_id) {
      await updateKnowledgeEntry(editForm.entry_id, payload)
    } else {
      await createKnowledgeEntry(payload)
    }
    ElMessage.success('已保存')
    editVisible.value = false
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '保存失败')
  } finally {
    saving.value = false
  }
}

// ── 审核与治理 ──
const doReview = async (row: KnowledgeEntry, action: 'submit' | 'approve' | 'reject' | 'reopen') => {
  try {
    await reviewKnowledgeEntry(row.entry_id, action)
    ElMessage.success('状态已更新')
    await load()
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '操作失败')
  }
}

const doExpire = async (row: KnowledgeEntry) => {
  try {
    const { value } = await ElMessageBox.prompt('失效原因（可选）', '失效条目', { inputPlaceholder: '可选' })
    await expireKnowledgeEntry(row.entry_id, value || undefined)
    ElMessage.success('条目已失效')
    await load()
  } catch (e: unknown) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error((e as Error)?.message || '失效失败')
  }
}

const onMore = async (cmd: string, row: KnowledgeEntry) => {
  if (cmd === 'reopen') {
    await doReview(row, 'reopen')
    return
  }
  try {
    const { value } = await ElMessageBox.prompt(
      cmd === 'merge' ? '输入目标条目 ID（当前条目将并入目标）' : '输入冲突条目 ID',
      cmd === 'merge' ? '合并条目' : '标记冲突',
      { inputPlaceholder: 'entry_id' }
    )
    if (!value?.trim()) return
    if (cmd === 'merge') {
      await mergeKnowledgeEntry(row.entry_id, value.trim())
    } else {
      await markKnowledgeEntryConflict(row.entry_id, value.trim())
    }
    ElMessage.success('操作成功')
    await load()
  } catch (e: unknown) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error((e as Error)?.message || '操作失败')
  }
}

// ── 修订历史 ──
const revVisible = ref(false)
const revisions = ref<Record<string, unknown>[]>([])
const openRevisions = async (row: KnowledgeEntry) => {
  try {
    const res = await getKnowledgeEntryRevisions(row.entry_id)
    revisions.value = (res.data as unknown as Record<string, unknown>[]) || []
    revVisible.value = true
  } catch (e: unknown) {
    ElMessage.error((e as Error)?.message || '加载修订历史失败')
  }
}

const statusTagType = (s: string): 'success' | 'warning' | 'danger' | 'info' => {
  if (s === 'approved') return 'success'
  if (s === 'pending_review') return 'warning'
  if (s === 'rejected') return 'danger'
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
.lesson-text {
  white-space: pre-wrap;
  line-height: 1.5;
}
.sub-line {
  margin-top: 4px;
}
.tag {
  margin-right: 4px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
</style>
