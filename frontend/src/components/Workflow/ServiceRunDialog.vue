<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="min(760px, 94vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!executing"
    :show-close="!executing"
    destroy-on-close
    append-to-body
    class="service-run-dialog-root"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div v-loading="loadingSpec" class="service-run-dialog">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="生成预览不会写入数据。确认执行后，系统将保存本次操作和运行记录。"
      />

      <el-alert v-if="specError" type="error" :closable="false" show-icon :title="specError">
        <el-button size="small" @click="init">重试加载</el-button>
      </el-alert>

      <el-empty
        v-else-if="!loadingSpec && !nodes.length"
        description="该工作流没有可执行的业务节点"
        :image-size="64"
      />

      <template v-else-if="!loadingSpec">
        <el-alert
          v-if="missingSpecHash"
          type="warning"
          :closable="false"
          show-icon
          title="未获取到工作流版本标识 spec_hash，已禁止预览和执行；请关闭后重新打开流程。"
        />

        <div class="node-line">
          <span class="node-line-label">执行节点</span>
          <el-tag v-for="node in nodes" :key="node" size="small" effect="plain">
            {{ SERVICE_NODE_LABELS[node] || node }}（{{ node }}）
          </el-tag>
        </div>

        <!-- 筛选 -->
        <template v-if="workflowMode === 'screening'">
          <el-form label-position="top" size="small" class="run-form" @submit.prevent>
            <div class="form-grid">
              <el-form-item label="策略模板（strategy_id）">
                <el-select
                  v-model="screeningForm.strategy_id"
                  filterable
                  clearable
                  :loading="strategiesLoading"
                  placeholder="留空则使用条件 DSL"
                  style="width: 100%"
                >
                  <el-option
                    v-for="opt in strategies"
                    :key="opt.id"
                    :value="opt.id"
                    :label="`${opt.name || opt.id}（${opt.id}）`"
                  />
                </el-select>
                <div v-if="strategiesError" class="form-hint is-error">{{ strategiesError }}</div>
              </el-form-item>
              <el-form-item label="截止日（date）">
                <el-date-picker
                  v-model="screeningForm.date"
                  type="date"
                  value-format="YYYY-MM-DD"
                  format="YYYY-MM-DD"
                  placeholder="留空 = 最新交易日"
                  :disabled-date="isFutureDate"
                  clearable
                  style="width: 100%"
                />
                <div class="form-hint">指定筛选使用的历史截止日，不得晚于今天</div>
              </el-form-item>
              <el-form-item label="市场">
                <span>A 股（CN）</span>
              </el-form-item>
              <el-form-item label="返回数量（limit）">
                <el-input-number v-model="screeningForm.limit" :min="1" :max="500" :step="10" controls-position="right" />
              </el-form-item>
              <el-form-item label="偏移（offset）">
                <el-input-number v-model="screeningForm.offset" :min="0" :step="10" controls-position="right" />
              </el-form-item>
              <el-form-item label="价格口径">
                <span>行情用原价，技术序列按窗口末日对齐</span>
              </el-form-item>
              <el-form-item label="打分口径（score_style）">
                <el-select v-model="screeningForm.score_style" clearable placeholder="不指定" style="width: 100%">
                  <el-option label="短线 short_term" value="short_term" />
                  <el-option label="均衡 balanced" value="balanced" />
                  <el-option label="价值 value" value="value" />
                </el-select>
              </el-form-item>
              <el-form-item label="排除新股天数（exclude_new_days）">
                <el-input-number v-model="screeningForm.exclude_new_days" :min="0" :max="1000" :step="10" controls-position="right" />
              </el-form-item>
              <el-form-item label="排除 ST（exclude_st）">
                <el-switch v-model="screeningForm.exclude_st" />
              </el-form-item>
              <el-form-item label="排除停牌（exclude_suspended）">
                <el-switch v-model="screeningForm.exclude_suspended" />
              </el-form-item>
            </div>
            <el-form-item label="条件 DSL（conditions，JSON 对象）">
              <el-input
                v-model="screeningForm.conditionsText"
                type="textarea"
                :rows="4"
                placeholder='例：{"logic":"AND","children":[{"field":"pe_ttm","operator":"<=","value":20}]}'
              />
              <div class="form-hint">与策略模板可同时填写（作为附加条件）；留空则不传 conditions</div>
            </el-form-item>
            <el-collapse>
              <el-collapse-item title="高级参数" name="advanced">
                <div class="form-grid">
                  <el-form-item label="universe（JSON 对象）">
                    <el-input
                      v-model="screeningForm.universeText"
                      type="textarea"
                      :rows="3"
                      placeholder='可选：{"industries":["银行"],"symbols":["600519"]}'
                    />
                  </el-form-item>
                  <el-form-item label="order_by（JSON 数组）">
                    <el-input
                      v-model="screeningForm.orderByText"
                      type="textarea"
                      :rows="3"
                      placeholder='可选：[{"field":"pe_ttm","direction":"asc"}]'
                    />
                  </el-form-item>
                </div>
                <el-form-item label="数据库优化（use_database_optimization）">
                  <el-switch v-model="screeningForm.use_database_optimization" />
                </el-form-item>
              </el-collapse-item>
            </el-collapse>
          </el-form>
        </template>

        <!-- 验证评分 / 人工复核 -->
        <template v-else-if="workflowMode === 'verification'">
          <el-form label-position="top" size="small" class="run-form" @submit.prevent>
            <el-form-item label="验证任务 task_id（必填）" required>
              <div class="task-query-row">
                <el-input
                  v-model="verificationForm.task_id"
                  clearable
                  placeholder="粘贴验证任务 task_id，查询结果后再复核"
                  @keyup.enter="loadVerificationTask"
                />
                <el-button :loading="taskLoading" @click="loadVerificationTask">查询任务</el-button>
              </div>
              <div class="form-hint">先查询任务并校验已有评分结果；只读查询，不产生副作用。复核会绑定查询到的最新任务版本，任务变更时需重新查询。</div>
            </el-form-item>

            <el-alert v-if="taskError" type="error" :closable="false" show-icon :title="taskError" />

            <template v-if="taskLoadedMatches">
              <el-descriptions :column="2" border size="small" class="task-meta">
                <el-descriptions-item label="标的">{{ loadedTask?.symbol || '—' }}（{{ loadedTask?.market || '—' }}）</el-descriptions-item>
                <el-descriptions-item label="截止日">{{ loadedTask?.as_of_date || '—' }}</el-descriptions-item>
                <el-descriptions-item label="任务状态">
                  {{ TASK_STATUS_LABELS[loadedTask?.status || ''] || loadedTask?.status || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="期限">{{ HORIZON_LABELS[loadedTask?.horizon || ''] || loadedTask?.horizon || '—' }}</el-descriptions-item>
                <el-descriptions-item label="当时信号">
                  {{ formatValue(loadedTask?.decision?.signal) }} / 置信度 {{ formatValue(loadedTask?.decision?.confidence) }}
                </el-descriptions-item>
                <el-descriptions-item label="结算结果">
                  收益 {{ formatValue(loadedTask?.outcome?.return_pct, '%') }} · 超额 {{ formatValue(loadedTask?.outcome?.alpha_pct, '%') }} · 方向 {{ formatValue(loadedTask?.outcome?.actual_direction) }}
                </el-descriptions-item>
                <el-descriptions-item label="初步评分" :span="2">
                  方向命中 {{ formatValue(loadedTask?.prelim_score?.direction_hit) }} ·
                  区间命中 {{ formatValue(loadedTask?.prelim_score?.range_hit) }} ·
                  置信度校准 {{ formatValue(loadedTask?.prelim_score?.confidence_calibrated) }} ·
                  结算状态 {{ formatValue(loadedTask?.prelim_score ? loadedTask?.outcome?.settlement_status : '未评分') }}
                </el-descriptions-item>
                <el-descriptions-item v-if="loadedTask?.review?.verdict" label="已有审核" :span="2">
                  {{ VERDICT_LABELS[String(loadedTask.review.verdict)] || loadedTask.review.verdict }} ·
                  {{ REVIEW_STATUS_LABELS[loadedTask.review.review_status || 'pending'] }} ·
                  {{ loadedTask.review.reviewer || '—' }} {{ formatTime(loadedTask.review.reviewed_at) }}
                </el-descriptions-item>
              </el-descriptions>

              <el-alert
                v-if="!taskPrecheck.ok"
                type="warning"
                :closable="false"
                show-icon
                :title="taskPrecheck.message"
              />
            </template>

            <template v-if="hasVerificationReview">
              <el-alert
                type="warning"
                :closable="false"
                show-icon
                title="复核边界：本次只保存待复核判定（review_status=pending），不会自动确认审核（不提交 reviewed）；确认复核须由审核人在验证页本人完成。"
              />
              <el-alert
                v-if="loadedTask?.review?.verdict"
                :type="loadedTask?.status === 'reviewed' || loadedTask?.review?.review_status === 'reviewed' ? 'error' : 'info'"
                :closable="false"
                show-icon
                :title="loadedTask?.status === 'reviewed' || loadedTask?.review?.review_status === 'reviewed'
                  ? '该任务已确认复核（reviewed），不能在业务执行中覆盖；如需修改请到验证页显式编辑。'
                  : '该任务已有待复核判定：本次执行会替换待复核内容并保持 pending，不会自动确认审核。'"
              />
              <div class="form-grid">
                <el-form-item label="审核判定 verdict" required>
                  <el-radio-group v-model="verificationForm.verdict">
                    <el-radio-button value="accurate">准确</el-radio-button>
                    <el-radio-button value="partial">部分准确</el-radio-button>
                    <el-radio-button value="inaccurate">不准确</el-radio-button>
                  </el-radio-group>
                </el-form-item>
                <el-form-item label="可控因素 controllable_factors">
                  <el-select
                    v-model="verificationForm.controllable_factors"
                    multiple
                    placeholder="可多选"
                    style="width: 100%"
                  >
                    <el-option
                      v-for="opt in CONTROLLABLE_FACTOR_OPTIONS"
                      :key="opt.value"
                      :label="opt.label"
                      :value="opt.value"
                    />
                  </el-select>
                </el-form-item>
              </div>
              <el-form-item label="审核理由 reason（必填，≤4000 字符）" required>
                <el-input
                  v-model="verificationForm.reason"
                  type="textarea"
                  :rows="3"
                  maxlength="4000"
                  show-word-limit
                  placeholder="依据上方评分结果与对照行情填写判定理由与证据"
                />
              </el-form-item>
              <el-form-item label="不可控因素 uncontrollable_factors">
                <el-select
                  v-model="verificationForm.uncontrollable_factors"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  placeholder="输入后回车添加，如：突发政策、行业黑天鹅（最多 20 条）"
                  style="width: 100%"
                />
              </el-form-item>
              <div class="form-hint">
                审核人以服务端登录身份记录，表单不提交 reviewer 等身份字段。
              </div>
            </template>
            <el-alert
              v-else
              type="info"
              :closable="false"
              show-icon
              title="当前流程仅包含评分节点：不提交审核内容。"
            />
          </el-form>
        </template>

        <!-- 复盘 / 知识沉淀 -->
        <template v-else-if="workflowMode === 'review'">
          <el-form label-position="top" size="small" class="run-form" @submit.prevent>
            <template v-if="hasReviewCreate">
              <el-form-item label="复盘记录来源">
                <el-radio-group v-model="reviewCreateForm.mode">
                  <el-radio-button value="verification">由验证任务生成</el-radio-button>
                  <el-radio-button value="manual">手动创建</el-radio-button>
                </el-radio-group>
              </el-form-item>
              <template v-if="reviewCreateForm.mode === 'verification'">
                <el-form-item label="验证任务编号 verification_id（必填）" required>
                  <el-input
                    v-model="reviewCreateForm.verification_id"
                    clearable
                    placeholder="已有复盘记录时按幂等规则返回既有记录"
                  />
                </el-form-item>
                <div class="form-hint">不覆盖他人已有记录：同一验证任务已有复盘时返回既有记录。</div>
              </template>
              <template v-else>
                <div class="form-grid">
                  <el-form-item label="标的代码 symbol（必填）" required>
                    <el-input v-model="reviewCreateForm.symbol" placeholder="如 600519" />
                  </el-form-item>
                  <el-form-item label="关联任务 task_id">
                    <el-input v-model="reviewCreateForm.task_id" placeholder="可选" />
                  </el-form-item>
                  <el-form-item label="市场 market">
                    <el-select v-model="reviewCreateForm.market" style="width: 100%">
                      <el-option label="CN" value="CN" />
                      <el-option label="HK" value="HK" />
                      <el-option label="US" value="US" />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="截止日 as_of_date">
                    <el-date-picker
                      v-model="reviewCreateForm.as_of_date"
                      type="date"
                      value-format="YYYY-MM-DD"
                      format="YYYY-MM-DD"
                      placeholder="YYYY-MM-DD"
                      :disabled-date="isFutureDate"
                      clearable
                      style="width: 100%"
                    />
                  </el-form-item>
                  <el-form-item label="期限 horizon">
                    <el-select v-model="reviewCreateForm.horizon" clearable placeholder="可选" style="width: 100%">
                      <el-option label="短线 short" value="short" />
                      <el-option label="中线 mid" value="mid" />
                      <el-option label="长线 long" value="long" />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="判定 verdict">
                    <el-select v-model="reviewCreateForm.verdict" style="width: 100%">
                      <el-option label="准确 accurate" value="accurate" />
                      <el-option label="部分准确 partial" value="partial" />
                      <el-option label="不准确 inaccurate" value="inaccurate" />
                    </el-select>
                  </el-form-item>
                </div>
                <div class="form-grid">
                  <el-form-item label="可控因素 controllable_factors">
                    <el-select
                      v-model="reviewCreateForm.controllable_factors"
                      multiple
                      placeholder="可多选"
                      style="width: 100%"
                    >
                      <el-option
                        v-for="opt in REVIEW_CONTROLLABLE_OPTIONS"
                        :key="opt.value"
                        :label="opt.label"
                        :value="opt.value"
                      />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="不可控因素 uncontrollable_factors">
                    <el-select
                      v-model="reviewCreateForm.uncontrollable_factors"
                      multiple
                      placeholder="可多选"
                      style="width: 100%"
                    >
                      <el-option
                        v-for="opt in REVIEW_UNCONTROLLABLE_OPTIONS"
                        :key="opt.value"
                        :label="opt.label"
                        :value="opt.value"
                      />
                    </el-select>
                  </el-form-item>
                </div>
                <el-form-item label="做对了什么 why_right（≤8000 字符）">
                  <el-input v-model="reviewCreateForm.why_right" type="textarea" :rows="2" maxlength="8000" show-word-limit />
                </el-form-item>
                <el-form-item label="做错了什么 why_wrong（≤8000 字符）">
                  <el-input v-model="reviewCreateForm.why_wrong" type="textarea" :rows="2" maxlength="8000" show-word-limit />
                </el-form-item>
                <el-form-item label="复盘摘要 summary（≤8000 字符）">
                  <el-input v-model="reviewCreateForm.summary" type="textarea" :rows="2" maxlength="8000" show-word-limit />
                </el-form-item>
              </template>
              <div class="form-hint">复盘创建参数放在 service_params.payload；不会自动审核复盘记录。</div>
            </template>

            <template v-if="hasReviewPromote">
              <div class="section-title">知识沉淀参数（service_params.promotion）</div>
              <el-alert
                type="warning"
                :closable="false"
                show-icon
                title="晋升仅创建待审核（pending_review）知识条目，不会自动审核通过；执行后不会自动批准任何知识。"
              />
              <el-alert
                v-if="hasReviewCreate"
                type="info"
                :closable="false"
                show-icon
                title="组合流程不提交 record_id，晋升优先使用上一步生成的复盘记录号；创建参数在 payload，晋升参数在 promotion，互不混用。"
              />
              <el-form-item v-if="!hasReviewCreate" label="复盘记录编号 record_id（必填）" required>
                <el-input
                  v-model="promoteForm.record_id"
                  clearable
                  placeholder="已有复盘记录 record_id"
                />
              </el-form-item>
              <div class="form-grid">
                <el-form-item label="归因分类 category（留空由记录推导）">
                  <el-input v-model="promoteForm.category" clearable placeholder="可选" />
                </el-form-item>
              </div>
              <el-form-item label="经验正文 lesson（留空由复盘记录正文推导）">
                <el-input
                  v-model="promoteForm.lesson"
                  type="textarea"
                  :rows="3"
                  maxlength="20000"
                  show-word-limit
                  placeholder="沉淀为知识条目的经验表述"
                />
              </el-form-item>
              <el-form-item label="标签 tags">
                <el-select
                  v-model="promoteForm.tags"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  placeholder="输入后回车添加"
                  style="width: 100%"
                />
              </el-form-item>
              <div class="form-grid">
                <el-form-item label="子分类 sub_category">
                  <el-input v-model="promoteForm.sub_category" clearable placeholder="可选" />
                </el-form-item>
                <el-form-item label="置信度 confidence（0-1）">
                  <el-input-number
                    v-model="promoteForm.confidence"
                    :min="0"
                    :max="1"
                    :step="0.05"
                    :precision="2"
                    controls-position="right"
                  />
                </el-form-item>
                <el-form-item label="生效日 valid_from">
                  <el-date-picker
                    v-model="promoteForm.valid_from"
                    type="date"
                    value-format="YYYY-MM-DD"
                    format="YYYY-MM-DD"
                    placeholder="可选"
                    clearable
                    style="width: 100%"
                  />
                </el-form-item>
                <el-form-item label="失效日 valid_until">
                  <el-date-picker
                    v-model="promoteForm.valid_until"
                    type="date"
                    value-format="YYYY-MM-DD"
                    format="YYYY-MM-DD"
                    placeholder="可选"
                    clearable
                    style="width: 100%"
                  />
                </el-form-item>
              </div>
              <el-form-item label="补充说明 detail">
                <el-input v-model="promoteForm.detail" type="textarea" :rows="2" maxlength="4000" show-word-limit />
              </el-form-item>
            </template>
          </el-form>
        </template>

        <!-- 其它业务节点 -->
        <template v-else>
          <el-form label-position="top" size="small" class="run-form" @submit.prevent>
            <el-form-item label="service_params（JSON 对象）" required>
              <el-input
                v-model="genericText"
                type="textarea"
                :rows="6"
                placeholder='按服务节点参数填写 JSON，例如 {"task_id":"..."}'
              />
              <div class="form-hint">未识别的业务节点按原始 service_params 传递；不得填写 user_id/actor/owner_id/reviewer 等身份字段。</div>
            </el-form-item>
          </el-form>
        </template>

        <el-alert v-if="previewErrors.length" type="error" :closable="false" show-icon title="参数校验未通过">
          <div v-for="err in previewErrors" :key="err" class="err-line">{{ err }}</div>
        </el-alert>

        <div ref="previewArea" class="preview-area">
          <div class="section-title">预览与执行（执行前请核对）</div>
          <el-empty
            v-if="!previewSnapshot"
            description="点击「生成预览」查看将提交的参数（不产生任何副作用）"
            :image-size="56"
          />
          <template v-else>
            <el-alert
              v-if="!previewFresh"
              type="warning"
              :closable="false"
              show-icon
              title="表单或任务状态已变更，当前预览已过期，请重新生成预览后再执行。"
            />
            <el-alert
              v-for="warn in previewSnapshot?.warnings || []"
              :key="warn"
              type="warning"
              :closable="false"
              show-icon
              :title="warn"
            />
            <div class="preview-meta">将提交的请求体（含 expected_spec_hash，不含任何身份字段；预览阶段未调用执行接口）</div>
            <pre class="json-block">{{ JSON.stringify(previewSnapshot?.payload, null, 2) }}</pre>
          </template>
        </div>

        <el-alert v-if="runError" type="error" :closable="false" show-icon title="业务执行失败">
          <div class="err-line">{{ runError }}</div>
        </el-alert>

        <div ref="resultArea" class="result-area">
          <div class="section-title">执行结果</div>
          <el-empty
            v-if="!result"
            description="执行后将在此展示 run_id、可读结果与节点报告摘要"
            :image-size="56"
          />
          <ServiceRunResults v-else :result="result" :workflow-name="workflowName" />
        </div>
      </template>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="executing" @click="emit('update:modelValue', false)">关闭</el-button>
        <el-button v-if="result?.run_id" :disabled="executing" @click="emit('view-runs')">查看运行记录</el-button>
        <el-button
          :disabled="executing || loadingSpec || !!specError || !nodes.length || !specHash"
          @click="buildPreview"
        >
          生成预览
        </el-button>
        <el-button
          type="primary"
          :loading="executing"
          :disabled="executing || loadingSpec || !!specError || !specHash || !previewFresh"
          @click="execute"
        >
          确认执行
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  listScreeningStrategies,
  workflowApi,
  type ScreeningStrategyOption,
  type ServiceRunResult,
  type WorkflowDetail,
} from '@/api/workflows'
import {
  CONTROLLABLE_FACTOR_OPTIONS,
  getVerificationTask,
  type VerificationTask,
} from '@/api/verification'
import { isFutureDate, isValidScreeningDate } from '@/constants/screening'
import { extractApiError, formatTime } from './workflowFeedback'
import ServiceRunResults from './ServiceRunResults.vue'
import {
  HORIZON_LABELS,
  REVIEW_STATUS_LABELS,
  SERVICE_NODE_LABELS,
  TASK_STATUS_LABELS,
  VERDICT_LABELS,
  buildServiceRunPayload,
  evaluateVerificationTask,
  extractServiceNodeSlugs,
  resolveWorkflowMode,
  type ReviewCreateForm,
  type ReviewPromoteForm,
  type ScreeningRunForm,
  type ServiceRunRequest,
  type VerificationRunForm,
  type WorkflowMode,
} from './serviceRunParams'

const REVIEW_CONTROLLABLE_OPTIONS = [
  { value: 'data', label: '数据 data' },
  { value: 'prompt', label: '提示词 prompt' },
  { value: 'role', label: '角色 role' },
  { value: 'rule', label: '规则 rule' },
  { value: 'flow', label: '流程 flow' },
  { value: 'screening', label: '筛选 screening' },
  { value: 'other', label: '其他 other' },
]

const REVIEW_UNCONTROLLABLE_OPTIONS = [
  { value: 'external_event', label: '外部事件 external_event' },
  { value: 'market_regime', label: '市场环境 market_regime' },
  { value: 'other', label: '其他 other' },
]

const props = defineProps<{
  modelValue: boolean
  slug: string
  workflowName?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'executed', result: ServiceRunResult): void
  (e: 'view-runs'): void
}>()

