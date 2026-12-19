<template>
  <div class="stock-screening">
    <!-- 页面标题 -->
    <div class="page-header">
      <h1 class="page-title">
        <el-icon><Search /></el-icon>
        股票筛选
      </h1>
      <p class="page-description">
        通过多维度筛选条件，快速找到符合投资策略的优质股票
      </p>
    </div>

    <!-- 四层定位 Tab：今日推荐（AI，默认）/ 策略选股（0 token 即时过滤）/ 自定义条件 / 运行历史 -->
    <el-tabs v-model="activeTab" class="screening-tabs">
      <el-tab-pane label="今日推荐（AI）" name="daily" lazy>
        <p class="tab-intro">系统每交易日自动运行全部策略并生成 AI 研判，开盘前即可查看结论</p>
        <DailyTab />
      </el-tab-pane>

      <el-tab-pane label="策略选股" name="strategy" lazy>
        <p class="tab-intro">内置策略模板即时过滤最新因子数据（不消耗 AI 额度），支持自定义策略模板与结果导出</p>
        <StrategyTab />
      </el-tab-pane>

      <el-tab-pane label="自定义条件" name="custom">
        <p class="tab-intro">
          自由组合行业/市值/估值等条件筛选（与策略模板相互独立），支持嵌套条件树、字段比较、排序分页与结果导出
        </p>
        <!-- 筛选条件面板 -->
        <div ref="filterPanelRef" class="filter-panel-anchor" tabindex="-1"></div>
        <el-card class="filter-panel" shadow="never">
          <template #header>
            <div class="card-header">
              <div style="display: flex; align-items: center; gap: 12px;">
                <span>筛选条件</span>
                <el-tag type="info" size="small" effect="plain">数据来自本地标准库</el-tag>
              </div>
              <div class="header-actions">
                <el-button link @click="resetFilters">
                  <el-icon><Refresh /></el-icon>
                  重置
                </el-button>
              </div>
            </div>
          </template>

          <el-form :model="filters" label-width="120px" class="filter-form">
            <el-row :gutter="16">
              <el-col :span="24">
                <div class="mode-switch">
                  <el-radio-group v-model="conditionMode" size="small">
                    <el-radio-button label="simple">简单条件</el-radio-button>
                    <el-radio-button label="builder">高级条件构造器</el-radio-button>
                  </el-radio-group>
                  <span class="mode-tip">
                    {{ conditionMode === 'simple'
                      ? '按表单填写常用条件（行业/市值/估值/技术指标）'
                      : '支持 AND / OR / NOT 嵌套、字段比较、多值与区间条件，最多嵌套 5 层' }}
                  </span>
                </div>
              </el-col>
            </el-row>

            <!-- 截止日期：留空按最新数据；选择后按该日收盘为上限（未复权） -->
            <el-row :gutter="24">
              <el-col :xs="24" :sm="12" :md="8">
                <el-form-item label="截止日期">
                  <el-date-picker
                    v-model="asOfDate"
                    type="date"
                    placeholder="最新（默认）"
                    value-format="YYYY-MM-DD"
                    format="YYYY-MM-DD"
                    clearable
                    :editable="false"
                    :disabled-date="isFutureDate"
                    class="as-of-picker"
                    @change="onCustomDateChange"
                  />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="12" :md="16">
                <div class="as-of-hint">
                  留空按最新数据筛选；选择日期后按该日收盘为上限，使用未复权日线，财务数据按公告日不晚于截止日。
                </div>
              </el-col>
            </el-row>

            <!-- 简单条件表单（兼容既有交互） -->
            <template v-if="conditionMode === 'simple'">
              <el-row :gutter="24">
                <!-- 基础信息 -->
                <el-col :span="8">
                  <el-form-item label="市场类型">
                    <el-select v-model="filters.market" placeholder="选择市场" disabled>
                      <el-option label="A股" value="A股" />
                    </el-select>
                  </el-form-item>
                </el-col>

                <el-col :span="8">
                  <el-form-item label="行业分类">
                    <el-select
                      v-model="filters.industry"
                      placeholder="选择行业"
                      multiple
                      collapse-tags
                      collapse-tags-tooltip
                      :disabled="industryOptions.length === 0"
                    >
                      <template #empty>
                        <p style="padding: 10px; color: var(--el-text-color-secondary); text-align: center; font-size: 13px;">
                          暂无行业数据，请先同步基础数据
                        </p>
                      </template>
                      <el-option
                        v-for="industry in industryOptions"
                        :key="industry.value"
                        :label="industry.label"
                        :value="industry.value"
                      />
                    </el-select>
                  </el-form-item>
                </el-col>

                <el-col :span="8">
                  <el-form-item label="市值范围">
                    <el-select v-model="filters.marketCapRange" placeholder="选择市值范围">
                      <el-option label="小盘股 (< 100亿)" value="small" />
                      <el-option label="中盘股 (100-500亿)" value="medium" />
                      <el-option label="大盘股 (> 500亿)" value="large" />
                    </el-select>
                  </el-form-item>
                </el-col>
              </el-row>

              <el-row :gutter="24">
                <!-- 财务指标 -->
                <el-col :span="8">
                  <el-form-item label="市盈率 (PE)">
                    <el-input-number
                      v-model="filters.peRatio.min"
                      placeholder="最小值"
                      :min="0"
                      :precision="2"
                      style="width: 45%"
                    />
                    <span style="margin: 0 8px">-</span>
                    <el-input-number
                      v-model="filters.peRatio.max"
                      placeholder="最大值"
                      :min="0"
                      :precision="2"
                      style="width: 45%"
                    />
                  </el-form-item>
                </el-col>

                <el-col :span="8">
                  <el-form-item label="市净率 (PB)">
                    <el-input-number
                      v-model="filters.pbRatio.min"
                      placeholder="最小值"
                      :min="0"
                      :precision="2"
                      style="width: 45%"
                    />
                    <span style="margin: 0 8px">-</span>
                    <el-input-number
                      v-model="filters.pbRatio.max"
                      placeholder="最大值"
                      :min="0"
                      :precision="2"
                      style="width: 45%"
                    />
                  </el-form-item>
                </el-col>

                <el-col :span="8">
                  <el-form-item label="ROE (%)">
                    <el-input-number
                      v-model="filters.roe.min"
                      placeholder="最小值"
                      :min="0"
                      :max="100"
                      :precision="2"
                      style="width: 45%"
                    />
                    <span style="margin: 0 8px">-</span>
                    <el-input-number
                      v-model="filters.roe.max"
                      placeholder="最大值"
                      :min="0"
                      :max="100"
                      :precision="2"
                      style="width: 45%"
                    />
                  </el-form-item>
                </el-col>
              </el-row>

              <el-row :gutter="24">
                <!-- 技术指标 -->
                <el-col :span="8">
                  <el-form-item label="涨跌幅 (%)">
                    <el-input-number
                      v-model="filters.changePercent.min"
                      placeholder="最小值"
                      :precision="2"
                      style="width: 45%"
                    />
                    <span style="margin: 0 8px">-</span>
                    <el-input-number
                      v-model="filters.changePercent.max"
                      placeholder="最大值"
                      :precision="2"
                      style="width: 45%"
                    />
                  </el-form-item>
                </el-col>

                <el-col :span="8">
                  <el-form-item label="成交额">
                    <el-select v-model="filters.volumeLevel" placeholder="选择成交额水平">
                      <el-option label="活跃 (高成交额)" value="high" />
                      <el-option label="正常 (中等成交额)" value="medium" />
                      <el-option label="清淡 (低成交额)" value="low" />
                    </el-select>
                  </el-form-item>
                </el-col>

                <!-- 技术形态暂不实现，先隐藏 -->
                <el-col :span="8" v-if="false">
                  <el-form-item label="技术形态">
                    <el-select
                      v-model="filters.technicalPattern"
                      placeholder="选择技术形态"
                      multiple
                      collapse-tags
                    >
                      <el-option label="突破上升趋势" value="breakout_up" />
                      <el-option label="回调买入机会" value="pullback" />
                      <el-option label="底部反转" value="bottom_reversal" />
                      <el-option label="强势整理" value="consolidation" />
                    </el-select>
                  </el-form-item>
                </el-col>
              </el-row>
            </template>

            <!-- 高级条件构造器 -->
            <template v-else>
              <div class="builder-section">
                <ConditionBuilder
                  v-model="builderRoot"
                  :fields="fieldsMap"
                  :categories="fieldConfig?.categories"
                />
              </div>
            </template>

            <el-divider content-position="left">排序、分页与排除规则</el-divider>
            <el-row :gutter="24">
              <el-col :span="6">
                <el-form-item label="多因子打分">
                  <el-select v-model="queryOptions.score_style" placeholder="不启用" clearable>
                    <el-option label="不启用" value="" />
                    <el-option label="短线 short_term" value="short_term" />
                    <el-option label="均衡 balanced" value="balanced" />
                    <el-option label="价值 value" value="value" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="排序字段">
                  <el-select v-model="queryOptions.sortField" filterable placeholder="选择排序字段">
                    <el-option
                      v-for="opt in sortFieldOptions"
                      :key="opt"
                      :label="fieldOptionLabel(opt, fieldsMap)"
                      :value="opt"
                    />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="排序方向">
                  <el-select v-model="queryOptions.sortDirection">
                    <el-option label="降序（从高到低）" value="desc" />
                    <el-option label="升序（从低到高）" value="asc" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="每页条数">
                  <el-select v-model="pageSize" @change="handleSizeChange">
                    <el-option :value="20" label="20 条/页" />
                    <el-option :value="50" label="50 条/页" />
                    <el-option :value="100" label="100 条/页" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :span="24">
                <el-form-item label="排除规则">
                  <div class="exclude-options">
                    <el-checkbox v-model="queryOptions.exclude_st">剔除 ST/*ST</el-checkbox>
                    <el-checkbox v-model="queryOptions.exclude_suspended">剔除停牌</el-checkbox>
                    <span class="exclude-new">
                      剔除上市不足
                      <el-input-number
                        v-model="queryOptions.exclude_new_days"
                        :min="0"
                        :max="1000"
                        size="small"
                        style="width: 110px; margin: 0 4px"
                      />
                      个交易日（0 为不剔除）
                    </span>
                    <el-tooltip
                      placement="top"
                      content="统一排除规则：按 ST/*ST → 停牌 → 新股顺序先命中先归类；条件字段缺失导致无法判定的标的计入「缺失字段」"
                    >
                      <el-icon class="meta-help"><QuestionFilled /></el-icon>
                    </el-tooltip>
                  </div>
                </el-form-item>
              </el-col>
            </el-row>

            <!-- 筛选按钮 -->
            <el-row>
              <el-col :span="24">
                <div class="filter-actions">
                  <el-button
                    type="primary"
                    @click="performScreening"
                    :loading="screeningLoading"
                    size="large"
                  >
                    <el-icon><Search /></el-icon>
                    开始筛选
                  </el-button>
                  <el-button @click="resetFilters" size="large">
                    重置条件
                  </el-button>
                  <el-button @click="activeTab = 'runs'" size="large">
                    运行历史
                  </el-button>
                </div>
              </el-col>
            </el-row>
          </el-form>
        </el-card>

        <!-- 筛选结果 -->
        <el-card v-if="hasSearched" class="results-panel" shadow="never">
          <template #header>
            <div class="card-header">
              <span v-if="hasCompletedResult">
                筛选结果（共 {{ screeningTotal }} 只，本页 {{ screeningResults.length }} 只）
              </span>
              <span v-else>筛选结果</span>
              <div v-if="hasCompletedResult" class="header-actions">
                <el-button
                  type="primary"
                  @click="batchAnalyze"
                  :disabled="selectedStocks.length === 0"
                >
                  <el-icon><TrendCharts /></el-icon>
                  批量分析 ({{ selectedStocks.length }})
                </el-button>
                <el-button
                  :disabled="screeningResults.length === 0"
                  :loading="exporting === 'csv'"
                  @click="exportResults('csv')"
                >
                  <el-icon><Download /></el-icon>
                  导出 CSV
                </el-button>
                <el-button
                  :disabled="screeningResults.length === 0"
                  :loading="exporting === 'json'"
                  @click="exportResults('json')"
                >
                  导出 JSON
                </el-button>
              </div>
            </div>
          </template>

          <div v-loading="screeningLoading">
            <el-alert
              v-if="screeningError"
              type="error"
              :closable="false"
              show-icon
              :title="`筛选请求失败：${screeningError}`"
              class="block-gap"
            >
              <el-button size="small" @click="retryScreening">重试</el-button>
            </el-alert>

            <div
              v-else-if="screeningLoading && !hasCompletedResult"
              class="result-loading"
              role="status"
              aria-live="polite"
            >
              正在筛选，请稍候…
            </div>

            <template v-else>
              <div class="result-summary">
                <span>总命中 <b>{{ screeningTotal }}</b> 只</span>
                <span v-if="lastTookMs !== null">耗时 {{ lastTookMs }} ms</span>
                <el-tag v-if="lastOptimization" size="small" effect="plain">
                  {{ optimizationText }}
                </el-tag>
                <el-tag v-if="resultDate" type="warning" size="small" effect="plain">
                  历史截止日 {{ resultDate }}
                </el-tag>
                <el-tag v-else type="info" size="small" effect="plain">最新数据</el-tag>
                <span v-if="lastRunId" class="run-id">运行 ID: {{ lastRunId.slice(0, 10) }}…</span>
              </div>

              <ScreeningResultMeta
                :historical-date="resultDate"
                :exclusions="lastExclusions"
                :data-status="lastDataStatus"
                :rule-flags="lastRuleFlags"
              />

              <!-- 结果表格 -->
              <el-table
                v-if="screeningResults.length > 0"
                :data="screeningResults"
                @selection-change="handleSelectionChange"
                stripe
                style="width: 100%"
                class="hidden-sm-and-down"
              >
                <el-table-column type="selection" width="55" />

                <el-table-column type="expand">
                  <template #default="{ row }">
                    <div class="expand-content">
                      <div class="expand-section">
                        <span class="expand-label">命中解释：</span>
                        <template v-if="row.hits && row.hits.length">
                          <el-tag
                            v-for="(h, i) in formatHits(row.hits, fieldsMap)"
                            :key="i"
                            size="small"
                            type="success"
                            effect="plain"
                            class="hit-tag"
                          >
                            {{ h }}
                          </el-tag>
                        </template>
                        <span v-else class="text-gray">无附加条件命中解释（未设置条件）</span>
                      </div>
                      <div v-if="row.factor_date || row.trade_date" class="expand-section">
                        <span class="expand-label">截面日期：</span>
                        <el-tag v-if="row.factor_date" size="small" effect="plain" class="hit-tag">
                          因子 {{ row.factor_date }}
                        </el-tag>
                        <el-tag v-if="row.trade_date" size="small" effect="plain" class="hit-tag">
                          行情 {{ row.trade_date }}
                        </el-tag>
                      </div>
                      <div class="expand-section">
                        <span class="expand-label">缺失字段：</span>
                        <template v-if="row.missing_fields && row.missing_fields.length">
                          <el-tag
                            v-for="f in row.missing_fields"
                            :key="f"
                            size="small"
                            type="warning"
                            effect="plain"
                            class="hit-tag"
                          >
                            {{ fieldLabel(f, fieldsMap) }}
                          </el-tag>
                        </template>
                        <span v-else class="text-gray">无</span>
                      </div>
                    </div>
                  </template>
                </el-table-column>

                <el-table-column prop="symbol" label="股票代码" width="120">
                  <template #default="{ row }">
                    <el-link type="primary" @click="viewStockDetail(row)">
                      {{ row.symbol || row.code }}
                    </el-link>
                  </template>
                </el-table-column>

                <el-table-column prop="name" label="股票名称" width="150" />

                <el-table-column prop="industry" label="行业" width="120" />

                <el-table-column prop="close" label="行情价" width="100" align="right">
                  <template #default="{ row }">
                    <span v-if="row.close">¥{{ row.close?.toFixed(2) }}</span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>

                <el-table-column prop="pct_chg" label="涨跌幅" width="100" align="right">
                  <template #default="{ row }">
                    <span v-if="row.pct_chg !== null && row.pct_chg !== undefined" :class="getChangeClass(row.pct_chg)">
                      {{ row.pct_chg > 0 ? '+' : '' }}{{ row.pct_chg?.toFixed(2) }}%
                    </span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>

                <el-table-column v-if="queryOptions.score_style" prop="score" label="多因子分" width="100" align="right">
                  <template #default="{ row }">
                    <span v-if="row.score !== null && row.score !== undefined">{{ row.score?.toFixed(1) }}</span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>

                <el-table-column prop="total_mv" label="市值" width="120" align="right">
                  <template #default="{ row }">
                    {{ formatMarketCap(row.total_mv) }}
                  </template>
                </el-table-column>

                <el-table-column prop="pe" label="市盈率" width="130" align="right">
                  <template #default="{ row }">
                    <span v-if="row.pe">
                      {{ row.pe?.toFixed(2) }}
                      <el-tag v-if="row.pe_is_realtime" type="success" size="small" style="margin-left: 4px">实时</el-tag>
                    </span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>

                <el-table-column prop="pb" label="市净率" width="130" align="right">
                  <template #default="{ row }">
                    <span v-if="row.pb">
                      {{ row.pb?.toFixed(2) }}
                      <el-tag v-if="row.pe_is_realtime" type="success" size="small" style="margin-left: 4px">实时</el-tag>
                    </span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>
                <el-table-column prop="roe" label="ROE(%)" width="110" align="right">
                  <template #default="{ row }">
                    <span v-if="row.roe !== null && row.roe !== undefined">{{ row.roe?.toFixed(2) }}%</span>
                    <span v-else class="text-gray">-</span>
                  </template>
                </el-table-column>

                <el-table-column prop="board" label="板块" width="100">
                  <template #default="{ row }">
                    {{ row.board || '-' }}
                  </template>
                </el-table-column>

                <el-table-column prop="exchange" label="交易所" width="140">
                  <template #default="{ row }">
                    {{ row.exchange || '-' }}
                  </template>
                </el-table-column>

                <el-table-column label="操作" width="180" fixed="right">
                  <template #default="{ row }">
                    <el-button link size="small" @click="analyzeSingle(row)">
                      分析
                    </el-button>
                    <el-button link size="small" @click="goVerify(row)">验证</el-button>
                    <el-button link size="small" @click="toggleFavorite(row)">
                      <el-icon><Star /></el-icon>
                      {{ isFavorited(row.symbol || row.code) ? '取消自选' : '加入自选' }}
                    </el-button>
                  </template>
                </el-table-column>
              </el-table>

              <!-- 移动端卡片列表 -->
              <MobileTable
                v-if="screeningResults.length > 0"
                class="hidden-md-and-up"
                :rows="screeningResults"
                :columns="mobileColumns"
                row-key="symbol"
                head-prop="symbol"
                head-right-prop="pct_chg"
              >
                <template #head="{ row }">
                  <el-link type="primary" @click.stop="viewStockDetail(row)">{{ row.symbol || row.code }}</el-link>
                </template>
                <template #headRight="{ row }">
                  <span v-if="row.pct_chg !== null && row.pct_chg !== undefined" :class="getChangeClass(row.pct_chg)">
                    {{ row.pct_chg > 0 ? '+' : '' }}{{ row.pct_chg?.toFixed(2) }}%
                  </span>
                  <span v-else>-</span>
                </template>
                <template #actions="{ row }">
                  <el-button link size="small" @click="analyzeSingle(row)">分析</el-button>
                  <el-button link size="small" @click="goVerify(row)">验证</el-button>
                  <el-button link size="small" @click="toggleFavorite(row)">
                    {{ isFavorited(row.symbol || row.code) ? '取消自选' : '加入自选' }}
                  </el-button>
                </template>
              </MobileTable>

              <!-- 空状态：与加载/异常互斥；按已完成查询快照区分缺失、翻页超出与普通空 -->
              <el-empty
                v-if="emptyResultState.kind !== 'none'"
                class="empty-state"
                :image-size="120"
              >
                <template #description>
                  <div class="empty-state-copy">
                    <p class="empty-state-title">{{ emptyResultState.title }}</p>
                    <p class="empty-state-desc">{{ emptyResultState.description }}</p>
                  </div>
                </template>
                <div class="empty-state-actions">
                  <template v-if="emptyResultState.kind === 'page-out-of-range'">
                    <el-button type="primary" @click="handleCurrentChange(1)">返回第一页</el-button>
                    <el-button @click="returnToFilterForm">调整条件</el-button>
                  </template>
                  <template v-else>
                    <el-button type="primary" @click="returnToFilterForm">调整条件</el-button>
                    <el-button @click="resetFilters">重置条件</el-button>
                  </template>
                </div>
              </el-empty>

              <!-- 服务端分页 -->
              <div v-if="screeningTotal > 0" class="pagination-wrapper">
                <el-pagination
                  v-model:current-page="currentPage"
                  :page-size="pageSize"
                  :page-sizes="[20, 50, 100]"
                  :total="screeningTotal"
                  layout="total, sizes, prev, pager, next, jumper"
                  @size-change="handleSizeChange"
                  @current-change="handleCurrentChange"
                />
              </div>
            </template>
          </div>
        </el-card>
      </el-tab-pane>

      <el-tab-pane label="运行历史" name="runs" lazy>
        <p class="tab-intro">查看当前用户的筛选运行记录（自定义筛选/策略选股），支持详情查看与 JSON/CSV 导出</p>
        <RunHistory />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
// 显式组件名：BasicLayout 的 keep-alive include 名单按组件名匹配，
// script-setup 无显式名时推断名为文件名 index，缓存永不生效
defineOptions({ name: 'StockScreening' })
import { normalizeMarketCode } from '@/constants/market'
import { ref, computed, reactive, nextTick, onMounted, onActivated } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Search, Refresh, TrendCharts, Download, Star, QuestionFilled
} from '@element-plus/icons-vue'
import type { StockInfo } from '@/types/analysis'
import {
  extractApiErrorMessage,
  screeningApi,
  unwrapScreeningData,
  type DataStatusEntry,
  type FieldConfigResponse,
  type FieldInfo,
  type ScreeningConditionNode,
  type ScreeningExclusions,
  type ScreeningHit,
  type ScreeningRunItem,
  type ScreeningRunReq,
  type ScreeningRunResp
} from '@/api/screening'
import { useFavoritesStore } from '@/stores/favorites'
import { normalizeMarketForAnalysis, exchangeCodeToMarket, getMarketByStockCode } from '@/utils/market'
import {
  builderToConditionTree,
  createBuilderGroup,
  describeConditionNode,
  downloadCsvBlob,
  downloadCsvText,
  downloadJsonFile,
  fieldLabel,
  fieldOptionLabel,
  formatHits,
  validateBuilder,
  buildScreeningCsv,
  buildScreeningExportPayload,
  isFutureDate,
  isValidScreeningDate,
  type BuilderGroup
} from '@/constants/screening'
import StrategyTab from './StrategyTab.vue'
import DailyTab from './DailyTab.vue'
import MobileTable from '@/components/Global/MobileTable.vue'
import ConditionBuilder from '@/components/Screening/ConditionBuilder.vue'
import ScreeningResultMeta from '@/components/Screening/ScreeningResultMeta.vue'
import RunHistory from '@/components/Screening/RunHistory.vue'

type ScreeningResultRow = StockInfo & {
  hits: ScreeningHit[]
  missing_fields: string[]
  score?: number | null
  factor_date?: string
  trade_date?: string
}

// 四 Tab 状态：默认落在今日推荐（AI），策略选股/自定义条件/运行历史按需进入
const activeTab = ref('daily')

// 响应式数据
const screeningLoading = ref(false)
let screeningSeq = 0 // 竞态保护：用于丢弃旧请求的过期响应
const hasSearched = ref(false)
const hasCompletedResult = ref(false)
const screeningResults = ref<ScreeningResultRow[]>([])
const rawResultItems = ref<ScreeningRunItem[]>([])
const screeningTotal = ref(0)
const screeningError = ref('')
const selectedStocks = ref<StockInfo[]>([])
const currentPage = ref(1)
const pageSize = ref(20)
const exporting = ref<'' | 'csv' | 'json'>('')

// 结果元信息
const lastRunId = ref('')
const lastTookMs = ref<number | null>(null)
const lastOptimization = ref('')
const lastExclusions = ref<ScreeningExclusions | null>(null)
const lastDataStatus = ref<DataStatusEntry[]>([])
const lastRuleFlags = ref<{
  exclude_st?: boolean
  exclude_suspended?: boolean
  exclude_new_days?: number
} | null>(null)
const lastPayload = ref<ScreeningRunReq | null>(null)
// 历史筛选：编辑框中的截止日（null=最新）与最近一次成功结果实际对应的截止日（响应 date，null=最新）
// 选择器值：空串/null 均表示最新；运行时清除可能写回 null
const asOfDate = ref('')
const resultDate = ref<string | null>(null)
const filterPanelRef = ref<HTMLElement | null>(null)

const missingExclusionCount = computed(() => {
  const missing = lastExclusions.value?.missing
  return typeof missing === 'number' && Number.isFinite(missing) && missing > 0 ? missing : 0
})

type EmptyResultKind = 'none' | 'missing' | 'page-out-of-range' | 'plain'

interface EmptyResultState {
  kind: EmptyResultKind
  title: string
  description: string
}

/** 空状态只依据上一次已完成查询的响应快照；加载中或失败时不显示 */
const emptyResultState = computed<EmptyResultState>(() => {
  if (screeningLoading.value || screeningError.value || screeningResults.value.length > 0) {
    return { kind: 'none', title: '', description: '' }
  }
  if (screeningTotal.value > 0) {
    return {
      kind: 'page-out-of-range',
      title: '当前页超出结果范围',
      description: `当前查询共命中 ${screeningTotal.value} 只股票，第 ${currentPage.value} 页暂无记录。请返回第一页查看。`
    }
  }
  if (missingExclusionCount.value > 0) {
    return {
      kind: 'missing',
      title: '没有可确认的匹配结果',
      description: `有 ${missingExclusionCount.value} 只股票缺少所需数据，无法判断是否匹配。请调整条件或选择数据更完整的日期。`
    }
  }
  return {
    kind: 'plain',
    title: '没有符合条件的股票',
    description: '当前条件下未找到匹配的股票，可调整筛选条件或截止日期后重试。'
  }
})

