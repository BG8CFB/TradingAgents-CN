# Web/API 侧问题修复（外部 PR 深度审核，W 组）

> 读者：仓库维护者。本文档按问题分节，每节固定含：现象与证据 / 根因 / 修法 / 影响面 / 新问题与对策 / 测试 / 遗留。
> 术语随文解释：**越权访问**（拿到别人的资源 id 就能读/删/下载）、**读改写竞态**（两个请求同时「读整份配置→改→存回」，后到的会把先到的修改覆盖掉）、**掩码**（密钥回显给前端时只显示前 6 位+`...`+后 6 位，如 `dde8ac...9cc3c3`）、**乐观锁**（保存时比对「读取时的版本号」，版本被别人动过就拒绝，防止旧数据覆盖新数据）、**默认拒绝**（查不到归属就当无权处理，宁可拒绝不可放行）。

---

## W1（高危，存量）报告接口越权：任何登录用户拿到 id 就能读、删、下载别人的报告

### 现象与证据

- 读：`app/routers/reports.py` 原 90-97 行用 `report.get("user_id")` 做归属校验，但 `app/services/reports_service.py` 的 `_format_report_detail_from_reports_collection`（516-539 行）与兜底 `_restore_report_from_tasks`（586-609 行）返回的格式化字典**根本没有 `user_id` 键** → `report.get("user_id", "")` 恒为空串 → `if report_user_id and ...` 恒为 False → 校验永不触发。临时探针复现（修复前的校验逻辑 + 实际格式化键集，脚本按惯例已清理）：`用户 B 读用户 A 的报告 → 200 放行`、`任意用户下载无主报告 → 200 放行`。
- 删：`reports_service.py` 原 322-336 行 `delete_report(report_id, user_id=None)` 收了 `user_id` 参数却完全不用，`delete_one` 不带归属条件 → 任何登录用户可删任意报告。
- 下载：`reports.py` 原 162-164 行 `str(doc.get("user_id", ""))` 对**没有 `user_id` 键**的存量文档取值是空串 → 一律放行；另有一个连带 bug：字段值是 `None` 时 `str(None)` 得到字符串 `"None"`，谁都匹配不上 → 无主报告连归属者本人也 403。
- 列表接口倒是一直按 `user_id` 过滤（`_build_list_query`），所以页面上「看不到别人的」，但拿到 id 直接调 API 就能越权——这类缺陷在界面上不可见，只能靠代码审查/攻击面测试发现。

### 根因

归属校验放在了**路由层查后比对**，而比对所依赖的 `user_id` 字段在 service 层格式化输出中被丢弃（格式化函数逐字段白名单式构造返回值，`user_id` 从未列入）。三层（读/删/下载）各自为政：读是「查出来再比」、删是「收参数不用」、下载是「查出来再比但比对逻辑本身有 bug」。属于 #43 给报告补 `user_id` 时只写了库、没把消费端闭环。

### 修法

归属条件**并入 MongoDB 查询**（`user_id` 与三种 id 的 `$or` 条件并列，MongoDB 隐式 AND），不再「查出来再比」：

- `_build_report_query(report_id, user_id)`：归属参数没有默认值；`user_id` 非 None 时并入查询；`None` 表示管理员直通（与任务侧口径 `user_id = None if user.get("is_admin") else user["id"]` 一致，即**契约 4**）。
- `get_report` / `get_report_by_task_id` / `delete_report` / `download_report` / `list_reports` 全部增加 `user_id` **关键字参数（必填，无默认值）**并并入查询；任务兜底路径 `_restore_report_from_tasks` 的 `analysis_tasks` 查询同样并入。
- 路由层新增 `_owner_filter(user)` 帮助函数，四个端点统一传参；删除原来的查后比对代码（连同 `str(None)=="None"` bug 一起消失）。
- 越权时返回 **404 而非 403**：归属并入查询后无法区分「不存在」和「不是你的」，统一 404 也是安全惯例（不向未授权者泄露资源是否存在，避免被人拿 id 枚举遍历）。

**否掉的做法**：保留「查出来再比对」并在格式化输出里补 `user_id` 键。否掉原因：a) 任务指令明确要求并入查询；b) 查后比对在每个消费端都要重复实现，漏一处就重新出现漏洞（这次的三端不一致就是证据）；c) 先把别人的报告完整读出来再判断「不给看」，信息已经经过了应用层。

### 影响面

- 调用方：仅 `app/routers/reports.py` 的列表 / 详情 / 删除 / 下载端点调用这些 service 方法（已全仓 grep 核实）。`user_id` 是必填关键字参数：新调用方漏传会直接报 `TypeError`，不会静默变成全量可读（独立评审指出「默认值即放行语义」的风险后收紧）。
- 数据：普通用户从此看不到、删不了、下载不了别人的报告；**存量无主报告（无 `user_id` 字段或为空）对普通用户变为 404（默认拒绝），管理员仍全量可见**——这是契约 4 的既定口径，普通用户的可见性靠回填脚本（见下）恢复。
- 性能：查询多了一个等值条件；`analysis_reports.user_id` 已有索引（`app/core/database.py` 启动时创建）。
- 兼容性：前端入口（列表 / 详情 / 任务面板 / 批量详情）不感知变化；管理员从「列表只看到自己的」变为「列表看到全部」（原 `list` 端点无条件按 `user["id"]` 过滤，连管理员也被过滤，现与任务接口口径统一）。