const dialogTitle = computed(() => `业务执行 · ${props.workflowName || props.slug}`)

const loadingSpec = ref(false)
const specError = ref('')
const specHash = ref('')
const nodes = ref<string[]>([])
const genericText = ref('')
const previewErrors = ref<string[]>([])
const executing = ref(false)
const runError = ref('')
const result = ref<ServiceRunResult | null>(null)

const strategies = ref<ScreeningStrategyOption[]>([])
const strategiesLoading = ref(false)
const strategiesError = ref('')

const createScreeningForm = (): ScreeningRunForm => ({
  strategy_id: '',
  conditionsText: '',
  universeText: '',
  orderByText: '',
  date: '',
  market: 'CN',
  limit: 50,
  offset: 0,
  exclude_st: true,
  exclude_suspended: true,
  exclude_new_days: 60,
  score_style: '',
  use_database_optimization: true,
})

const createVerificationForm = (): VerificationRunForm => ({
  task_id: '',
  verdict: 'accurate',
  reason: '',
  controllable_factors: [],
  uncontrollable_factors: [],
})

const createReviewCreateForm = (): ReviewCreateForm => ({
  mode: 'verification',
  verification_id: '',
  task_id: '',
  symbol: '',
  market: 'CN',
  as_of_date: '',
  horizon: '',
  verdict: 'partial',
  why_right: '',
  why_wrong: '',
  controllable_factors: [],
  uncontrollable_factors: [],
  summary: '',
})

