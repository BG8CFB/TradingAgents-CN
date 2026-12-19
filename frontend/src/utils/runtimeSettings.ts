import type { SettingMeta } from '../api/config'

// 这里只列当前表单有控件且运行时实际消费的字段。默认值仅用于展示。
const defaults = {
  analyst_model: '',
  debate_model: '',
  app_timezone: 'Asia/Shanghai',
  default_analysis_timeout: 300,
  worker_heartbeat_interval_seconds: 30,
  queue_poll_interval_seconds: 1,
  queue_cleanup_interval_seconds: 60,
  log_level: 'INFO',
  enable_monitoring: true,
  screening_daily_insight_enabled: false,
  screening_manual_insight_daily_limit: 10,
  screening_insight_model: '',
  screening_insight_prompt: '',
  chat_enabled: false,
  chat_daily_limit: 20,
  chat_model: '',
  chat_enable_mcp: false,
  chat_system_prompt: ''
}

export type RuntimeSettings = typeof defaults
type Key = keyof RuntimeSettings
type Metadata = Partial<Record<Key, Pick<SettingMeta, 'editable' | 'sensitive' | 'source'>>>
const fields = Object.keys(defaults) as Key[]

function fieldValue(value: unknown, fallback: RuntimeSettings[Key]) {
  if (typeof fallback === 'string') return typeof value === 'string' ? value : fallback
  if (value == null || value === '') return fallback
  if (typeof fallback === 'boolean') {
    return typeof value === 'boolean' ? value : ['1', 'true', 'yes', 'on'].includes(String(value).trim().toLowerCase())
  }
  const number = Number(value)
  return Number.isFinite(number) ? number : fallback
}

/** 从旧版平铺或带版本的设置响应生成表单，丢弃响应元数据和未展示字段。 */
export function readRuntimeSettings(response: unknown = {}): RuntimeSettings {
  const body = response && typeof response === 'object' ? response as Record<string, unknown> : {}
  const values = body.config && typeof body.config === 'object'
    ? body.config as Record<string, unknown> : body
  return Object.fromEntries(fields.map(key => [key, fieldValue(values[key], defaults[key])])) as RuntimeSettings
}

/** 新库还没有对应记录时使用默认可编辑状态，环境覆盖和敏感项始终只读。 */
export function canEditSetting(key: Key, metadata: Metadata): boolean {
  const item = metadata[key]
  return !item || (item.editable && !item.sensitive && item.source !== 'environment')
}

/** 只提交相对加载快照的变更。可清空的模型下拉框用空串恢复系统默认。 */
export function runtimeSettingsChanges(
  initial: RuntimeSettings, current: RuntimeSettings, metadata: Metadata
): Partial<RuntimeSettings> {
  const entries = fields
    .filter(key => canEditSetting(key, metadata))
    .map(key => [key, typeof defaults[key] === 'string' ? current[key] ?? '' : current[key]] as const)
    .filter(([key, value]) => value !== initial[key])
  return Object.fromEntries(entries)
}