### 修复可能引入的新问题及对策

1. **存量无主报告对普通用户「消失」**（列表 0 条、详情 404）→ 对策：`scripts/backfill_report_ownership.py` 一次性回填（见文末脚本节）；回填前管理员不受影响，可作为过渡期的查看入口。
2. **404 语义变化**：修复前 B 读 A 的报告是 200（错误地放行），不存在「403 改 404」的兼容包袱；但若未来有前端代码专门处理 403 分支需注意——当前前端只统一 toast，无此分支。
3. **`user_id` 类型不一致风险**：报告与用户 id 均以字符串存储（任务创建即 `str(user.id)`），等值匹配成立；若任务的 `user_id` 历史上是 ObjectId 型，回填脚本会统一转成字符串写入，与报告接口的等值匹配一致。

### 测试

新增 `tests/routers/test_reports_access_control.py`（真实 MongoDB `tradingagents_test_w` + 真实 JWT 鉴权路径，普通用户 A/B + 管理员三个真实用户文档）：

- 列表：A 见 1 条 / B 见 0 条 / 管理员见 2 条（含无主存量）。
- 详情：三种 id（ObjectId / analysis_id / task_id）A 200、B 404、管理员 200；无主报告 A 404、管理员 200。
- 删除：B 删 A 的 → 404 且报告仍在；A 删自己的 → 200 且确实删除。
- 下载：B → 404；A → 200。
- 任务兜底还原路径：A（任务归属者）200 且 `source=analysis_tasks`，B 404。
- 修复前失败证明：临时探针（旧校验逻辑 + 实际格式化键集）复现「200 放行」，输出已引于上文；测试矩阵在修复后的代码上全部通过（命令见文末）。

### 遗留

- 回填脚本已在**开发库 `tradingagents`** 上执行（2026-12-04：演练 11 条可回填 → `--execute` 更新 11 / 11 条，无主报告 0 条），见脚本节。换一个库部署时需要再执行一次（先演练看清单，再 `--execute`）。
- `_restore_report_from_tasks` 兜底读取的报告若 `analysis_tasks` 里也无 `user_id`，对普通用户不可见（默认拒绝），回填后自动恢复。

---

## W2 报告归属的保存逻辑（#43 引入）

### W2 现象与证据

`app/services/analysis/reports.py` 原 329-341 行：`execute_analysis_background(self, task_id, user_id, request)`（`app/services/analysis/executor.py:71`）**本来就持有** `user_id`，保存时却按 `task_id` 回查 `analysis_tasks` 拿归属；回查失败只打 WARNING 然后落一条 `user_id: None` 的无主报告（W1 修复后这种报告连本人都看不到）。329-331 行注释写着「列表/详情接口都按 user_id 过滤」，与当时事实不符（列表过滤、详情不过滤）。

### W2 根因

PR #43 给 `analysis_reports` 补 `user_id` 时选择了「保存侧绕道回查」而非「调用链直传」：executor → 保存函数的调用链上 `user_id` 一直都在，却人为多了一次按 `task_id` 的数据库往返，既多一次查询又引入了「回查失败落无主报告」的失败模式。`_find_report_by_task_id`（398-405 行）则反向放宽：`user_id` 非 None 时用 `$or [user_id=uid, user_id 不存在, user_id=None]`，把无主报告对所有登录用户可见——与 W1 的默认拒绝口径相反。

### W2 修法

- `_save_analysis_results_complete(task_id, user_id, result)` / `_save_analysis_result_web_style(task_id, user_id, result)` 签名增加 `user_id`，executor（215 行）直传；`user_id is None` 时（调用方未携带归属，例如不经 Web 入口的调用；Web 入口对管理员同样传 `user["id"]`）保留按 `task_id` 回查任务文档的兜底。
- 注释改写为描述当前真实行为。
- `_find_report_by_task_id` 收紧为严格 `user_id` 等值（非 None 时），且**终段按 `analysis_id` 的回查也补上归属过滤**（原 422 行 `find_one({"analysis_id": ...})` 无任何归属条件，是最后一个漏点）。

**否掉的做法**：把 `_find_report_by_task_id` 的宽松 `$or` 保留为「老数据兼容」。否掉原因：这正是越权面（无主报告人人可见）。任务侧 `tasks.py` 的状态 / 结果 / 概览查询原本保留着同样的 `$or` 兼容，独立评审指出两侧口径矛盾（同一份数据经 `/api/reports/{task_id}/detail` 是 404，经 `/api/analysis/tasks/{task_id}/result` 却能读），集成阶段一并收紧为严格等值，两侧口径一致。

### W2 影响面

