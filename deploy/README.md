# TradingAgents-CN 生产部署指南

生产部署目录。所有持久化数据都落在本目录 `data/` 下，完整复制 `deploy/` 即可迁移原有实例。

## 目录结构

```
deploy/
├── docker-compose.yml        # 生产：本地源码构建（需完整仓库）
├── docker-compose.hub.yml    # 生产：拉取预构建镜像（本目录可独立迁移）
├── .env.example              # 环境变量模板（.env 可选）
├── nginx/nginx.conf          # Nginx 反向代理配置（两个生产文件共用）
└── data/                     # 宿主机数据目录（首次启动自动创建，已 git 忽略）
    ├── mongodb/              # MongoDB /data/db
    ├── redis/                # Redis /data
    ├── runtime/              # 后端 /app/runtime（日志、缓存、结果、密钥兜底）
    └── config/               # 后端 /app/config（MCP、模型/系统配置、技能等）
```

## 启动方式

以下命令都在 `deploy/` 目录执行，保证 `.env` 与相对路径解析一致。

### 1. 预构建镜像（推荐，目录可独立迁移）

无需完整代码仓库，只需要 `deploy/` 目录和目标机器能拉取镜像：

```bash
cd deploy
cp .env.example .env    # 可选；不创建也能用内置默认值启动
vi .env                 # 按需修改端口、密码、Token
docker compose -f docker-compose.hub.yml up -d
```

镜像默认从 `docker.1ms.run/bg8cfb/...` 拉取，可用 `.env` 的 `TA_VERSION` 固定版本。

### 2. 本地源码构建

在完整代码仓库内执行，构建上下文指向仓库根目录 `..`：

```bash
cd deploy
cp .env.example .env    # 可选
docker compose up -d --build
```

首次构建或修改了 `pyproject.toml`、Dockerfile、前端依赖后需要 `--build`。

### 3. 访问与默认账号

- 地址：`http://localhost:8080`（由 `.env` 的 `NGINX_PORT` 控制）
- 默认管理员：`admin` / `admin123`（首次登录后立即修改）

### 切换构建/拉取方式

两个生产文件共用同一个 Compose 项目名与 `data/` 目录，先停旧方式再启动新方式：

```bash
cd deploy
docker compose -f docker-compose.hub.yml down
docker compose up -d --build
```

不要同时启动两个生产文件（容器名、网络与端口会冲突）。

## 数据与迁移

- 停止服务会保留 `data/` 下全部数据；`docker compose down` 不会删除宿主机目录。
- **复制迁移必须整体复制 `deploy/` 目录（包含隐藏文件 `.env` 和 `data/`）**：

```bash
# 1. 先停止服务，确保 MongoDB/Redis 数据落盘一致
cd deploy
docker compose -f docker-compose.hub.yml down

# 2. 复制整个 deploy/ 到目标机器（示例）
scp -r deploy user@new-host:/path/to/deploy

# 3. 目标机器启动
cd /path/to/deploy
docker compose -f docker-compose.hub.yml up -d
```

- 目标机器必须有 Docker 且能拉取镜像；离线环境可先在源机器导出镜像，再在目标机器导入：

```bash
docker save -o tradingagents-images.tar \
  docker.1ms.run/bg8cfb/tradingagents-backend:latest \
  docker.1ms.run/bg8cfb/tradingagents-frontend:latest \
  docker.1ms.run/library/mongo:7.0 \
  docker.1ms.run/library/redis:7-alpine \
  docker.1ms.run/library/nginx:alpine
# 目标机器
docker load -i tradingagents-images.tar
```

- 备份：先停服务再复制 `deploy/data/`，或直接复制整个 `deploy/`；不要在容器运行时直接复制 MongoDB 数据目录。
- 升级：`git pull` 后重新执行 `docker compose up -d --build`，或 `docker compose -f docker-compose.hub.yml pull && docker compose -f docker-compose.hub.yml up -d`。升级不会清空 `data/`。
- 不要删除 `deploy/data/`；由于全部改为 bind mount，`docker compose down -v` 也不会清理数据，但 `rm -rf data` 会永久丢失。
- 首次启动时，空的 `data/config` 会由后端 entrypoint 从镜像内静态配置副本补齐；内置 `seeds/agents.json`、`seeds/workflows.json` 随镜像版本刷新，用户自定义的 `mcp.json`、`settings.json`、技能等不会被覆盖。

### 首次启动权限

- 后端 entrypoint 以 root 修正 `/app/runtime`、`/app/config` 归属后降权到 `appuser`。
- MongoDB / Redis 官方镜像会在启动时初始化各自数据目录；若使用 NFS 或带 ACL 的 NAS 目录导致容器无法写入，先确认 Docker 进程对 `deploy/data/*` 有写权限。

## 从旧命名卷迁移（一次性）

旧版本使用命名卷（`tradingagents_mongodb_data` 等）。确认新部署验证通过前保留旧卷，不要删除。

```bash
# 1. 停止旧栈（不要加 -v）
docker compose -f docker-compose.hub.nginx.yml down   # 或旧的 docker-compose.build.yml 等

# 2. 查看旧卷的实际名称（Compose 会带项目名前缀）
docker volume ls

# 3. 将各卷内容复制到 deploy/data 对应子目录（替换 <volume> 为实际卷名）
mkdir -p deploy/data/{mongodb,redis,runtime,config}
docker run --rm -v <mongodb_volume>:/from -v "$PWD/deploy/data/mongodb":/to alpine sh -c 'cp -a /from/. /to/'
docker run --rm -v <redis_volume>:/from   -v "$PWD/deploy/data/redis":/to   alpine sh -c 'cp -a /from/. /to/'
docker run --rm -v <runtime_volume>:/from -v "$PWD/deploy/data/runtime":/to alpine sh -c 'cp -a /from/. /to/'
docker run --rm -v <config_volume>:/from  -v "$PWD/deploy/data/config":/to  alpine sh -c 'cp -a /from/. /to/'

# 4. 用新 compose 启动并验证数据
cd deploy && docker compose -f docker-compose.hub.yml up -d
```

## 常用操作

```bash
cd deploy
docker compose -f docker-compose.hub.yml ps
docker compose -f docker-compose.hub.yml logs -f backend
docker compose -f docker-compose.hub.yml restart backend
docker compose -f docker-compose.hub.yml down
```

## 故障排查

- **首次启动慢**：MongoDB 初始化与健康检查约需 30-60 秒。
- **JWT 警告**：`JWT_SECRET` / `CSRF_SECRET` 留空时会自动生成并持久化，属正常现象。
- **忘记 admin 密码**：停止后端后进入 `data/mongodb` 对应的 Mongo 数据，或按项目密码重置说明处理。
- **配置丢失**：检查 `data/config` 是否误删；重新启动会从镜像补齐缺失的静态配置（不会覆盖已有文件）。

开发环境说明见仓库根目录 README 与 `docker-compose.dev.yml`。
