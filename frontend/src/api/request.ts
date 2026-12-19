import axios from 'axios'
import type { AxiosInstance, AxiosRequestConfig, AxiosError, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { useAppStore } from '@/stores/app'
import router from '@/router'
import { getCsrfToken } from './csrf'

// API响应接口
export interface ApiResponse<T = any> {
  success: boolean
  data: T
  message: string
  code?: number
  timestamp?: string
  request_id?: string
}

// 请求配置接口
export interface RequestConfig extends AxiosRequestConfig {
  skipAuth?: boolean
  skipAuthError?: boolean  // 跳过 401 错误的自动处理（用于登录等接口）
  skipErrorHandler?: boolean
  showLoading?: boolean
  loadingText?: string
  retryCount?: number  // 重试次数
  retryDelay?: number  // 重试延迟（毫秒）
  /** 非幂等请求（POST 等）默认不自动重试；确需重试的调用方显式传 true */
  retryNonIdempotent?: boolean
  /** 显式跳过 CSRF Token 注入（用于登录/注册/获取 CSRF token 本身等"无 token 也能调"的端点） */
  skipCsrf?: boolean
  /** 内部标志：已通过 ensureCsrfToken 补刷过 CSRF Token，防止 403 无限循环 */
  __csrfRefreshed?: boolean
  /** 内部标志：已通过 token 刷新重试过，防止 401 无限循环 */
  __tokenRefreshed?: boolean
  /** 内部标志：当前重试计数 */
  __retryCount?: number
}

// 消息去重：记录最近显示的错误消息
const recentMessages = new Map<string, number>()
const MESSAGE_THROTTLE_TIME = 3000 // 3秒内相同消息不重复显示

// 401 错误处理标志（避免多个请求同时触发登录跳转）
let isHandling401 = false

// 显示错误消息（带去重）
const showErrorMessage = (message: string) => {
  const now = Date.now()
  const lastTime = recentMessages.get(message)

  // 如果3秒内已经显示过相同消息，则跳过
  if (lastTime && now - lastTime < MESSAGE_THROTTLE_TIME) {
    console.log('⏭️ 跳过重复消息:', message)
    return
  }

  // 记录消息显示时间
  recentMessages.set(message, now)

  // 清理过期的消息记录（保持Map不会无限增长）
  if (recentMessages.size > 50) {
    const entries = Array.from(recentMessages.entries())
    entries.sort((a, b) => a[1] - b[1])
    // 删除最旧的25条记录
    entries.slice(0, 25).forEach(([key]) => recentMessages.delete(key))
  }

  ElMessage.error(message)
}

// 处理 401 错误（带防抖）
const handle401Error = (authStore: ReturnType<typeof useAuthStore>, message: string = '登录已过期，请重新登录') => {
  // 如果正在处理 401 错误，跳过
  if (isHandling401) {
    console.log('⏭️ 正在处理 401 错误，跳过重复处理')
    return
  }

  isHandling401 = true

  // 清除认证信息并跳转到登录页
  console.log('🔒 处理 401 错误：清除认证信息并跳转登录页')
  authStore.clearAuthInfo()
  router.push('/login')
  showErrorMessage(message)

  // 3秒后重置标志
  setTimeout(() => {
    isHandling401 = false
  }, 3000)
}

// 创建axios实例
const createAxiosInstance = (): AxiosInstance => {
  const instance = axios.create({
    baseURL: import.meta.env.VITE_API_BASE_URL || '',
    timeout: 60000, // 增加超时时间到60秒（数据同步等长时间操作）
    headers: {
      'Content-Type': 'application/json',
      'Cache-Control': 'no-cache',  // 禁用客户端缓存
      'Pragma': 'no-cache'
    }
  })

  // 请求拦截器
  instance.interceptors.request.use(
    (config: InternalAxiosRequestConfig & RequestConfig) => {
      const authStore = useAuthStore()
      const appStore = useAppStore()

      // 添加认证头（总是覆盖为最新Token；支持localStorage兜底，避免早期请求丢Token）
      if (!config.skipAuth) {
        const token = authStore.token || localStorage.getItem('auth-token')
        if (token) {
          config.headers = config.headers || {}
          config.headers.Authorization = `Bearer ${token}`
          if (import.meta.env.DEV) {
            console.log('🔐 已设置Authorization头:', {
              hasToken: true,
              tokenLength: token.length
            })
          }
        } else {
          if (import.meta.env.DEV) {
            console.log('⚠️ 未设置Authorization头:', {
              skipAuth: config.skipAuth,
              hasToken: !!authStore.token,
              localStored: !!localStorage.getItem('auth-token'),
              url: config.url
            })
          }
        }
      }

      // CSRF 双提交：仅不安全方法（POST/PUT/PATCH/DELETE）注入 X-CSRF-Token header
      // Cookie 中的 csrf_token 由 login/register/refresh 端点 Set-Cookie 下发；
      // 这里读取 cookie 值后注入 header，后端校验 cookie == header 即放行。
      // skipCsrf=true 用于显式豁免（如 login 本身不需要 CSRF）
      const method = (config.method || 'get').toLowerCase()
      const UNSAFE_METHODS = ['post', 'put', 'patch', 'delete']
      if (UNSAFE_METHODS.includes(method) && !config.skipCsrf) {
        // 复用 csrf.ts 的 getCsrfToken()，避免重复维护 cookie 解析正则
        const csrfValue = getCsrfToken()
        if (csrfValue) {
          config.headers = config.headers || {}
          config.headers['X-CSRF-Token'] = csrfValue
        }
        // 若 cookie 缺失，由全局响应拦截器在收到 403 后触发 ensureCsrfToken 补刷；
        // 此处不阻塞请求，保持单一职责
      }

      // 添加请求ID
      config.headers['X-Request-ID'] = generateRequestId()

      // 添加语言头
      config.headers['Accept-Language'] = appStore.language

      // 显示加载状态
      if (config.showLoading) {
        appStore.setLoading(true, 0)
      }

      // 输出请求日志，排除敏感的 Authorization 头
      const safeHeaders = { ...config.headers }
      delete safeHeaders.Authorization
      delete safeHeaders.authorization
      if (import.meta.env.DEV) {
        console.log(`🚀 API请求: ${config.method?.toUpperCase()} ${config.url}`, {
          baseURL: config.baseURL,
          fullURL: `${config.baseURL}${config.url}`,
          params: config.params,
          data: config.data,
          headers: safeHeaders,
        timeout: config.timeout
      })
      }

      return config
    },
    (error) => {
      console.error('❌ 请求拦截器错误:', error)
      return Promise.reject(error)
    }
  )

  // 响应拦截器
  instance.interceptors.response.use(
    (response: AxiosResponse) => {
      const appStore = useAppStore()
      const authStore = useAuthStore()
      const config = response.config as RequestConfig

      // 隐藏加载状态
      if (config.showLoading) {
        appStore.setLoading(false)
      }

      // Blob/Document 等二进制响应直接透传，跳过业务码判断（避免对 Blob 取 'success' in data 误判）
      const responseType = config.responseType
      if (responseType === 'blob' || responseType === 'arraybuffer' || responseType === 'document') {
        return response.data
      }

      if (import.meta.env.DEV) {
        console.log(`✅ API响应: ${response.status} ${response.config.url}`, response.data)
      }

      // 检查业务状态码
      const data = response.data as ApiResponse
      if (data && typeof data === 'object' && 'success' in data) {
        if (!data.success) {
          // 检查是否是认证错误（优先处理，不依赖 skipErrorHandler）
          const code = data.code
          if (code === 401 || code === 40101 || code === 40102 || code === 40103) {
            // 如果请求标记为跳过认证错误处理（如登录请求），不自动处理
            if (!config.skipAuthError) {
              console.log('🔒 业务错误：认证失败 (HTTP 200)')
              handle401Error(authStore, data.message || '登录已过期，请重新登录')
            }
            return Promise.reject(new Error(data.message || '认证失败'))
          }

          // 其他业务错误
          if (!config.skipErrorHandler) {
            handleBusinessError(data)
            return Promise.reject(new Error(data.message || '请求失败'))
          }
        }
      }

      // 返回 response.data 而不是 response，这样调用方可以直接访问 ApiResponse
      return response.data
    },
    async (error) => {
      const appStore = useAppStore()
      const authStore = useAuthStore()
      const config = error.config as RequestConfig
      // 下载方自行解析 Blob 中的业务错误，重试和身份校验仍由拦截器处理。
      const notifyFailure = (message: string) => {
        if (config?.skipErrorHandler && config.responseType === 'blob') return
        showErrorMessage(message)
      }

      // 隐藏加载状态
      if (config?.showLoading) {
        appStore.setLoading(false)
      }

      console.error(`❌ API错误: ${error.response?.status} ${error.config?.url}`, {
        error: error,
        message: error.message,
        code: error.code,
        response: error.response,
        request: error.request,
        config: error.config,
        stack: error.stack
      })

      // 处理HTTP状态码错误
      if (error.response) {
        const { status, data } = error.response

        switch (status) {
          case 401:
            // 如果请求标记为跳过认证错误处理（如登录请求），直接返回错误
            if (config?.skipAuthError) {
              console.log('⏭️ 跳过 401 错误自动处理（skipAuthError=true）')
              break
            }

            // 如果是refresh请求本身失败，不要再次尝试刷新（避免无限循环）
            if (config?.url?.includes('/auth/refresh')) {
              console.error('❌ Refresh token请求失败')
              handle401Error(authStore, '登录已过期，请重新登录')
              break
            }

            // 未授权，尝试刷新token
            if (!config?.skipAuth && authStore.refreshToken) {
              // 防止无限重试：如果已经刷新过 token 仍然 401，直接登出
              if (config?.__tokenRefreshed) {
                console.warn('⚠️ Token 已刷新仍 401，直接登出以防止无限循环')
                handle401Error(authStore, '登录已过期，请重新登录')
                break
              }
              try {
                console.log('🔄 401错误，尝试刷新token...')
                const success = await authStore.refreshAccessToken()
                if (success) {
                  console.log('✅ Token刷新成功，重试原请求')
                  // 重新发送原请求，并标记已刷新过 token
                  const newConfig = { ...config, __tokenRefreshed: true }
                  return instance.request(newConfig)
                } else {
                  console.log('❌ Token刷新失败')
                }
              } catch (refreshError) {
                console.error('❌ Token刷新异常:', refreshError)
              }
            }

            // 清除认证信息并跳转到登录页
            handle401Error(authStore, '登录已过期，请重新登录')
            break

          case 403:
            // CSRF 失败兜底：后端返回的 detail 标识"CSRF token 缺失/无效"时，
            // 主动通过 GET /api/auth/csrf-token 补刷一次并重试请求，避免用户因
            // Cookie 丢失被卡死。重试限制 1 次（__csrfRefreshed 标志防循环）。
            if (
              !config?.skipCsrf &&
              !config?.__csrfRefreshed &&
              data?.detail &&
              typeof data.detail === 'string' &&
              data.detail.includes('CSRF')
            ) {
              try {
                console.log('🔄 CSRF 校验失败，自动补刷 token...')
                const { ensureCsrfToken } = await import('./csrf')
                const ok = await ensureCsrfToken()
                if (ok) {
                  console.log('✅ CSRF token 已补刷，重试原请求')
                  const newConfig = { ...config, __csrfRefreshed: true }
                  return instance.request(newConfig)
                }
              } catch (refreshError) {
                console.error('❌ CSRF token 补刷异常:', refreshError)
              }
            }
            notifyFailure('权限不足，无法访问该资源')
            break

          case 400:
            // 参数错误，显示详细的错误信息
            if (!config?.skipErrorHandler) {
              const message = data?.detail || data?.message || error.message || '请求参数错误'
              showErrorMessage(message)
            }
            break

          case 404:
            notifyFailure('请求的资源不存在')
            break

          case 429:
            notifyFailure('请求过于频繁，请稍后重试')
            break

          case 500:
            notifyFailure('服务器内部错误，请稍后重试')
            break

          case 502:
          case 503:
          case 504:
            notifyFailure('服务暂时不可用，请稍后重试')
            break

          default:
            if (!config?.skipErrorHandler) {
              const message = data?.detail || data?.message || error.message || '网络请求失败'
              showErrorMessage(message)
            }
        }
      } else if (error.code === 'ECONNABORTED') {
        console.error('🔍 [REQUEST] 请求超时错误:', {
          code: error.code,
          message: error.message,
          timeout: config?.timeout,
          url: config?.url
        })

        // 尝试重试
        if (await shouldRetry(config, error)) {
          return retryRequest(instance, config)
        }

        notifyFailure('请求超时，请检查网络连接')
      } else if (error.message === 'Network Error') {
        console.error('🔍 [REQUEST] 网络连接错误:', {
          message: error.message,
          code: error.code,
          url: config?.url,
          baseURL: config?.baseURL
        })

        // 尝试重试
        if (await shouldRetry(config, error)) {
          return retryRequest(instance, config)
        }

        notifyFailure('网络连接失败，请检查网络设置')
      } else if (error.message.includes('Failed to fetch')) {
        console.error('🔍 [REQUEST] Fetch失败错误:', {
          message: error.message,
          code: error.code,
          url: config?.url,
          baseURL: config?.baseURL
        })

        // 尝试重试
        if (await shouldRetry(config, error)) {
          return retryRequest(instance, config)
        }

        notifyFailure('网络请求失败，请检查服务器连接')
      } else if (!config?.skipErrorHandler) {
        console.error('🔍 [REQUEST] 其他错误:', {
          message: error.message,
          code: error.code,
          name: error.name,
          url: config?.url
        })
        showErrorMessage(error.message || '未知错误')
      }

      return Promise.reject(error)
    }
  )

  return instance
}

// 处理业务错误（401 系列由响应拦截器提前拦截，此函数仅处理其余业务码）
const handleBusinessError = (data: ApiResponse) => {
  const { code, message } = data

  switch (code) {
    case 40001:
      showErrorMessage('参数错误')
      break
    case 403:
    case 40003:
      showErrorMessage('权限不足')
      break
    case 40004:
      showErrorMessage('资源不存在')
      break
    case 40005:
      showErrorMessage('操作失败')
      break
    case 50001:
      showErrorMessage('服务器错误')
      break
    default:
      if (message) {
        showErrorMessage(message)
      }
  }
}

// 生成请求ID
const generateRequestId = (): string => {
  return `req_${Date.now()}_${Math.random().toString(36).slice(2, 11)}`
}

// 判断是否应该重试
const shouldRetry = async (config: RequestConfig | undefined, error: AxiosError): Promise<boolean> => {
  if (!config) return false

  // 获取重试配置（默认重试 2 次）
  let retryCount = 2
  if (config.retryCount !== undefined) {
    retryCount = config.retryCount
  }
  const currentRetry = config.__retryCount || 0

  // 如果已经重试过指定次数，不再重试
  if (currentRetry >= retryCount) {
    console.log(`🔄 已达到最大重试次数 (${retryCount})，停止重试`)
    return false
  }

  // 非幂等方法（POST/PUT/DELETE/PATCH）默认不自动重试：
  // 网络错误/超时下请求可能已到达后端并被执行，盲目重试会重复触发
  // 同步任务、重复提交表单。确需重试的调用方显式传 retryNonIdempotent: true。
  const method = (config.method || 'get').toLowerCase()
  if (!['get', 'head', 'options'].includes(method) && config.retryNonIdempotent !== true) {
    return false
  }

  // 只对网络错误和超时错误重试
  const shouldRetryError =
    error.code === 'ECONNABORTED' ||
    error.message === 'Network Error' ||
    error.message.includes('Failed to fetch') ||
    (error.response !== undefined && [502, 503, 504].includes(error.response.status))

  return shouldRetryError
}

// 重试请求
const retryRequest = async (instance: AxiosInstance, config: RequestConfig): Promise<ApiResponse> => {
  const currentRetry = config.__retryCount || 0
  // 使用显式的默认值处理
  let retryDelay = 1000
  if (config.retryDelay !== undefined) {
    retryDelay = config.retryDelay
  }

  // 增加重试计数
  config.__retryCount = currentRetry + 1

  console.log(`🔄 第 ${currentRetry + 1} 次重试请求: ${config.url}`)

  // 延迟后重试
  await new Promise(resolve => setTimeout(resolve, retryDelay * (currentRetry + 1)))

  return instance.request(config)
}

// 创建请求实例
const request = createAxiosInstance()

// 请求方法封装
export class ApiClient {
  // GET请求
  static async get<T = any>(
    url: string,
    params?: Record<string, unknown>,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.get(url, { params, ...config })
  }

  // POST请求
  static async post<T = any>(
    url: string,
    data?: unknown,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.post(url, data, config)
  }

  // PUT请求
  static async put<T = any>(
    url: string,
    data?: unknown,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.put(url, data, config)
  }

  // DELETE请求
  static async delete<T = any>(
    url: string,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.delete(url, config)
  }

  // PATCH请求
  static async patch<T = any>(
    url: string,
    data?: unknown,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.patch(url, data, config)
  }

  // 上传文件
  static async upload<T = any>(
    url: string,
    file: File,
    onProgress?: (progress: number) => void,
    config?: RequestConfig
  ): Promise<ApiResponse<T>> {
    const formData = new FormData()
    formData.append('file', file)

    // 响应拦截器已经返回 response.data，所以这里直接返回
    return await request.post(url, formData, {
      headers: {
        'Content-Type': 'multipart/form-data'
      },
      onUploadProgress: (progressEvent) => {
        if (onProgress && progressEvent.total) {
          const progress = Math.round((progressEvent.loaded * 100) / progressEvent.total)
          onProgress(progress)
        }
      },
      ...config
    })
  }

  // 下载文件
  static async download(
    url: string,
    filename?: string,
    config?: RequestConfig
  ): Promise<void> {
    // 对于 blob 响应，响应拦截器返回的就是 blob 数据
    const blobData: Blob = await request.get(url, {
      responseType: 'blob',
      ...config
    })

    const blob = new Blob([blobData])
    const downloadUrl = window.URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = downloadUrl
    link.download = filename || 'download'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    window.URL.revokeObjectURL(downloadUrl)
  }
}

export default request
export { request }