- 新报告：普通用户发起 → 归属直落（少一次 DB 往返）；管理员发起 → 归属是该管理员的 id（Web 入口对管理员同样传 `user["id"]`，报告归发起的管理员所有）。
- 老数据（回填前）：无主报告与无主任务经任务侧端点（状态 / 结果 / 事件 / 取消）和报告侧端点对普通用户都不可见（404），管理员可见。回填后报告回到发起者名下；任务本身无主的存量数据没有回填来源，保持仅管理员可见。
- 调用方：`executor.py` 调用点同步改传参；`tests/services/test_analysis_snapshot.py` 调用点同步更新。无其他调用方（已 grep 核实）。
- 任务侧收紧的调用方：`/status`、`/result`、`/events`、`/overview`、WebSocket 实时通道原本就传 `None if is_admin else user["id"]`，无需改动；`/cancel` 原先只认队列记录里的归属（记录不带归属时对任何人放行，且管理员反而取消不了别人的任务），改为同一口径：管理员不受限，普通用户按内存 / 库里的归属判定。

### W2 修复可能引入的新问题及对策

1. **管理员发起的报告归属**：报告归发起的管理员所有；其他管理员凭 `is_admin` 直通同样看得到；普通用户看不到。
2. **保存函数签名变更**是破坏性改动（位置参数）→ 已全仓 grep 确认仅 executor 与一个测试调用，均已更新。
3. **存量无主任务对普通用户「消失」**（状态 404、结果取不到、不能取消）：这类任务文档没有 `user_id`，无从推断发起者，只能保持仅管理员可见。开发库执行回填后可用只读查询统计仍无主的任务数（见总览）。

### W2 测试

新增 `tests/services/test_report_ownership.py`（真实库）：

- 直传 `user_id` → 报告归属即该值（不依赖回查）；
- 传 None + 任务有归属 → 回查兜底生效；
- 传 None + 任务无主 → 报告保持无主（不伪造归属，仅管理员可见）；
- `_find_report_by_task_id`：本人可查 / 他人 None / 无主对普通用户 None、对管理员命中；
- 经 `analysis_id` 兜底的终段归属：u2 的任务指向 u1 的报告时不得返回给 u2（修复前该终段无过滤，会返回）；
- 任务侧（`tasks.py`）：库内任务与内存态任务都是本人可查 / 他人 None / 无主对普通用户 None、对管理员命中（状态、结果、概览三条查询）。

### W2 遗留

- 任务本身无主的存量任务没有回填来源（无从推断发起者），保持仅管理员可见。

---

## W3 数据源密钥掩码守卫不完整（#31）

### W3 现象与证据

`app/routers/config/data_sources.py`：

- 守卫 `resolve_submitted_api_key`（原 97-125 行）比对掩码用的是**模块内本地副本** `_truncate_api_key`（不 strip），而 GET 回显用的是 `app/utils/api_key_utils.truncate_api_key`（先 strip 再截断）。库内密钥带首尾空白（典型：粘贴时带进空格）时，回显掩码是 strip 后的，守卫按不 strip 的现值生成掩码 → 两者永不相等 → 用户**没改密钥只改别的字段**也 400「请输入完整 API Key」，该数据源在界面上**再也保存不了**。临时探针复现（旧函数逐行复制，脚本按惯例已清理）：`修复前：用户未改密钥仅保存其他字段 → 400 拒绝：请输入完整 API Key`。
- `api_secret`：GET 同样脱敏回显（原 59-63 行），PUT/POST 都没有守卫（原 255-260、158-162 行）→ 掩码会被当真值落库（与 #31 修掉的事故同构；当前 `app/` 内暂无数据源 `api_secret` 的消费方，所以尚未爆雷）。
- `update_data_source_config` 里有一个没人调用的嵌套 `_truncate_api_key`（原 231-235 行），与模块级那份（原 97-101 行）重复。

### W3 根因

同一个「生成掩码」逻辑存在**两份实现且口径不一致**（一份 strip、一份不 strip），守卫用了错的那份；`api_secret` 字段加入时只做了回显脱敏、没同步做提交守卫——脱敏回显与提交守卫必须成对出现，缺一半就会发生「掩码落库」或「保存被拒」。

### W3 修法

- 守卫内先对提交值 strip（None 除外），掩码比对统一走 `api_key_utils.truncate_api_key`（与 GET 回显**同一个函数**，单一权威定义）；用户新输入的完整密钥去空白后落库（与回显口径一致，防止再产生带空白的库内值；不存在合法密钥带首尾空白——HTTP 认证头会因此失效）。
- 掩码匹配成功时保留库内原值（含空白，不静默改写凭据）。
- POST/PUT 的 `api_secret` 全部接入 `resolve_submitted_api_key`（与 `api_key` 同构：None 沿用现值、掩码匹配保留、掩码不符 400、新值去空白保存）。
- 删除两份重复的 `_truncate_api_key`（模块级 + 嵌套）。
- 「提交值是不是掩码」的判定走 `api_key_utils.is_truncated_api_key`：对值再做一次 `truncate_api_key`，结果不变即为掩码。回显格式与识别是同一个函数，不另写一份「前 6 位 + … + 后 6 位」的规则；`truncate_api_key` 里保留的首尾位数与生成掩码的最短长度是具名常量（`_MASK_EDGE_CHARS`、`_TRUNCATED_KEY_MIN_LENGTH`）。

### W3 影响面

- 调用方：POST/PUT 路由内部逻辑，请求/响应格式不变；新增 400 拒绝分支（掩码不符的 `api_secret`）。
- 数据：带空白密钥的存量数据源从「保存不了」恢复为「可保存且密钥不被意外覆盖」；`api_secret` 不再有掩码落库风险。
- 兼容性：提交 `None` / 空串 / 占位符（`your-xxx` 等）的行为与原来一致（空串=显式清空）。

