# AGENTS.md

This file provides guidance to Codex (Codex.ai/code) when working with code in this repository.

## Project Overview

**TradingAgents-CN** (`v1.4.0`) is a Chinese stock analysis platform using a multi-agent AI system built on a hand-written orchestrator (LangGraph/langchain fully removed). It consists of:

- **Backend API**: FastAPI (`app/`) — Web server, database management, real-time notifications
- **Frontend**: Vue 3 + Element Plus + Vite (`frontend/`) — Single SPA UI
- **Core Engine**: Multi-agent system (`app/engine/` + `app/llm/`) — 4-stage ordered analysis pipeline
- **Data Layer**: Multi-source stock data with MongoDB + Redis caching
- **Runtime**: `runtime/` holds `cache/`, `data/`, `logs/`, `results/` (created at startup)

## Environment & Execution Model

### Two Execution Modes

| Mode | Where to Run | Infrastructure | When to Use |
|------|-------------|----------------|-------------|
| **Development** | Docker containers | MongoDB, Redis in Docker Compose | Running the app, API development, feature work |
| **Testing** | Host machine (Miniconda) | Connect to Docker-hosted MongoDB/Redis | Running tests, debugging, CI |

### Development Mode (Container-First)

The project runs inside Docker containers during development. Database and Redis are always containerized.

```bash
# Start full dev environment (backend hot-reload + frontend HMR + MongoDB + Redis)
docker compose -f docker-compose.dev.yml up --build

# Start only infrastructure services (for testing or standalone scripts)
docker compose -f docker-compose.dev.yml up -d mongodb redis

# Access points:
#   Frontend (Vite HMR): http://localhost:3000
#   Backend API docs:    http://localhost:8000/docs
#   MongoDB:             localhost:27017
#   Redis:               localhost:6379
```

**Why containers?** The backend Docker image includes all Python dependencies pre-installed. Source code is volume-mounted for hot-reload (`./app:/app/app`). No need to manage Python environments on the host for development.

### Testing Mode (Host + Miniconda)

Tests run on the host machine inside a Miniconda conda environment. They connect to containerized MongoDB/Redis for real I/O.

```bash
# 1. Ensure infrastructure is running
docker compose -f docker-compose.dev.yml up -d mongodb redis

# 2. Activate conda environment
conda activate tradingagents

# 3. Run tests
python -m pytest tests/ -v --tb=short
```

**Environment Setup (Miniconda Only):**

```bash
# Create conda environment (do NOT use the base environment)
conda env create -f environment.yml       # or: conda create -n tradingagents python=3.12 -y
conda activate tradingagents

# Install project dependencies inside conda env
pip install -e .                          # pyproject.toml is the source of truth

# Optional extras
pip install -e ".[qianfan]"
pip install -e ".[dev]"

# Verify installation
python -c "import fastapi; print(f'fastapi={fastapi.__version__}')"

# Frontend dependencies (if working on frontend)
cd frontend && npm install
```

**Environment Rules**:
- **Miniconda only** — never use system Python, venv, or virtualenv
- All `pip install` commands run inside the activated conda environment
- Do not create `.venv/` or `venv/` directories — if found, delete them
- `uv.lock` is committed for reference; `uv sync` only within conda env if used

## Docker Reference

**Container Selection Rule**: 默认始终使用根目录 `docker-compose.dev.yml`（开发模式）。仅在用户明确要求"生产部署"时，才使用根目录两个生产文件之一。

| Compose File | Mode | Use When |
|--------------|------|----------|
| `docker-compose.dev.yml` | Development (backend reload, frontend HMR) | **默认** — 始终优先使用 |
| `docker-compose.yml` | Production（预构建镜像拉取） | 用户明确说"生产部署"，且无需本地构建；复制 `data/` + 本文件即可迁移，数据全部绑定到根目录 `data/` |
| `docker-compose.build.yml` | Production（本地源码构建） | 用户明确说"生产部署"且需从源码构建镜像；数据同样在根目录 `data/`，构建上下文为仓库根目录 |

生产两个文件共用项目名 `tradingagents-prod` 与 `data/{mongodb,redis,runtime,config}`，可切换但不可同时启动；生产配置位于 `data/.env`，命令必须在仓库根目录执行：`docker compose --env-file data/.env up -d`（预构建）或 `docker compose -f docker-compose.build.yml --env-file data/.env up -d --build`（本地构建）。前端镜像内置 Nginx 提供页面与 `/api` 代理，无独立 Nginx 容器。切换/迁移/备份说明见 `docs/deployment.md`。

### 开发模式热重载机制（重要）

`docker-compose.dev.yml` 只挂载源码并用开发专用卷保存运行状态：

- **`./app:/app/app`** — Python 源码卷挂载，修改后 uvicorn 自动检测并重启
- **`./frontend:/app/frontend`** — 前端源码挂载，Vite HMR 热更新
- **`dev_runtime`、`dev_config`、`dev_mongodb`、`dev_redis`、`dev_node_modules`** — 开发运行产物/配置/数据库/依赖卷，不写入生产 `data/`，也不在根目录生成 `runtime/`

**因此：修改 Python 代码后不需要重新构建容器镜像。** 只需要保存文件，uvicorn 会自动重载。只有在以下场景才需要重新构建：
- 修改了 `pyproject.toml` 中新增/删除了依赖包（首次 `--build` 时安装）
- 修改了 `Dockerfile.backend` 本身
- 第一次启动项目

