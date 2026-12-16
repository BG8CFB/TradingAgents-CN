# 调研：投研方法、预测评估、学习闭环、工作流引擎与选股（方向三/四/五/六/七）

> 2026-12-17，指挥官整理（第一批）。结论均标来源；未找到权威来源标「行业惯例 / 待验证」。
> 配套调研：`docs/research/2026-12-17-research-data-update-timing.md`（方向一）。

## 1. 投研流程参照（方向三）

- 主参照：`docs/真人投研团队参考.md`（2026-12-04，用户提供，带 [S#] 出处索引，含来源列表）。其核心结论：
  - 投研分「决策层 / 研究层 / 投资层 / 执行与保障层」；一只股票由 1 名主研究员全程负责 + 1 名复核 + 0–2 名协助，宏观/策略/量化/风控按流程介入。
  - 一只股票的分析流程（该文档第 3 节）：判断值不值得研究 → 财务与行业分析 → 盈利预测与估值 → 写报告 → 复核 → 评审入池 → 基金经理决策 → 交易执行 → 持有期跟踪 → 卖出 → 复盘。
  - 硬约束：任何投资分析和建议均应有充分的事实和数据支持（证监会《证券投资基金管理公司公平交易制度指导意见》第七条，见该文档 [S31]）。
- 映射到多智能体流程（结论/建议）：
  - 分析师团队对应行业研究（基本面、财务、行情技术、资金、新闻舆情、宏观策略）；
  - 多空辩论 + 研究经理对应投研评审与复核；
  - 交易员（主研究员）形成交易计划；风险三方辩论 + 首席风控官对应风险管理部事前否决；
  - 最终决策与报告要带数据引用、数据截止时间、不确定性、非投资建议提示；
  - 复盘环节对接方向五（知识库与学习闭环）。

## 2. 预测验证与评估方法（方向四）

来源：
- Brier Score / 概率校准：scikit-learn 文档《概率校准》 https://scikit-learn.cn/stable/modules/calibration.html ；Ultralytics 术语页 https://www.ultralytics.com/zh/glossary/brier-score ；ECE 解析 https://blog.csdn.net/qq_42718887/article/details/113695473
- 前视偏差 / PIT 数据：知乎《有些坑你必须要知道——前视偏差》 https://zhuanlan.zhihu.com/p/404044117 ；台大团队《什麼是前視偏誤？》 https://www.tejwin.com/insight/什麼是前視偏誤/ ；量化数据陷阱 https://quant67.com/post/quant/06-survivorship-bias/06-survivorship-bias.html
- 样本偏差：幸存者偏差（只看当前仍上市的股票会剔除退市样本）、过拟合（参数在样本内调优）

指标设计（结论）：

| 指标 | 定义 | 说明 |
|---|---|---|
| 方向命中率 | 预测方向（Buy/Sell）与持有期真实收益方向一致 / 非 Hold 样本数 | 分母只含已结算且信号非 Hold；按 horizon 分组（与现有 `settlement_service` 记分卡口径一致） |
| 区间命中率 | 目标价/止损价区间是否覆盖实际路径（可选） | 自定口径，需在文档中写清 |
| 平均收益 / 超额收益 | 持有期收益，及相对基准（沪深300 或中证500 或同行业中位数）超额 | 必须与基准比较，不能用绝对收益 alone |
| 置信度校准 | 分桶（如 0–20/20–40/…）后各桶实际命中率 vs 平均置信度；Brier Score = mean((p−y)²)；ECE | 来源：sklearn 概率校准文档；Brier 范围 0–1 越低越好 |
| 样本量与置信区间 | 样本数、命中率的 Wilson 置信区间 | 样本少时不能下结论 |

流程与防偏要求（结论）：
- 选样：按时间顺序或随机抽样固定清单，禁止只挑命中案例；记录样本选取规则与排除规则。
- 时点隔离：分析只能使用该历史时点之前已公开的数据（PIT / as-of 查询）；财报按实际披露时间对齐；公告、新闻按发布时间对齐；缓存、工具、提示词、检索、知识库都不得引入未来信息。参考「前视偏差」定义（tejwin）与 PIT 数据说明（知乎）。
- 对照流程：创建验证任务（股票 + 历史日期 + horizon）→ 在隔离上下文跑完整分析 → 生成当时视角报告 → 对照真实走势与事件 → 自动初步评分 → 人工审核（判定：准确 / 部分准确 / 不准确；理由；可控/不可控因素归类；复核状态）→ 最终结论。
- 人工审核评分标准（建议，写进设计文档后冻结）：
  - 准确：方向正确且主要依据成立；
  - 部分准确：方向正确但依据或幅度偏差大 / 方向错但风险提示正确（按细则）；
  - 不准确：方向错误或关键依据被证伪；
  - 归因分类：数据缺失 / 信息滞后 / 推理偏差 / 规则缺陷 / 外部突发事件 / 模型局限 / 其他。

## 3. 知识库与学习进化机制（方向五）

来源：
- Reflexion：verbal reinforcement / self-reflection https://www.promptingguide.ai/techniques/reflexion
- LangChain Reflection Agents：https://www.langchain.com/blog/reflection-agents
- Contextual Experience Replay (CER)：https://www.researchgate.net/publication/394297802_Contextual_Experience_Replay_for_Self-Improvement_of_Language_Agents
- Experiential Reflective Learning (ERL)：https://arxiv.org/html/2603.24639v1
- Memory for Agents 综述合集：https://github.com/TsinghuaC3I/Awesome-Memory-for-Agents
- 反思型 AI 智能体在变化环境中表现更好：Stanford HAI https://hai.stanford.edu/news/ai-agents-self-reflect-perform-better-changing-environments

设计结论（建议）：
- 知识条目（经验）字段：id、来源（task_id/股票/历史时点）、场景上下文（市场环境/行业/期限）、归因分类（见 2）、结论与教训、适用范围与有效期、置信度、标签、版本、审核状态（待审/已审/已失效）、引用统计。
- 检索：按股票/行业/时间/错误类型 + 语义检索（Embedding），注入时控长与相关性阈值；注入后必须在报告里列出引用了哪些经验（可追溯）。
- 治理：去重合并、冲突标记与裁决、过期失效、人工审核与编辑、防错误经验固化；时点隔离同样适用（只检索历史时点之前产生的知识）。
- 闭环：验证/人工审核后生成复盘记录 → 可沉淀为知识条目与改进动作（数据缺口、提示词、规则/流程、筛选条件）→ 后续分析/验证命中并注入 → 评测对比使用前后命中率与准确率变化。
- 效果评估：A/B 对比（同一样本集合启用知识注入 vs 不启用），记录命中数、命中后命中率差异。

## 4. 工作流引擎设计模式（方向六）

来源：
- Temporal《Designing a Workflow engine from first principles》 https://temporal.io/blog/workflow-engine-principles
- awesome-workflow-engines（开源实现全景） https://github.com/meirwah/awesome-workflow-engines
- Microsoft Frontier《Hitchhikers Guide to Workflow Engines》 https://devblogs.microsoft.com/frontier-engineering/guide-to-workflow-engines
- Vercel《The best workflow engine is a programming language》 https://vercel.com/blog/the-best-workflow-engine-is-a-programming-language

本项目已落地的模式（2026-09-14 设计，见 `docs/superpowers/specs/2026-09-14-workflow-generalization-design.md`）：
- 声明式规格（`WorkflowSpec` / `NodeSpec` / 三类 `StageSpec`）→ 校验 → 纯函数编译为 `CompiledPlan` → 执行器遍历执行。
- 现有不足（待审计报告确认）：版本/克隆/停用、参数化、试运行、运行记录、可组合复用、通用节点类型覆盖其他工作流（验证/筛选/复盘）等。

设计要求（从资料归纳）：
- 权威载体一种（DB + 种子 JSON），核心编排器不得含特定工作流硬编码；节点、智能体、工具、Skill 通过注册表接入。
- 规格字段至少包含：节点（id、类型、依赖、参数、并发、重试、超时、事件、输出契约）、阶段、版本、启用状态、内置/自定义标记。
- 管理能力：创建、克隆、启用/停用、版本管理、参数化、校验、试运行（dry-run）、运行记录。
- 提供「如何新增一个工作流」开发者文档与可运行示例；用一个新工作流（仅规格/注册/配置）作为扩展性验收。

## 5. 选股与筛选（方向七）

来源：
- Fama-French 五因子 A 股实证（李志冰 2017，《金融研究》） http://www.jryj.org.cn/CN/abstract/abstract132.shtml
- 国信证券《使用多因子策略，选股更"科学"》 https://www3.guosen.com.cn/guosen/newxwfiles/upload/2020/02/17/ba911431.pdf
- 东方财富《多因子量化选股系列》 https://pdf.dfcfw.com/pdf/H3_AP202304251585791417_1.pdf
- 米筐因子研究（申万一级行业分类） https://www.ricequant.com/doc/quant/factor-system
- 东方财富《重新认识 PB-ROE》 https://pdf.dfcfw.com/pdf/H3_AP202006231386856732_1.pdf
- 36kr《PB-ROE选股策略》 https://m.36kr.com/p/2105441070628992
- A股数据API 22 个现成选股方案 https://ashareapi.com/docs/guides/stock-screening-strategies

设计结论（建议）：
- 因子维度：价值（PE(TTM)、PB、PS、股息率）、质量（ROE、毛利率、经营现金流/净利润、负债率）、成长（营收/净利同比增速）、动量（近 N 日涨幅、换手率）、规模（总市值）。来源：国信、东方财富研报；Fama-French 因子。
- 筛选能力：条件表达式（AND/OR/比较/区间）、多因子标准化打分（分位数/截面标准化，权重可配）、预设策略模板（低估值、高股息、高 ROE、成长、PB-ROE 组合等）、自定义筛选、排序、解释（每只票命中原因与因子得分）、结果存储与导出。
- 边界处理：数据缺失则该因子不参与或标记；新股（上市不足 N 日）排除规则；停牌股处理规则（明确写进文档并在结果里标注）。
- 每个预设策略配套说明文档：含义、适用场景、风险提示。

## 6. 文档—代码对应表

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| 本文件为调研文档 | 设计落地后回填 | 调研阶段 |
