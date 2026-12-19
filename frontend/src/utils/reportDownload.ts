import { reportsApi } from '@/api/reports'

const FORMAT_NAMES: Record<string, string> = {
  markdown: 'Markdown',
  docx: 'Word',
  pdf: 'PDF',
  json: 'JSON',
}

const FORMAT_EXTENSIONS: Record<string, string> = {
  markdown: 'md',
  docx: 'docx',
  pdf: 'pdf',
  json: 'json',
}

/** 报告下载参数：调用时一次性取值，异步等待期间不受页面切换影响。 */
export interface ReportDownloadTarget {
  /** 报告 id 或分析任务 task_id */
  reportId: string
  /** 用于文件名的股票代码 */
  code?: string
  /** 实际分析日期，缺失时使用下载当日 */
  analysisDate?: string
  /** 导出格式：markdown / docx / pdf / json */
  format?: string
}

/**
 * 获取报告格式的展示名称。
 *
 * @param format 导出格式标识
 * @returns 用于提示文案的格式名，未知格式原样返回
 */
export function getReportFormatName(format: string): string {
  return FORMAT_NAMES[format] || format
}

/**
 * 生成报告下载文件名：`<代码>_分析报告_<日期>.<扩展名>`。
 *
 * 日期优先取实际分析日期的前 10 位，缺失时回退到下载当日；
 * 代码缺失时为 `report`，未知格式扩展名为 `txt`。
 */
function buildReportFileName(code: string, analysisDate: string | undefined, format: string): string {
  const safeCode = code || 'report'
  const datePart = String(analysisDate ?? '').trim().slice(0, 10)
  const date = datePart || new Date().toISOString().slice(0, 10)
  const ext = FORMAT_EXTENSIONS[format] || 'txt'
  return `${safeCode}_分析报告_${date}.${ext}`
}

/**
 * 下载单份报告并触发浏览器保存。
 *
 * 所有参数在发请求前一次性拍下，文件名在等待响应前确定，避免用户切换页面后
 * 旧响应被命名成新报告。接口失败时抛出含后端文案的 Error，由调用方决定提示方式。
 * ObjectURL 与临时 a 元素在 finally 中释放，无论成功失败都不残留。
 */
export async function downloadReportFile(target: ReportDownloadTarget): Promise<void> {
  const reportId = target.reportId
  const code = target.code || ''
  const analysisDate = target.analysisDate
  const format = target.format || 'markdown'
  const fileName = buildReportFileName(code, analysisDate, format)

  const blob = await reportsApi.download(reportId, format)
  let url: string | null = null
  let anchor: HTMLAnchorElement | null = null
  try {
    url = window.URL.createObjectURL(blob)
    anchor = document.createElement('a')
    anchor.href = url
    anchor.download = fileName
    document.body.appendChild(anchor)
    anchor.click()
  } finally {
    if (anchor?.parentNode) {
      anchor.parentNode.removeChild(anchor)
    }
    if (url) {
      window.URL.revokeObjectURL(url)
    }
  }
}