const createPromoteForm = (): ReviewPromoteForm => ({
  record_id: '',
  lesson: '',
  category: '',
  sub_category: '',
  detail: '',
  tags: [],
  valid_from: '',
  valid_until: '',
  confidence: null,
})

const screeningForm = reactive<ScreeningRunForm>(createScreeningForm())
const verificationForm = reactive<VerificationRunForm>(createVerificationForm())
const reviewCreateForm = reactive<ReviewCreateForm>(createReviewCreateForm())
const promoteForm = reactive<ReviewPromoteForm>(createPromoteForm())

const taskLoading = ref(false)
const taskError = ref('')
const loadedTask = ref<VerificationTask | null>(null)

interface PreviewSnapshot {
  signature: string
  payload: ServiceRunRequest
  warnings: string[]
}
const previewSnapshot = ref<PreviewSnapshot | null>(null)

const workflowMode = computed<WorkflowMode>(() => resolveWorkflowMode(nodes.value))
const hasVerificationReview = computed(() => nodes.value.includes('verification-review'))
const hasReviewCreate = computed(() => nodes.value.includes('review-create'))
const hasReviewPromote = computed(() => nodes.value.includes('review-promote'))
const missingSpecHash = computed(
  () => !loadingSpec.value && !specError.value && nodes.value.length > 0 && !specHash.value,
)

