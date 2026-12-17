<template>
  <div class="source-config" v-loading="loading">
    <!-- 市场标识横幅 -->
    <div class="market-banner" :class="props.market">
      <div class="market-icon">
        {{ marketFlag }}
      </div>
      <div class="market-info">
        <h2 class="market-name">{{ marketName }} 数据源配置</h2>
        <p class="market-desc">
          配置 {{ marketName }} 各数据域的优先获取链路。当首选数据源熔断或不可用时，系统将自动降级至备用源。
        </p>
      </div>
    </div>

    <!-- 源健康告警 -->
    <transition name="fade">
      <div v-if="unhealthySources.length > 0" class="health-alerts">
        <div class="alert-header">
          <el-icon :size="18" color="var(--el-color-danger)"><WarningFilled /></el-icon>
          <span>{{ unhealthySources.length }} 个数据源出现异常，已触发熔断或处于半开状态</span>
        </div>
        <div class="alert-list">
          <div v-for="h in unhealthySources" :key="`${h.data_source}-${h.domain}`" class="alert-item">
            <div class="alert-info">
              <el-tag :type="h.circuit_state === 'open' ? 'danger' : 'warning'" size="small" effect="dark" round>
                {{ h.circuit_state === 'open' ? '熔断' : '半开' }}
              </el-tag>
              <span class="alert-source">{{ h.data_source?.toUpperCase() }}</span>
              <el-icon class="alert-arrow"><Right /></el-icon>
              <span class="alert-domain">{{ domainLabel(h.domain) }}</span>
            </div>
            <div class="alert-metrics">
              <span class="metric-badge">成功率: <strong :class="{ 'text-danger': (h.success_rate_1h ?? 1) < 0.8 }">{{ h.success_rate_1h === null ? '无信号' : formatPercent(h.success_rate_1h) }}</strong></span>
              <span class="metric-badge">连续失败: <strong>{{ h.consecutive_failures }} 次</strong></span>
            </div>
            <el-button type="warning" size="small" plain round @click="handleReset(h)">
              <el-icon><RefreshRight /></el-icon> 重置熔断器
            </el-button>
          </div>
        </div>
      </div>
    </transition>

    <!-- 域配置列表 -->
    <div class="section-header">
      <div class="section-title">
        <el-icon :size="18"><Connection /></el-icon>
        数据域路由策略
      </div>
      <div class="header-actions">
        <el-button size="small" type="primary" plain round @click="loadConfig" :loading="loading">
          <el-icon><Refresh /></el-icon> 刷新配置
        </el-button>
      </div>
    </div>

    <div v-if="configDomains.length > 0" class="config-grid">
      <div v-for="item in configDomains" :key="item.domain" class="domain-card">
        <!-- 域头部：名称与说明 -->
        <div class="domain-header">
          <div class="domain-title-area">
            <h3 class="domain-name">{{ item.label }}</h3>
            <el-tag size="small" type="info" effect="plain" class="domain-code">{{ item.domain }}</el-tag>
          </div>
          <el-button class="edit-btn" size="small" text type="primary" @click="openPriorityEditor(item)">
            <el-icon><Setting /></el-icon> 调整优先级
          </el-button>
        </div>
        
        <p class="domain-desc">{{ domainDescription(item.domain) }}</p>

        <!-- 当前优先级链 -->
        <div class="priority-section">
          <div class="section-label">路由优先级 (Fallback Chain):</div>
          <div class="priority-chain" v-if="item.priority.length > 0">
            <template v-for="(p, idx) in item.priority" :key="idx">
              <div class="priority-step" :class="{ 'is-primary': idx === 0 }">
                <span class="step-rank">{{ idx + 1 }}</span>
                <span class="step-name">{{ p.toUpperCase() }}</span>
              </div>
              <el-icon v-if="idx < item.priority.length - 1" class="chain-arrow"><Right /></el-icon>
            </template>
          </div>
          <div v-else class="no-priority">未配置路由，将导致该域数据无法获取。</div>
        </div>

        <!-- 能力矩阵 -->
        <div class="capability-section">
          <div class="section-label">支持的数据源 (Capability):</div>
          <div class="capability-list">
            <el-tooltip
              v-for="src in item.sources"
              :key="src.name"
              :content="`${src.name.toUpperCase()} 提供 ${src.levelLabel} 支持`"
              placement="top"
            >
              <div class="source-tag" :class="src.levelClass">
                <span class="source-tag-name">{{ src.name.toUpperCase() }}</span>
                <el-icon v-if="src.level === 'full'" class="source-tag-icon"><Check /></el-icon>
                <el-icon v-else-if="src.level === 'partial'" class="source-tag-icon"><Minus /></el-icon>
              </div>
            </el-tooltip>
          </div>
        </div>
      </div>
    </div>

    <div v-else-if="!loading" class="empty-state">
      <el-empty description="该市场暂无数据源配置信息" />
    </div>

    <!-- 图例说明 -->
    <div class="legend-panel">
      <div class="legend-title"><el-icon><InfoFilled /></el-icon> 状态说明</div>
      <div class="legend-items">
        <div class="legend-item">
          <div class="source-tag full"><span class="source-tag-name">数据源</span><el-icon><Check /></el-icon></div>
          <span class="legend-text">完整支持：可提供该域的全部字段和历史数据。</span>
        </div>
        <div class="legend-item">
          <div class="source-tag partial"><span class="source-tag-name">数据源</span><el-icon><Minus /></el-icon></div>
          <span class="legend-text">部分支持：缺少某些字段或历史数据长度有限。</span>
        </div>
        <div class="legend-item">
          <div class="priority-step is-primary"><span class="step-rank">1</span><span class="step-name">首选源</span></div>
          <span class="legend-text">首选数据源：系统请求该域数据时的第一选择。</span>
        </div>
      </div>
    </div>

    <!-- 编辑优先级对话框 -->
    <el-dialog
      v-model="showEditor"
      :title="`调整路由优先级 — ${editingDomainLabel}`"
      width="500px"
      :close-on-click-modal="false"
      custom-class="priority-dialog"
    >
      <div class="editor-header">
        <el-alert 
          title="配置原则" 
          type="info" 
          description="将稳定性高、字段全的源设为首选(1)。当首选源熔断时，系统按此列表顺序向下尝试获取。" 
          show-icon 
          :closable="false"
        />
      </div>
      <div class="editor-list">
        <div v-for="(src, idx) in editingPriority" :key="src" class="editor-item">
          <div class="editor-item-left">
            <span class="editor-rank" :class="{ 'is-first': idx === 0 }">{{ idx + 1 }}</span>
            <span class="editor-source">{{ src.toUpperCase() }}</span>
            <el-tag v-if="idx === 0" size="small" type="success" effect="plain" style="margin-left: 8px">首选</el-tag>
          </div>
          <div class="editor-arrows">
            <el-button :disabled="idx === 0" size="small" @click="moveUp(idx)" plain>
              <el-icon><ArrowUp /></el-icon> 上移
            </el-button>
            <el-button :disabled="idx === editingPriority.length - 1" size="small" @click="moveDown(idx)" plain>
              <el-icon><ArrowDown /></el-icon> 下移
            </el-button>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="dialog-footer">
          <el-button @click="showEditor = false" round>取消</el-button>
          <el-button type="primary" :loading="saving" @click="savePriority" round>确认保存</el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  Connection, Refresh, RefreshRight, WarningFilled, Check, Minus, Right,
  Setting, ArrowUp, ArrowDown, InfoFilled
} from '@element-plus/icons-vue'
import {
  getSourceConfig, updateSourcePriority, getSourcesHealth, resetCircuitBreaker,
  type SourceHealthItem,
  DOMAIN_LABELS,
} from '@/api/marketData'
import type { MarketCode } from '@/api/marketData'

