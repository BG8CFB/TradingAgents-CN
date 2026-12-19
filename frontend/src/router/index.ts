import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import { nextTick } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useAppStore } from '@/stores/app'
import { ElMessage } from 'element-plus'
import NProgress from 'nprogress'
import 'nprogress/nprogress.css'

// 配置NProgress
NProgress.configure({
  showSpinner: false,
  minimum: 0.2,
  easing: 'ease',
  speed: 500
})

// 路由配置
const routes: RouteRecordRaw[] = [
  {
    path: '/',
    redirect: '/dashboard'
  },
  // 兼容文档链接：将 /paper/<name>.md 重定向到学习中心文章路由
  {
    path: '/paper/:name.md',
    name: 'PaperMdRedirect',
    redirect: (to) => `/learning/article/${to.params.name as string}`,
    meta: { title: '文档跳转', hideInMenu: true, requiresAuth: false }
  },
  {
    path: '/dashboard',
    name: 'Dashboard',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '仪表板',
      icon: 'Dashboard',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'DashboardHome',
        component: () => import('@/views/Dashboard/index.vue'),
        meta: {
          title: '仪表板',
          requiresAuth: true
        }
      }
    ]
  },
  {
    path: '/analysis',
    name: 'Analysis',
    component: () => import('@/layouts/BasicLayout.vue'),
    redirect: '/analysis/single',
    meta: {
      title: '智能分析',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: 'single',
        name: 'SingleAnalysis',
        component: () => import('@/views/Analysis/SingleAnalysis.vue'),
        meta: { title: '单股分析', requiresAuth: true }
      },
      {
        path: 'batch',
        name: 'BatchAnalysis',
        component: () => import('@/views/Analysis/BatchAnalysis.vue'),
        meta: { title: '批量分析', requiresAuth: true }
      },
      {
        path: 'tasks/:taskId',
        name: 'AnalysisTaskDetail',
        component: () => import('@/views/Analysis/TaskDetail.vue'),
        meta: { title: '分析任务详情', requiresAuth: true }
      },
      {
        path: 'batches/:batchId',
        name: 'AnalysisBatchDetail',
        component: () => import('@/views/Analysis/BatchDetail.vue'),
        meta: { title: '批量分析详情', requiresAuth: true }
      },

    ]
  },
  {
    path: '/screening',
    name: 'StockScreening',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '股票筛选',
      icon: 'Search',
      requiresAuth: true,
      transition: 'slide-up'
    },
    children: [
      {
        path: '',
        name: 'StockScreeningHome',
        component: () => import('@/views/Screening/index.vue'),
        meta: {
          title: '股票筛选',
          requiresAuth: true
        }
      }
    ]
  },

  {
    path: '/ai-chat',
    name: 'AiChat',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: 'AI 选股助手',
      icon: 'ChatDotRound',
      requiresAuth: true,
      transition: 'slide-up'
    },
    children: [
      {
        path: '',
        name: 'AiChatHome',
        component: () => import('@/views/AiChat/index.vue'),
        meta: {
          title: 'AI 选股助手',
          requiresAuth: true
        }
      }
    ]
  },

  {
    path: '/favorites',
    name: 'Favorites',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '我的自选',
      icon: 'Star',
      requiresAuth: true,
      transition: 'slide-up'
    },
    children: [
      {
        path: '',
        name: 'FavoritesHome',
        component: () => import('@/views/Favorites/index.vue'),
        meta: {
          title: '我的自选',
          requiresAuth: true
        }
      }
    ]
  },

  // ==================== 数据中心 ====================
  {
    path: '/data',
    name: 'DataCenter',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '数据中心',
      icon: 'Coin',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'DataCenterHome',
        component: () => import('@/views/Data/index.vue'),
        meta: {
          title: '数据中心',
          requiresAuth: true
        }
      }
    ]
  },
  // 兼容旧路径
  { path: '/settings/data', redirect: '/data' },
  { path: '/settings/sync', redirect: '/data' },
  { path: '/settings/sources', redirect: '/data' },
  { path: '/data/sync', redirect: '/data' },
  { path: '/data/quality', redirect: '/data' },
  { path: '/data/viewer', redirect: '/data' },
  { path: '/data/sources', redirect: '/data' },
  // ==================== 知识库 ====================
  {
    path: '/knowledge',
    name: 'Knowledge',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '知识库',
      icon: 'Collection',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'KnowledgeHome',
        component: () => import('@/views/Knowledge/index.vue'),
        meta: {
          title: '知识库',
          requiresAuth: true
        }
      }
    ]
  },
  {
    path: '/learning',
    name: 'Learning',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '学习中心（教程）',
      icon: 'Reading',
      requiresAuth: false,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'LearningHome',
        component: () => import('@/views/Learning/index.vue'),
        meta: {
          title: '学习中心（教程）',
          requiresAuth: false
        }
      },
      {
        path: ':category',
        name: 'LearningCategory',
        component: () => import('@/views/Learning/Category.vue'),
        meta: {
          title: '学习分类',
          requiresAuth: false
        }
      },
      {
        path: 'article/:id',
        name: 'LearningArticle',
        component: () => import('@/views/Learning/Article.vue'),
        meta: {
          title: '文章详情',
          requiresAuth: false
        }
      }
    ]
  },
  {
    path: '/stocks',
    name: 'Stocks',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '股票详情',
      icon: 'TrendCharts',
      requiresAuth: true,
      hideInMenu: true,
      transition: 'fade'
    },
    children: [
      {
        path: ':code',
        name: 'StockDetail',
        component: () => import('@/views/Stocks/Detail.vue'),
        meta: {
          title: '股票详情',
          requiresAuth: true,
          hideInMenu: true,
          transition: 'fade'
        }
      }
    ]
  },


  {
    path: '/tasks',
    name: 'TaskCenter',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '任务中心',
      icon: 'List',
      requiresAuth: true,
      transition: 'slide-up'
    },
    children: [
      {
        path: '',
        name: 'TaskCenterHome',
        component: () => import('@/views/Tasks/TaskCenter.vue'),
        meta: { title: '任务中心', requiresAuth: true }
      }
    ]
  },
  { path: '/queue', redirect: '/tasks' },
  { path: '/analysis/history', redirect: '/tasks?tab=completed' },
  {
    path: '/settlement',
    name: 'Settlement',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '结算记分卡',
      icon: 'Trophy',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'SettlementHome',
        component: () => import('@/views/Settlement/index.vue'),
        meta: {
          title: '结算记分卡',
          icon: 'Trophy',
          requiresAuth: true,
          transition: 'fade'
        }
      }
    ]
  },
  {
    path: '/verification',
    name: 'Verification',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '预测验证',
      icon: 'Aim',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'VerificationHome',
        component: () => import('@/views/Verification/index.vue'),
        meta: {
          title: '预测验证',
          icon: 'Aim',
          requiresAuth: true,
          transition: 'fade'
        }
      }
    ]
  },
  {
    path: '/reports',
    name: 'Reports',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '分析报告',
      icon: 'Document',
      requiresAuth: true,
      transition: 'fade'
    },
    children: [
      {
        path: '',
        name: 'ReportsHome',
        component: () => import('@/views/Reports/index.vue'),
        meta: {
          title: '分析报告',
          requiresAuth: true
        }
      },
      {
        path: 'view/:id',
        name: 'ReportDetail',
        component: () => import('@/views/Reports/ReportDetail.vue'),
        meta: {
          title: '报告详情',
          requiresAuth: true
        }
      },
      {
        path: 'token',
        name: 'TokenStatistics',
        component: () => import('@/views/Reports/TokenStatistics.vue'),
        meta: {
          title: 'Token 使用统计',
          requiresAuth: true
        }
      }
    ]
  },
  {
    path: '/settings',
    name: 'Settings',
    component: () => import('@/layouts/BasicLayout.vue'),
    meta: {
      title: '设置',
      icon: 'Setting',
      requiresAuth: true,
      transition: 'slide-left'
    },
    children: [
      {
        path: '',
        name: 'SettingsHome',
        component: () => import('@/views/Settings/index.vue'),
        meta: {
          title: '设置',
          requiresAuth: true
        }
      },
      {
        path: 'config',
        name: 'ConfigManagement',
        component: () => import('@/views/Settings/ConfigManagement.vue'),
        meta: {
          title: '配置管理',
          requiresAuth: true
        }
      },
      {
        path: 'mcp',
        name: 'MCPManagement',
        component: () => import('@/views/Settings/MCPManagement.vue'),
        meta: {
          title: 'MCP 管理',
          requiresAuth: true
        }
      },
      {
        path: 'skills',
        name: 'SkillsManagement',
        component: () => import('@/views/Settings/SkillsManagement.vue'),
        meta: {
          title: '技能管理',
          requiresAuth: true
        }
      },
      {
        path: 'agents',
        name: 'AgentManagement',
        component: () => import('@/views/Settings/AgentManagement.vue'),
        meta: {
          title: '智能体管理',
          requiresAuth: true
        }
      },
      {
        path: 'workflows',
        name: 'WorkflowManagement',
        component: () => import('@/views/Settings/WorkflowManagement.vue'),
        meta: {
          title: '工作流管理',
          requiresAuth: true
        }
      },
      {
        path: 'workflows/:slug/edit',
        name: 'WorkflowEditor',
        component: () => import('@/views/Settings/WorkflowEditor.vue'),
        meta: {
          title: '工作流编辑',
          requiresAuth: true
        }
      },
      {
        path: 'database',
        name: 'DatabaseManagement',
        component: () => import('@/views/System/DatabaseManagement.vue'),
        meta: {
          title: '数据库管理',
          requiresAuth: true
        }
      },
      {
        path: 'logs',
        name: 'OperationLogs',
        component: () => import('@/views/System/OperationLogs.vue'),
        meta: {
          title: '操作日志',
          requiresAuth: true,
          requiresAdmin: true
        }
      },
      {
        path: 'system-logs',
        name: 'LogManagement',
        component: () => import('@/views/System/LogManagement.vue'),
        meta: {
          title: '系统日志',
          requiresAuth: true,
          requiresAdmin: true
        }
      },
      {
        path: 'cache',
        name: 'CacheManagement',
        component: () => import('@/views/Settings/CacheManagement.vue'),
        meta: {
          title: '缓存管理',
          requiresAuth: true,
          requiresAdmin: true
        }
      },
      {
        path: 'usage',
        name: 'UsageStatistics',
        component: () => import('@/views/Reports/TokenStatistics.vue'),
        props: { adminSettings: true },
        meta: {
          title: '使用统计',
          requiresAuth: true,
          requiresAdmin: true
        }
      },
      {
        path: 'scheduler',
        name: 'SchedulerManagement',
        component: () => import('@/views/System/SchedulerManagement.vue'),
        meta: {
          title: '定时任务',
          requiresAuth: true,
          requiresAdmin: true
        }
      }
    ]
  },

  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/Auth/Login.vue'),
    meta: {
      title: '登录',
      hideInMenu: true,
      transition: 'fade'
    }
  },

  {
    path: '/about',
    name: 'About',
    component: () => import('@/views/About/index.vue'),
    meta: {
      title: '关于',
      icon: 'InfoFilled',
      requiresAuth: false, // 关于页面不需要认证
      transition: 'fade'
    }
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'NotFound',
    component: () => import('@/views/Error/404.vue'),
    meta: {
      title: '页面不存在',
      hideInMenu: true,
      requiresAuth: true
    }
  }
]

