/**
 * 模型能力管理 API
 */
import { ApiClient } from './request'

/**
 * 模型能力信息
 */
export interface ModelCapabilityInfo {
  model_name: string
  capability_level: number
  suitable_roles: string[]
  features: string[]
  performance_metrics?: {
    speed: number
    cost: number
    quality: number
  }
  description?: string
}

export type AnalysisRole = 'analyst' | 'debate'

/** 当前用户可选的对话模型。缺少对应角色时默认值为 null。 */
export interface AnalysisModelOptions {
  analyst: string[]
  debate: string[]
  analyst_model: string | null
  debate_model: string | null
  labels: Record<string, { model_display_name: string; provider: string; capability_level: number }>
}

/** 获取模型名称、显示标签与实际默认选择，不需要读取厂家管理配置。 */
export async function getAnalysisModelOptions(): Promise<AnalysisModelOptions> {
  const { data } = await ApiClient.get<AnalysisModelOptions>('/api/model-capabilities/options')
  return data
}

/**
 * 获取指定模型的能力信息
 * @param modelName 模型名称
 */
export function getModelCapability(modelName: string) {
  return ApiClient.get<ModelCapabilityInfo>(`/api/model-capabilities/model/${encodeURIComponent(modelName)}`)
}