const props = defineProps<{ market: MarketCode }>()

interface SourceInfo {
  name: string
  level: string
  levelLabel: string
  levelClass: string
}

interface ConfigDomain {
  domain: string
  label: string
  sources: SourceInfo[]
  priority: string[]
}

const loading = ref(false)
const matrixRows = ref<Record<string, Record<string, string>>>({})
const priorities = ref<Record<string, string[]>>({})
const healthData = ref<SourceHealthItem[]>([])
const domainMeta = ref<Record<string, { label: string; description: string }>>({})

// 编辑优先级
const showEditor = ref(false)
const editingDomain = ref('')
const editingDomainLabel = ref('')
const editingPriority = ref<string[]>([])
const saving = ref(false)

const marketName = computed(() => {
  if (props.market === 'cn') return 'A股'
  if (props.market === 'hk') return '港股'
  if (props.market === 'us') return '美股'
  return '未知市场'
})

const marketFlag = computed(() => {
  if (props.market === 'cn') return '🇨🇳'
  if (props.market === 'hk') return '🇭🇰'
  if (props.market === 'us') return '🇺🇸'
  return '🌐'
})

function domainLabel(domain: string) { return domainMeta.value[domain]?.label || DOMAIN_LABELS[domain] || domain }
function domainDescription(domain: string) { return domainMeta.value[domain]?.description || '该数据域提供相关的专业数据支撑。' }
function formatPercent(v: number) { return (v * 100).toFixed(1) + '%' }