### W3 修复可能引入的新问题及对策

1. **新密钥 strip 后保存**是行为变化：若真有人故意要存带空白的「密钥」（实际不存在这种合法场景），会被去掉空白 → 文档明示；GET 回显本来就按 strip 展示，口径闭环。
2. **掩码拒收 400** 可能拦住「前端把掩码当默认值回填」的正常流程？——不会：掩码与现值一致时判定为「用户未修改」，保留库内完整值，这正是 #31 守卫的设计意图。

### W3 测试

- `tests/services/test_api_key_mask_guard.py`：新增 `test_mask_of_whitespace_padded_stored_key_matches_echo`（带空白存量 + 回显掩码提交 → 保留库内值；修复前为 400）与 `test_new_key_is_saved_stripped`；掩码格式断言改用权威函数 `truncate_api_key`。提交前复审补两个：`test_echo_of_every_key_length_is_recognised_as_mask`（13、15、20、64、200 个字符的密钥，回显掩码提交回来都判为未修改）与 `test_short_value_with_ellipsis_is_not_a_mask`（`sk-...` 这类不到 13 个字符的占位式值回显时不生成掩码，照常保存）。
- 新增 `tests/routers/test_datasource_config_guard.py`（真实库 + 真实管理员 JWT）：GET 回显锁定 strip 口径；带空白密钥 + 未改密钥只改优先级 → 200 且库内完整密钥原样保留（**修复前此用例 400**）；掩码不符 → 400 且库内不动；新密钥去空白落库；`api_secret` 回显掩码提交 → 保留完整值、掩码不符 → 400；POST 提交掩码 `api_secret` → 400。

### W3 遗留

- 库内已带空白的密钥**不会被自动清洗**（匹配成功时保留原值，避免静默改写凭据）——如需清洗，由维护者在界面重新输入一次完整密钥即可（新值会 strip 落库）。

---

## W4 导出功能的能力检查与真实依赖不符（#32）

### W4 现象与证据

- PDF 链路实际是 Markdown → HTML（`markdown` 包）→ `pdfkit` + wkhtmltopdf（`app/utils/report_exporter.py` 的 `generate_pdf_report` → `_markdown_to_html` → `_generate_pdf_with_pdfkit`），**全程不调用 pandoc**；路由却要求 `pandoc_available`（原 259-274 行把 pandoc 列入 PDF 缺失清单）。本机环境实测（临时探针，脚本按惯例已清理）：pandoc 3.12.1 **已安装**、wkhtmltopdf **缺失** → 修复前 PDF 下载报「缺少 pandoc 与 wkhtmltopdf」，误导用户去装根本不需要的 pandoc。
- 缺 `pdfkit` 这个 pip 包时被报成缺 wkhtmltopdf（原 `report_exporter.py` 44-63 行把「pip 包缺失」与「系统二进制缺失」混在一个 `PDFKIT_AVAILABLE` 标志里）。
- 文案写 `sudo apt install`，但项目默认容器部署（AGENTS.md），应指向「在运行后端的环境/镜像内安装」。
- 路由 docstring（原 150-151 行）与模块 docstring（原 4-9 行）还是旧说法（称 PDF 需要 pandoc/LaTeX——代码里从无 LaTeX 路径）。
- 前端三个入口都拿不到后端文案：`Reports/ReportDetail.vue` / `Reports/index.vue` 用 `error.message.includes('pandoc')` 判断，但下载请求 `responseType: 'blob'`，失败响应体也是 Blob，axios 的 `error.message` 只有「Request failed with status code 400」（`frontend/src/api/request.ts` 329-335 行对 Blob 取不到 `detail`）；`TaskReportPanel.vue` 能解析 Blob，却只要文案含 "pandoc" 就替换成硬编码「需要安装 pandoc 工具」——只缺 wkhtmltopdf 时反而让用户去装 pandoc。
- `tests/` 里没有任何 `report_exporter` 用例。

### W4 根因

导出链路从 pandoc 方案演进为 pdfkit 方案后，**能力探测与路由守卫没有跟着改**：探测结构把「pip 依赖」与「系统二进制」两类缺失压成一个布尔，路由守卫直接复用了 Word 链路的 pandoc 标志。前端的关键字匹配（`includes('pandoc')`）则是对「后端文案不可达」的应急补偿——补偿文案本身也过时了。

### W4 修法

后端（`report_exporter.py` + `reports.py`）：

- 能力探测拆分为独立事实：`PYPANDOC_INSTALLED` / `PANDOC_AVAILABLE`（Word 链路）与 `MARKDOWN_INSTALLED` / `PDFKIT_INSTALLED` / `WKHTMLTOPDF_AVAILABLE`（PDF 链路）；`pdfkit_available` 属性保持「pip 包 + 二进制齐备」的旧语义（兼容既有引用）。
- 新增 `docx_missing_dependencies()` / `pdf_missing_dependencies()`：返回**带安装指引的缺失项清单**（区分 pip 包与系统工具），路由原样拼进 400 detail。
- 路由：PDF 分支只查 `pdf_missing_dependencies()`（不再要求 pandoc）；DOCX 分支查 `docx_missing_dependencies()`；文案改为「请在运行后端的环境安装（容器部署时需加入镜像）」，删除 `sudo apt`。
- 更新两处 docstring 为真实链路。

