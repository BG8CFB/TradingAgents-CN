<div align="center">

# TradingAgents-CN

**面向中文市场的多智能体 AI 股票投研平台**

自研无 LangGraph 双协议编排引擎 · 可视化工作流 · 多空对抗辩论 · 预测验证与反思闭环 · MCP & Agent Skills 生态

**简体中文** | [English](./README_EN.md)

[![Release](https://img.shields.io/github/v/release/BG8CFB/TradingAgents-CN?color=success&label=Release)](https://github.com/BG8CFB/TradingAgents-CN/releases)
[![Stars](https://img.shields.io/github/stars/BG8CFB/TradingAgents-CN?style=flat&color=gold)](https://github.com/BG8CFB/TradingAgents-CN/stargazers)
[![Live Demo](https://img.shields.io/badge/Demo-%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-orange?logo=googlechrome&logoColor=white)](http://nas.aonas.cn:3000/dashboard)
[![Python](https://img.shields.io/badge/Python-3.10--3.13-3776AB?logo=python&logoColor=white)](./pyproject.toml)
[![Vue](https://img.shields.io/badge/Vue-3.4%20%2B%20TypeScript-4FC08D?logo=vuedotjs&logoColor=white)](./frontend/package.json)
[![Docker](https://img.shields.io/badge/Docker-Compose%20Ready-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)
[![License](https://img.shields.io/badge/License-Mixed%20(Apache%202.0%20%2F%20Proprietary)-blue)](./LICENSE)

[在线演示](#-在线演示live-demo) · [核心亮点](#-核心亮点) · [界面预览](#-界面预览) · [架构与工作流](#-智能体架构与工作流) · [快速部署](#-快速部署) · [文档导航](#-文档导航) · [社区交流](#-社区交流与贡献)

</div>

> **维护说明**：本项目由 [BG8CFB](https://github.com/BG8CFB) 二次开发与持续维护，当前版本 `v1.4.0`（`main` 分支持续迭代中）。
>
> **免责声明**：本项目仅供学习与投研方法论研究使用，不具备证券投资咨询资质，不构成任何投资建议。AI 模型输出具有不确定性，股市有风险，投资需谨慎。

---

## 🌐 在线演示（Live Demo）

无需本地部署，可直接打开浏览器体验界面与核心功能：

- **演示地址**：[http://nas.aonas.cn:3000/dashboard](http://nas.aonas.cn:3000/dashboard)

> **使用提示**：
> - 该站点部署于个人自建演示环境（HTTP），如遇偶发加载缓慢或维护重启，请稍后重试。
> - 请勿在公开演示环境中填写个人私钥、敏感 API Key 或真实持仓信息。
> - 演示环境可能存在账号权限或并发额度限制；如需完整分析、自由配置大模型与数据源，推荐使用下方 [Docker Compose 一键自托管部署](#-快速部署)。

---

## ✨ 核心亮点

相比只停留在“调用框架生成一段文本报告”的同类项目，TradingAgents-CN 围绕**可控、可验证、可扩展**构建了完整的投研闭环：

1. **彻底移除 LangGraph / LangChain，自研双协议 LLM 运行时（`app/llm/`）**
   - 原生直连 **Anthropic Messages** 与 **OpenAI 兼容** 双协议官方 SDK，零黑盒编排框架依赖。
   - 支持思考/推理模型（Thinking Block 跨协议回传）、分层上下文压缩、指数退避重试与工具返回硬上限保护。
   - **实时事件流与运行中插话**：全链路事件通过 WebSocket/SSE 实时推送并持久化回放，支持在智能体运行过程中注入用户消息纠偏。
2. **Spec 声明式工作流引擎与可视化编排（`app/engine/orchestrator/workflow/`）**
   - 采用「规格（Spec）→ 编译（Compile）→ 执行（Execute）」三段式架构，智能体与工作流全量入库（MongoDB `agent_specs` / `workflow_specs`），**无需修改 Python 代码即可在 Web UI 增删分析师、调整 Prompt 与编排阶段**。
   - 单股/批量分析支持**按需勾选分析师、自由开关任意阶段、动态调节辩论轮次**，并在启动前预览完整执行计划与预计耗时。
   - **投资期限贯通**：短线（7 交易日）/ 中线（20 交易日）/ 长线（60 交易日）贯穿分析参数、提示词锚点、结算窗口与记分卡统计。
3. **投研闭环：选股 → 分析 → 验证 → 结算反思 → 经验回流**
   - **智能选股（`Screening`）**：内置策略模板、每日推荐与支持 `AND / OR / NOT` 多层嵌套的自定义条件构造器。
   - **预测验证（`Verification`）**：基于历史时点（`as_of`）防未来函数分析，到期对照真实行情自动结算并支持人工审核，统计方向命中率、收益分布以及 **Brier / ECE 置信度校准指标**。
   - **结算记分卡与知识库（`Settlement` / `Knowledge`）**：复盘总结沉淀为待审经验条目，审核通过后回注下一轮分析，并提供**经验注入效果对照**。
4. **全市场统一数据层（`app/data/`）**
   - 覆盖 **A股 / 港股 / 美股**，所有业务消费方统一通过 `DataInterface` 读取标准库，与底层数据源彻底解耦。
   - 内置多源回退、熔断器、限流重试、定时增量同步、数据质量评分与底层抽样校验。
5. **开放工具生态：MCP & Agent Skills**
   - 原生集成官方 `mcp` SDK 消费端，可接入外部 MCP Server 工具并集中管理健康状态与调用任务。
   - 支持对齐 [Agent Skills](https://agentskills.io/specification) 标准的技能包（纯 Prompt / 带脚本 / 带依赖），按需渐进式披露加载。
6. **现代化全栈体验**
   - **深色 / 浅色双主题**，支持桌面端与移动端响应式布局。
   - 完整用户认证、角色权限、配置中心、Token 用量统计、操作审计日志，以及 **Markdown / Word / PDF** 报告导出。

---

## 📸 界面预览

### 仪表板（深色 / 浅色双主题）

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/dashboard-dark.png" alt="仪表板深色模式" />
      <p align="center"><em>深色模式工作台：快速发起分析、任务动态与多源同步状态</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/dashboard-light.png" alt="仪表板浅色模式" />
      <p align="center"><em>浅色模式工作台：一键切换主题，支持桌面与移动端</em></p>
    </td>
  </tr>
</table>

### 单股分析配置与阶段编排

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/analysis-config-dark.png" alt="单股分析与分析师选择" />
      <p align="center"><em>选择市场、7/20/60 交易日期限、工作流、分析师及分角色模型</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/analysis-stages-dark.png" alt="阶段开关与辩论轮次" />
      <p align="center"><em>自由开关各阶段、调节辩论轮次并实时估算耗时</em></p>
    </td>
  </tr>
</table>

### 分析报告与数据中心

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/task-report-dark.png" alt="分析报告详情" />
      <p align="center"><em>结构化分析报告：倾向、置信度、风险评分、关键点位与执行计划</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/data-center-dark.png" alt="数据中心" />
      <p align="center"><em>数据中心：多市场数据域健康度、记录规模与底层抽样校验</em></p>
    </td>
  </tr>
</table>

### 自定义选股与预测验证闭环

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/screening-builder.png" alt="自定义条件选股构造器" />
      <p align="center"><em>可视化条件构造器：支持嵌套逻辑、字段对比、数据鲜活度提示</em></p>
    </td>
    <td width="50%">
      <img src="docs/images/verification-stats.png" alt="预测验证统计看板" />
      <p align="center"><em>验证统计看板：命中率、收益分布与 Brier / ECE 置信度校准</em></p>
    </td>
  </tr>
</table>

<details>
<summary>点击查看预测验证详情与人工审核截图</summary>
<p align="center">
  <img src="docs/images/verification-detail.png" alt="预测验证详情与人工审核" width="85%" />
</p>
</details>

---

## 🧠 智能体架构与工作流

默认分析工作流 `default-4stage` 由 5 个编排组组成，所有阶段均可在发起分析时按需启用或跳过：

```mermaid
flowchart TD
    S["选定标的 / 市场 / 历史截止日 / 投资期限 (7·20·60日)"] --> A

    subgraph A["1. 分析师团队（并行批处理，可自由勾选）"]
        A1["市场技术分析师"]
        A2["基本面分析师"]
        A3["财经新闻分析师"]
        A4["新闻舆情与市场情绪分析师"]
        A5["中国市场分析师"]
        A6["短线资金分析师"]
    end

    A --> B

    subgraph B["2. 研究辩论（多轮公平对抗 · 可选）"]
        B1["多头研究员"] <-->|"交替发言"| B2["空头研究员"]
        B1 --> B3["研究部主管裁决"]
        B2 --> B3
    end

    B --> C["3. 交易员决策（专业交易员 · 可选）"]
    C --> D

    subgraph D["4. 风险管理辩论（三视角博弈 · 可选）"]
        D1["激进 / 保守 / 中性风险分析师"] --> D2["首席风控官终审"]
    end

    D --> E["5. 总结报告（结构化结论 · 可选）"]
    E --> F["预测验证 → 到期结算 → 复盘反思 → 知识库回流"]
```

### 内置工作流（`config/seeds/workflows.json`）

| 工作流 Slug | 名称 | 说明 |
|---|---|---|
| `default-4stage` | 默认四阶段分析 | 6 位分析师并行 → 多空研究辩论 → 交易计划 → 风险管理辩论 → 总结报告 |
| `quick-2stage` | 快速两分析师分析 | 市场技术 + 短线资金并行 → 交易员计划 → 总结（跳过辩论，适合快速研判） |
| `flow-screening` | 筛选策略执行 | 服务节点工作流：按策略模板/条件 DSL 筛选并持久化运行记录 |
| `flow-verification` | 预测验证评分与审核 | 服务节点工作流：基于 `as_of` 时点分析结果对照真实走势评分 → 人工审核 |
| `flow-review-learning` | 复盘与知识沉淀 | 服务节点工作流：从验证记录生成复盘 → 晋升为待审核知识条目 |

### 内置智能体库（`config/seeds/agents.json`）

| 阶段 | 内置角色（共 14 个） |
|---|---|
| **阶段 1（分析师）** | `market-analyst`（市场技术）、`fundamentals-analyst`（基本面）、`financial-news-analyst`（财经新闻）、`social-media-analyst`（新闻舆情与情绪）、`china-market-analyst`（中国市场）、`short-term-capital-analyst`（短线资金） |
| **阶段 2（研究与交易）** | `bull-researcher`（多头研究员）、`bear-researcher`（空头研究员）、`research-manager`（研究部主管）、`trader`（专业交易员） |
| **阶段 3（风控）** | `risky-analyst`（激进风险）、`safe-analyst`（保守风险）、`neutral-analyst`（中性风险）、`risk-manager`（首席风控官） |

> 注：以上 JSON 种子仅用于首次启动注入与内置版本升级，运行时权威配置保存在 MongoDB 的 `agent_specs` 与 `workflow_specs` 集合中。

---

## 📊 数据层与多市场支持

| 市场 | 已集成数据源（`app/data/sources/`） | 默认开关 / 说明 |
|---|---|---|
| **A股（CN）** | Tushare、AKShare、BaoStock、东方财富（Eastmoney） | 默认启用；支持多源自动降级、熔断与限流 |
| **港股（HK）** | Tushare HK、AKShare HK、腾讯行情（Tencent HK）、yfinance HK | 可通过 `HK_UNIFIED_ENABLED=true` 启用统一调度 |
| **美股（US）** | Tushare US、Finnhub、Alpha Vantage、yfinance | 可通过 `US_UNIFIED_ENABLED=true` 启用统一调度 |

**架构原则**：
- 任何数据源接入只需实现标准 Provider / Adapter 并将数据规范化入库（使用 `symbol` / `trade_date` / `data_source` 等中立字段）。
- 所有消费方（智能体工具、API 路由、业务服务）**只通过 `DataInterface` 读取标准数据库**，禁止直连数据源 API 兜底。
- A股/港股/美股 Tushare Token 支持独立配置（`TUSHARE_CN_TOKEN` / `TUSHARE_HK_TOKEN` / `TUSHARE_US_TOKEN`），凭据与积分互不干扰。

---

## 🛠 技术栈

| 层级 | 技术选型 |
|---|---|
| **后端 API** | FastAPI + Uvicorn + Pydantic v2 + APScheduler，异步 RESTful + SSE + WebSocket |
| **前端界面** | Vue 3 + TypeScript + Element Plus + Pinia + Vue Router 4 + ECharts + Vue Flow（Vite 构建） |
| **LLM 与编排层** | 自研 Spec 编排引擎 + 原生 Anthropic / OpenAI 双协议 SDK + 官方 `mcp` SDK + Agent Skills |
| **数据与向量存储** | MongoDB 7.0（Motor 异步驱动）+ Redis 7 + ChromaDB |
| **模型兼容** | 支持在 Web UI「系统设置 → 大模型」中动态配置任意 Anthropic 或 OpenAI 兼容服务（DeepSeek、通义千问、Claude、OpenAI、火山方舟、Gemini、SiliconFlow、OpenRouter、本地 Ollama / vLLM 等） |
| **容器部署** | Docker Compose（预构建镜像 / 本地源码构建 / 开发热重载三种模式），前端镜像内置 Nginx 代理 `/api` |

---

## 🚀 快速部署

仓库根目录提供 3 个 Compose 文件，按场景选择：

| 场景 | Compose 文件 | 数据位置 | 说明 |
|---|---|---|---|
| **生产 · 预构建镜像（推荐）** | `docker-compose.yml` | `./data/` | 无需本地编译；仅需 `data/` + Compose 文件即可迁移 |
| **生产 · 本地源码构建** | `docker-compose.build.yml` | `./data/` | 需要完整仓库源码，与预构建方式共用 `data/`（不可同时启动） |
| **开发 · 前后端热更新** | `docker-compose.dev.yml` | Docker 命名卷 | 仅挂载 `app/`、`frontend/` 源码，不影响生产 `data/` |

### 方式一：生产部署（预构建镜像，推荐）

#### 1. 准备配置文件

```bash
mkdir -p data
cp .env.example data/.env
vi data/.env
```

常用关键环境变量：

| 变量 | 默认值 / 说明 |
|---|---|
| `WEB_PORT` | `8080`（对外访问端口，映射到前端容器 80） |
| `TA_VERSION` | `latest`（预构建镜像版本 tag，可固定为指定 Release） |
| `MONGODB_PASSWORD` | MongoDB root 密码（**首次启动前修改，之后请勿随意变更**） |
| `REDIS_PASSWORD` | Redis 密码（**首次启动前修改，之后请勿随意变更**） |
| `INITIAL_ADMIN_USERNAME` | `admin`（首次管理员账号） |
| `INITIAL_ADMIN_PASSWORD` | `admin123`（**首次登录后请立即修改**） |
| `JWT_SECRET` / `CSRF_SECRET` | 留空则首次启动自动生成并持久化 |
| `TUSHARE_TOKEN` | Tushare Pro Token（也支持按市场分开填 `TUSHARE_CN_TOKEN` / `HK` / `US`，或在 Web UI 配置） |
| `FINNHUB_API_KEY` / `ALPHA_VANTAGE_API_KEY` | 可选，美股数据源凭据 |

#### 2. 启动与访问

```bash
docker compose --env-file data/.env up -d
```

- **访问地址**：`http://localhost:8080`
- **默认管理员**：`admin` / `admin123`（若未修改 `INITIAL_ADMIN_PASSWORD`）
- **首次必做**：
  1. 登录后进入 **系统设置 → 大模型** 配置你的 LLM Provider 与 API Key（无须修改代码或重启）；
  2. 进入 **数据中心** 配置数据源并执行首次数据同步，然后再发起股票分析。

#### 3. 常用运维命令

```bash
docker compose --env-file data/.env ps                             # 查看服务状态
docker compose --env-file data/.env logs -f backend                # 查看后端日志
docker compose --env-file data/.env down                           # 停止服务（保留 data/）
docker compose --env-file data/.env pull && docker compose --env-file data/.env up -d  # 升级镜像
```

#### 4. 备份与迁移

生产持久化数据全部位于根目录 `data/`（包含 `.env`、`mongodb/`、`redis/`、`runtime/`、`config/`）：
- 停止服务（`down`）后打包复制 `data/` + `docker-compose.yml` 到新机器，执行 `up -d` 即可恢复。
- 请勿在 MongoDB 运行期间直接复制 `data/mongodb/`。
- 完整迁移与故障排查见 [生产部署指南](./docs/deployment.md)。

---

### 方式二：生产部署（本地源码构建）

```bash
mkdir -p data
cp .env.example data/.env
docker compose -f docker-compose.build.yml --env-file data/.env up -d --build
```

修改 `pyproject.toml`、`docker/` 或前端依赖后重新执行 `--build`。

---

### 方式三：本地开发与测试

```bash
# 1. 启动开发全栈（后端热重载 + 前端 Vite HMR + MongoDB + Redis）
cp .env.example .env
docker compose -f docker-compose.dev.yml up --build -d

# 前端开发服务: http://localhost:3000
# 后端 API 文档: http://localhost:8000/docs
```

- 修改 `app/` 下 Python 代码或 `frontend/` 下前端代码均会自动热重载，无需重建镜像。
- 修改 `pyproject.toml`、`config/` 默认种子后需执行 `docker compose -f docker-compose.dev.yml up --build -d backend`。

**宿主机运行测试（仅使用 Miniconda，测试需连接真实容器化 MongoDB / Redis，禁止 Mock）**：

```bash
docker compose -f docker-compose.dev.yml up -d mongodb redis
conda create -n tradingagents python=3.12 -y
conda activate tradingagents
pip install -e .
python -m pytest tests/ -v --tb=short
```

---

## 📁 项目结构

```text
TradingAgents-CN/
├── app/
│   ├── main.py                  # FastAPI 应用入口与 lifespan 初始化
│   ├── core/                    # 配置、数据库、日志（setup_logging）、安全工具
│   ├── data/                    # 统一数据层（core/schema/sources/processor/storage/scheduler/sync/monitoring）
│   ├── engine/                  # 多智能体引擎
│   │   ├── agents/              # 分析师、辩手、交易员、风控与后处理
│   │   ├── orchestrator/        # Spec 工作流编排（registry/spec/compiler/executor/store/pipeline）
│   │   ├── prompts/             # 提示词模板
│   │   └── tools/               # 内置工具、数据源工具与 Skill 集成
│   ├── llm/                     # 原生双协议 LLM 运行时（Anthropic/OpenAI、compact、mcp、skills、events）
│   ├── routers/                 # REST / SSE / WebSocket 路由（auth/analysis/workflows/screening/verification...）
│   ├── services/                # 业务逻辑层（分析、选股、报告、验证、结算、知识库、工作流执行）
│   ├── models/                  # 数据模型
│   ├── middleware/              # 中间件
│   └── worker/                  # 独立分析任务 Worker 与调度装配
├── frontend/                    # Vue 3 + TypeScript + Element Plus + Vite 前端
│   └── src/views/               # Dashboard/Analysis/Screening/Verification/Settlement/Knowledge/Data/Settings...
├── config/                      # 默认配置、logging*.toml、pricing.json、seeds/、screening/、skills/
├── docker/                      # Dockerfile、entrypoint、前端内置 Nginx 配置
├── docs/                        # 部署、架构、工作流与设计文档（docs/images/ 存放 README 展示图）
├── scripts/                     # 维护脚本、全量测试脚本与 CLI 示例
├── tests/                       # 单元测试、集成测试与架构规范 lint 测试
├── docker-compose.yml           # 生产：预构建镜像
├── docker-compose.build.yml     # 生产：本地构建
├── docker-compose.dev.yml       # 开发：热更新
└── pyproject.toml               # Python 依赖与 Ruff / Import-Linter / Pytest 配置
```

---

## 📚 文档导航

| 文档 | 内容说明 |
|---|---|
| [生产部署指南](./docs/deployment.md) | 目录布局、环境变量、备份迁移、旧卷升级、反向代理与排障 |
| [智能体工作流程](./docs/智能体工作流程.md) | 多智能体阶段协作与职责说明 |
| [新增工作流开发指南](./docs/how-to-add-workflow.md) | 如何仅通过规格与注册表扩展自定义工作流 |
| [Skill 架构文档](./docs/skill-architecture.md) | Skill 技能包目录、规范、依赖安装与安全控制 |
| [全市场股票数据架构设计](./docs/全市场股票数据架构设计文档.md) | 数据域、标准 Schema、多源回退与消费边界 |
| [投资期限贯通](./docs/投资期限贯通.md) | 短/中/长线期限如何贯穿分析、结算与记分卡 |
| [核心设计文档目录](./docs/design/) | 数据层、分析边界、预测验证、知识学习、工作流引擎等模块契约 |
| [贡献指南](./CONTRIBUTING.md) | 开发环境、架构约束、测试规范与 PR 流程 |

---

## 💬 社区交流与贡献

- **在线演示**：[http://nas.aonas.cn:3000/dashboard](http://nas.aonas.cn:3000/dashboard)
- **Bug 反馈与功能建议**：[GitHub Issues](https://github.com/BG8CFB/TradingAgents-CN/issues)
- **经验交流与路线图讨论**：[GitHub Discussions](https://github.com/BG8CFB/TradingAgents-CN/discussions)
- **参与贡献**：请阅读 [CONTRIBUTING.md](./CONTRIBUTING.md)，欢迎提交 Bug 修复、数据源适配器、工作流模板、Skill 技能包与文档改进！
- **QQ 交流群**：

<div align="left">
  <img src="docs/BG8CFBQQ.jpg" alt="QQ交流群" width="180" />
</div>

---

## ❓ 常见问题（FAQ）

<details>
<summary><b>1. 为什么启动后分析报告提示“数据缺失”或“无行情”？</b></summary>
分析引擎默认只消费本地标准库，不会在分析时随意直连外部接口兜底。请先进入「数据中心」配置数据源凭据（如 Tushare Token），并执行对应市场的数据同步任务。
</details>

<details>
<summary><b>2. 如何接入 DeepSeek、通义千问或本地 Ollama / vLLM 模型？</b></summary>
在 Web UI「系统设置 → 大模型」中添加厂家（选择 `openai` 兼容或 `anthropic` 协议，填写 Base URL 与 API Key），再为「分析师」与「辩论推理」角色选择对应模型即可，无需修改源码。
</details>

<details>
<summary><b>3. 为什么 README 的演示站或某些功能需要登录？</b></summary>
公开演示站面向访客体验，可能设有体验权限或限流策略。若需完整管理大模型、数据源、MCP 与批量任务，建议通过 Docker Compose 在本地或私有服务器上自行部署。
</details>

<details>
<summary><b>4. 这个项目可以实盘自动下单吗？</b></summary>
不可以。本项目定位为开源投研辅助与多智能体研究平台，不接入实盘交易下单，所有结论仅供参考。
</details>

---

## 📄 许可证

本项目采用 **混合许可证**（详情请参阅根目录及子目录许可文件）：

- **Apache License 2.0** — 除 `app/` 与 `frontend/` 外的文件与目录（见 [LICENSE](./LICENSE)）
- **专有许可证** — `app/` 与 `frontend/` 目录条款见 [app/LICENSE](./app/LICENSE) 与 [frontend/LICENSE](./frontend/LICENSE)

---

## 🙏 致谢

本项目基于 [TradingAgents](https://github.com/TauricResearch/TradingAgents)（Tauric Research）开发，感谢原作者与社区贡献者的开源贡献。本仓库由 [BG8CFB](https://github.com/BG8CFB) 持续维护与迭代。

---

<div align="center">

**如果这个项目对您有帮助，欢迎点亮右上角 Star 支持！**

[返回顶部](#tradingagents-cn) · [English README](./README_EN.md)

</div>
