import assert from 'node:assert/strict'
import test from 'node:test'
import { canEditSetting, readRuntimeSettings, runtimeSettingsChanges } from '../src/utils/runtimeSettings.ts'

test('设置只接收当前表单字段，兼容扁平响应和带版本的响应', () => {
  const config = {
    analyst_model: 'qwen-plus', debate_model: 'deepseek-reasoner', app_timezone: 'UTC',
    enable_monitoring: 'false', queue_poll_interval_seconds: '0.25', chat_daily_limit: 0,
    chat_system_prompt: 'false', ta_use_app_cache: true, ta_hk_max_retries: 3, cache_ttl: 120,
    enable_cache: true, auto_save_usage: true, default_provider: 'legacy', future_setting: true
  }
  const form = readRuntimeSettings({ config, version: 5, cached_at: '2026-12-18' })
  assert.deepEqual(form, readRuntimeSettings(config))
  assert.equal(form.enable_monitoring, false)
  assert.equal(form.queue_poll_interval_seconds, 0.25)
  assert.equal(form.chat_daily_limit, 0)
  assert.equal(form.chat_system_prompt, 'false')
  assert.equal(form.analyst_model, config.analyst_model)
  assert.equal(form.debate_model, config.debate_model)
  assert.equal(form.app_timezone, 'UTC')
  for (const key of ['version', 'cached_at', 'ta_use_app_cache', 'ta_hk_max_retries', 'cache_ttl',
    'enable_cache', 'auto_save_usage', 'default_provider', 'future_setting']) {
    assert.equal(key in form, false)
  }
})

test('仅保存实际改动且可编辑的字段，保留关闭、清空和零配额', () => {
  const original = readRuntimeSettings({ chat_model: 'qwen-plus', chat_enabled: true, app_timezone: 'UTC' })
  const metadata = {
    analyst_model: { editable: false, sensitive: false, source: 'environment' as const },
    log_level: { editable: false, sensitive: false, source: 'database' as const }
  }
  assert.equal(canEditSetting('analyst_model', metadata), false)
  assert.equal(canEditSetting('chat_enabled', metadata), true)
  assert.deepEqual(runtimeSettingsChanges(original, { ...original }, metadata), {})
  const edits = {
    ...original, log_level: 'DEBUG', analyst_model: 'qwen-turbo', chat_enabled: false, chat_daily_limit: 0,
    chat_model: '', ta_google_news_sleep_max_seconds: 3, unknown: true, version: 5, cached_at: 'today'
  }
  assert.deepEqual(runtimeSettingsChanges(original, edits, metadata), {
    chat_enabled: false, chat_daily_limit: 0, chat_model: ''
  })
  assert.equal(original.chat_model, 'qwen-plus')
})