前端（`api/reports.ts` + 四个调用方）：

- `reportsApi.download` 内统一解析 Blob 错误体（读文本 → 解析 JSON `detail`）后 `throw new Error(文案)`；请求配置加 `skipErrorHandler: true`（拦截器对 Blob 错误体只能弹通用文案，避免双重 toast）。只采用后端 JSON 里的 `detail` / `message`：响应体不是 JSON（如反向代理返回的 502 / 504 HTML 错误页）时回退到 axios 的通用文案，不把整页 HTML 当提示。
- 报告列表、报告详情、任务报告面板三个入口删除 `includes('pandoc')` 关键字替换，直接展示 `error.message`（即后端返回的文案，含具体缺哪个依赖与安装指引）。
- 批量分析详情页（`Analysis/BatchDetail.vue`）的下载入口原本失败时不带原因，改为在失败提示里带上 `error.message`。

**否掉的做法**：在 `request.ts` 拦截器里统一处理 Blob 错误体。否掉原因：`request.ts` 是共享拦截器（明确不在本次文件范围），且「解析业务错误体」目前只有下载场景需要，收敛在 `reports.ts` 影响面最小。

### W4 影响面

- 有 wkhtmltopdf、没 pandoc 的环境：PDF 导出从「误拒」变为可用；缺 wkhtmltopdf 的环境（如本机）报错文案只提 wkhtmltopdf。
- 前端四个下载入口（报告列表、报告详情、任务报告面板、批量分析详情）错误提示从「axios 通用报错 / 误导性 pandoc 提示 / 不带原因」变为后端真实文案。
- `export_available` / `pandoc_available` / `pdfkit_available` 属性名保留，`app/` 内无其他消费方（已 grep 核实，仅 reports 路由使用，且已切换到新方法）。

### W4 修复可能引入的新问题及对策

1. **环境相关断言**：wkhtmltopdf 已装的环境里「缺依赖报错」用例无从触发 → 测试写成条件分支（装了就断言 200 生成路径，没装就断言 400 文案），两种环境都有意义。
2. **`skipErrorHandler` 关掉拦截器 toast 后**，非 400 错误（404/403）仍会有拦截器的通用 toast + 页面内 toast 双弹——与修复前行为一致（修复前也是双弹），不在本次扩大范围。

### W4 测试

- 新增 `tests/services/test_report_exporter.py`：Markdown 生成内容断言；`pdf_missing_dependencies()` 在本机（wkhtmltopdf 缺失、pandoc 存在）断言含 wkhtmltopdf 且**不含 pandoc**（修复前无此方法，且路由文案含 pandoc）；`docx_missing_dependencies()` 对应断言；pandoc 可用环境下真实生成 Word（`PK` zip 魔数，已实际运行通过）。
- `tests/routers/test_reports_access_control.py::test_pdf_download_missing_dep_message_matches_real_chain`：HTTP 端到端，本机断言 400 + 文案含 wkhtmltopdf 不含 pandoc（修复前该请求的文案为「缺少 pandoc 与 wkhtmltopdf」→ 用例失败）。

### W4 遗留

- 生产/演示容器镜像是否包含 pandoc、wkhtmltopdf 属部署事项，代码只能保证「缺什么报什么」。若维护者希望演示站支持 Word/PDF 导出，需在 `Dockerfile.backend` 加装对应系统包（另行决策，不在本次范围）。

---

## W5 数据源配置保存的读改写竞态（先核实后修复）

### 现象与证据（核实结论：属实）

`data_sources.py` 的 PUT/POST/DELETE 都是「`get_system_config()` 读整份配置 → 在快照上改 → `save_system_config()` 插入新版本」，全程无版本比对（`system_service.py` 原 201-244 行：停用旧活跃文档 → 插入新文档，最后写入者胜出）。真实测试库探针（用不带版本参数的保存——即修复前的唯一路径；脚本按惯例已清理）：

```text
A 保存=True, B 保存=True, 最终密钥='old-key-0123456789', 优先级=99
结论： 新密钥被回滚成旧值（竞态成立）
```

时间线：A、B 都读到版本 N → A 存入新密钥（vN+1）→ B 用旧快照（含旧密钥）存入 → 旧密钥回来了。触发条件是两个保存请求在服务端交错执行（都读到版本 N 之后才各自写回）。

**覆盖范围的边界**：`expected_version` 取的是本次请求在服务端读到配置时的版本，前端不传版本号。所以「页面开了很久再提交」这种长窗口过期不在乐观锁的覆盖内——密钥字段由掩码守卫兜住（回传掩码时不覆盖），其余字段仍是最后写入胜出。

### W5 根因

配置以「整份文档替换 + 版本号自增」方式保存，但版本号只是记录、不参与写入条件——读与写之间没有任何一致性校验（无乐观锁），也没字段级更新。

### 修法（乐观锁，改动收敛在 service 层 + 三个路由传参）

