/**
 * 报告管理 API
 *
 * 注意：download 方法使用底层 request 实例而非 ApiClient，因为需要
 * responseType: 'blob' 而 ApiClient 的类型签名不直接支持此参数。
 * 其他方法（CRUD）统一使用 ApiClient 保持风格一致。
 */
import { ApiClient, request, type ApiResponse, type RequestConfig } from './request'

export interface ReportItem {
  id: string
  title?: string
  stock_code?: string
  stock_name?: string
  symbol?: string
  market?: string
  analysis_date?: string
  created_at?: string
  status?: string
  [key: string]: any
}

export interface ReportListResponse {
  reports: ReportItem[]
  total: number
}

export interface ReportDetail extends ReportItem {
  summary?: string
  recommendation?: string
  modules?: Record<string, any>
  [key: string]: any
}

const HTTP_STATUS_MESSAGES: Record<number, string> = {
  400: '下载参数有误，请检查后重试',
  401: '登录已过期，请重新登录',
  403: '权限不足，无法下载该报告',
  404: '报告或下载资源不存在',
  408: '请求超时，请检查网络连接',
  409: '报告状态已变化，请稍后重试',
  422: '下载参数无效，请检查后重试',
  429: '请求过于频繁，请稍后重试',
  500: '服务器内部错误，请稍后重试',
  502: '服务暂时不可用，请稍后重试',
  503: '服务暂时不可用，请稍后重试',
  504: '服务暂时不可用，请稍后重试'
}

const HTML_MESSAGE_PATTERN = /^\s*<|<(?:!doctype\s+html|html|head|body)\b|<\/(?:html|head|body)\s*>/i

function toDisplayMessage(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed || HTML_MESSAGE_PATTERN.test(trimmed)) return null
  return trimmed
}

/**
 * 从下载请求的错误中提取后端返回的文案。
 *
 * 下载走 responseType: 'blob'，失败响应（如 400「缺少 wkhtmltopdf」）的 body
 * 也是 Blob——axios 的 error.message 只有「Request failed with status code 400」，
 * 必须读出 Blob 文本并解析 JSON detail，调用方才能拿到真实原因。
 *
 * 只采用 JSON 中可展示的 detail 或 message，HTML 错误页按状态码提示。
 */
async function extractDownloadErrorMessage(err: unknown): Promise<string> {
  const anyErr = err as {
    message?: unknown
    code?: unknown
    response?: { status?: unknown; data?: unknown }
  }
  const data = anyErr?.response?.data
  if (data instanceof Blob) {
    try {
      const parsed = JSON.parse(await data.text()) as { detail?: unknown; message?: unknown }
      const detail = toDisplayMessage(parsed.detail) ?? toDisplayMessage(parsed.message)
      if (detail) {
        return detail
      }
    } catch {
      // 响应体不是 JSON（如网关的 HTML 错误页）：继续使用通用文案
    }
  }

  const status = anyErr?.response?.status
  if (typeof status === 'number') {
    const message = HTTP_STATUS_MESSAGES[status] ?? `下载失败（HTTP ${status}），请稍后重试`
    return message
  }

  const code = typeof anyErr?.code === 'string' ? anyErr.code : ''
  const rawMessage = typeof anyErr?.message === 'string' ? anyErr.message : ''
  if (code === 'ECONNABORTED' || code === 'ETIMEDOUT' || /timeout/i.test(rawMessage)) {
    return '请求超时，请检查网络连接'
  }
  if (
    code === 'ERR_NETWORK' ||
    code === 'ECONNRESET' ||
    rawMessage === 'Network Error' ||
    rawMessage.includes('Failed to fetch') ||
    rawMessage.includes('NetworkError')
  ) {
    return '网络连接失败，请检查网络设置'
  }

  return toDisplayMessage(rawMessage) ?? '下载报告失败，请稍后重试'
}

export const reportsApi = {
  /**
   * 获取报告列表
   */
  list(params?: {
    page?: number
    page_size?: number
    search_keyword?: string
    market_filter?: string
    start_date?: string
    end_date?: string
    stock_code?: string
  }): Promise<ApiResponse<ReportListResponse>> {
    return ApiClient.get('/api/reports/list', params)
  },

  /**
   * 获取报告详情
   */
  detail(reportId: string): Promise<ApiResponse<ReportDetail>> {
    return ApiClient.get(`/api/reports/${reportId}/detail`)
  },

  /**
   * 删除报告
   */
  delete(reportId: string): Promise<ApiResponse<any>> {
    return ApiClient.delete(`/api/reports/${reportId}`)
  },

  /**
   * 下载报告（返回 Blob 供调用方处理文件名）。
   *
   * - 使用底层 request 而非 ApiClient：需要 responseType: 'blob' 且不需要
   *   ApiResponse 包装（响应拦截器对 blob 直接透传）。
   * - 下载错误由本方法解析，调用方展示一次。网络重试与身份校验沿用拦截器。
   */
  async download(reportId: string, format: string = 'markdown'): Promise<Blob> {
    try {
      const config: RequestConfig = {
        params: { format },
        responseType: 'blob',
        skipErrorHandler: true
      }
      // 响应拦截器对 blob 直接返回 response.data
      return await request.get<Blob, Blob>(`/api/reports/${reportId}/download`, config)
    } catch (err) {
      throw new Error(await extractDownloadErrorMessage(err))
    }
  }
}