// 路由 & 自选集
const router = useRouter()
const favoritesStore = useFavoritesStore()
const favoriteSet = ref<Set<string>>(new Set())

// 字段配置
const fieldConfig = ref<FieldConfigResponse | null>(null)
const fieldsMap = computed<Record<string, FieldInfo>>(() => fieldConfig.value?.fields || {})

// 条件模式：简单表单（保留既有交互）/ 高级构造器
const conditionMode = ref<'simple' | 'builder'>('simple')
const builderRoot = ref<BuilderGroup>(createBuilderGroup('AND'))

// 筛选条件（简单模式）
const filters = reactive({
  market: 'A股',
  industry: [] as string[],
  marketCapRange: '',
  peRatio: { min: null as number | null, max: null as number | null },
  pbRatio: { min: null as number | null, max: null as number | null },
  roe: { min: null as number | null, max: null as number | null },
  changePercent: { min: null as number | null, max: null as number | null },
  volumeLevel: '',
  technicalPattern: [] as string[]
})

// 排序、分页与排除规则
const queryOptions = reactive({
  sortField: 'total_mv',
  sortDirection: 'desc' as 'asc' | 'desc',
  score_style: '' as '' | 'short_term' | 'balanced' | 'value',
  exclude_st: true,
  exclude_suspended: true,
  exclude_new_days: 60
})

