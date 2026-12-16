# AI 进度追踪（任务目标：全项目重构、进化与完善）

> 起始：2026-12-17。规则来源：`docs/任务目标.md`（指挥官模式 + 全权模式）。
> 本文件是追踪矩阵与决策记录的唯一事实源；每完成一步更新状态并登记 commit。

## 1. 基线（2026-12-17）

| 项 | 结果 |
|---|---|
| 分支 | `main` @ `8effc3ee`，领先/同步 `origin/main` |
| 工作区 | `M docker-compose.dev.yml`（非本任务改动，保留不动）；`?? docs/任务目标.md`、`?? docs/真人投研团队参考.md`（用户提供文档，纳入提交） |
| 运行环境 | NAS Docker 开发栈：`tradingagents-dev-{backend,frontend,mongodb,redis}` 均 Up；无宿主机 conda/pytest；测试通过 `docker exec tradingagents-dev-backend` 运行（容器内补装 pytest 9.2.0 / pytest-asyncio / pytest-timeout / import-linter 2.17，`pyproject.toml` 与 `tests/` 已复制进容器 `/app`） |
| `ruff check app/ tests/ scripts/` | 通过（All checks passed） |
| `lint-imports` | 2 contracts kept, 0 broken（Analyzed 556 files, 1740 dependencies） |
| `pytest tests/lint` | 11 passed |
| 前端 `npm run type-check` | 通过（无输出错误） |
| 前端 `npm run lint` | 通过 |
| 单元测试基线 | 待填（后台运行中，使用独立库 `tradingagents_test` + `REDIS_DB=15`，不写开发库） |

### 关于「股票预测机」

仓库内与 `/vol1/1000/System/DockerYml` 工作区未发现独立的「股票预测机」项目；`预测机` 一词只出现在 `docs/任务目标.md`。裁定：用户所指即本项目内的分析/预测流程（`app/engine/` 分析管线）与 `app/services/settlement_service.py` 的决策结算记分卡（方向四的雏形）。

## 2. 追踪矩阵

状态：`TODO` 未开始 / `WIP` 进行中 / `BLOCKED` 受阻 / `DONE` 已验收。

| 方向 | 任务 | 子任务 | 负责 | 产物 | 验收方式 | 状态 | commit |
|---|---|---|---|---|---|---|---|
| 方向一 | 数据层与更新机制审计 | 盘点现状与缺口 | audit-data-kb 子代理 | `docs/research/2026-12-17-audit-data-kb.md` | 报告存在且逐条带证据 | WIP | - |
| 方向五 | 学习进化与知识库审计 | 同上 | audit-data-kb 子代理 | 同上 | 同上 | WIP | - |
| 方向二/三/四/六/七 | 引擎、回测、工作流、筛选、界面审计 | 盘点现状与缺口 | audit-engine-ui 子代理 | `docs/research/2026-12-17-audit-engine-ui.md` | 报告存在且逐条带证据 | WIP | - |
| 全方向 | 状态文件与基线 | 建立追踪矩阵、基线记录 | 指挥官 | `docs/ai-progress.md` | 本文件 | DONE | 待提交 |

## 3. 自主裁定与决策记录

| 日期 | 事项 | 裁定 | 理由 |
|---|---|---|---|
| 2026-12-17 | 「股票预测机」指向 | 指本项目分析/预测流程与结算记分卡 | 工作区无独立项目 |
| 2026-12-17 | 测试运行方式 | 在 dev 后端容器内运行 pytest，环境变量强制 `MONGODB_DATABASE=tradingagents_test`、`REDIS_DB=15` | NAS 无 conda；容器 env 默认 `MONGODB_DATABASE=tradingagents`，不覆盖会污染开发库 |
| 2026-12-17 | 未提交的 `docker-compose.dev.yml` | 保留不动，不纳入本任务提交 | 任务目标第七节第4条：不覆盖他人未提交改动 |