function levelInfo(level: string) {
  if (level === 'full') return { label: '完整', cls: 'full' }
  if (level === 'partial') return { label: '部分', cls: 'partial' }
  return { label: '不支持', cls: 'none' }
}

const unhealthySources = computed(() =>
  healthData.value.filter(h => h.circuit_state === 'open' || h.circuit_state === 'half_open'),
)

const configDomains = computed<ConfigDomain[]>(() => {
  return Object.entries(matrixRows.value).map(([domain, sources]) => {
    const sourceList: SourceInfo[] = Object.entries(sources).map(([name, level]) => {
      const li = levelInfo(level)
      return { name, level, levelLabel: li.label, levelClass: li.cls }
    })

    // 排序：完整的排前面
    const levelOrder: Record<string, number> = { full: 0, partial: 1, none: 2 }
    sourceList.sort((a, b) => (levelOrder[a.level] ?? 9) - (levelOrder[b.level] ?? 9))

    return {
      domain,
      label: domainLabel(domain),
      sources: sourceList,
      priority: priorities.value[domain] || [],
    }
  })
})

async function loadConfig() {
  loading.value = true
  try {
    const [configRes, healthRes] = await Promise.allSettled([
      getSourceConfig(props.market),
      getSourcesHealth(props.market),
    ])

    if (configRes.status === 'fulfilled' && configRes.value.success) {
      matrixRows.value = configRes.value.data?.capability_matrix || {}
      priorities.value = configRes.value.data?.priorities || {}
      domainMeta.value = configRes.value.data?.domain_meta || {}
    }

    if (healthRes.status === 'fulfilled' && healthRes.value.success) {
      healthData.value = healthRes.value.data || []
    }
  } catch { /* 静默 */ } finally {
    loading.value = false
  }
}

function openPriorityEditor(item: ConfigDomain) {
  editingDomain.value = item.domain
  editingDomainLabel.value = item.label
  editingPriority.value = [...item.priority]
  showEditor.value = true
}

function moveUp(idx: number) {
  if (idx <= 0) return
  const list = [...editingPriority.value]
  ;[list[idx - 1], list[idx]] = [list[idx], list[idx - 1]]
  editingPriority.value = list
}

function moveDown(idx: number) {
  if (idx >= editingPriority.value.length - 1) return
  const list = [...editingPriority.value]
  ;[list[idx], list[idx + 1]] = [list[idx + 1], list[idx]]
  editingPriority.value = list
}

async function savePriority() {
  saving.value = true
  try {
    await updateSourcePriority(props.market, editingDomain.value, editingPriority.value)
    ElMessage.success(`${editingDomainLabel.value} 优先级已更新`)
    priorities.value[editingDomain.value] = [...editingPriority.value]
    showEditor.value = false
  } catch {
    ElMessage.error('更新优先级失败')
  } finally {
    saving.value = false
  }
}