// 行业选项（动态加载）
const industryOptions = ref<Array<{label: string, value: string, count?: number}>>([])

const optimizationText = computed(() => {
  if (lastOptimization.value === 'database') return '数据库优化'
  if (lastOptimization.value === 'traditional') return '传统筛选'
  if (lastOptimization.value === 'strategy') return '策略因子'
  return lastOptimization.value
})

const sortFieldOptions = computed<string[]>(() => {
  const fields = fieldsMap.value
  const categories = fieldConfig.value?.categories || {}
  const list: string[] = []
  for (const names of Object.values(categories)) {
    for (const name of names || []) {
      if (name !== 'code' && fields[name] && !list.includes(name)) list.push(name)
    }
  }
  if (!list.includes(queryOptions.sortField) && queryOptions.sortField) {
    list.unshift(queryOptions.sortField)
  }
  return list.length ? list : ['total_mv', 'close', 'pct_chg', 'pe', 'pb', 'roe']
})

// 移动端卡片列定义（与桌面表格对应；代码/涨跌幅在卡片头展示）
const mobileColumns = [
  { prop: 'symbol', label: '代码', skip: true },
  { prop: 'name', label: '名称' },
  { prop: 'pct_chg', label: '涨跌幅', skip: true },
  { prop: 'industry', label: '行业' },
  { prop: 'close', label: '行情价', formatter: (r: StockInfo) => r.close ? `¥${Number(r.close).toFixed(2)}` : '-' },
  { prop: 'total_mv', label: '市值', formatter: (r: StockInfo) => formatMarketCap(r.total_mv as number) },
  { prop: 'pe', label: '市盈率', formatter: (r: StockInfo) => r.pe ? Number(r.pe).toFixed(2) : '-' },
  { prop: 'pb', label: '市净率', formatter: (r: StockInfo) => r.pb ? Number(r.pb).toFixed(2) : '-' },
  { prop: 'roe', label: 'ROE', formatter: (r: StockInfo) => r.roe !== null && r.roe !== undefined ? `${Number(r.roe).toFixed(2)}%` : '-' },
  { prop: 'board', label: '板块', formatter: (r: StockInfo) => String(r.board || '-') }
]

