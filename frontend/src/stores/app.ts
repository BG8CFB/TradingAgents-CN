import { defineStore } from 'pinia'
import type { RouteLocationNormalized } from 'vue-router'

// Vite 编译期注入的应用版本号（来源：frontend/package.json，与 pyproject.toml 保持一致）
declare const __APP_VERSION__: string
declare const __BUILD_TIME__: string

export interface AppState {
  // 应用基础状态
  loading: boolean
  loadingProgress: number
  theme: 'light' | 'dark' | 'auto'
  language: 'zh-CN' | 'en-US'

  // 网络状态
  isOnline: boolean
  apiConnected: boolean
  lastApiCheck: number

  // 布局状态
  sidebarCollapsed: boolean
  sidebarWidth: number

  // 当前路由信息
  currentRoute: RouteLocationNormalized | null

  // 用户偏好
  preferences: {
    defaultMarket: 'A股' | '美股' | '港股'
    defaultDebateRounds: number  // 辩论默认轮数（1-4，默认2）
    defaultAnalysts?: string[]  // 默认分析师列表
    autoRefresh: boolean
    refreshInterval: number
    showWelcome: boolean
  }

  // 系统信息
  version: string
  buildTime: string
}

export const useAppStore = defineStore('app', {
  state: (): AppState => ({
    loading: false,
    loadingProgress: 0,
    theme: (localStorage.getItem('app-theme') || 'auto') as 'light' | 'dark' | 'auto',
    language: (localStorage.getItem('app-language') || 'zh-CN') as 'zh-CN' | 'en-US',

    isOnline: navigator.onLine,
    apiConnected: false,
    lastApiCheck: 0,

    sidebarCollapsed: localStorage.getItem('sidebar-collapsed') === 'true',
    sidebarWidth: Number(localStorage.getItem('sidebar-width')) || 240,

    currentRoute: null,

    preferences: (() => {
      try {
        const raw = localStorage.getItem('user-preferences')
        return raw ? JSON.parse(raw) : {
          defaultMarket: 'A股',
          defaultDebateRounds: 2,
          autoRefresh: true,
          refreshInterval: 30,
          showWelcome: true
        }
      } catch {
        return {
          defaultMarket: 'A股',
          defaultDebateRounds: 2,
          autoRefresh: true,
          refreshInterval: 30,
          showWelcome: true
        }
      }
    })() as AppState['preferences'],

    version: typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '0.0.0+unknown',
    buildTime: typeof __BUILD_TIME__ !== 'undefined' ? __BUILD_TIME__ : new Date().toISOString()
  }),

  getters: {
    // 是否为暗色主题
    isDarkTheme(): boolean {
      if (this.theme === 'auto') {
        return window.matchMedia('(prefers-color-scheme: dark)').matches
      }
      return this.theme === 'dark'
    },
    
    // 侧边栏实际宽度
    actualSidebarWidth(): number {
      return this.sidebarCollapsed ? 64 : this.sidebarWidth
    },
    
    // 当前页面标题
    currentPageTitle(): string {
      return this.currentRoute?.meta?.title as string || 'TradingAgents-CN'
    }
  },

  actions: {
    // 设置加载状态
    setLoading(loading: boolean, progress = 0) {
      this.loading = loading
      this.loadingProgress = progress
    },
    
    // 设置加载进度
    setLoadingProgress(progress: number) {
      this.loadingProgress = Math.max(0, Math.min(100, progress))
    },
    
    // 切换主题（循环 light → dark → auto），并持久化到 localStorage
    toggleTheme() {
      const themes: Array<'light' | 'dark' | 'auto'> = ['light', 'dark', 'auto']
      const currentIndex = themes.indexOf(this.theme)
      this.theme = themes[(currentIndex + 1) % themes.length]
      this.applyTheme()
    },

    // 设置主题
    setTheme(theme: 'light' | 'dark' | 'auto') {
      this.theme = theme
      this.applyTheme()
    },

    // 应用主题并写入 localStorage，确保页面刷新后保持当前选择
    applyTheme() {
      const isDark = this.isDarkTheme
      document.documentElement.classList.toggle('dark', isDark)
      localStorage.setItem('app-theme', this.theme)

      // 更新meta标签
      const themeColorMeta = document.querySelector('meta[name="theme-color"]')
      if (themeColorMeta) {
        themeColorMeta.setAttribute('content', isDark ? '#0C0A0F' : '#C5A55A')
      }
    },
    
    // 切换语言
    setLanguage(language: 'zh-CN' | 'en-US') {
      this.language = language
      document.documentElement.lang = language
      // 同步到 localStorage
      localStorage.setItem('app-language', language)
    },
    
    // 切换侧边栏
    toggleSidebar() {
      this.sidebarCollapsed = !this.sidebarCollapsed
      // 同步到 localStorage（与 setSidebarCollapsed 保持一致）
      localStorage.setItem('sidebar-collapsed', String(this.sidebarCollapsed))
    },
    
    // 设置侧边栏状态
    setSidebarCollapsed(collapsed: boolean) {
      this.sidebarCollapsed = collapsed
      // 同步到 localStorage
      localStorage.setItem('sidebar-collapsed', String(collapsed))
    },

    // 设置侧边栏宽度
    setSidebarWidth(width: number) {
      this.sidebarWidth = Math.max(200, Math.min(400, width))
      // 同步到 localStorage
      localStorage.setItem('sidebar-width', String(this.sidebarWidth))
    },
    
    // 设置当前路由
    setCurrentRoute(route: RouteLocationNormalized) {
      this.currentRoute = route
    },
    
    // 更新用户偏好
    updatePreferences(preferences: Partial<AppState['preferences']>) {
      this.preferences = { ...this.preferences, ...preferences }
      // 同步到 localStorage
      localStorage.setItem('user-preferences', JSON.stringify(this.preferences))
    },
    
    // 重置偏好设置
    resetPreferences() {
      this.preferences = {
        defaultMarket: 'A股',
        defaultDebateRounds: 2,
        autoRefresh: true,
        refreshInterval: 30,
        showWelcome: true
      }
      localStorage.setItem('user-preferences', JSON.stringify(this.preferences))
    },
    
    // 设置网络状态
    setOnlineStatus(isOnline: boolean) {
      this.isOnline = isOnline
    },

    // 设置API连接状态
    setApiConnected(connected: boolean) {
      this.apiConnected = connected
      this.lastApiCheck = Date.now()
    },

    // 检查API连接状态
    async checkApiConnection() {
      try {
        // 使用 AbortController 实现超时
        const controller = new AbortController()
        const timeoutId = setTimeout(() => controller.abort(), 3000) // 3秒超时

        // 用纯内存 liveness 探针（/api/healthz），不碰盘、不依赖版本读取，
        // 避免 informative /api/health 的读盘长尾把探测拖到超时误报断连
        const response = await fetch('/api/healthz', {
          method: 'GET',
          signal: controller.signal
        })

        clearTimeout(timeoutId)
        const connected = response.ok
        this.setApiConnected(connected)
        return connected
      } catch (error) {
        if ((error as Error).name === 'AbortError') {
          console.warn('API连接检查超时')
        } else {
          console.warn('API连接检查失败:', error)
        }
        this.setApiConnected(false)
        return false
      }
    },

    // 重置应用状态
    resetAppState() {
      this.loading = false
      this.loadingProgress = 0
      this.currentRoute = null
    }
  }
})