// 创建路由实例
const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
  scrollBehavior(_to, _from, savedPosition) {
    if (savedPosition) {
      return savedPosition
    } else {
      return { top: 0 }
    }
  }
})

// 全局前置守卫
router.beforeEach(async (to, _from, next) => {
  // 开始进度条
  NProgress.start()

  const authStore = useAuthStore()
  const appStore = useAppStore()

  // 设置页面标题
  const title = to.meta.title as string
  if (title) {
    document.title = `${title} - TradingAgents-CN`
  }

  if (import.meta.env.DEV) {
    console.log('[Router] beforeEach:', to.fullPath, 'requiresAuth=', !!to.meta.requiresAuth, 'auth=', authStore.isAuthenticated)
  }

  // 检查是否需要认证
  if (to.meta.requiresAuth && !authStore.isAuthenticated) {
    if (import.meta.env.DEV) {
      console.log('[Router] requires auth but not authenticated, redirect to /login:', to.fullPath)
    }
    // 保存原始路径，登录后跳转
    authStore.setRedirectPath(to.fullPath)
    next('/login')
    return
  }

  // 检查是否需要管理员权限
  // 后端 API 已有 require_admin 兜底，这里只是避免普通用户进入页面后看到 403 弹窗
  // 项目尚未提供独立的 /403 页面，因此重定向到首页并提示
  if (to.meta.requiresAdmin) {
    // 等待 roles 加载完成（冷启动时 fetchUserInfo 可能尚未完成，避免误把 admin 拦截）
    if (!authStore.rolesLoaded) {
      await authStore.waitForRoles(2000)
    }
    if (!authStore.isAdmin) {
      if (import.meta.env.DEV) {
        console.log('[Router] requires admin but user is not admin, redirect to /dashboard:', to.fullPath)
      }
      ElMessage.warning('该页面仅管理员可访问')
      next('/dashboard')
      return
    }
  }



  // 如果已登录且访问登录页，重定向到仪表板
  if (authStore.isAuthenticated && to.name === 'Login') {
    next('/dashboard')
    return
  }

  // 更新当前路由信息
  appStore.setCurrentRoute(to)

  next()
})

// 全局后置守卫
router.afterEach((_to, _from) => {
  // 结束进度条
  NProgress.done()

  // 页面切换后的处理
  nextTick(() => {
    // 可以在这里添加页面分析、埋点等逻辑
  })
})

// 路由错误处理
router.onError((error) => {
  console.error('路由错误:', error)
  NProgress.done()
  ElMessage.error('页面加载失败，请重试')
})

export default router

// 导出路由配置供其他地方使用
export { routes }
