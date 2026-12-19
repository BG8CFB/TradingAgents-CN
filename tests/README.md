# TradingAgents-CN 测试

## 本机运行

在仓库根目录使用 Miniconda 的 `tradingagents` 环境。MongoDB、Redis 使用开发容器。每组并发测试使用独立的测试库和空闲的 Redis 逻辑库，避免日历、锁、配额或任务相互污染。禁止使用业务库。以下是一次独立 PowerShell 会话示例。

```powershell
docker compose -f docker-compose.dev.yml up -d mongodb redis
docker compose -f docker-compose.dev.yml ps
conda activate tradingagents
$env:MONGODB_DATABASE = 'tradingagents_test_' + [guid]::NewGuid().ToString('N')
$env:REDIS_DB = '12'
python -m pytest tests --collect-only -q
python -m pytest tests -m "not ai" -q --tb=short -ra
python -m pytest tests -m "ai" -q --tb=short -ra
ruff check app tests scripts
lint-imports
```

测试数量以当前检出收集结果为准。`-m "not ai"` 仍有真实外部数据源和市场目录访问。`-m ai` 需要可用的模型配置和网络，可能产生实际用量。缺少本地配置和服务拒绝认证要分开记录。遇到外部服务错误，记录具体失败并单独重跑，不能将它替换为模拟成功。

前端在 `frontend/` 运行 `node --test tests/*.test.ts`、`npm run type-check` 和 `npm run build`。页面改动还要复查桌面与移动视口下的交互和状态。

## 按目标查找测试

| 目标 | 入口与代码对应 |
|---|---|
| 基础设施、配置、账户 | `tests/core`、`tests/auth`、`tests/security` 对应 `app/core`、账户服务和中间件。登录限流与行情源配额相互独立 |
| 数据接入、同步、历史截止和多源回退 | `tests/data`、`tests/data/contract` 对应 `app/data`，源配额用 `test_rate_limiter_token_key.py` 和 `processor/test_rate_limiter_atomic.py` |
| 分析、工作流、模型和工具 | `tests/analysis`、`tests/engine/workflow`、`tests/llm` 分别覆盖 `app/services/analysis/`、编排器和协议。用 `-k golden` 找现有工作流等价回归 |
| 业务服务、模型、路由和整链 | `tests/services`、`tests/models`、`tests/routers`、`tests/features` 和 `tests/integration`，用 `-k "verification or settlement or knowledge or screening"` 查找验证、结算、学习、选股相关用例 |
| 目录边界和编码约束 | `tests/lint` 与 `pyproject.toml`。辅助工具和维护脚本分别在 `tests/utils`、`tests/scripts` |

标记见 `pyproject.toml` 和 `tests/conftest.py::pytest_collection_modifyitems`。与基础设施交互的用例使用真实连接和独立数据，保留失败与清理路径。验证报告及本次实际命令结果见[进度矩阵](../docs/ai-progress.md)。