async function handleReset(h: SourceHealthItem) {
  try {
    await resetCircuitBreaker(props.market, h.data_source, h.domain)
    ElMessage.success(`${h.data_source}/${domainLabel(h.domain)} 熔断器已重置`)
    loadConfig()
  } catch {
    ElMessage.error('重置失败')
  }
}

watch(() => props.market, () => {
  loadConfig()
})

onMounted(loadConfig)
</script>

<style scoped lang="scss">
.source-config {
  display: flex;
  flex-direction: column;
  gap: 24px;
  animation: fadeIn 0.4s ease-out;
}

@keyframes fadeIn {
  from { opacity: 0; transform: translateY(10px); }
  to { opacity: 1; transform: translateY(0); }
}

/* ── 市场横幅 ── */
.market-banner {
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 24px 30px;
  border-radius: 16px;
  color: #fff;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.08);

  // 白色文字需在各渐变停靠点 ≥ 4.5 对比度，故在深浅主题下统一使用加深的金/玫瑰/暖灰渐变
  &.cn { background: linear-gradient(135deg, #8A6A2F 0%, #6A5121 100%); }
  &.hk { background: linear-gradient(135deg, #9A5661 0%, #7A424C 100%); }
  &.us { background: linear-gradient(135deg, #7E6E4C 0%, #6B6458 100%); }

  .market-icon {
    font-size: 48px;
    line-height: 1;
    filter: drop-shadow(0 4px 8px rgba(0,0,0,0.2));
  }

  .market-info {
    flex: 1;
    .market-name {
      margin: 0 0 8px;
      font-size: 24px;
      font-weight: 700;
      letter-spacing: 1px;
    }
    .market-desc {
      margin: 0;
      font-size: 14px;
      opacity: 0.9;
      line-height: 1.5;
    }
  }
}

/* ── 健康告警 ── */
.health-alerts {
  background: var(--el-color-danger-light-9);
  border-left: 4px solid var(--el-color-danger);
  border-radius: 8px;
  padding: 16px 24px;
  box-shadow: 0 2px 12px rgba(229, 115, 115, 0.1);

  .alert-header {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 600;
    font-size: 15px;
    color: var(--el-color-danger);
    margin-bottom: 16px;
  }

  .alert-list {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  .alert-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    background: var(--el-bg-color);
    padding: 12px 16px;
    border-radius: 8px;
    border: 1px solid var(--el-color-danger-light-7);

    .alert-info {
      display: flex;
      align-items: center;
      gap: 10px;
      .alert-source { font-weight: 700; color: var(--el-text-color-primary); }
      .alert-arrow { color: var(--el-text-color-secondary); }
      .alert-domain { font-size: 13px; color: var(--el-text-color-regular); background: var(--el-fill-color-light); padding: 2px 8px; border-radius: 4px; }
    }

    .alert-metrics {
      display: flex;
      gap: 16px;
      .metric-badge {
        font-size: 13px;
        color: var(--el-text-color-regular);
        background: var(--el-fill-color-light);
        padding: 4px 10px;
        border-radius: 6px;
        border: 1px solid var(--el-border-color-lighter);
        .text-danger { color: var(--el-color-danger); }
      }
    }
  }
}

/* ── 区域头部 ── */
.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 2px solid var(--el-border-color-lighter);
  padding-bottom: 12px;

  .section-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 18px;
    font-weight: 600;
    color: var(--el-text-color-primary);
  }
}

/* ── 域配置网格 ── */
.config-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(400px, 1fr));
  gap: 20px;
}

.domain-card {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 12px;
  padding: 20px;
  transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
  display: flex;
  flex-direction: column;

  &:hover {
    transform: translateY(-4px);
    box-shadow: 0 12px 24px rgba(0, 0, 0, 0.06);
    border-color: var(--el-color-primary-light-5);
  }

  .domain-header {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 8px;

    .domain-title-area {
      display: flex;
      align-items: center;
      gap: 10px;
      
      .domain-name {
        margin: 0;
        font-size: 18px;
        font-weight: 600;
        color: var(--el-text-color-primary);
      }
      .domain-code { font-family: monospace; }
    }
  }

  .domain-desc {
    margin: 0 0 20px 0;
    font-size: 13px;
    color: var(--el-text-color-regular);
    line-height: 1.5;
    min-height: 40px;
  }

  .section-label {
    font-size: 12px;
    font-weight: 600;
    color: var(--el-text-color-secondary);
    margin-bottom: 10px;
    text-transform: uppercase;
  }

  .priority-section {
    margin-bottom: 20px;
    padding: 12px;
    background: var(--el-bg-color);
    border-radius: 8px;
    border: 1px dashed var(--el-border-color-lighter);

    .priority-chain {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }

    .priority-step {
      display: flex;
      align-items: center;
      background: var(--el-bg-color);
      border: 1px solid var(--el-border-color);
      border-radius: 6px;
      padding: 4px 10px;
      font-size: 13px;
      font-weight: 600;
      color: var(--el-text-color-primary);

      .step-rank {
        display: flex;
        align-items: center;
        justify-content: center;
        width: 18px;
        height: 18px;
        background: var(--el-border-color-lighter);
        color: var(--el-text-color-secondary);
        border-radius: 4px;
        font-size: 11px;
        margin-right: 6px;
      }

      &.is-primary {
        border-color: var(--el-color-primary);
        background: var(--el-color-primary-light-9);
        color: var(--el-color-primary);
        .step-rank {
          background: var(--el-color-primary);
          color: var(--app-btn-on-color);
        }
      }
    }

    .chain-arrow { color: var(--el-text-color-placeholder); }
    .no-priority { font-size: 13px; color: var(--el-color-danger); }
  }

  .capability-section {
    margin-top: auto;

    .capability-list {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .source-tag {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 16px;
      font-size: 12px;
      font-weight: 600;
      border: 1px solid transparent;

      &.full { background: var(--el-color-success-light-9); color: var(--el-color-success); border-color: var(--el-color-success-light-7); }
      &.partial { background: var(--el-color-warning-light-9); color: var(--el-color-warning); border-color: var(--el-color-warning-light-7); }
      &.none { background: var(--el-fill-color-lighter); color: var(--el-text-color-placeholder); border-color: var(--el-border-color-lighter); text-decoration: line-through; }
    }
  }
}

/* ── 图例说明 ── */
.legend-panel {
  margin-top: 10px;
  padding: 16px 20px;
  background: var(--el-fill-color-light);
  border-radius: 12px;
  
  .legend-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    margin-bottom: 12px;
    color: var(--el-text-color-regular);
  }

  .legend-items {
    display: flex;
    flex-wrap: wrap;
    gap: 24px;

    .legend-item {
      display: flex;
      align-items: center;
      gap: 10px;
      
      .legend-text { font-size: 13px; color: var(--el-text-color-secondary); }
    }
  }
}

/* ── 弹窗 ── */
.editor-header { margin-bottom: 20px; }
.editor-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.editor-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  transition: all 0.2s;

  &:hover { background: var(--el-fill-color-light); border-color: var(--el-color-primary-light-5); box-shadow: 0 2px 8px rgba(0,0,0,0.05); }

  .editor-item-left {
    display: flex;
    align-items: center;
    
    .editor-rank {
      display: flex;
      align-items: center;
      justify-content: center;
      width: 24px;
      height: 24px;
      background: var(--el-border-color);
      color: var(--el-text-color-primary);
      border-radius: 6px;
      font-weight: 700;
      font-size: 12px;
      margin-right: 12px;

      &.is-first { background: var(--el-color-success); color: var(--app-btn-on-color); }
    }

    .editor-source { font-weight: 600; font-size: 15px; color: var(--el-text-color-primary); }
  }
}
</style>