- `SystemService.save_system_config(config, expected_version=None)`：提供 `expected_version` 时，保存只「认领」读取时的那一版——停用活跃文档这一步的过滤条件是 `{is_active: True, version: expected_version}`；**认领落空且库中确有活跃配置**时抛 `ConfigVersionConflictError`（落空也可能是「库为空的首次保存」，用存在性查询区分，不误伤）。事务路径在事务内完成认领 + 插入；无事务路径先插入新文档再认领，认领落空就撤回刚插入的文档。
- 不提供 `expected_version` 时保持原「最后写入胜出」语义（`set_default_data_source` / `update_system_settings` / 配置导入等既有调用方零改动）。
- 数据源三个写路由传 `expected_version=config.version`（读取时的版本），捕获冲突 → **409**「配置已被其他会话修改，请刷新后重试」。
- 保存流程的并发安全靠三层（单机版 MongoDB 没有事务，「插入新文档 → 停用旧文档」分多步，并发保存在这几步之间交错会出现零份或两份活跃配置；零份活跃的后果是读者找不到活跃文档时新建默认配置，把数据源密钥等真实配置顶掉）：

  1. **进程内排队**：同一进程内的保存在一把按事件循环的 `asyncio.Lock` 上串行执行。后端是单进程 uvicorn，这一层即覆盖实际部署里的全部并发。
  2. **按版本封顶的收尾**：带版本的保存，收尾只停用不晚于读取版本的文档。更晚版本的文档来自基于本次保存结果的后续保存，由它们自己的认领步骤负责停用本次写入的文档——无条件停用其它活跃文档，会把「读到本次在途文档并基于它保存」的那次保存的文档一起停掉，库里一份活跃配置都不剩。
  3. **后置条件**：保存后库里没有活跃文档时，重新激活本次写入的文档并打 WARNING。

**否掉的做法**：

1. 字段级更新（只 `$set` 被改的字段）——需要为每个路由定义可变字段集与合并语义，改动面大且与「整份配置文档」的现有模型相悖。
2. 无签名变化的启发式 CAS（用 config 对象自带的 `_id`/`version` 判断是否库读快照）——`SystemConfig.id` 字段 `default_factory=ObjectId`，新构造的对象也带随机 `_id`，无法与库读快照区分；`version` 默认 1，全新构造（如配置导入）会被误判冲突。

**范围说明**：`save_system_config` 的乐观锁参数加在 `SystemService`，`config_service` facade（`app/services/config/__init__.py`）的 `save_system_config` 透传 `expected_version`，数据源路由经 facade 调用（其余调用方不传版本号，行为不变）。

### W5 影响面

- 数据源配置的增/改/删在「读取后已被他人修改」时返回 409，前端会显示该文案，用户刷新重试即可（单人使用场景几乎不会触发）。
- 其他走 `save_system_config` 的调用方（LLM 配置、系统设置、导入）语义不变（未传版本号，最后写入胜出），但同样经过进程内排队与后置条件。
- 性能：无事务路径每次保存多 1-2 次查询（认领落空时多一次存在性查询；另有一次活跃文档计数）。

### W5 修复可能引入的新问题及对策

1. **并发保存从「静默互相覆盖」变为「一方 409」**：这是有意的取舍——静默覆盖丢的是刚输入的真实密钥，409 只是要求重试。
2. **首次保存（库中无活跃配置）**：认领落空 + 存在性查询为空 → 正常放行，不会误报（有测试覆盖正常保存路径：`test_optimistic_lock_...` 中 A 的保存成功）。
3. **409 映射仅在数据源三个路由**：其他路由不会抛该异常（未传版本号），无意外 409。
4. **读到在途文档的那次保存可能让先到的一方拿到 409**：B 读到了 A 尚未收尾的在途文档并基于它保存。若 B 的认领先于 A 的认领落库，A 被判冲突并撤回（B 成功）；若 A 先认领，两者都成功且 B 盖在 A 之上。两种结果库里都恰好一份活跃配置，B 的内容不会丢；A 的客户端刷新后重试即可。
5. **已知限制（仅跨进程）**：若将来以多 worker 部署，不带版本号的两个保存在不同进程里并发，可能留下两份活跃文档（零份活跃由后置条件兜住，不会出现），下一次保存时收敛为一份。带版本号的保存在跨进程交错下仍正确（认领是单文档原子更新）。

### W5 测试

`tests/routers/test_datasource_config_guard.py`（真实库）：

- `test_optimistic_lock_rejects_stale_snapshot`：双快照交错保存——A 成功、B（旧快照）抛 `ConfigVersionConflictError`、A 的新密钥未被回滚。修复前：无该参数（TypeError），且行为上 B 会回滚 A 的密钥（探针已证）。
- `test_concurrent_puts_report_conflict`：HTTP 层 `asyncio.gather` 并发两个 PUT——至少一个 200；两个请求都先读到配置再写回时，落败方 409 且文案正确。
- 同文件其余用例覆盖了「正常保存成功」路径（多个 200 断言）。

`tests/services/test_system_config_save.py`（真实库，走的是单机版 MongoDB 的无事务回退路径）：