const taskLoadedMatches = computed(
  () => !!loadedTask.value && loadedTask.value.task_id === verificationForm.task_id.trim(),
)

const taskPrecheck = computed(() =>
  evaluateVerificationTask({
    taskId: verificationForm.task_id,
    task: loadedTask.value,
    loading: taskLoading.value,
    error: taskError.value,
    hasReview: hasVerificationReview.value,
  }),
)

let initSeq = 0
let strategySeq = 0
let taskSeq = 0

const formatValue = (value: unknown, suffix = ''): string => {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return `${String(value)}${suffix}`
}

const resetForms = () => {
  strategySeq += 1
  taskSeq += 1
  nodes.value = []
  specHash.value = ''
  genericText.value = ''
  previewErrors.value = []
  previewSnapshot.value = null
  specError.value = ''
  runError.value = ''
  result.value = null
  strategies.value = []
  strategiesError.value = ''
  strategiesLoading.value = false
  loadedTask.value = null
  taskError.value = ''
  taskLoading.value = false
  loadingSpec.value = false
  Object.assign(screeningForm, createScreeningForm())
  Object.assign(verificationForm, createVerificationForm())
  Object.assign(reviewCreateForm, createReviewCreateForm())
  Object.assign(promoteForm, createPromoteForm())
}

