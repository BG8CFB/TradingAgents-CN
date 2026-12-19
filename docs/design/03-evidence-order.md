# 分析证据的展示顺序与缺项说明 v1.0

## 问题与证据

`300750_20261219_043610` 的 `D220abf78` 是带标题、空行、表头和分隔线的 Markdown 降序表。载荷按日期倒序返回，摘录从末尾装入，最后一行落在 10 月 20 日，只能看到截至 11 月 4 日的值。查询标准库能核实 11 月 9 日 PE TTM 13.12 / PB 2.97，单靠摘录无法验证。日线表本来是升序，不能全局反转。相同日线证据还因两个研究员分别调用而在报告重复出现。快速工作流没有启用风险辩论，总结却收到与已执行失败相似的提示。

## 冻结范围

1. 证据摘要按可识别的 `trade_date` 选择最近的行。支持 JSON 记录、带标题和空行的 Markdown 表、升序和降序及混排。日期可确认时排除截止日之后的记录，忽略无法当作有效日期使用的行，不得让未来数据进入摘录或区间统计。保留标题、表头与分隔线，同日行的原有相对次序不变。沿用原字符上限及脱敏白名单。其他非日期的正文仍用现有流程，不重新解释任意数字。保持原始合规输入的摘要指纹、引用编号、日线统计口径和旧报告不变。
2. 重复引用按报告维度展示一次，保留每位分析师的来源归属，原始记录可回溯。不修改旧库或用户自定义工作流。不同摘要或引用碰撞不得合并。
3. 仅从本次执行计划或明确绑定中判断哪些阶段未启用。未选阶段不计为失败或获取数据失败，已启用但为空、失败、降级的输入继续提示。无可靠计划时保留旧输入约定。指数工具缺行和单次访问失败分别表达，不能把工具一次取数失败扩写成全市场均无数据。
4. 主控运行真实代码验证升序、降序、跨日、限长、重复、降级和旧版兼容，并用实际样本对照日期与数值。新生成的报告才使用新摘录，旧报告不会自动获得已省略的字段。

### 截止日与指纹 v1.1

原 `test_date_after_as_of_rejects_stats` 禁止计算混入未来数据的统计却要求展示未来行，和历史隔离相冲突。保留其拒绝统计的断言，增加截至日仍可见、之后不可见、变更未来内容不改变合法证据身份的断言。结构化数据先过滤再确定列，避免未来独有的字段进入表头。合规内容指纹仍按输入顺序生成，展示按日期稳定排序。含日期列却无法确认截止日期时不生成证据。无日期表格保留原逻辑。

### 导出范围 v1.2

复查发现网页详情与任务面板均已通过 `frontend/src/utils/reportDataEvidence.ts` 按同一编号和完整指纹合并，分研究员保存 uses。保留该逻辑。Markdown 下载在 `app/routers/reports.py` 逐段拼接，Word 和 PDF 使用 `app/utils/report_exporter.py`，两处均未包含证据快照，无法仅靠离线文件核对数据引用。统一使用 ReportExporter.generate_markdown_report 产生三种格式的正文，JSON 保持原始完整快照。

1. 保留股票代码、分析日期、已执行/计划/候选分析师标识、原摘要与各模块，不抹去已有免责声明。新加简短的数据截止与刷新说明。只能采信持久化 prefetch_status 和结构化摘要中的实际字段，缺失时明确未记录，禁止从分析日期推定所有数据已更新。
2. 证据附录按网页规则校验编号、完整指纹和归属。相同 ref 与完整散列只列一次，保留各报告实际引用/仅取得的差别，若同身份出现不同非空摘录须显式区分。保留来源工具、标的、截止日、指纹与限定长度摘录。严禁输出内部状态、原始工具入参、调试异常、HTML 或活动链接。异常旧条目不阻断导出。
3. 测试用真实导出方法与数据库接口。主控检查实际样本、Markdown 下载，以及 DOCX 与 PDF 的可读性。

### 已选择的总结输入 v1.3

编译后 `PlannedBatch.members`、`PlannedDebate`、`PlannedSingle` 是本次实际选择的唯一来源。由 `workflow.inputs.planned_input_keys(plan, stage)` 返回本次总结节点各槽位与此前各阶段产出交集，形状为 `dict[str, tuple[str, ...]]`，缺少计划或当前阶段时返回 None。槽名通过节点物化上下文传给总结工厂，不写入黑板，不读取原始快照重新编译。兼容旧式批次、点路径和 all_upstream。原报告数据已明确输入时保留，不从未声明的旁路引入报告。