const toNumber = (value: unknown): number | undefined => {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const num = Number(value)
    if (Number.isFinite(num)) return num
  }
  return undefined
}

const toStringOrUndef = (value: unknown): string | undefined =>
  typeof value === 'string' && value ? value : undefined

/** 后端结果条目 → 页面行（保留 hits / missing_fields 解释信息） */
const mapResultRow = (item: ScreeningRunItem): ScreeningResultRow => {
  const raw = item as Record<string, unknown>
  const symbol = String(raw.symbol || raw.code || '')
  const result: ScreeningResultRow = {
    symbol,
    code: toStringOrUndef(raw.code),
    name: String(raw.name || symbol),
    market: normalizeMarketForAnalysis(String(raw.market || filters.market)),
    industry: toStringOrUndef(raw.industry),
    area: toStringOrUndef(raw.area),
    board: toStringOrUndef(raw.board),
    exchange: toStringOrUndef(raw.exchange),
    total_mv: toNumber(raw.total_mv),
    circ_mv: toNumber(raw.circ_mv),
    pe: toNumber(raw.pe),
    pb: toNumber(raw.pb),
    pe_ttm: toNumber(raw.pe_ttm),
    pb_mrq: toNumber(raw.pb_mrq),
    roe: toNumber(raw.roe),
    close: toNumber(raw.close),
    pct_chg: toNumber(raw.pct_chg),
    amount: toNumber(raw.amount),
    turnover_rate: toNumber(raw.turnover_rate),
    volume_ratio: toNumber(raw.volume_ratio),
    ma20: toNumber(raw.ma20),
    rsi14: toNumber(raw.rsi14),
    kdj_k: toNumber(raw.kdj_k),
    kdj_d: toNumber(raw.kdj_d),
    kdj_j: toNumber(raw.kdj_j),
    dif: toNumber(raw.dif),
    dea: toNumber(raw.dea),
    macd_hist: toNumber(raw.macd_hist),
    hits: Array.isArray(raw.hits) ? raw.hits as ScreeningHit[] : [],
    missing_fields: Array.isArray(raw.missing_fields) ? raw.missing_fields as string[] : [],
    score: toNumber(raw.score),
    factor_date: toStringOrUndef(raw.factor_date),
    trade_date: toStringOrUndef(raw.trade_date)
  }
  return result
}