const loadStrategies = async () => {
  const seq = ++strategySeq
  strategiesLoading.value = true
  strategiesError.value = ''
  try {
    const res = await listScreeningStrategies()
    if (seq !== strategySeq) return
    strategies.value = res.data?.strategies || []
  } catch (error) {
    if (seq !== strategySeq) return
    console.error('加载筛选策略模板失败', error)
    strategies.value = []
    strategiesError.value = extractApiError(error, '加载筛选策略模板失败，可直接使用条件 DSL')
  } finally {
    if (seq === strategySeq) strategiesLoading.value = false
  }
}

const init = async () => {
  const seq = ++initSeq
  resetForms()
  if (!props.slug) return
  loadingSpec.value = true
  try {
    const res = await workflowApi.get(props.slug)
    if (seq !== initSeq) return
    const detail = res.data as (WorkflowDetail & { spec_hash?: unknown }) | undefined
    const spec = detail?.workflow
    specHash.value = typeof detail?.spec_hash === 'string' ? detail.spec_hash.trim() : ''
    nodes.value = extractServiceNodeSlugs(spec?.nodes || [])
    if (!nodes.value.length && spec) {
      specError.value = '该工作流未包含 service 业务节点，不能在此执行业务'
    } else if (!spec) {
      specError.value = '未读取到工作流定义'
    }
  } catch (error) {
    if (seq !== initSeq) return
    console.error('加载业务工作流配置失败', error)
    specError.value = extractApiError(error, '加载工作流配置失败')
  } finally {
    if (seq === initSeq) loadingSpec.value = false
  }
  if (seq === initSeq && workflowMode.value === 'screening') void loadStrategies()
}

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      void init()
    } else {
      initSeq += 1
      strategySeq += 1
      taskSeq += 1
    }
  },
  { immediate: true },
)