```bash
# ── Development (DEFAULT) ──
# 首次启动或修改了依赖/Dockerfile（需要 --build）
docker compose -f docker-compose.dev.yml up --build -d

# 日常开发：修改 Python 代码后无需任何操作，uvicorn 自动重载
# 如果容器已在运行，直接保存文件即可

# 如果需要重启后端服务（不重新构建）
docker compose -f docker-compose.dev.yml restart backend

# ── Production (ONLY when user requests) ──
# 在仓库根目录执行（项目名 tradingagents-prod，数据绑定根目录 data/）
# 首次：mkdir -p data && cp .env.example data/.env
# 预构建镜像（推荐，复制 data/ + docker-compose.yml 即可迁移）
docker compose --env-file data/.env up -d
# 本地源码构建
docker compose -f docker-compose.build.yml --env-file data/.env up -d --build
# Access: http://localhost:8080（前端内置 Nginx 统一入口）| API: http://localhost:8080/api
# 切换前先对旧方式执行 down；停止服务不删除 data/

# ── Infrastructure Only (for testing) ──
docker compose -f docker-compose.dev.yml up -d mongodb redis
# Tear down when done
docker compose -f docker-compose.dev.yml down
```

## CLI / Programmatic Entry

`pyproject.toml` registers `tradingagents -> scripts.examples.run_analysis:main`. After `pip install -e .` (inside conda env), run `tradingagents` for a sample end-to-end analysis.

## Frontend Commands

```bash
cd frontend
npm run dev          # Vite dev server
npm run build        # vue-tsc type check + production build
npm run type-check   # vue-tsc --noEmit only
npm run lint         # ESLint with --fix
npm run format       # Prettier
```

## Testing Rules (Mandatory)

**All tests must be real — no mocks allowed. All tests run inside the Miniconda conda environment.**

1. **Real Database & Cache**: Tests needing MongoDB or Redis connect to containerized instances:
   ```bash
   docker compose -f docker-compose.dev.yml up -d mongodb redis
   # Wait for health checks, then run tests
   ```

2. **Conda Environment Only**: Test dependencies in `tradingagents` conda env. **venv is forbidden** — delete `.venv/` or `venv/` if found.

3. **No Mocking**: No `unittest.mock`, `pytest-mock`, `MagicMock`, `patch`, or any mock library. Tests must exercise real code paths with real data and real I/O.

4. **Logical Coherence**: Tests must form coherent end-to-end flows — setup → action → assertion → cleanup.

5. **Test Structure**: Integration tests in `tests/integration/`, unit tests in `tests/` by domain. Temporary verification scripts in `.ai_temp/tests/` (deleted after use, covered by `.gitignore`).

## Architecture Overview

### Legacy Code Layout

The historical `tradingagents/` package has been merged into `app/engine/`. All core agent logic lives under `app/engine/`. Any remaining `tradingagents` imports are compatibility shims — use `app.engine.*` for new code.

### Governance & 架构约束（2026-08 工具化重构）

架构约束不再使用 bash grep 钩子（误报/漏报、Windows 上失效），改为声明式工具，配置集中在 `pyproject.toml`：

| 约束 | 执行方式 |
|---|---|
| 禁止 import 已移除的 `config_manager` | ruff `TID251` banned-api（`pyproject.toml`） |
| routers 不得 import `app.data.storage` / `app.data.sources` | import-linter forbidden 契约（`lint-imports`） |
| routers 不得直接调用 MongoDB 方法（`find_one` 等） | `tests/lint/test_router_conventions.py`（pytest，跨平台） |
| `os.getenv()` 仅限配置层白名单模块 | `tests/lint/test_env_access_conventions.py`（pytest，跨平台） |
| Python 风格 | ruff + ruff-format（pre-commit） |

**os.getenv 白名单**（改动时须同步 `tests/lint/test_env_access_conventions.py`）：
`core/config.py`、`core/env.py`、`core/config_bridge.py`、`core/config_initializer.py`、`core/startup_validator.py`、`llm/config.py`、`worker/scheduler_setup.py`

路由命名约定（API prefix `/api/<domain>`、英文 Title-Case tags）同样由 `tests/lint/test_router_conventions.py` 强制。

### Multi-Agent Workflow (`app/engine/`)

Spec-compiled pipeline（2026-09 工作流通用化重构，no LangGraph）：

1. **Stage 1 — Analysts**: Vertical analysts (parallel batch, configurable concurrency). Library: `agent_specs` DB collection
2. **Stage 2 — Research Debate** (`app/engine/agents/stage_2/`): Bull/Bear fair debate (Bull first, alternating, equal turns)
3. **Stage 3 — Risk Management** (`app/engine/agents/stage_3/`): Risky→Safe→Neutral debate + judge
4. **Stage 4 — Trader** (`app/engine/agents/stage_4/`): Final trading decision

**Key entry point**: `TradingAgentsGraph.propagate(company_name, trade_date, progress_callback=None, task_id=None, event_sink=None)` in `app/engine/runtime.py`

### Workflow Orchestration (`app/engine/orchestrator/workflow/`)

编排走「spec → compile → execute」三段（设计文档 `docs/superpowers/specs/2026-09-14-workflow-generalization-design.md`）：

- **`spec.py`** — pydantic v2 工作流模型（NodeSpec / 三类 StageSpec / WorkflowSpec / CompileParams）
- **`store.py`** — `agent_specs` / `workflow_specs` 两 MongoDB 集合（运行时权威；进程缓存 TTL + 写后失效；集合整空才降级种子——防 tombstone 被种子复活）
- **`seeds.py` + `config/seeds/*.json`** — 种子数据（agents.json / workflows.json，YAML 已退役；JSON 仅初始注入用）
- **`seeder.py`** — lifespan/worker 启动注入：DB 空 → 插入；builtin + hash 变化 → 覆盖升级；非 builtin 不动；tombstone 不复活；首次迁移（旧 `config/agents/` YAML 存在时逐条比对入库，服务已部署环境）
- **`loader.py`** — 从 DB 读默认 spec（slug 定位 + sha256）
- **`validator.py`** / **`compiler.py`** — spec 校验（含种子↔registry 一致性锚点）；`compile_workflow(spec, params)` 纯函数产 `CompiledPlan`（plan.py）；`params_from_legacy_config` 单点承接旧 API 契约（phase2_enabled / phaseN_debate_rounds / analyst_concurrency → CompileParams）
- **`executor.py`** — 按 plan 遍历阶段执行（batch/debate/single 三类；节点重试/事件/计时、辩论公平轮次、黑板合并机制全部在此）