- 不带版本号连续保存：每次之后活跃文档恰好一份；
- 基于旧版本的保存被拒，落败方插入的文档被撤回，库里不留第二份活跃文档；
- 基于最新版本（另一保存刚写入的文档）再保存：正常生效，只有它一份活跃；
- 8 个带版本号的保存并发提交：恰好一个成功、其余被拒，活跃文档恰好一份；
- 8 个不带版本号的保存并发提交：全部成功，活跃文档恰好一份。

随机交错探针（临时脚本，已清理；用内存假集合驱动真实的保存实现、绕过进程内锁以模拟跨进程交错，每个库操作由调度器随机放行；每种场景 3000 次）：

| 场景 | 零份活跃 | 两份活跃 | 结果分布 |
| --- | --- | --- | --- |
| 两个带版本的保存，同一读取版本 | 0 | 0 | 3000 次都是一成一拒 |
| 带版本：一个读旧版、一个读到对方的在途文档 | 0 | 0 | 1841 次都成功，1159 次先到的一方被拒 |
| 带版本 + 不带版本 | 0 | 0 | 1446 次都成功，1554 次带版本的一方被拒 |
| 两个不带版本的保存 | 0 | 609 | 全部成功；609 次留下两份活跃（即上面的已知限制） |

独立评审对修正前的实现做过同样的测量：第二行场景 3000 次里有 764 次零份活跃（两层防护加入之前是 2073 次），这是本节三层防护的由来。

**未验证**：事务路径（副本集）。开发环境是单机版 MongoDB，事务路径只有读代码层面的核对，没有实际执行过。

### W5 遗留

- `set_default_data_source` / `update_system_settings` / LLM 配置等其余「读-改-写」调用方仍为最后写入胜出（本次范围外，且均为低频单人操作）；如需统一，给它们同样接上 `expected_version` 即可（机制已就绪）。

---

## 回填脚本 `scripts/backfill_report_ownership.py`

- **用途**：W1 收紧后，给存量无主报告补 `user_id`（按 `task_id` 从 `analysis_tasks` 复制，统一写成字符串）。
- **安全设计**：默认**演练模式**（只扫描、分类、打印将改动的条数与样本，不写库）；加 `--execute` 才写。三种分类：可回填（任务有归属）/ 无法定位任务（报告无 `task_id` 或任务已删）/ 任务无归属（任务本身 `user_id` 缺失）——后两类**不改**，打印清单交维护者人工决定。无主的判定包含「没有 `user_id` 字段、为空、为空串」三种。已有归属的报告不进清单（幂等，可重复执行）。写入按文档 `_id` 的原值定位，`_id` 不是 ObjectId 的存量报告也能回填；单条写入失败只记 ERROR 并继续其余条目，有失败时进程退出码为 1。
- **用法**（宿主机 conda 环境）：

  ```bash
  conda activate tradingagents
  python scripts/backfill_report_ownership.py            # 演练
  python scripts/backfill_report_ownership.py --execute  # 实际回填
  ```

- **测试**：`tests/services/test_backfill_report_ownership.py`（真实库，6 个用例）覆盖分类正确性、只改目标文档、演练不写库、执行写库且其余文档不受影响、`_id` 是字符串的报告照样回填、单条写入失败后其余条目照常回填。
- **执行记录**（开发库 `tradingagents`，2026-12-04）：演练报「可回填 11 条；无法定位任务 0 条；任务无归属 0 条」，`--execute` 更新 11 / 11 条，退出码 0；执行后逐个核对 11 个报告 id 的 `user_id` 均为字符串、无主报告 0 条。回填前的 id 清单保存在 `runtime/backups/report-ownership-20261204/ownerless-report-ids.txt`，回滚就是对这 11 个 id 去掉 `user_id`。换一个库部署时需要再执行一次（先演练、确认清单后执行）。

---

## 提交前复审返工（2026-12-05）

提交前由一路只读评审看 Web 侧的改动，查出两条低危；我核对「写死的数」时另处理两条。都不阻塞，已修。

### 1（低）掩码形态的规则写了两份

- 现象：守卫用正则 `^.{6}\.\.\..{6}$` 判断提交值是不是掩码，「前 6 位 + … + 后 6 位」在 `truncate_api_key` 和这条正则里各写一份。回显格式一改，正则就对不上，回显的掩码会被当成新密钥落库——正是这个守卫要防的事故。
- 修法：见 W3 修法最后一条（`is_truncated_api_key`）。
- 行为差异：只有一种输入的判定变了——不到 13 个字符且含 `...` 的值。原先按新值保存，现在先当作掩码与现值比对，对不上则拒绝；真实密钥里没有 `...`，项目自己的 `is_placeholder_api_key` 也把它当占位符。长度不到 13 的值回显时原样展示、不生成掩码，所以不存在「回显值被误拒」。
- 过程中的一处差错：第一版把最短长度写成了「首尾位数 × 2 + 省略号长度」（15），比原逻辑的 13 大，13、14 个字符的密钥回显时会被改成掩码。参数化用例（长度 13）当场失败，改回 `2 × 首尾位数 + 1`。

### 2（低）回填脚本：一条解析失败会中断整批