`summary_agent.prepare_summary_input(state, input_scope=None)` 返回 `(user_prompt: str, assessment: dict)`。未选择的核心字段不生成标签和缺项提醒，已选择但空缺的报告仍有提示，失败占位仍算降级。任意自定义报告键遵守同样规则。缺少可靠计划保留原处理方式。

## 编译、取数和总结的文档—代码对应表

| 规则 | 运行位置 | 验收 |
| --- | --- | --- |
| 先排除未来记录及其独有字段，再按日期摘录，原始合规行顺序用于指纹 | `app/engine/orchestrator/data_evidence.py` 的 `_from_records`、`_evidence_bodies` 和 `_fit_excerpt` | `tests/engine/test_data_evidence.py`、`tests/engine/test_daily_evidence_stats.py` |
| 只处理本次选中且在总结之前的产出 | `app/engine/orchestrator/workflow/executor.py` 的 `_run_single_stage` 传入当前阶段，`node_types.py` 的 `_materialize_summarizer` 调用 `inputs.py` 的 `planned_input_keys` | `tests/engine/workflow/test_summary_input_scope.py` 覆盖默认和快速工作流、点路径、全上游、自定义报告与关闭阶段残值 |
| 缺项提示、已失败占位、别名和期限 | `app/engine/agents/stage_4/summary_agent.py` 的 `prepare_summary_input`、`create_summary_agent` | 同上，另见 `tests/engine/workflow/test_horizon_prompt.py` 短线与长线实际提示词 |

在隔离库运行 `python -m pytest tests/engine/test_engine_summary_agent.py tests/engine/workflow tests/engine/test_data_evidence.py tests/engine/test_daily_evidence_stats.py -m "not ai" -q`，397 项通过、1 项模型测试未选中。首次新增的自定义计划与重复执行用例暴露了旧报告穿透，已将明确声明但来源未执行的槽位也纳入过滤。没有可识别计划时仍用旧规则。仅影响新执行的分析，回退可恢复原代码，无需迁移记录。

## 导出与故障交互 v1.4

前端两个报告页只在成功时关闭永久的“正在生成”消息，导出失败后会保留旧提示。报告列表、详情、任务报告、批量页分别实现了 Blob 下载，文件名、资源释放和失败处理存在偏差。使用同一个下载函数处理扩展名、日期与浏览器资源。文件名优先使用实际分析日期，保留批量串行处理与单项重试。各入口保留业务判断和反馈，等待中禁止重复提交，失败时关闭加载、恢复操作并显示已有接口返回的信息。用户切换页面时不得把旧响应命名成新报告。用浏览器临时断网验证异常反馈，恢复联网后验证真实下载，禁止替身响应。

服务端先按现有报告归属取快照，再把 Word 和 PDF 同步转换移出事件循环。使用无脚本、无外部图片和本地文件访问的渲染方式；分页标题、长行、长指纹需可读。Markdown、DOCX、PDF 统一正文和本地数据附录，JSON 保持完整快照。

375 像素截图中，桌面式的标题与操作横排导致返回按钮被卡片裁掉，固定网络状态条还覆盖了下载失败提示。窄屏改为标题信息上置、下载和返回同排，网络状态条避开顶部反馈与底部导航，重试按钮不得遮挡。浏览器须验证两个操作的可见边界、网络提示互不重叠、菜单展开及三格式下载。

### 离线导出的文档—代码对应表

| 内容 | 实现 | 复验 |
|---|---|---|
| 预取状态与截止声明 | `app/utils/report_prefetch.py`、`app/services/reports_service.py`、`app/utils/report_exporter.py` | test_report_prefetch_visibility、test_report_evidence_export；只展示固定原因和已记录的时间、条数 |
| 快照编号、摘录、归属 | `app/utils/report_evidence.py`、`app/engine/orchestrator/data_evidence.py`、导出器 | 同号不同完整指纹分开，重复引用不丢归属；真实测试包含异常条目、摘录和日期分离 |
| 统一文档与权限 | `app/routers/reports.py`、`app/utils/report_exporter.py` | test_reports_access_control、test_report_rendering；真实 HTML 渲染、DOCX 压缩包、PDF、四种格式跨用户返回 404 |