const loadVerificationTask = async () => {
  if (taskLoading.value) return
  const taskId = verificationForm.task_id.trim()
  const seq = ++taskSeq
  taskError.value = ''
  loadedTask.value = null
  if (!taskId) {
    taskError.value = '请填写验证任务 task_id'
    return
  }
  taskLoading.value = true
  try {
    const res = await getVerificationTask(taskId)
    if (seq !== taskSeq) return
    if (!res.data || !res.data.task_id) {
      taskError.value = '未查询到对应验证任务'
      return
    }
    loadedTask.value = res.data
  } catch (error) {
    if (seq !== taskSeq) return
    console.error('查询验证任务失败', error)
    taskError.value = extractApiError(error, '查询验证任务失败')
  } finally {
    if (seq === taskSeq) taskLoading.value = false
  }
}

const buildResult = () =>
  buildServiceRunPayload(
    {
      specHash: specHash.value,
      nodes: nodes.value,
      screening: screeningForm,
      verification: verificationForm,
      reviewCreate: reviewCreateForm,
      promote: promoteForm,
      genericText: genericText.value,
      task: loadedTask.value,
      taskLoading: taskLoading.value,
      taskError: taskError.value,
    },
    { isValidScreeningDate },
  )

const currentSignature = computed(() =>
  JSON.stringify({
    specHash: specHash.value,
    slug: props.slug,
    mode: workflowMode.value,
    nodes: nodes.value,
    screening: workflowMode.value === 'screening' ? { ...screeningForm } : null,
    verification:
      workflowMode.value === 'verification'
        ? {
            ...verificationForm,
            task: loadedTask.value
              ? {
                  task_id: loadedTask.value.task_id,
                  status: loadedTask.value.status,
                  updated_at: loadedTask.value.updated_at,
                  prelim_score: loadedTask.value.prelim_score || null,
                  outcome: loadedTask.value.outcome || null,
                  review: loadedTask.value.review || null,
                }
              : null,
          }
        : null,
    review:
      workflowMode.value === 'review'
        ? { ...reviewCreateForm, promote: { ...promoteForm } }
        : null,
    generic: workflowMode.value === 'generic' ? genericText.value : null,
  }),
)