/** 简单模式表单条件 */
const buildSimpleConditions = (): ScreeningConditionNode => {
  const children: Array<{ field: string; operator: string; value: unknown }> = []
  if (filters.industry && filters.industry.length > 0) {
    children.push({ field: 'industry', operator: 'in', value: filters.industry })
  }
  // 市值单位：后端 total_mv 单位为亿元
  const capRangeMap: Record<string, [number, number] | null> = {
    small: [0, 100],
    medium: [100, 500],
    large: [500, Number.MAX_SAFE_INTEGER]
  }
  const cap = filters.marketCapRange ? capRangeMap[filters.marketCapRange] : null
  if (cap) {
    children.push({ field: 'total_mv', operator: 'between', value: cap })
  }
  if (filters.peRatio.min != null || filters.peRatio.max != null) {
    const lo = filters.peRatio.min ?? 0
    const hi = filters.peRatio.max ?? Number.MAX_SAFE_INTEGER
    children.push({ field: 'pe', operator: 'between', value: [lo, hi] })
  }
  if (filters.pbRatio.min != null || filters.pbRatio.max != null) {
    const lo = filters.pbRatio.min ?? 0
    const hi = filters.pbRatio.max ?? Number.MAX_SAFE_INTEGER
    children.push({ field: 'pb', operator: 'between', value: [lo, hi] })
  }
  if (filters.roe.min != null || filters.roe.max != null) {
    const lo = filters.roe.min ?? 0
    const hi = filters.roe.max ?? 100
    children.push({ field: 'roe', operator: 'between', value: [lo, hi] })
  }
  if (filters.changePercent.min != null || filters.changePercent.max != null) {
    const lo = filters.changePercent.min ?? -100
    const hi = filters.changePercent.max ?? 100
    children.push({ field: 'pct_chg', operator: 'between', value: [lo, hi] })
  }
  if (filters.volumeLevel) {
    const volumeRangeMap: Record<string, [number, number]> = {
      high: [1000000000, Number.MAX_SAFE_INTEGER],
      medium: [300000000, 1000000000],
      low: [0, 300000000]
    }
    const range = volumeRangeMap[filters.volumeLevel]
    if (range) children.push({ field: 'amount', operator: 'between', value: range })
  }
  return { logic: 'AND', children }
}