旧摘录直接透出异常上下文、截止测试错取栏目标题、第一次生成 Word 后日期和名单挤成一段，都已通过回归修正。测试初稿的格式字符串语法错误在收集时被拒绝，修正后重跑。真实首版 PDF 附录长行越界、末页只剩页脚，调整为单层页边距、固定表宽与摘录换行。主控用 Pandoc 3.12.1、wkhtmltopdf 0.12.6（patched qt）、pypdf 和 pdftoppm 验证。不同部署的字体与分页可能不同，缺少转换依赖应按具体格式返回错误，JSON 与 Markdown 不依赖外部转换器。

```powershell
$env:MONGODB_DATABASE = 'tradingagents_test_1219_exps6'
$env:REDIS_DB = '10'
python -m pytest tests/services/test_report_exporter.py tests/services/test_report_evidence_export.py tests/routers/test_reports_access_control.py tests/services/test_report_rendering.py tests/services/test_report_prefetch_visibility.py tests/services/test_reports_service.py tests/engine/test_data_evidence.py tests/engine/test_daily_evidence_stats.py -q --disable-warnings --tb=short
# 95 passed in 28.37s
ruff check app tests scripts
lint-imports
# All checks passed! / Contracts: 4 kept, 0 broken.
```

隔离历史报告 300750_20261219_061658，五条归属对应四份快照。实际输出 Markdown 41296 字节、Word 34829 字节、PDF 269567 字节共 13 页。逐份解析正文均有四个编号和四个完整指纹。参见 [PDF 首页](../research/screenshots/evidence-sheet-qa3-01.png)、[PDF 末页](../research/screenshots/evidence-sheet-qa3-13.png)。以上数字仅指 v1.4 渲染样本，后续展示变更不以文件大小为契约。回退导出器、路由和预取规范化模块即可，不改存量报告。

### 下载入口与移动端实测

| 契约 | 代码 | 验证 |
|---|---|---|
| 文件名与资源回收 | `frontend/src/utils/reportDownload.ts`，`views/Reports/{index,ReportDetail}.vue`、`components/Analysis/TaskReportPanel.vue`、`views/Analysis/BatchDetail.vue` | 请求前保存标的和日期，临时链接及 URL 在 finally 中释放，批量串行 |
| 错误信息 | `frontend/src/api/reports.ts`、`api/request.ts` | 仅下载方明确承接的 Blob 消息交由调用方展示，保留会话与网络重试处理 |
| 小屏按钮与离线状态 | `frontend/src/views/Reports/ReportDetail.vue`、`components/NetworkStatus.vue` | 标题、操作分行，网络状态避开顶部消息与底部导航 |

2026-12-19 浏览器使用隔离用户和真实报告 000001_20261219_064611，通过 [桌面菜单](../research/screenshots/report-download-000001-20261219-064611.png) 与 [手机菜单](../research/screenshots/report-download-000001-20261219-064611-fix-mobile.png) 实际下载三份文件。文件名使用 2026-11-10 而非下载日期。该次服务加载版本下，Markdown 34381 字节、Word 30433 字节、PDF 236628 字节，重读各有 4 个编号和 4 个完整指纹。后端加统一学习提示后的复验见上表与自动化用例。

先断网发现错误出现后仍残留一个永久生成提示。修复后，浏览器断网产生预期网络错误日志，界面仅一条中文下载错误，永久生成提示 0 条，恢复网络直接重试并取得 `000001_分析报告_2026-11-10.md`。[375px](../research/screenshots/report-offline-000001-20261219-064611-fix-mobile.png) 卡片内宽和滚动宽均 349，提示底边 56，网络状态顶边 687。[320px](../research/screenshots/report-offline-000001-20261219-064611-fix-tiny-mobile.png) 对应 294、68、551。两按钮均在卡片内可触达。底部状态提示仅在断网时浮在内容上方，恢复联网后消失。下载成功场景无控制台异常。

前端目录执行 `node --test tests/*.test.ts` 69 passed、`npm run type-check`、只读 ESLint 和 `npm run build`（built in 16.73s），均通过。无需数据迁移，回退时四个调用方和下载工具需一起还原。