const previewFresh = computed(
  () => !!previewSnapshot.value && previewSnapshot.value.signature === currentSignature.value,
)

const previewArea = ref<HTMLElement | null>(null)
const buildPreview = async () => {
  if (executing.value) return
  const { payload, errors, warnings } = buildResult()
  previewErrors.value = errors
  if (errors.length || !payload) {
    previewSnapshot.value = null
    ElMessage.warning('请先修正参数校验问题')
    return
  }
  previewSnapshot.value = {
    signature: currentSignature.value,
    payload,
    warnings,
  }
  await nextTick()
  previewArea.value?.scrollIntoView({ block: 'start' })
}

const getErrorStatus = (error: unknown): number | undefined => {
  const err = error as { response?: { status?: unknown } } | null | undefined
  return typeof err?.response?.status === 'number' ? err.response.status : undefined
}

const isTaskConflict = (detail: string): boolean =>
  /验证|任务|评分|审核|复核|updated_at|task/i.test(detail)

const handleTaskConflict = () => {
  taskSeq += 1
  taskLoading.value = false
  loadedTask.value = null
  taskError.value = '验证任务或评分已更新（409），请重新查询任务后再复核'
  previewSnapshot.value = null
  runError.value = taskError.value
  ElMessage.warning(taskError.value)
}