const buildConditionPayload = (): ScreeningConditionNode | null => {
  if (conditionMode.value === 'builder') {
    return builderToConditionTree(builderRoot.value)
  }
  return buildSimpleConditions()
}

/** 清空当前展示的结果与元信息，避免旧快照被当成新日期或新条件的结果 */
const clearCustomResult = () => {
  screeningSeq++
  screeningLoading.value = false
  screeningResults.value = []
  rawResultItems.value = []
  screeningTotal.value = 0
  screeningError.value = ''
  selectedStocks.value = []
  hasSearched.value = false
  hasCompletedResult.value = false
  currentPage.value = 1
  resultDate.value = null
  lastRunId.value = ''
  lastTookMs.value = null
  lastOptimization.value = ''
  lastExclusions.value = null
  lastDataStatus.value = []
  lastRuleFlags.value = null
  lastPayload.value = null
}

const onCustomDateChange = () => {
  clearCustomResult()
}

/** 翻页和重试只改变分页参数，沿用点击筛选时的条件、数据范围和排序。 */
const runQuery = async (snapshot: ScreeningRunReq | null) => {
  if (!snapshot) return
  const payload = {
    ...snapshot,
    limit: pageSize.value,
    offset: (currentPage.value - 1) * pageSize.value
  }
  const requestDate = payload.date ?? null
  lastPayload.value = payload
  lastRuleFlags.value = {
    exclude_st: payload.exclude_st,
    exclude_suspended: payload.exclude_suspended,
    exclude_new_days: payload.exclude_new_days
  }
  const seq = ++screeningSeq
  screeningLoading.value = true
  hasSearched.value = true
  screeningError.value = ''

  try {
    const res = await screeningApi.run(payload, { timeout: 120000 })
    if (seq !== screeningSeq) return
    const data = unwrapScreeningData<ScreeningRunResp>(res)
    const items = data?.items || []
    rawResultItems.value = items
    screeningResults.value = items.map(mapResultRow)
    screeningTotal.value = data?.total ?? screeningResults.value.length
    // 结果绑定实际请求快照：以响应 date 为准（旧后端缺字段时退回请求日）
    resultDate.value = data?.date !== undefined ? (data.date ?? null) : requestDate
    lastRunId.value = data?.run_id || ''
    lastTookMs.value = typeof data?.took_ms === 'number' ? data.took_ms : null
    lastOptimization.value = data?.optimization_used || ''
    lastExclusions.value = data?.exclusions || null
    lastDataStatus.value = data?.data_status || []
    selectedStocks.value = []
    hasCompletedResult.value = true
    if (screeningTotal.value > 0 && screeningResults.value.length > 0) {
      ElMessage.success(`筛选完成，共命中 ${screeningTotal.value} 只股票`)
    } else if (screeningTotal.value > 0) {
      ElMessage.warning(`筛选完成，共命中 ${screeningTotal.value} 只股票，但当前页没有可显示的记录`)
    } else if (missingExclusionCount.value > 0) {
      ElMessage.warning(`${missingExclusionCount.value} 只股票因数据缺失无法判断`)
    } else {
      ElMessage.info('筛选完成，没有符合条件的股票')
    }
  } catch (error) {
    if (seq !== screeningSeq) return
    const msg = extractApiErrorMessage(error)
    screeningError.value = msg
    hasCompletedResult.value = false
    screeningResults.value = []
    rawResultItems.value = []
    screeningTotal.value = 0
    resultDate.value = null
    lastRunId.value = ''
    lastExclusions.value = null
    lastDataStatus.value = []
    selectedStocks.value = []
    ElMessage.error(`筛选请求失败：${msg}`)
  } finally {
    if (seq === screeningSeq) screeningLoading.value = false
  }
}