- 现象：`apply_backfill` 把每条的 `report_id` 字符串解析成 ObjectId 再更新。`_id` 不是 ObjectId 的报告会抛 `InvalidId`，整批在那一处中断，之前已写入的保留，没有失败清单。评审标注为「读代码推定、未复现」（开发库当前的 `_id` 都是标准 ObjectId）。
- 修法：见上文「回填脚本」的安全设计——按 `_id` 原值定位，单条失败记 ERROR 后继续，有失败时退出码为 1。
- 测试：`test_run_backfill_handles_report_whose_id_is_not_an_object_id`、`test_apply_backfill_continues_after_a_failing_target`。

### 3 前后端的 A 股前缀白名单各写一份

- 现象：`app/utils/stock_validator.py` 与 `frontend/src/utils/stockValidator.ts` 各有一个前缀列表，提示文案里又各写一遍「60/68/00/30/43/83/87/92」。两种语言没法共用一个常量，但每种语言里也只应定义一次，并且要能发现两边不一致。
- 修法：两边各提取为 `A_SHARE_PREFIXES`，提示文案由它拼出来；注释互相点名。
- 测试：`tests/utils/test_stock_validator.py::test_a_share_prefixes_match_frontend_validator` 读前端源码做文本锚定，两边列表不一致时失败（环境里没有前端源码时跳过）；`test_rejection_hint_lists_the_whitelist`。

### 4 前端三个同步表单各自写死 `3650`

- 现象：单股同步、批量同步、自选股单股同步三处表单各写两遍 `3650`（输入上限与提示文案），后端的同一个上限另有两处（见 `data-core.md` R20）。
- 修法：新增 `frontend/src/constants/sync.ts` 的 `SYNC_HISTORY_DAYS_MAX`，三处表单引用它；注释指明与后端 `HISTORY_DAYS_MAX_DAYS` 对应。

---

## 验证命令与结果汇总

协调者复跑（2026-12-04；测试库与 Redis 库号换成自己专用的）：

```bash
# ① 本组测试（含评审返工后新增的保存并发、任务侧归属用例）→ 47 passed in 34.87s，exit 0（收尾后复跑，归属测试加 1 个）
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_w REDIS_DB=2 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/routers/test_reports_access_control.py tests/routers/test_datasource_config_guard.py \
  tests/services/test_api_key_mask_guard.py tests/services/test_report_exporter.py \
  tests/services/test_report_ownership.py tests/services/test_backfill_report_ownership.py \
  tests/services/test_analysis_snapshot.py tests/services/test_system_config_save.py \
  -q -p no:cacheprovider --timeout=180

# ② 相邻回归（受签名/约定影响的既有用例 + 架构约定 lint）→ 16 passed, 5 warnings in 13.44s，exit 0
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_w REDIS_DB=2 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/integration/test_llm_config_thinking.py tests/services/test_reports_service.py \
  tests/lint/test_router_conventions.py tests/lint/test_env_access_conventions.py \
  tests/lint/test_data_access_conventions.py -q -p no:cacheprovider --timeout=180

# ③ 静态检查（整个仓库，全量结果见 README）→ All checks passed! / Contracts: 2 kept, 0 broken.
ruff check app/ tests/ scripts/
conda run -n tradingagents --no-capture-output lint-imports

# ④ 前端 → type-check exit 0；eslint exit 0（无输出）
cd frontend && npm run type-check
npx eslint src/api/reports.ts src/views/Reports/ReportDetail.vue src/views/Reports/index.vue \
  src/components/Analysis/TaskReportPanel.vue src/views/Analysis/BatchDetail.vue
```

`tests/services/test_system_config_save.py` 的 5 个用例：单次保存只有一份活跃配置；基于过期版本保存被拒且输家撤回；基于最新版本保存成功；8 路并发带版本保存恰好一路成功、库内一份活跃；8 路并发不带版本保存库内一份活跃。另有一次性交错探针（随机交错 3000 次/场景，脚本未入库）：带版本的全部场景零活跃 0 次、两活跃 0 次；不带版本的两路跨进程交错两活跃 609 次——这是已知限制，见下节。

## 全局遗留与待维护者决策

1. **回填**：开发库 `tradingagents` 上 11 份报告全部缺 `user_id`，都从对应任务回填得了。执行记录见 `README.md` 的「存量数据」一节。不回填的后果：存量无主报告普通用户看不到（管理员可见）。
2. **事务路径未在本机执行过**：本机 MongoDB 是单机版，`save_system_config` 走的是无事务回退路径；事务路径（副本集 / 分片集群）只做过读代码核对。
3. **不带版本的并发保存在跨进程时仍可能短暂出现两份活跃文档**：进程内已用按事件循环的 `asyncio.Lock` 串行化；`uvicorn --workers > 1` 或多实例部署下，两个进程同时不带 `expected_version` 保存时，后写者的收尾会把先写者停用，正常情况下仍是一份活跃，极端交错下会短暂两份。带上 `expected_version` 则两种部署都是恰好一份——数据源配置的三个保存入口都带：服务端先读一次当前配置、用读到的版本号作 `expected_version` 再保存，不依赖前端回传版本号。
4. **其余「读-改-写」调用方仍为最后写入胜出**：`set_default_data_source` / `update_system_settings` / LLM 配置等（低频单人操作）。要统一的话给它们接上 `expected_version` 即可，机制已就绪。
5. **容器镜像是否安装 pandoc / wkhtmltopdf**：决定演示站的 Word/PDF 导出可用性（部署事项，本轮未改镜像）。
