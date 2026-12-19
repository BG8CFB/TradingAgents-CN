<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElMessage } from 'element-plus'
import { configApi, type LLMConfig, type LLMProvider, type SettingMeta } from '@/api/config'
import {
  canEditSetting, readRuntimeSettings, runtimeSettingsChanges, type RuntimeSettings
} from '@/utils/runtimeSettings'

const systemSettings = ref(readRuntimeSettings())
const savedSettings = shallowRef<RuntimeSettings | null>(null)
const metadata = shallowRef<Record<string, SettingMeta>>({})
const systemLoading = shallowRef(false)
const systemSaving = shallowRef(false)
const isEditable = (key: keyof RuntimeSettings) => canEditSetting(key, metadata.value)
const changes = computed(() => savedSettings.value
  ? runtimeSettingsChanges(savedSettings.value, systemSettings.value, metadata.value)
  : {})
const canSave = computed(() => !systemLoading.value && Object.keys(changes.value).length > 0)

// 厂家与大模型配置（模型选择下拉框与默认模型回退依赖）
const providers = shallowRef<LLMProvider[]>([])
const llmConfigs = shallowRef<LLMConfig[]>([])

// 计算属性：所有启用的对话模型（跨厂家，用于系统设置中的模型选择；向量模型不参与）
const allEnabledModels = computed(() => {
  const activeProviderNames = new Set(providers.value.filter(p => p.is_active).map(p => p.name))
  return llmConfigs.value.filter(config =>
    config.enabled && config.model_type !== 'embedding' && activeProviderNames.has(config.provider))
})

// 加载厂家列表
const loadProviders = async () => {
  try {
    const providerListResp = await configApi.getLLMProviders()
    providers.value = Array.isArray(providerListResp) ? providerListResp : providerListResp.data
  } catch (error) {
    console.error('❌ 加载厂家列表失败:', error)
    ElMessage.error('加载厂家列表失败')
  }
}

// 加载大模型配置（本 tab 仅用于模型下拉选择，不构建分组）
const loadLLMConfigs = async () => {
  try {
    const configsResp = await configApi.getLLMConfigs()
    llmConfigs.value = Array.isArray(configsResp) ? configsResp : configsResp.data
  } catch (error) {
    console.error('❌ 加载大模型配置失败:', error)
    ElMessage.error('加载大模型配置失败')
  }
}

// 获取厂家显示名称
const getProviderDisplayName = (providerId: string) => {
  const provider = providers.value.find(p => p.name === providerId)
  return provider?.display_name || providerId
}

// 由配置页切换到本标签时触发。设置与只读信息均成功后才允许编辑。
const load = async () => {
  systemLoading.value = true
  try {
    const [form, meta] = await Promise.all([
      configApi.getSystemSettings(), configApi.getSystemSettingsMeta(), loadProviders(), loadLLMConfigs()
    ])
    if (!Array.isArray(meta?.items)) throw new Error('设置来源信息缺失')
    metadata.value = Object.fromEntries(meta.items.map(item => [item.key, item]))

    // 默认选中的模型属于加载快照，编辑其他选项时不应将其写为用户偏好。
    const firstModel = allEnabledModels.value[0]?.model_name || ''
    for (const key of ['analyst_model', 'debate_model'] as const) {
      if (!form[key] && isEditable(key)) form[key] = firstModel
    }
    savedSettings.value = { ...form }
    systemSettings.value = form
  } catch {
    savedSettings.value = null
    ElMessage.error('加载系统设置失败，请重新打开此标签页')
  } finally {
    systemLoading.value = false
  }
}

const saveSystemSettings = async () => {
  if (!canSave.value || systemSaving.value || !savedSettings.value) return
  const payload = changes.value
  if (Object.values(payload).some(value => value == null || (typeof value === 'number' && !Number.isFinite(value)))) {
    ElMessage.error('请填写有效数值')
    return
  }
  systemSaving.value = true
  try {
    await configApi.updateSystemSettings(payload)
    savedSettings.value = { ...savedSettings.value, ...payload }
    ElMessage.success('系统设置保存成功')
  } catch {
    ElMessage.error('系统设置保存失败')
  } finally {
    systemSaving.value = false
  }
}

defineExpose({ reload: load })
</script>

