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

/**
 * 从下载请求的错误中提取后端返回的文案。
 *
 * 下载走 responseType: 'blob'，失败响应（如 400「缺少 wkhtmltopdf」）的 body
 * 也是 Blob——axios 的 error.message 只有「Request failed with status code 400」，
 * 必须读出 Blob 文本并解析 JSON detail，调用方才能拿到真实原因。
 *
 * 只采用后端 JSON 里的 detail / message：反向代理返回的 502 / 504 错误页是
 * 整页 HTML，原样当提示会刷出一大段源码，这种情况回退到 axios 的通用文案。
 */
async function extractDownloadErrorMessage(err: unknown): Promise<string> {
  const anyErr = err as { message?: string; response?: { data?: unknown } }
  const fallback = anyErr?.message || '未知错误'
  const data = anyErr?.response?.data
  if (data instanceof Blob) {
    try {
      const parsed = JSON.parse(await data.text()) as { detail?: string; message?: string }
      const detail = parsed.detail ?? parsed.message
      if (typeof detail === 'string' && detail) {
        return detail
      }
    } catch {
      // 响应体不是 JSON（如网关的 HTML 错误页）：用通用文案
    }
  }
  return fallback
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
   * - skipErrorHandler：拦截器对 Blob 错误体取不到 detail，只会弹通用
   *   「Request failed...」；关掉它，由这里解析出后端文案后抛 Error，
   *   调用方统一用 error.message 展示。
   */
  async download(reportId: string, format: string = 'markdown'): Promise<any> {
    try {
      const config: RequestConfig = {
        params: { format },
        responseType: 'blob',
        skipErrorHandler: true
      }
      return await request.get(`/api/reports/${reportId}/download`, config)
    } catch (err) {
      throw new Error(await extractDownloadErrorMessage(err))
    }
  }
}
