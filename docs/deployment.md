# TradingAgents-CN 生产部署指南

## 目录与数据布局

生产持久化数据全部在仓库根目录 `data/` 下，复制 `data/` 文件夹 + 生产 Compose 即可迁移实例。

```text
.
├── docker-compose.yml          # 生产：拉取预构建镜像（默认）
├── docker-compose.build.yml    # 生产：本地源码构建
├── docker-compose.dev.yml      # 开发：前后端热更新
├── .env.example                # 环境变量模板
├── docker/                     # Dockerfile、entrypoint
├── data/                       # 生产数据（首次启动创建，git 忽略）
│   ├── .env                    # 生产配置
│   ├── mongodb/                # MongoDB 数据 -> /data/db
│   ├── redis/                  # Redis 数据 -> /data
│   ├── runtime/                # 后端 /app/runtime（日志、缓存、结果）
│   └── config/                 # 后端 /app/config（运行配置，由镜像初始化）
└── ...
```

生产只启动 4 个服务：`mongodb`、`redis`、`backend`、`frontend`。前端镜像内置 Nginx 提供页面与 `/api` 代理，只暴露前端容器的 `80` 端口（宿主机 `${WEB_PORT:-8080}`），不需要额外 Nginx 容器。

## 快速启动

### 方式一：预构建镜像（推荐，目录可独立迁移）

```bash
# 首次部署创建环境变量（已有 data/.env 可跳过）
mkdir -p data
cp .env.example data/.env
vi data/.env

# 启动
docker compose --env-file data/.env up -d
```

访问 `http://localhost:8080`，默认管理员 `admin` / `admin123`（首次登录后修改）。

### 方式二：本地源码构建

需要完整代码仓库与 `docker/` 目录：

```bash
mkdir -p data
cp .env.example data/.env
docker compose -f docker-compose.build.yml --env-file data/.env up -d --build
```

修改 `pyproject.toml`、Dockerfile 或前端依赖后重新 `--build`。两个生产文件共用项目名 `tradingagents-prod` 与 `data/` 目录，可切换但不要同时启动；切换前先 `down` 旧方式。

## 关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `WEB_PORT` | `8080` | 对外访问端口（映射到前端容器 80） |
| `TA_VERSION` | `latest` | 预构建镜像 tag，可固定到指定版本 |
| `MONGODB_PASSWORD` | `tradingagents123` | MongoDB root 密码（首次部署后请勿修改） |
| `REDIS_PASSWORD` | `tradingagents123` | Redis 密码（首次部署后请勿修改） |
| `JWT_SECRET` / `CSRF_SECRET` | 空 → 自动生成 | 安全密钥（自动生成并持久化） |
| `INITIAL_ADMIN_PASSWORD` | `admin123` | 首次管理员密码（首次登录后立即修改） |
| `TUSHARE_TOKEN` | 空 | Tushare Pro API Token（也可在 Web UI 配置） |

## 迁移与复制

迁移时只需要两样：`data/` 文件夹 + 生产 Compose 文件（预构建方式用 `docker-compose.yml`）。

```bash
# 1. 停止服务（保留 data/）
docker compose --env-file data/.env down

# 2. 复制到新机器（data/ 中包含 .env、数据库、日志、运行配置）
scp -r data user@new-host:/path/to/instance/data
scp docker-compose.yml user@new-host:/path/to/instance/

# 3. 新机器启动
cd /path/to/instance
docker compose --env-file data/.env up -d
```

- 目标机器需能拉取镜像；离线环境可先在源机器 `docker save` 导出镜像并在目标机 `docker load`。
- 备份：先 `down` 停服务再复制 `data/`，不要在容器运行时直接复制 MongoDB 数据文件。
- 升级：`docker compose --env-file data/.env pull && docker compose --env-file data/.env up -d`，或本地构建方式重新 `up -d --build`；不会清空 `data/`。
- 不要删除 `data/`。`docker compose down -v` 不会删除宿主机绑定目录，但 `rm -rf data` 会永久丢失数据。
- 首次启动时，空的 `data/config` 由后端 entrypoint 从镜像内配置副本自动补齐；内置 seeds 随镜像版本刷新，用户可改配置不覆盖。

### 从旧版命名卷/旧目录迁移（一次性）

旧部署运行在生产目录的 `runtime/`、`config/` 与命名卷中。确认新部署验证通过前保留旧容器、旧卷与旧数据目录。

```bash
# 1. 停止旧容器（容器名按旧部署实际名称替换）
docker stop tradingagents-nginx tradingagents-frontend tradingagents-backend tradingagents-mongodb tradingagents-redis

# 2. 准备新数据目录
mkdir -p data/{mongodb,redis,runtime,config}
cp .env.example data/.env    # 或复制旧 .env 并确认端口变量使用 WEB_PORT

# 3. 查看旧命名卷实际名称
docker volume ls

# 4. 将 MongoDB / Redis 旧卷内容复制到 data/ 下（替换 <volume> 为实际卷名）
docker run --rm -v <mongodb_volume>:/from -v "$PWD/data/mongodb":/to alpine sh -c 'cp -a /from/. /to/'
docker run --rm -v <redis_volume>:/from -v "$PWD/data/redis":/to alpine sh -c 'cp -a /from/. /to/'

# 5. 旧目录中的运行产物与配置复制到 data/
cp -a runtime/. data/runtime/
cp -a config/. data/config/

# 6. 用新 Compose 启动并验证
docker compose --env-file data/.env up -d
```

验证数据正常后，再移除旧容器（`docker rm`）并删除旧目录/旧命名卷；不要在新旧同时运行时删除。

## 主机反向代理（可选）

生产默认只暴露前端容器端口（默认 8080）。若宿主机已有 Nginx/Caddy 做 HTTPS 或域名，直接反向代理到 `127.0.0.1:8080` 即可；前端容器内部已代理 `/api` 并支持 WebSocket/SSE 长连接。

## 常用操作与排查

```bash
docker compose --env-file data/.env ps
docker compose --env-file data/.env logs -f backend
docker compose --env-file data/.env restart backend
docker compose --env-file data/.env down
```

- **首次启动慢**：MongoDB 初始化与健康检查约 30-60 秒。
- **端口占用**：修改 `data/.env` 中 `WEB_PORT`。
- **权限问题**：后端 entrypoint 会修正 `/app/runtime`、`/app/config` 属主；NAS/NFS 目录需保证 Docker 进程有写权限。
- **开发环境**：见根目录 `README.md` 与 `docker-compose.dev.yml`。

### 开发环境首次启动与重启（2026-12-18）

| 场景 | 代码位置 | 验收 |
|---|---|---|
| 首次挂载空卷时目录已存在，旧逻辑误跳过安装 | `docker-compose.dev.yml` 的 frontend.command | Vite 不存在或清单校验失败时执行 npm ci，成功后记录两个文件的 SHA-256 |
| 日常重启 | 同上，dev_node_modules 卷中的 .dev-deps.sha256 | 清单未变且 Vite 可执行时直接启动 |

执行 `docker compose -f docker-compose.dev.yml up -d --no-deps frontend`，查看 `docker compose -f docker-compose.dev.yml logs frontend`，重启 frontend 后验证 `http://localhost:3000/api/healthz`。首次升级会重装开发依赖卷内的包，宿主机依赖、生产配置及数据库不变。回滚只需恢复原 Compose 配置并重新创建前端容器。