const performScreening = async () => {
  const requestDate = asOfDate.value || null
  if (!isValidScreeningDate(requestDate)) {
    ElMessage.warning('截止日期格式须为 YYYY-MM-DD 且不晚于今天')
    return
  }
  if (conditionMode.value === 'builder') {
    const validationError = validateBuilder(builderRoot.value, fieldsMap.value)
    if (validationError) {
      ElMessage.warning(`条件有误：${validationError}`)
      return
    }
  }
  currentPage.value = 1
  await runQuery({
    market: 'CN',
    date: requestDate,
    adj: requestDate ? 'none' : 'qfq',
    conditions: buildConditionPayload(),
    order_by: queryOptions.sortField
      ? [{ field: queryOptions.sortField, direction: queryOptions.sortDirection }]
      : undefined,
    exclude_st: queryOptions.exclude_st,
    exclude_suspended: queryOptions.exclude_suspended,
    exclude_new_days: queryOptions.exclude_new_days,
    score_style: queryOptions.score_style || undefined
  })
}

const retryScreening = async () => {
  await runQuery(lastPayload.value)
}

/** 回到筛选条件面板，不改动已填写的条件与截止日 */
const returnToFilterForm = async () => {
  await nextTick()
  const anchor = filterPanelRef.value
  if (!anchor) return
  anchor.scrollIntoView({ behavior: 'smooth', block: 'start' })
  anchor.focus({ preventScroll: true })
}

const resetFilters = () => {
  Object.assign(filters, {
    market: 'A股',
    industry: [],
    marketCapRange: '',
    peRatio: { min: null, max: null },
    pbRatio: { min: null, max: null },
    roe: { min: null, max: null },
    changePercent: { min: null, max: null },
    volumeLevel: '',
    technicalPattern: []
  })
  Object.assign(queryOptions, {
    sortField: 'total_mv',
    sortDirection: 'desc',
    exclude_st: true,
    exclude_suspended: true,
    exclude_new_days: 60
  })
  asOfDate.value = ''
  builderRoot.value = createBuilderGroup('AND')
  clearCustomResult()
}

const handleSelectionChange = (selection: ScreeningResultRow[]) => {
  selectedStocks.value = selection
}

const batchAnalyze = async () => {
  if (selectedStocks.value.length === 0) {
    ElMessage.warning('请先选择要分析的股票')
    return
  }

  try {
    await ElMessageBox.confirm(
      `确定要对选中的 ${selectedStocks.value.length} 只股票进行批量分析吗？`,
      '确认批量分析',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'info'
      }
    )

    // 跳转到批量分析页面（携带统一市场参数）
    router.push({
      name: 'BatchAnalysis',
      query: {
        stocks: selectedStocks.value.map(s => s.symbol || s.code).join(','),
        market: normalizeMarketForAnalysis(filters.market)
      }
    })
  } catch {
    // 用户取消
  }
}

const analyzeSingle = (stock: StockInfo) => {
  router.push({
    name: 'SingleAnalysis',
    query: {
      stock: stock.symbol || stock.code,
      market: normalizeMarketForAnalysis(stock.market || filters.market)
    }
  })
}

const goVerify = (stock: StockInfo) => {
  const code = normalizeMarketCode(stock.market || filters.market) || 'CN'
  // 历史结果跳转验证时带上结果快照的截止日，供验证页预填 as_of_date
  const symbol = stock.symbol || stock.code
  if (!symbol) {
    ElMessage.warning('该结果缺少股票代码，无法发起验证')
    return
  }
  const query: Record<string, string> = { symbol, market: code }
  if (resultDate.value) query.as_of_date = resultDate.value
  router.push({ path: '/verification', query })
}

const viewStockDetail = (stock: StockInfo) => {
  // 跳转到股票详情页面
  router.push({
    name: 'StockDetail',
    params: { code: stock.symbol || stock.code }
  })
}

const isFavorited = (code: string) => favoriteSet.value.has(code)

const toggleFavorite = async (stock: StockInfo) => {
  try {
    const code = (stock.symbol || stock.code) as string
    if (favoriteSet.value.has(code)) {
      // 取消自选
      const res = await favoritesStore.remove(code)
      if ((res as unknown as { success?: boolean; message?: string })?.success === false) {
        throw new Error((res as unknown as { message?: string })?.message || '取消失败')
      }
      favoriteSet.value.delete(code)
      ElMessage.success(`已取消自选：${stock.name || code}`)
    } else {
      // 加入自选
      let marketType = 'A股'
      if (stock.market) {
        marketType = exchangeCodeToMarket(stock.market)
      } else {
        marketType = getMarketByStockCode(code)
      }

      const payload = {
        symbol: code,
        stock_code: code,  // 兼容字段
        stock_name: stock.name || code,
        market: marketType
      }
      const res = await favoritesStore.add(payload)
      if ((res as unknown as { success?: boolean; message?: string })?.success === false) {
        throw new Error((res as unknown as { message?: string })?.message || '添加失败')
      }
      favoriteSet.value.add(code)
      ElMessage.success(`已加入自选：${stock.name || code}`)
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '自选操作失败')
  }
}

const exportResults = async (format: 'csv' | 'json') => {
  if (exporting.value) return
  exporting.value = format
  try {
    if (lastRunId.value) {
      if (format === 'csv') {
        const blob = await screeningApi.exportRunCsv(lastRunId.value)
        await downloadCsvBlob(blob, `screening_${lastRunId.value}.csv`)
      } else {
        const data = await screeningApi.exportRunJson(lastRunId.value)
        downloadJsonFile(data, `screening_${lastRunId.value}.json`)
      }
    } else {
      // 无 run_id 时前端按当前结果回退生成
      const payload = lastPayload.value
      const meta = {
        run_id: null,
        kind: 'screen',
        date: resultDate.value,
        market: payload?.market,
        adj: payload?.adj,
        score_style: payload?.score_style,
        created_at: new Date().toISOString(),
        conditions: payload?.conditions ?? null,
        conditions_summary: describeConditionNode(payload?.conditions, fieldsMap.value) || '自定义筛选',
        order_by: payload?.order_by || [],
        universe: payload?.universe ?? null,
        rule_flags: lastRuleFlags.value,
        exclusions: lastExclusions.value,
        data_status: lastDataStatus.value,
        total: screeningTotal.value
      }
      const rawItems = rawResultItems.value as unknown as Array<Record<string, unknown>>
      const stamp = Date.now()
      if (format === 'csv') {
        downloadCsvText(buildScreeningCsv(meta, rawItems), `screening_${stamp}.csv`)
      } else {
        downloadJsonFile(buildScreeningExportPayload(meta, rawItems), `screening_${stamp}.json`)
      }
    }
    ElMessage.success(`导出 ${format.toUpperCase()} 成功`)
  } catch (error) {
    ElMessage.error(`导出失败：${extractApiErrorMessage(error)}`)
  } finally {
    exporting.value = ''
  }
}