const handleSpecConflict = () => {
  initSeq += 1
  specHash.value = ''
  previewSnapshot.value = null
  specError.value = '工作流定义已变更（409），请关闭后重新打开流程'
  runError.value = specError.value
  ElMessage.error(specError.value)
}

const resultArea = ref<HTMLElement | null>(null)

const execute = async () => {
  if (executing.value) return
  if (!previewFresh.value || !previewSnapshot.value) {
    ElMessage.warning('预览已过期或尚未生成，请先重新生成预览')
    return
  }
  const { payload, errors } = buildResult()
  previewErrors.value = errors
  if (errors.length || !payload) {
    previewSnapshot.value = null
    ElMessage.warning('参数校验未通过，请修正后重新预览')
    return
  }
  executing.value = true
  runError.value = ''
  result.value = null
  try {
    const res = await workflowApi.run(props.slug, payload)
    result.value = res.data
    previewSnapshot.value = null
    emit('executed', res.data)
    await nextTick()
    resultArea.value?.scrollIntoView({ block: 'start' })
  } catch (error) {
    const status = getErrorStatus(error)
    if (status === 409) {
      const detail = extractApiError(error, '')
      if (workflowMode.value === 'verification' && hasVerificationReview.value && isTaskConflict(detail)) {
        handleTaskConflict()
      } else {
        handleSpecConflict()
      }
      return
    }
    console.error('业务工作流执行失败', error)
    runError.value = extractApiError(error, '业务工作流执行失败')
    ElMessage.error(runError.value)
  } finally {
    executing.value = false
  }
}
</script>

<style lang="scss" scoped>
.service-run-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.node-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.node-line-label {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.run-form {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 12px;
}

.form-hint {
  width: 100%;
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);

  &.is-error {
    color: var(--el-color-danger);
  }
}

.task-query-row {
  display: flex;
  gap: 8px;
  width: 100%;

  .el-input {
    flex: 1;
    min-width: 0;
  }
}

.task-meta {
  margin-bottom: 8px;
}

.section-title {
  margin-top: 4px;
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
}

.preview-area,
.result-area {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.preview-meta {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.json-block {
  margin: 0;
  padding: 8px 10px;
  border-radius: 4px;
  background-color: var(--el-fill-color-light);
  font-family: 'Menlo', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 240px;
  overflow: auto;
}

.err-line {
  font-size: 12px;
  line-height: 1.8;
  word-break: break-word;
}

.dialog-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;

  .el-button {
    margin: 0;
  }
}

@media (max-width: 640px) {
  .dialog-footer {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));

    .el-button:last-child:nth-child(odd) {
      grid-column: 1 / -1;
    }
  }

  .form-grid {
    grid-template-columns: 1fr;
  }

  .task-query-row {
    flex-direction: column;
  }
}
</style>
