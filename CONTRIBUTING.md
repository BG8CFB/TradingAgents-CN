# 贡献指南（Contributing Guide）

感谢你关注 **TradingAgents-CN**！欢迎提交 Bug 修复、新功能、数据源适配器、工作流模板、Skill 技能包与文档改进。

> *English summary*: Contributions are welcome! Please use Docker Compose (`docker-compose.dev.yml`) for local development and Miniconda (`tradingagents`) for host-side testing. All tests must use real MongoDB/Redis containers with **no mocks**. Keep data consumers going through `DataInterface`, and run `ruff`, `lint-imports`, and `pytest` before opening a PR.

---

## 开发环境准备

1. **Fork 并克隆仓库**，从 `main` 创建功能分支：
   ```bash
   git checkout -b feat/your-feature-name
   ```
2. **启动开发容器**（后端自动热重载 + 前端 Vite HMR + MongoDB + Redis）：
   ```bash
   cp .env.example .env
   docker compose -f docker-compose.dev.yml up --build -d
   ```
   - 前端：`http://localhost:3000`
   - 后端 API 文档：`http://localhost:8000/docs`
3. **宿主机测试环境（仅限 Miniconda，禁止 venv / virtualenv）**：
   ```bash
   docker compose -f docker-compose.dev.yml up -d mongodb redis
   conda create -n tradingagents python=3.12 -y
   conda activate tradingagents
   pip install -e .
   ```

---

## 核心架构约束（PR 必读）

- **统一数据层消费边界**：消费方（`app/routers`、`app/services`、`app/engine`）必须通过 `DataInterface.get_instance()` 读取标准数据库，禁止直接 import `app.data.sources` / `app.data.storage`，禁止“查库为空就直连数据源 API 兜底”。
- **字段中立**：标准 schema 与接口使用 `symbol` / `trade_date` / `data_source`，不携带单一数据源方言（如将 `ts_code` 作为必填字段）。
- **无 LangGraph / LangChain**：LLM 调用统一经 `app/llm/` 双协议层完成，工作流编排走 `app/engine/orchestrator/workflow/`。
- **路由与日志**：
  - Router 使用 `prefix="/api/<domain>"` 与英文 Title-Case `tags=[]`，禁止直接调用 MongoDB 方法。
  - 日志统一使用 `logger = logging.getLogger(__name__)`，禁止 `print()` 或业务代码重配 `setup_logging`。
- **环境变量读取**：`os.getenv()` 仅限配置层白名单模块（见 `tests/lint/test_env_access_conventions.py`）。

---

## 测试与检查要求

所有测试必须运行在真实逻辑与真实容器化 MongoDB / Redis 上，**禁止使用 `unittest.mock` / `pytest-mock` / `MagicMock` / `patch` 等 Mock 库**。

```bash
# Python 单元测试与架构 lint 检查
python -m pytest tests/lint/ -v
python -m pytest tests/ -v --tb=short

# 静态检查与架构导入契约
ruff check .
lint-imports

# 前端检查（如修改了 frontend/）
cd frontend
npm run type-check
npm run lint
npm run build
```

---

## 提交与 PR 规范

- 提交信息遵循 Conventional Commits 风格，例如：`feat(data): ...`、`fix(llm): ...`、`docs: ...`、`refactor(ui): ...`。
- 单个 PR 尽量聚焦一个主题，附带清晰的变更说明与验证结果。
- 涉及界面改动时，请附带桌面端/移动端截图（如适用）。
- 请先确认没有提交 `.env`、API Key、Token 或本地运行产物（`data/`、`runtime/`）。
- 关于仓库的许可证条款，请参阅根目录 [LICENSE](./LICENSE) 及子目录许可文件。

---

## 反馈与交流

- **Bug / 功能建议**：[GitHub Issues](https://github.com/BG8CFB/TradingAgents-CN/issues)
- **经验交流 / 路线图**：[GitHub Discussions](https://github.com/BG8CFB/TradingAgents-CN/discussions)
- **在线演示**：[http://nas.aonas.cn:3000/dashboard](http://nas.aonas.cn:3000/dashboard)