const getChangeClass = (changePercent: number) => {
  if (changePercent > 0) return 'text-red'
  if (changePercent < 0) return 'text-green'
  return ''
}

const formatMarketCap = (marketCap?: number) => {
  if (!marketCap) return '-'
  if (marketCap >= 10000) {
    return `${(marketCap / 10000).toFixed(2)}万亿`
  } else {
    return `${marketCap.toFixed(2)}亿`
  }
}

const handleSizeChange = (size: number) => {
  pageSize.value = size
  currentPage.value = 1
  // 重新计算页数时，仍沿用上次实际提交的查询。
  if (hasSearched.value && !screeningError.value) runQuery(lastPayload.value)
}

const handleCurrentChange = (page: number) => {
  currentPage.value = page
  if (hasSearched.value && !screeningError.value) runQuery(lastPayload.value)
}

// 获取字段配置
const loadFieldConfig = async () => {
  try {
    const response = await screeningApi.getFields()
    fieldConfig.value = unwrapScreeningData<FieldConfigResponse>(response)
  } catch (error) {
    console.error('加载字段配置失败:', error)
    ElMessage.error('加载字段配置失败')
  }
}

// 加载行业列表
const loadIndustries = async () => {
  try {
    const response = await screeningApi.getIndustries()
    const data = unwrapScreeningData<{ industries?: Array<{ value: string; label: string; count?: number }> }>(response)
    const loaded = (data?.industries || []).filter(i => i.value && i.label)
    industryOptions.value = loaded

    if (loaded.length === 0) {
      console.warn('行业列表为空，可能尚未同步基础数据或后端未提供行业分类')
    }
  } catch (error) {
    console.error('加载行业列表失败:', error)
    ElMessage.warning('加载行业列表失败，请确认已同步基础数据')
    industryOptions.value = []
  }
}

// 加载自选列表，初始化 favoriteSet
const loadFavorites = async () => {
  try {
    const list = await favoritesStore.fetch()
    const set = new Set<string>()
    ;(list || []).forEach(item => {
      const raw = item as unknown as Record<string, unknown>
      const code = (raw.symbol || raw.stock_code || raw.code) as string | undefined
      if (code) set.add(code)
    })
    favoriteSet.value = set
  } catch (e) {
    console.warn('加载自选列表失败，可能未登录或接口不可用。', e)
  }
}

// 生命周期
let lastLoadedAt = 0

const loadPageData = () => {
  lastLoadedAt = Date.now()
  // 加载字段配置和行业列表
  loadFieldConfig()
  loadIndustries()
  // 初始化自选状态
  loadFavorites()
}

onMounted(loadPageData)

// keep-alive 复活新鲜度：距上次加载超过 60s 才重新拉数据（字段配置/行业列表/自选状态可能已变化）
onActivated(() => {
  if (Date.now() - lastLoadedAt > 60 * 1000) {
    loadPageData()
  }
})
</script>

<style lang="scss" scoped>
.stock-screening {
  .page-header {
    margin-bottom: 24px;

    .page-title {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 24px;
      font-weight: 600;
      color: var(--el-text-color-primary);
      margin: 0 0 8px 0;
    }

    .page-description {
      color: var(--el-text-color-regular);
      margin: 0;
    }
  }

  // 各 Tab 顶部的一行说明文字
  .tab-intro {
    margin: 0 0 16px;
    font-size: 13px;
    color: var(--el-text-color-secondary);
    line-height: 1.5;
  }

  .card-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;

    .header-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;

      .el-button + .el-button {
        margin-left: 0;
      }
    }
  }

  .filter-panel {
    margin-bottom: 24px;

    .mode-switch {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 16px;
    }

    .mode-tip {
      font-size: 12px;
      color: var(--el-text-color-secondary);
    }

    .as-of-picker {
      width: 100%;
      max-width: 100%;
    }

    .as-of-hint {
      display: flex;
      align-items: center;
      min-height: 32px;
      padding-bottom: 18px;
      font-size: 12px;
      line-height: 1.5;
      color: var(--el-text-color-secondary);
      word-break: break-word;
    }

    .builder-section {
      margin-bottom: 8px;
    }

    .exclude-options {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }

    .exclude-new {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 13px;
      color: var(--el-text-color-regular);
    }

    .filter-form {
      .filter-actions {
        display: flex;
        justify-content: center;
        gap: 16px;
        margin-top: 24px;
      }
    }
  }

  .filter-panel-anchor {
    scroll-margin-top: 76px;

    &:focus {
      outline: none;
    }
  }

  .results-panel {
    .result-loading {
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 180px;
      padding: 24px 12px;
      color: var(--el-text-color-secondary);
      font-size: 14px;
      text-align: center;
    }

    .empty-state {
      padding: 8px 0;

      .empty-state-copy {
        width: 100%;
        max-width: 520px;
        margin: 0 auto;
        text-align: center;
      }

      .empty-state-title {
        margin: 0 0 8px;
        color: var(--el-text-color-primary);
        font-size: 16px;
        font-weight: 600;
        line-height: 1.5;
      }

      .empty-state-desc {
        margin: 0;
        color: var(--el-text-color-regular);
        font-size: 13px;
        line-height: 1.6;
        word-break: break-word;
      }

      .empty-state-actions {
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        gap: 8px;
        width: 100%;
        margin-top: 16px;

        .el-button {
          margin-left: 0;
        }
      }
    }

    .block-gap {
      margin-bottom: 12px;
    }

    .result-summary {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 10px;
      font-size: 13px;
      color: var(--el-text-color-regular);
    }

    .run-id {
      color: var(--el-text-color-secondary);
      font-family: monospace;
    }

    .pagination-wrapper {
      display: flex;
      justify-content: center;
      margin-top: 24px;
    }

    .expand-content {
      padding: 8px 16px;
    }

    .expand-section {
      display: flex;
      align-items: flex-start;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 6px;
      font-size: 13px;
    }

    .expand-label {
      color: var(--el-text-color-secondary);
      white-space: nowrap;
    }

    .hit-tag {
      margin: 0 4px 4px 0;
    }

    .text-gray {
      color: var(--el-text-color-secondary);
    }
  }

  .meta-help {
    color: var(--el-text-color-secondary);
    cursor: help;
  }

  .text-red {
    color: var(--el-color-danger);
  }

  .text-green {
    color: var(--el-color-success);
  }
}
</style>

