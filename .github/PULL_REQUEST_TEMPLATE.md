## 变更说明 / Summary

<!-- 简要说明本次 PR 解决的问题或新增的功能，关联的 Issue 编号（如有：Fixes #xxx） -->

## 变更类型 / Type of Change

- [ ] Bug 修复（`fix`）
- [ ] 新功能（`feat`）
- [ ] 架构重构 / 性能优化（`refactor` / `perf`）
- [ ] 文档 / 模板更新（`docs`）
- [ ] 测试 / CI（`test` / `ci`）

## 架构与测试检查清单 / Checklist

- [ ] 消费层未直接 import `app.data.sources` 或 `app.data.storage`（统一走 `DataInterface`）
- [ ] 路由未直接调用 MongoDB 方法，且遵循 `/api/<domain>` 命名约定
- [ ] 测试运行于真实逻辑与容器化 MongoDB / Redis，未使用 Mock 库
- [ ] 未提交 `.env`、API Key、Token 或本地运行产物
- [ ] 已补充必要的文档更新或界面截图（如涉及前端/配置变更）

## 验证方式与结果 / Verification

<!-- 请贴出执行的命令与关键结果，例如 pytest / ruff / lint-imports / npm run build -->