身份表：`orchestrator/registry.py`（9 内置节点静态段 + 分析师动态段；`clear_registry_cache()` 与 store 缓存联动失效）。编排入口：`orchestrator/pipeline.py` 的 `run_pipeline`（compile 后 `state["_plan_snapshot"]` 冻结执行计划快照，analysis_service 提取存任务文档 `workflow_snapshot` 字段）。等价保证：`tests/engine/workflow/test_golden_equivalence.py`（4 场景事件序列/state 形状/reports 键集五层断言）。`orchestrator/state.py` — plain-dict state（字段形状与 legacy AgentState 一致）。LLM calls go through `app/engine/orchestrator/llm_bridge.py` → `app/llm/`.

### MCP Architecture

- **`app/llm/mcp/`** — MCP tool **consumer** runtime (official `mcp` SDK: client, tool discovery, service). Connections initialized at app startup in `main.py` lifespan. The project only consumes external MCP servers configured in `config/mcp.json`; it is not an MCP server itself.
- **`app/engine/tools/mcp/`** — MCP management plane (config file utils, validator, health monitor, task manager) — no runtime connections.

### Skill Architecture

可分发能力包（SKILL.md + manifest + scripts），详见 `docs/skill-architecture.md`（扫描目录、依赖自动安装安全控制、与 builtin 工具集成、API/前端入口）。

### Data Layer (`app/data/`)

Unified multi-market platform with automatic fallback, circuit breaking, and scheduled sync. Key sub-directories:

- **`core/`** — `DataInterface` singleton facade, data reader, refresh service, domain/market utilities, registries
- **`schema/`** — `MarketType`, per-entity schemas (basic_info, daily_quotes, financial_data), market-specific fields (cn/hk/us)
- **`sources/`** — Provider + Adapter pattern, organized by market (`cn/`, `hk/`, `us/`) with `base/` for shared abstractions
- **`processor/`** — Fallback router, circuit breaker (closed → open → half-open), rate limiter, retry policy, normalizer, validator, post-processors
- **`storage/`** — MongoDB (`mongo/`), Redis (`redis/`), in-memory TTL cache
- **`scheduler/`** — APScheduler-based sync engine with per-market jobs
- **`monitoring/`** — Source health, completeness, reconciliation, alerts
- **`config/`** — YAML defaults for markets, capabilities, priorities, freshness

**Architectural Rules**:
- Consumers MUST use `DataInterface.get_instance()` — no direct `app.data.sources` or `app.data.storage` imports from outside `app/data/`
- Routers MUST NOT call MongoDB directly — use `DataInterface` or service layer
- All new code uses `symbol` (not `code`) and `data_source` (not `source`)
- Per-market collections: A-share uses base names; HK/US use `_hk`/`_us` suffixes

```python
from app.data.core.interface import DataInterface

di = DataInterface.get_instance()
result = await di.read("CN", "daily_quotes", symbol="000001",
                       start_date="2024-01-01", end_date="2024-12-31")
```

**Development Roadmap (Data Layer)** — 源标准化入库、统一消费：

任何数据源接入时只需编写它自己的 Provider/Adapter，把数据规范化成数据库的标准 schema 入库；项目所有消费方（agent 工具、路由、服务）只通过 `DataInterface` 读取标准库，不感知具体数据源的存在。接入新源是纯增量工作（只加 adapter），消费方零改动；多源回退、熔断、限流全部收敛在 `app/data/` 内部。

具体约束：
- 消费层禁止"查库不到就直连数据源 API 兜底"。正确路径是 `di.read()` → 触发 `di.refresh()` 补数 → 再读，降级逻辑留在数据层内部
- 标准 schema 必须使用中立字段（`symbol` / `trade_date` 等），不得携带任何单一数据源的方言（如 tushare 的 `ts_code` 作为必填校验字段）
- 同一 domain 不同源入库的数据形状与主键语义必须一致（主键在 domain 级显式声明，不靠采样记录猜测）
- 数据源连接层（如 Tushare 上游地址覆写）必须由环境变量/settings 开关控制且默认关闭，不得无条件生效

### Backend API (`app/`)

- `main.py` — App entry, lifespan, APScheduler
- `routers/` — API handlers (auth, analysis, config, MCP, tools); sub-dirs `config/` and `sync/` for per-domain/market routes. Every router: `prefix="/api/<domain>"`, English Title-Case `tags=[]`, no direct MongoDB calls
- `services/` — Business logic (analysis, screening)
- `models/` — MongoDB models (Motor async driver)
- `core/` — Config, database, logging, config bridge
- `worker/` — 应用层任务装配：`scheduler_setup.py`（调度编排组装点）+ `analysis_worker.py`（分析任务进程）。数据同步生产已归位 `app/data/sync/`
- `middleware/` — Request/response middleware

### LLM Integration (`app/llm/`)

Dual-protocol direct SDK layer (Anthropic Messages + OpenAI-compatible), no langchain:

- `providers.py` — DB model configs (with `protocol` field) → clients; `.env` fallback; `get_engine_clients()` returns `{"analyst", "debate"}`
- `runner.py` — conversation loop with max_turns loop protection, layered context compaction, user-message injection between turns, event stream
- `retry.py` — withRetry (exponential backoff, rate-limit fallback)
- `events.py` — EventSink (realtime WS `agent_event` + Mongo `analysis_events` persistence, replay via `GET /api/analysis/tasks/{id}/events`)
- `message_queue.py` — per-agent user message queues (WS uplink `{"type":"user_message"}`, injected as `<system-reminder>` between turns; only running agents accept messages)
- `mcp/` — official `mcp` SDK client + tool discovery (`config/mcp.json` management plane stays in `app/engine/tools/mcp/`)
- `skills/`, `tools/` — SkillStore progressive disclosure + ToolDef adapters

Config loaded dynamically from database at runtime (`config_service`), `.env` as fallback.

## Configuration

### Environment Variables (`.env`)

Required:
- `MONGODB_HOST`, `MONGODB_PORT`, `MONGODB_USERNAME`, `MONGODB_PASSWORD`
- `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`
- `JWT_SECRET`, `CSRF_SECRET`

Optional (AI features):
- AI model configs (provider / model / API key / parameters) are managed in the database via the Web UI ("Settings → LLM"); the engine reads them from `system_configs.llm_configs` + `llm_providers` at runtime (`app/llm/providers.py`)
- `.env` only holds `ARK_API_KEY` / `ARK_BASE_URL` etc. as fallback when a model config carries no key (see `app/llm/config.py`)
- `TUSHARE_TOKEN` (stock data source)

### Runtime Configuration (`config/`)

- `seeds/agents.json` — 智能体库种子（9 内置节点 + phase1-3 智能体；仅初始注入，运行时权威在 DB `agent_specs` 集合）
- `seeds/workflows.json` — 工作流种子（default-4stage；运行时权威在 DB `workflow_specs` 集合）
- `models.json` — LLM model definitions
- `mcp.json` — MCP server configuration
- `logging.toml` / `logging_docker.toml` — Local vs container logging profiles
- `defaults/`, `skills/` — Bundled default configs and skill definitions

Note: Several `.json` files are auto-generated and may contain sensitive stats — do not commit them. 旧 `config/agents/*.yaml` 已退役（2026-09，DB 化）——修改智能体走 Web UI 或 `agent_specs` 集合，不要新建 YAML。

## Key Patterns

### Logging 规范（2026-08 标准化，强制）

- **唯一初始化点**：`app/core/logging_config.setup_logging()`，只在进程入口调用（`app/__main__.py`、`app/main.py` lifespan、`app/worker/analysis_worker.py` main）。业务代码禁止调用任何 setup_logging / basicConfig / 重配 root handler。旧的 `app/utils/logging_manager.py` / `logging_init.py` 已删除，禁止复活。
- **统一获取方式**：所有模块 `logger = logging.getLogger(__name__)`。禁止 print、禁止硬编码 logger 名（如 "webapi"）。web 层日志由 dictConfig 的 `app.routers` / `app.middleware` logger 路由到 webapi.log。
- **分级契约**：ERROR=需人介入的故障，必带 `exc_info=True`（禁止 `traceback.format_exc()` 单独打一条）；WARNING=可自愈需关注（熔断/降级/重试）；INFO=一个业务动作一条（事件级汇总）；DEBUG=逐条目过程细节。循环体内逐条目输出一律 DEBUG。
- **降噪**：大对象（LLM 入参/响应、DataFrame）打日志必须截断（~500 字符）；第三方库级别由 `config/logging.toml` `[logging.loggers]` 段统一控制（httpx/apscheduler/motor/pymongo 等压 WARNING）。
- **落盘**：error.log 只收 ERROR+；WARNING 属日常运行日志。worker 进程必须走 `setup_logging()` 使 worker.log 落盘。

### Adding a New Analyst Agent

1. Add an entry to the `agent_specs` DB collection (via Web UI 智能体管理, or `store.replace_phase_agent_specs` in tests) with `slug` / `name` / `roleDefinition` / `data_tools`; builtin seeds live in `config/seeds/agents.json`.
2. Implement tool under `app/engine/tools/` if needed.
3. Auto-picked up by `DynamicAnalystFactory` — no Python registration required.

### Data Source Fallback

Automatic degradation when a source fails: user-configured priority (default Tushare → AKShare → BaoStock for A-shares).

### Running Analysis Programmatically

```python
from app.engine.runtime import TradingAgentsGraph
from app.engine.agents.analysts.dynamic_analyst import DynamicAnalystFactory

selected_analysts = [a.get("slug") for a in DynamicAnalystFactory.get_all_agents() if a.get("slug")]
ta = TradingAgentsGraph(selected_analysts=selected_analysts, debug=True)
_, decision = ta.propagate("000001", "2024-12-31")
```

## Important Notes

- `app/` and `frontend/` are proprietary license; other code is Apache 2.0
- Analysis requires data sync first — sync stock data via web UI or API before running analysis
- Python deps: Miniconda + `pyproject.toml`; `uv.lock` for reference
- Frontend: Vue 3 + Element Plus + Pinia + Vue Router 4, built with Vite
- Real-time updates: SSE, WebSocket, Redis PubSub (`app/routers/sse.py`, `app/routers/websocket_notifications.py`)

## 项目经验