<template>
  <div>
    <el-card class="config-content" shadow="never">
      <template #header>
        <h3>系统设置</h3>
      </template>

      <el-alert type="info" show-icon :closable="false"
        title="敏感/ENV来源项已锁定"
        description="来自环境变量或标记为敏感的设置只读。仅保存改动项。时区、日志和队列设置在相应服务重启后生效。"
        style="margin-bottom: 12px;"
      />

      <el-form :model="systemSettings" label-width="150px" :disabled="!savedSettings || systemSaving" v-loading="systemLoading">
        <!-- 基础设置 -->
        <el-divider content-position="left">基础设置</el-divider>

        <el-form-item label="分析师模型">
          <el-select
            v-model="systemSettings.analyst_model"
            :disabled="!isEditable('analyst_model')"
            :placeholder="allEnabledModels.length ? '选择分析师模型（默认第一个启用模型）' : '未添加模型，请先在「模型配置」中添加'"
            filterable
          >
            <el-option
              v-for="model in allEnabledModels"
              :key="`${model.provider}/${model.model_name}`"
              :label="model.model_display_name || model.model_name"
              :value="model.model_name"
            >
              <div style="display: flex; justify-content: space-between; align-items: center;">
                <span>{{ model.model_display_name || model.model_name }}</span>
                <el-tag size="small" type="info">{{ getProviderDisplayName(model.provider) }}</el-tag>
              </div>
            </el-option>
          </el-select>
          <div class="setting-description">用于一阶段分析师（市场分析、新闻分析等），低幻觉、数字敏感；未设置时默认使用第一个启用的模型</div>
        </el-form-item>

        <el-form-item label="辩论推理模型">
          <el-select
            v-model="systemSettings.debate_model"
            :disabled="!isEditable('debate_model')"
            :placeholder="allEnabledModels.length ? '选择辩论推理模型（默认第一个启用模型）' : '未添加模型，请先在「模型配置」中添加'"
            filterable
          >
            <el-option
              v-for="model in allEnabledModels"
              :key="`${model.provider}/${model.model_name}`"
              :label="model.model_display_name || model.model_name"
              :value="model.model_name"
            >
              <div style="display: flex; justify-content: space-between; align-items: center;">
                <span>{{ model.model_display_name || model.model_name }}</span>
                <el-tag size="small" type="info">{{ getProviderDisplayName(model.provider) }}</el-tag>
              </div>
            </el-option>
          </el-select>
          <div class="setting-description">用于二至四阶段（辩论、风控、交易决策），强逻辑推理；未设置时默认使用第一个启用的模型</div>
        </el-form-item>

        <el-form-item label="系统时区">
          <el-select v-model="systemSettings.app_timezone" :disabled="!isEditable('app_timezone')" filterable>
            <el-option label="Asia/Shanghai (UTC+8)" value="Asia/Shanghai" />
            <el-option label="UTC (UTC+0)" value="UTC" />
          </el-select>
          <div class="setting-description">用于后端日期换算与时间展示，已有记录不变。</div>
        </el-form-item>

        <el-divider content-position="left">队列与 Worker</el-divider>

        <el-form-item label="队列租约时长">
          <el-input-number v-model="systemSettings.default_analysis_timeout" :min="60" :max="1800" :disabled="!isEditable('default_analysis_timeout')" />
          <span class="setting-description">秒。任务执行期间 Worker 会定期续租。</span>
        </el-form-item>

        <el-form-item label="Worker 心跳间隔">
          <el-input-number v-model="systemSettings.worker_heartbeat_interval_seconds" :min="1" :step="1" :disabled="!isEditable('worker_heartbeat_interval_seconds')" />
          <span class="setting-description">秒</span>
          <el-tooltip effect="dark" content="Worker 心跳上报周期；过小会增加负载，过大可能影响健康检查" placement="top">
            <i class="el-icon-info" style="margin-left:8px; color:var(--el-text-color-placeholder);" />
          </el-tooltip>
        </el-form-item>

        <el-form-item label="队列轮询间隔">
          <el-input-number v-model="systemSettings.queue_poll_interval_seconds" :min="0.1" :step="0.1" :disabled="!isEditable('queue_poll_interval_seconds')" />
          <span class="setting-description">秒</span>
          <el-tooltip effect="dark" content="队列拉取任务的频率；过小增加Redis压力，过大影响任务延迟" placement="top">
            <i class="el-icon-info" style="margin-left:8px; color:var(--el-text-color-placeholder);" />
          </el-tooltip>
        </el-form-item>

        <el-form-item label="队列清理间隔">
          <el-input-number v-model="systemSettings.queue_cleanup_interval_seconds" :min="1" :step="1" :disabled="!isEditable('queue_cleanup_interval_seconds')" />
          <span class="setting-description">秒</span>
          <el-tooltip effect="dark" content="清理超时/失败任务的频率；建议≥60秒" placement="top">
            <i class="el-icon-info" style="margin-left:8px; color:var(--el-text-color-placeholder);" />
          </el-tooltip>
        </el-form-item>

        <!-- 日志和监控 -->
        <el-divider content-position="left">日志和监控</el-divider>

        <el-form-item label="日志级别">
          <el-select v-model="systemSettings.log_level" :disabled="!isEditable('log_level')">
            <el-option label="DEBUG" value="DEBUG" />
            <el-option label="INFO" value="INFO" />
            <el-option label="WARNING" value="WARNING" />
            <el-option label="ERROR" value="ERROR" />
          </el-select>
        </el-form-item>

        <el-form-item label="启用监控">
          <el-switch v-model="systemSettings.enable_monitoring" :disabled="!isEditable('enable_monitoring')" />
        </el-form-item>

        <!-- 选股与 AI 研判 -->
        <el-divider content-position="left">选股与 AI 研判</el-divider>

        <el-form-item label="每日自动研判">
          <el-switch
            v-model="systemSettings.screening_daily_insight_enabled"
            :disabled="!isEditable('screening_daily_insight_enabled')"
          />
          <span class="setting-description">
            开启后每日推荐生成时自动对默认策略 Top-20 做 AI 研判（消耗 token），默认关闭
          </span>
        </el-form-item>

        <el-form-item label="手动研判日配额">
          <el-input-number
            v-model="systemSettings.screening_manual_insight_daily_limit"
            :min="0"
            :max="100"
            :step="1"
            :disabled="!isEditable('screening_manual_insight_daily_limit')"
          />
          <span class="setting-description">次/用户/日（失败不扣减）</span>
        </el-form-item>

        <el-form-item label="研判模型">
          <el-select
            v-model="systemSettings.screening_insight_model"
            :disabled="!isEditable('screening_insight_model')"
            clearable
            filterable
            :placeholder="allEnabledModels.length ? '留空则用分析师默认模型' : '未添加模型，请先在「模型配置」中添加'"
          >
            <el-option
              v-for="model in allEnabledModels"
              :key="`${model.provider}/${model.model_name}`"
              :label="model.model_display_name || model.model_name"
              :value="model.model_name"
            >
              <div style="display: flex; justify-content: space-between; align-items: center;">
                <span>{{ model.model_display_name || model.model_name }}</span>
                <el-tag size="small" type="info">{{ getProviderDisplayName(model.provider) }}</el-tag>
              </div>
            </el-option>
          </el-select>
        </el-form-item>

        <el-form-item label="研判系统提示词">
          <el-input
            v-model="systemSettings.screening_insight_prompt"
            type="textarea"
            :rows="6"
            :disabled="!isEditable('screening_insight_prompt')"
            placeholder="留空使用内置默认提示词（量化研究员角色：每只股票 2-3 句研判——核心逻辑 / 主要风险 / 适用风格，仅基于因子数据，禁止买卖建议，输出 JSON）"
          />
          <span class="setting-description">
            控制 AI 研判的角色与输出格式；修改后对新调用生效
          </span>
        </el-form-item>

        <!-- AI 问答助手 -->
        <el-divider content-position="left">AI 问答助手</el-divider>

        <el-form-item label="启用问答助手">
          <el-switch
            v-model="systemSettings.chat_enabled"
            :disabled="!isEditable('chat_enabled')"
          />
          <span class="setting-description">
            开启后可在「AI 选股助手」页对话式选股（每轮消耗 token），默认关闭
          </span>
        </el-form-item>

        <el-form-item label="每日问答配额">
          <el-input-number
            v-model="systemSettings.chat_daily_limit"
            :min="0"
            :max="200"
            :step="1"
            :disabled="!isEditable('chat_daily_limit')"
          />
          <span class="setting-description">轮/用户/日（仅成功的轮次计数，失败与停止不额外扣减）</span>
        </el-form-item>

        <el-form-item label="问答模型">
          <el-select
            v-model="systemSettings.chat_model"
            :disabled="!isEditable('chat_model')"
            clearable
            filterable
            :placeholder="allEnabledModels.length ? '留空则用分析师默认模型' : '未添加模型，请先在「模型配置」中添加'"
          >
            <el-option
              v-for="model in allEnabledModels"
              :key="`${model.provider}/${model.model_name}`"
              :label="model.model_display_name || model.model_name"
              :value="model.model_name"
            >
              <div style="display: flex; justify-content: space-between; align-items: center;">
                <span>{{ model.model_display_name || model.model_name }}</span>
                <el-tag size="small" type="info">{{ getProviderDisplayName(model.provider) }}</el-tag>
              </div>
            </el-option>
          </el-select>
        </el-form-item>

        <el-form-item label="启用 MCP 工具">
          <el-switch
            v-model="systemSettings.chat_enable_mcp"
            :disabled="!isEditable('chat_enable_mcp')"
          />
          <span class="setting-description">开启后对话中可调用已配置的 MCP 服务器工具</span>
        </el-form-item>

        <el-form-item label="问答系统提示词">
          <el-input
            v-model="systemSettings.chat_system_prompt"
            type="textarea"
            :rows="6"
            :disabled="!isEditable('chat_system_prompt')"
            placeholder="留空使用内置默认提示词（A股选股助手：三层选股体系——今日推荐/策略选股/个股因子，先查数据再回答，每轮最多 6 次工具调用，禁止买卖指令，中文回答）"
          />
          <span class="setting-description">
            控制问答助手的角色、数据使用规则与安全边界；修改后对新轮次生效
          </span>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :disabled="!canSave" :loading="systemSaving" @click="saveSystemSettings">
            保存设置
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<style lang="scss" scoped>
.config-content {
  min-height: 500px;

  .setting-description {
    margin-left: 8px;
    font-size: 12px;
    color: var(--el-text-color-placeholder);
  }
}
</style>