- 坑：单股/批量分析放开全部阶段开关后，旧版 `workflow_stage_toggles:` 记忆里只存了 optional 阶段且默认关闭，沿用旧键会让原本固定阶段恢复为关闭 ｜ 根因：阶段记忆结构从 optional 阶段扩到全部阶段、默认值从「关闭」改为「启用」 ｜ 做法：记忆键升级为 `workflow_stage_toggles:v2:`；`StageSwitches` 对 parallel_batch 分析师阶段禁用单独开关（由所选分析师决定），其他阶段均可开关，全部关闭时编译器报「至少需要启用一个阶段」；缺失输入契约只作为 warning，不阻断提交 ｜ 验证：`tests/engine/workflow/test_stage_selection.py` 5 passed、`tests/routers/test_workflows_api.py` 41 passed、浏览器关闭交易员/风险辩论/总结后计划为 2 组 7 单元 ｜ 2026-12-17
- 坑：`gh pr list --json` 同时取 `comments` / `reviews` / `commits` 等连接型字段，PR 数一多就报 `requesting up to 1,000,000 possible nodes which exceeds the maximum limit of 500,000` ｜ 根因：gh 按每个连接 `first: 100` 相乘预估节点数，`--limit` 越大越容易超 GraphQL 上限 ｜ 做法：列表只取标量字段（`number` / `state` / `mergeable` / `mergeStateStatus` / `additions` / `deletions` / `changedFiles`）；评论数用 `gh api --paginate "repos/<owner>/<repo>/issues?state=all&per_page=100"`，review 与 commit 数用 `gh api graphql` 取各连接的 `totalCount` ｜ 验证：`gh pr list --state all --limit 300 --json number,comments,reviews,commits` 报上述错误，`--limit 5` 同字段正常返回 ｜ 2026-12-03
- 坑：`gh pr checks` 与 `gh pr list --json statusCheckRollup` 对 PR 显示「无检查」，容易误判成没触发 CI ｜ 根因：fork PR 触发的 `Test` 运行一个 job 都没执行（`actions/runs/<id>/jobs` 的 `total_count` 为 0，head 提交的 check suite 为 `failure` 且 0 个 check-run），未启动的原因未查明 ｜ 做法：看 CI 以 `gh run list --event pull_request --limit 100 --json headBranch,conclusion,createdAt,updatedAt` 为准，再用 `gh api repos/<owner>/<repo>/actions/runs/<id>/jobs` 看 `total_count`；`conclusion=failure` 且 `total_count=0` 代表运行从未启动，不能当作代码测试失败 ｜ 验证：PR #41 的运行 `total_count=0`，tag `v1.4.0` 的成功运行 `total_count=6` ｜ 2026-12-03
- 坑：Claude Code 的 Bash 工具里命令中的 `\\` 进 shell 前被折成单个 `\`，jq 正则写 `gsub("\\s+"; " ")` 会报 `invalid escape sequence "\s" in string literal` ｜ 根因：命令字符串被多解一层转义 ｜ 做法：`--jq` 里不写反斜杠转义，合并空白用 `explode | map(if . < 32 then 32 else . end) | implode | gsub(" +"; " ")`，分隔交给 `@tsv` ｜ 验证：在该工具里 `printf '%s\n' 'a\\b'` 输出 `a\b` ｜ 2026-12-03
- 坑：工具层写成 `async def` 并直接 `await DataInterface.get_instance().read(...)`，在 Web 分析流程里取不到数（`DataUnavailableError`，底层是 Task attached to a different loop）｜ 根因：分析流水线跑在工作线程的独立事件循环里（`propagate_sync` 用 `asyncio.run`），而 Motor 客户端绑定在 Web 主循环上 ｜ 做法：工具保持同步函数，经 `read_with_refresh`（内部 `run_async` 桥回主循环）读数据层；预加载与 LLM 工具执行路径虽然支持协程函数，但不能借此绕开这座桥 ｜ 验证：在主循环上 `init_database()` 并 `set_main_loop()` 后，于工作线程的 `asyncio.run` 里原生 `await` 读取 `CN/basic_info` 报错，同一上下文里 `read_with_refresh("CN", "basic_info", symbol="000001")` 正常返回 ｜ 2026-12-04
- 坑：外部 PR 在 GitHub 上显示可合并，单独落地却在运行时出错 ｜ 根因：配套 PR 之间有隐式依赖，`mergeable` 只看文本冲突（实例：修 tool 消息顺序的那个 PR 引用了只有另一个 PR 才定义的 `ThinkingBlock`，单独合入 ruff 报 F821）｜ 做法：先在本地集成分支上按落地顺序合一遍，跑 ruff、lint-imports 与全量测试，全绿后再按同一顺序落远端；落地后比对 `git rev-parse origin/main^{tree}` 与集成分支的 tree ｜ 验证：两个 tree 值相同，即远端内容与测过的一致 ｜ 2026-12-04
- 坑：Claude Code 子代理的 worktree 隔离在本仓库不可用，报 `Refusing to use e:\Code\... as an isolation worktree`，并在 `.claude/worktrees/` 留下锁定的 `agent-*` 工作树 ｜ 根因：本机盘符大小写（`e:` 与 `E:`）不一致，路径比对失败 ｜ 做法：需要隔离检出时手工 `git worktree add --detach .ai_temp/<目录> origin/main`，用完 `git worktree remove`；残留的 `agent-*` 先 `git worktree unlock` 再 `git worktree remove --force` ｜ 验证：`git worktree list` 里不应出现 `agent-*` ｜ 2026-12-04
- 坑：`conda run -n tradingagents python -c "<多行代码>"` 报 `An unexpected error has occurred. Conda has prepared the above report` ｜ 根因：未查明（多行代码经 shell 传递后损坏）｜ 做法：把代码写进 `.ai_temp/` 下的脚本文件，再 `conda run -n tradingagents python <脚本>` ｜ 验证：同一段代码，`-c` 方式失败、脚本方式正常输出 ｜ 2026-12-04
- 坑：`conda run -n tradingagents python <脚本> "docs/<中文名>.md"` 报与上一条相同的 `An unexpected error has occurred. Conda has prepared the above report`，报告正文是 `UnicodeEncodeError: 'gbk' codec can't encode character '\ufffd'`，命令回显里的中文路径已是乱码，脚本本身没有执行 ｜ 根因：这是推断——Windows 控制台是 GBK 编码，中文参数经 `conda run` 转给子进程时损坏，子进程报错后 conda 回显含 U+FFFD 的输出时再次编码失败 ｜ 做法：参数或输出含中文时不经 `conda run`，直接调用 conda 环境目录里的 `python.exe`（`conda env list` 中 tradingagents 那一行对应的目录，`<环境目录>/python.exe <脚本>`），路径写进脚本，输出只用 ASCII；纯 ASCII 的参数和输出用 `conda run` 正常（本次只验证了纯标准库脚本）｜ 验证：同一个校验脚本，用 `conda run` 带中文路径参数运行 exit=1 且报上述错误，改为写死路径后用环境内的 `python.exe` 直接运行 exit=0 ｜ 2026-12-04
- 坑：在 main 上手动触发 CI（`Test` 工作流）会失败，容易误判成新改动引入的回归：Unit Tests 被 15 分钟超时取消，Integration Tests 固定 6 个失败（普通 push 到 main 按设计不触发 CI，所以平时看不到）｜ 根因：Unit Tests 是无数据库的 job，却包含真实访问外部数据源的用例（如 `tests/data/contract/test_auto_refresh.py` 会依次访问 AKShare / BaoStock，BaoStock 登出在境外 runner 上偶发卡死数分钟，原因未查明）和需要 MongoDB 的用例（进度里成片的 `E`），15 分钟跑不完；Integration 的 6 个失败是 `test_settlement_benchmark.py` 的 5 个（基准标的解析为 None，原因未查明）加 `test_install_runtime_tool_uv_idempotent`（CI 用 `uv venv` 建的环境里没有 pip）｜ 做法：判断「是不是回归」不看 CI 红不红，拿合并前的提交 `gh workflow run ci.yml --ref <临时分支>` 跑一次做对照，比对失败用例集合；Unit 被取消时比对里程碑行（同一个测试文件到达时已用的时间和百分比），不只看最终百分比；对照用的临时分支用完即删 ｜ 验证：74392aa1 与 7bfc88bd 的 Integration 失败用例相同；Unit 在 74392aa1 上到 63% 被取消，7bfc88bd 重跑同样到 63%，`test_auto_refresh.py` 分别用时 43 秒和 39 秒 ｜ 2026-12-04
- 坑：把外部 PR 里不认识的依赖名当成笔误改掉（实例：`app/llm/mcp/client.py` 的 `import httpx2` 被改成 `httpx`），改完本机测试全过，实际在目标版本上改错了 ｜ 根因：只凭本机环境（mcp 1.27.1，依赖 httpx）下结论，没查目标版本的依赖声明——mcp 2.x 声明的是 `Requires-Dist: httpx2>=…`，传输层要的是 `httpx2.AsyncClient`，异常体系也与 httpx 不相通 ｜ 做法：改掉任何不认识的 import 之前，先看该依赖目标版本的元数据（`pip show <包>` 或 wheel 的 `*.dist-info/METADATA` 里的 Requires-Dist），再在目标版本环境里验证；本机 conda 的 mcp（1.27.1）与 pyproject（`>=2.0.0`）不是同一个大版本，涉及 MCP 的结论必须两边都看 ｜ 验证：mcp 2.2.0 / 2.3.0 的 METADATA 含 `Requires-Dist: httpx2>=2.5.0` / `>=2.10.0`，`mcp/client/streamable_http.py` 的签名是 `http_client: httpx2.AsyncClient | None` ｜ 2026-12-04
- 坑：「事务 + 无事务回退」双路径的代码在本机测试全绿，但事务路径一次都没执行过 ｜ 根因：本机 MongoDB 是单机版（`hello` 返回的 `setName` 为空），多文档事务到第一次写入才报错，空事务不报错 ｜ 做法：涉及事务路径的改动要在副本集环境另测，交付里写明「事务路径未在本机执行」；探针必须在事务里真正写一行 ｜ 验证：宿主机脚本 `init_database()` 后在 `start_transaction()` 里对临时库 `insert_one`，报 `OperationFailure: Transaction numbers are only allowed on a replica set member or mongos` ｜ 2026-12-04
- 坑：同时派 4 个子代理会触发账户限流，其中 3 个以 429 中断；子代理模型的 5 小时用量用满后，所有子代理立即失败（报错里有重置时间） ｜ 根因：账户级限流与用量上限，原地重试无效 ｜ 做法：并发不超过 2 个；被中断的子代理产出未经验证，先按文件修改时间筛出它改过的文件逐一核对，再接着做，不要在此之前重派同一个任务 ｜ 验证：4 个评审同时启动时 3 个以 `429` 结束，改为 2 个并发后正常；用量上限的报错为 `[1308] 已达到 5 小时的使用上限…重置` ｜ 2026-12-04
- 坑：子代理清理临时目录时可能删掉不属于它的文件（实例：上两轮的评审报告被一并删除） ｜ 根因：临时产物都堆在同一个目录下，派单里「清理你的目录」边界不清 ｜ 做法：每个子代理一个独立子目录并写死在派单里，同时声明顶层与其它目录不是它的；被删的报告可以从子代理转录里找回 ｜ 验证：被删的两份报告从转录找回；此后按目录隔离的子代理没有再误删 ｜ 2026-12-04
- 坑：多组测试并行时共用一个测试库会互相污染，日历类用例随机失败（回看窗口里残留别的用例种下的合成开市日） ｜ 根因：结算等用例会往测试库补种合成交易日且不清理，而回退路由按最近 30 天的日历回看 ｜ 做法：每组用独立的 `MONGODB_DATABASE=tradingagents_test_<组>` 与 `REDIS_DB=<n>`；需要「日历全关」的用例把整个回看窗口（31 天）都种成休市 ｜ 验证：共用库时 `test_falls_back_to_db_dates_when_calendar_closed` 失败，改种 31 天后通过 ｜ 2026-12-04
- 坑：子代理的只读评审把「读代码推定」和「已执行验证」混在一张清单里，照单改会改错（实例：评审称某落库路径把 `user_id` 存成 ObjectId，实跑发现模型 `dict()` 已序列化成字符串） ｜ 根因：每条的置信度标注不显眼，验收时容易只看结论 ｜ 做法：改之前先按置信度分类；「读代码推定」的条目先写一个应当失败的测试去复现，复现不了就不改，改成钉住现状的回归测试 ｜ 验证：为该条写的测试第二句断言失败（字符串过滤查到了文档），据此撤销了改动 ｜ 2026-12-04
- 坑：按曲线形状判断复权因子是否混存（「真实除权只让累计因子单调步进」），把真实数据报成了脏数据（实例：600381 被修复脚本的后置校验告警）｜ 根因：数据源在破产重整、缩股时会把整段累计因子按比例下移——600381 在 2014 年乘以 0.124，东方财富降到 1.0175、BaoStock 降到 0.893 ｜ 做法：混存只按来源与口径两项精确判定；累计因子只要求为正，不拿 1 当下界；判定规则拿不准时先从数据源重取一遍与库内逐日比对 ｜ 验证：`FallbackRouter.get_instance().fetch("CN", "adj_factors", "600381", "1970-01-01", "2099-12-31", preferred_sources=["akshare"])` 取回的序列在 2014 年同样整体下移，与库内 9 行逐日一致 ｜ 2026-12-04
- 坑：用「除权日昨收有没有缺口」判断日线是否被复权，既会误报也会漏报（实例：000004 被误报——因子第 4 位小数的舍入抖动、0.22% 的现金分红、股权分置改革期间交易所不除权；000017、000020 被漏报——除权日落在停牌期间，当天没有行情行）｜ 根因：把「因子任何变化都是除权、交易所一定除权、除权日一定有行情行」当成了前提 ｜ 做法：阶跃按相对幅度（≥ 0.5%）判定；2005-06 至 2008-12 当天的无缺口不算证据；除权日当天没有行情行时看停牌前后第一个交易日，仍判断不了就取数据源的不复权价与除权日之前的收盘价比对 ｜ 验证：`tests/scripts/test_repair_data_consistency.py` 里 609301 至 609325 开头的用例；开发库终检 `python scripts/repair_data_consistency.py` 四类候选为 0 ｜ 2026-12-04
- 坑：测试全绿、两路只读评审也没发现，新写的读取路径却在开发库上对一部分股票静默走了降级分支（实例：复权价读取对 17 只有日线的股票返回的是不复权价——因子读取失败被降级成 1.0）｜ 根因：开发库里同一标的的行 `updated_at` 有 ISO 字符串（`CommonFields.to_db_doc` 写入）与 datetime 对象（早期写入路径留下）两种形态，`Reader.check_freshness` 跨行取最大值时类型不可比抛 `TypeError`，被包成 `DataUnavailableError`；测试库的行都是同一路径刚写入的，类型一致，复现不了 ｜ 做法：写「读取失败 → 默认值」的降级分支前，先确认被吞掉的错误会以什么形式表现（算错的数比报错更难发现）；数据层新增读取路径交付前在开发库跑一次只读探针（`.ai_temp/` 下脚本 + `init_database()`），逐只比较返回行数；跨行比较时间先归一类型 ｜ 验证：`db.stock_adj_factors.aggregate([{$group:{_id:{$type:"$updated_at"},n:{$sum:1}}}])` 返回 string 与 date 两组（373,936 行 / 65,248 行），19 只股票两种都有；`tests/data/test_data_freshness.py` 的两个混合类型用例在修复前以 `'>' not supported between instances of 'datetime.datetime' and 'str'` 失败 ｜ 2026-12-05
- 坑：清理种子提示词里没有依据的统计数字，改了评审点名的几处就以为清完了（实例：短线资金分析师提示词还剩「未来10日上涨概率68%」「5日平均超额收益+2.1%」等九处概率 / 收益 / 回撤断言，外加一节描述「做过的回测」的内容，与同一份提示词里的「无回测支撑不得编造数值」互相矛盾）｜ 根因：按点名条目逐条改，没有按模式扫整份提示词；`validate_analyst_prompt` 只查代码块里的输出模板，正文不管 ｜ 做法：清理这类数字时按正则扫全部智能体的 `roleDefinition`（概率加百分比、平均 / 超额收益与回撤、三位数以上的样本量、胜率、可信度增减、置信区间）；评分加减分和信号阈值是分析规则，可以留，概率、收益、回撤、样本量必须删或改成「须有真实回测支撑」 ｜ 验证：修改后扫描全部种子只剩 3 处命中，逐一确认不是统计断言（财经新闻分析师的可信度分级规则、短线资金分析师引用的 95% 置信区间、多头研究员对表述方式的要求） ｜ 2026-12-05
- 坑：本机跑全量单测在 65% 处被 300 秒超时终止，栈转储里主线程卡在事件循环关闭（`shutdown_default_executor`），另有一个线程卡在 `ssl.do_handshake`，容易被当成代码死锁 ｜ 根因：`tests/engine/workflow/test_golden_equivalence.py` 经预加载真实调用数据源（BaoStock 登录、AKShare 股票列表），`build_tool_data` 用 `to_thread` 派发、30 秒后放弃等待，但卡在外网 TLS 握手上的线程回不来，夹具收尾关闭事件循环时无限等它；该文件与 main 一致，不是新改动引入 ｜ 做法：先看栈转储里有没有应用帧卡在网络上，是外网问题就重跑（该文件单独跑正常约 3 分钟）；要定位是哪条用例在联网，用一次性 pytest 插件把 `akshare` 的入口函数换成打印 `PYTEST_CURRENT_TEST` 后抛错（插件放 `.ai_temp/`，不进仓库）｜ 验证：带该插件的运行打印 `REAL_NETWORK_CALL stock_info_a_code_name during tests/engine/workflow/test_golden_equivalence.py::TestGoldenEquivalence::test_scenario_matches_baseline[g1_full]`；不带插件单独跑该文件 7 passed in 189.45s ｜ 2026-12-05
- 坑：改了 `config/seeds/*.json` 或在容器内复制到 `/app/config/seeds` 后重启后端，种子变更不生效（DB `seed_hash` 不升级） ｜ 根因：`docker/docker-entrypoint.sh` 以 root 启动时每次都用镜像内 `/app/config.default/seeds/` 覆盖 `/app/config/seeds/` ｜ 做法：开发环境更新种子须同时 `docker cp config/seeds/<file> tradingagents-dev-backend:/app/config.default/seeds/` 再重启（生产靠重建镜像）；测试用 `AGENT_CONFIG_DIR` 指向独立目录并同步种子；容器内 `tests/` 不是挂载目录，改测试后先 `docker cp tests/. tradingagents-dev-backend:/app/tests/` ｜ 验证：只改 `/app/config/seeds/agents.json` 重启后 seeder 日志 `kept: 14, upgraded: 0` 且 DB 仍为旧文案；同步 `config.default/seeds` 后重启 `upgraded: 1` 且 DB 出现新文案 ｜ 2026-12-17
- 坑：后端容器重建后真实 LLM 调用超时；验证任务未指定模型时 401 报未配置的默认模型 ｜ 根因：容器 DNS 把 `nas.aonas.cn` 解析到被 NAS 防火墙拦截的 `192.168.5.100`，而非宿主桥接网关；`AnalysisParameters` 默认 `qwen-turbo/qwen-max` 为未配置模型 ｜ 做法：容器内 `/etc/hosts` 追加 `<当前桥接网关> nas.aonas.cn`（`docker inspect` 查 Gateway，本次 172.23.0.1；dev 组合已加 `extra_hosts: nas.aonas.cn:172.23.0.1`，子网/网关变化时同步改）；分析任务若卡在 15% 且日志反复 `LLMError Connection error`，先查该解析；验证任务已在 `VerificationService._resolve_default_models` 从引擎解析默认模型 ｜ 验证：加 hosts 前 LLM probe 超时；加后 `claude`/引擎 chat 返回 OK；新验证任务 parameters 中 `analyst_model=Qwen4-35B-A3B` ｜ 2026-12-17
- 坑：深色主题下选中卡片、Alert、Tag、侧栏激活项文字几乎不可见，用户反馈「完全看不清楚字」 ｜ 根因：`frontend/src/styles/theme.scss` 的 `html.dark` 把 Element Plus `--el-color-*-light-9..3` 设为浅色值，页面/Element 组件把 light-9 当浅底使用，浅色文字叠上去对比度低至 1.0–2.5；叠加多处硬编码 `#64748b/#6b7280/#374151` 与金色渐变配白字（表头 2.2） ｜ 做法：深色 light-3..9 按基色与暗底混色（light-9 接近暗底的有色 tint），统一 `--app-card-header-bg/color`、`--app-on-gold`、`--app-primary-button-bg` 等令牌并用语义变量替换硬编码色；主题切换写 localStorage 且同步服务端 `ui_theme`；每组页面改动后用 Chromium + playwright-core 在前端容器实测可见文本节点对比度（背景取最近非透明层）与截图并排比对，浅/深主题均须 ≥4.5 ｜ 验证：`node /tmp/ta_ui_contrast_audit.cjs`（容器内）28 路由×2 主题浅色违规 549→0、深色 215→0；服务器容器内 `npm run type-check && npm run lint && npm run build` 均 exit 0 ｜ 2026-12-17
- 坑：东方财富 push2 行情接口临时限流（`stock_board_concept_name_em`、`stock_board_concept_cons_em`、`stock_zh_a_spot_em` 等），错误文案提示「首次约 5 分钟恢复，反复触发后可能 40 分钟以上」；限流期间继续重试会延长封禁 ｜ 根因：同出口 IP 短时间请求过多触发东财风控 ｜ 做法：遇到该文案立即停止该源的所有请求并等待 40 分钟以上再试，先跑不依赖推送行情接口的域/任务；需要数据源健康/域状态时避免用失败重试刷屏 ｜ 验证：`CNConceptsJob` 首次 150 秒超时失败，间隔 32 分钟后单次 `fetch_concept_list()` 仍报同一限流；成功拉取过 `CNTradingSuspensionsJob`(6)、`CNEarningsForecastJob`(13932)、`CNAnnouncementsJob`(909)、`CNDividendJob`(9234)、`CNSectorQuotesJob`(576) ｜ 2026-12-17
- 坑：`docker exec <容器> python - <<'EOF'` 执行无输出 ｜ 根因：未加 `-i`，heredoc 没传到容器 stdin，python 立即正常退出 ｜ 做法：所有经 stdin 的探测/脚本用 `docker exec -i [env...] <容器> python - <<'EOF'`；脚本较长时先写宿主机 /tmp 再 `docker cp` 到容器执行 ｜ 验证：同一段读库探针加 `-i` 后输出 `SUMMARY {...}`，不加时无任何输出 ｜ 2026-12-17
