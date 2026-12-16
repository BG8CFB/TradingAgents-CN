"""
TradingAgents-CN FastAPI Backend
主应用程序入口

Copyright (c) 2025 hsliuping. All rights reserved.
版权所有 (c) 2025 hsliuping。保留所有权利。

This software is proprietary and confidential. Unauthorized copying, distribution,
or use of this software, via any medium, is strictly prohibited.
本软件为专有和机密软件。严禁通过任何媒介未经授权复制、分发或使用本软件。

For commercial licensing, please contact: hsliup@163.com
商业许可咨询，请联系：hsliup@163.com
"""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
import uvicorn
import logging
import re
import asyncio

from app.core.config import settings
from app.core.database import init_db, close_db
from app.core.logging_config import setup_logging
from app.core.response import safe_error_message
import jwt as _jwt
from app.routers import (
    auth_db as auth,
    analysis,
    screening,
    health,
    favorites,
    config,
    reports,
    database,
    operation_logs,
    tags,
    news_data,
    usage_statistics,
    model_capabilities,
    cache,
    logs,
    knowledge,
)
from app.routers import mcp, tools
from app.routers import chat as chat_router
from app.routers import registry as registry_router
from app.routers import agent_configs
from app.routers import agents as agents_router
from app.routers import workflows as workflows_router
from app.routers import skills as skills_router
from app.routers import stocks as stocks_router
from app.routers import notifications as notifications_router
from app.routers import websocket_notifications as websocket_notifications_router
from app.routers import scheduler as scheduler_router
from app.data.scheduler.engine import SchedulerEngine
from app.services.scheduler_service import set_scheduler_instance
from app.middleware.operation_log_middleware import OperationLogMiddleware
from app.routers.health import get_version


def _sanitize_url(url: str) -> str:
    """隐藏 URL 中的用户名密码部分，防止敏感信息泄露到日志。

    例如: http://user:pass@proxy:8080 -> http://***@proxy:8080
    """
    return re.sub(r"://([^@:]+):([^@]+)@", r"://***@", url)


async def _print_config_summary(logger):
    """显示配置摘要"""
    try:
        logger.info("=" * 70)
        logger.info("📋 TradingAgents-CN Configuration Summary")
        logger.info("=" * 70)

        # .env 文件路径信息
        from pathlib import Path
        from app.core.config import redact_env_line

        current_dir = Path.cwd()
        logger.info(f"📁 Current working directory: {current_dir}")

        # 检查可能的 .env 文件位置
        env_files_to_check = [
            current_dir / ".env",
            current_dir / "app" / ".env",
            Path(__file__).parent.parent / ".env",  # 项目根目录
        ]

        logger.info("🔍 Checking .env file locations:")
        env_file_found = False
        for env_file in env_files_to_check:
            if env_file.exists():
                logger.info(f"  ✅ Found: {env_file} (size: {env_file.stat().st_size} bytes)")
                env_file_found = True
                # 显示文件的前几行（使用共享脱敏函数）
                try:
                    with open(env_file, "r", encoding="utf-8") as f:
                        lines = f.readlines()[:5]  # 只读前5行
                        logger.info("     Preview (first 5 lines):")
                        for i, raw_line in enumerate(lines, 1):
                            safe_line = redact_env_line(raw_line.rstrip("\n"))
                            logger.info(f"       {i}: {safe_line}")
                except Exception as e:
                    logger.warning(f"     Could not preview file: {e}")
            else:
                logger.info(f"  ❌ Not found: {env_file}")

        if not env_file_found:
            logger.warning("⚠️  No .env file found in checked locations")

        # Pydantic Settings 配置加载状态
        logger.info("⚙️  Pydantic Settings Configuration:")
        logger.info(f"  • Settings class: {settings.__class__.__name__}")
        logger.info(f"  • Config source: {getattr(settings.model_config, 'env_file', 'Not specified')}")
        logger.info(f"  • Encoding: {getattr(settings.model_config, 'env_file_encoding', 'Not specified')}")

        # 显示一些关键配置值的来源（环境变量 vs 默认值）
        key_settings = ["HOST", "PORT", "DEBUG", "MONGODB_HOST", "REDIS_HOST"]
        logger.info("  • Key settings sources:")
        for setting_name in key_settings:
            env_var_name = setting_name
            from app.core.env import get_env

            env_value = get_env(env_var_name)
            config_value = getattr(settings, setting_name, None)
            if env_value is not None:
                logger.info(f"    - {setting_name}: from environment variable ({config_value})")
            else:
                logger.info(f"    - {setting_name}: using default value ({config_value})")

        # 环境信息
        env = "Production" if settings.is_production else "Development"
        logger.info(f"Environment: {env}")

        # 数据库连接
        logger.info(f"MongoDB: {settings.MONGODB_HOST}:{settings.MONGODB_PORT}/{settings.MONGODB_DATABASE}")
        logger.info(f"Redis: {settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}")

        # 代理配置
        if settings.HTTP_PROXY or settings.HTTPS_PROXY:
            logger.info("Proxy Configuration:")
            if settings.HTTP_PROXY:
                logger.info(f"  HTTP_PROXY: {_sanitize_url(settings.HTTP_PROXY)}")
            if settings.HTTPS_PROXY:
                logger.info(f"  HTTPS_PROXY: {_sanitize_url(settings.HTTPS_PROXY)}")
            if settings.NO_PROXY:
                # 只显示前3个域名
                no_proxy_list = settings.NO_PROXY.split(",")
                if len(no_proxy_list) <= 3:
                    logger.info(f"  NO_PROXY: {settings.NO_PROXY}")
                else:
                    logger.info(f"  NO_PROXY: {','.join(no_proxy_list[:3])}... ({len(no_proxy_list)} domains)")
            logger.info("  ✅ Proxy environment variables set successfully")
        else:
            logger.info("Proxy: Not configured (direct connection)")

        # 检查大模型配置
        try:
            from app.services.config_service import config_service

            config = await config_service.get_system_config()
            if config and config.llm_configs:
                enabled_llms = [llm for llm in config.llm_configs if llm.enabled]
                logger.info(f"Enabled LLMs: {len(enabled_llms)}")
                if enabled_llms:
                    for llm in enabled_llms[:3]:  # 只显示前3个
                        logger.info(f"  • {llm.provider}: {llm.model_name}")
                    if len(enabled_llms) > 3:
                        logger.info(f"  • ... and {len(enabled_llms) - 3} more")
                else:
                    logger.warning("⚠️  No LLM enabled. Please configure at least one LLM in Web UI.")
            else:
                logger.warning("⚠️  No LLM configured. Please configure at least one LLM in Web UI.")
        except Exception as e:
            logger.warning(f"⚠️  Failed to check LLM configs: {e}")

        # 检查数据源配置
        try:
            if config and config.data_source_configs:
                enabled_sources = [ds for ds in config.data_source_configs if ds.enabled]
                logger.info(f"Enabled Data Sources: {len(enabled_sources)}")
                if enabled_sources:
                    for ds in enabled_sources[:3]:  # 只显示前3个
                        logger.info(f"  • {ds.type.value}: {ds.name}")
                    if len(enabled_sources) > 3:
                        logger.info(f"  • ... and {len(enabled_sources) - 3} more")
            else:
                logger.info("Data Sources: Using default (AKShare)")
        except Exception as e:
            logger.warning(f"⚠️  Failed to check data source configs: {e}")

        logger.info("=" * 70)
    except Exception as e:
        logger.error(f"Failed to print config summary: {e}", exc_info=True)


async def _init_database(logger):
    """初始化数据库连接 + UserService"""
    await init_db()

    from app.services.user_service import user_service
    from app.core.database import get_mongo_db

    user_service.set_database(get_mongo_db())
    logger.info("✅ UserService 数据库连接已初始化")


async def _wire_module_injections(logger):
    """跨模块依赖注入接线（依赖方向统一为应用层 → 各模块）。

    - llm：系统配置加载器与 token 用量记录（llm 不再 import services）
    - data.knowledge：向量模型配置解析（data 不再 import llm）
    - 业务集合索引保障（core.database 不再 import data.storage）
    """
    try:
        from app.services.config import config_service
        from app.llm import providers as llm_providers

        llm_providers.set_system_config_loader(config_service.get_system_config)
        logger.info("✅ llm 系统配置加载器已注入")
    except Exception as e:
        logger.warning(f"⚠️ llm 系统配置加载器注入失败: {e}")

    try:
        from app.llm import runner as llm_runner
        from app.services.token_usage_recorder import token_usage_recorder

        llm_runner.set_usage_recorder(token_usage_recorder.record)
        logger.info("✅ llm token 用量记录已注入")
    except Exception as e:
        logger.warning(f"⚠️ llm token 用量记录注入失败: {e}")

    try:
        from app.data.knowledge import config as kb_config
        from app.llm.providers import resolve_embedding_config

        kb_config.set_embedding_config_resolver(resolve_embedding_config)
        logger.info("✅ 知识库向量配置解析器已注入")
    except Exception as e:
        logger.warning(f"⚠️ 知识库向量配置解析器注入失败: {e}")

    try:
        from app.data.core.interface import DataInterface

        await DataInterface.get_instance().ensure_indexes()
        logger.info("✅ 业务集合索引保障完成")
    except Exception as e:
        logger.warning(f"⚠️ 业务集合索引创建失败: {e}")


async def _init_secrets(logger):
    """自动生成并持久化安全密钥（JWT/CSRF）。

    持久化层级：
    1. MongoDB system_secrets 集合（主存储）
    2. runtime/.secrets.json 文件兜底（DB 不可达时使用）
    3. os.environ（运行期共享，多 worker 通过 fork 继承）
    """
    try:
        from app.services.secret_service import SecretService

        secrets = await SecretService.ensure_secrets()
        if secrets:
            logger.info(f"✅ 安全密钥已就绪（{len(secrets)} 个）")
        # 显式同步到 os.environ，保证多 worker 一致
        SecretService.persist_to_env()
        logger.debug("安全密钥已同步到 os.environ（多 worker 兼容）")
    except Exception as e:
        logger.warning(f"⚠️  安全密钥初始化失败: {e}，将使用运行期随机密钥")


async def _init_system_defaults(logger):
    """系统首次启动初始化（默认用户/配置）"""
    from app.services.system_init_service import SystemInitService

    await SystemInitService.initialize_system()


async def _migrate_protocol_to_providers(logger):
    """一次性迁移：模型级 protocol 回填到厂家级（幂等，失败不阻断启动）"""
    from app.services.config.llm_service import LLMService

    result = await LLMService().migrate_model_protocol_to_providers()
    if result.get("migrated_providers") or result.get("cleaned_configs"):
        logger.info(f"🔄 协议字段上移厂家级迁移完成: {result}")


async def _init_config_bridge(logger):
    """将数据库配置桥接到环境变量"""
    try:
        from app.core.config_bridge import bridge_config_to_env

        bridge_success = await asyncio.wait_for(bridge_config_to_env(), timeout=30)
        if not bridge_success:
            logger.warning("⚠️  配置桥接未成功完成，TradingAgents 将使用 .env 文件中的配置")
    except asyncio.TimeoutError:
        logger.error("❌ 配置桥接超时（30 秒），启动流程将降级使用 .env 配置", exc_info=True)
    except Exception as e:
        logger.warning(f"⚠️  配置桥接失败: {e}")


async def _apply_dynamic_settings(logger):
    """从 ConfigProvider 读取动态设置并应用"""
    try:
        from app.services.config_provider import provider as config_provider

        eff = await config_provider.get_effective_system_settings()

        from app.engine.config.runtime_settings import set_cached_settings

        set_cached_settings(eff)

        desired_level = str(eff.get("log_level", "INFO")).upper()
        setup_logging(log_level=desired_level)
        for name in ("webapi", "worker", "uvicorn", "fastapi"):
            logging.getLogger(name).setLevel(desired_level)
        try:
            from app.middleware.operation_log_middleware import set_operation_log_enabled

            set_operation_log_enabled(bool(eff.get("enable_monitoring", True)))
        except Exception as e:
            logging.getLogger(__name__).debug(f"设置操作日志开关失败: {e}")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Failed to apply dynamic settings: {e}")


async def _init_scheduler(logger):
    """初始化 APScheduler 定时任务"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    apscheduler = AsyncIOScheduler(timezone=settings.TIMEZONE)
    engine = SchedulerEngine(scheduler=apscheduler)
    engine.start()

    # 启动调度任务监控（超时检测、卡住任务恢复、执行统计、手动触发并发保护）。
    # H1 修复：此前 SchedulerMonitor.start() 从未被调用，导致 _get_monitor()
    # 永远返回 None，手动触发并发保护、超时检测、统计全部失效。
    from app.data.scheduler.monitors import SchedulerMonitor

    monitor = SchedulerMonitor()
    monitor.start(apscheduler)
    logger.info("✅ 调度任务监控已启动（超时检测 + 统计 + 并发保护）")

    set_scheduler_instance(apscheduler)
    logger.info("调度器服务已初始化（统一调度引擎）")

    # 接入 scheduler_setup.register_jobs：basics 同步 / 实时行情入库 /
    # A股完整性检查 / KB 增量索引 / 每日推荐等非域级任务统一注册
    # （此前 register_jobs 无调用方，上述任务全部缺失调度）
    from app.data.sync.multi_source_basics_sync_service import (
        get_multi_source_sync_service,
    )
    from app.worker.scheduler_setup import register_jobs

    basics_sync = get_multi_source_sync_service()
    await register_jobs(apscheduler, basics_sync, basics_sync.run_full_sync)

    # 决策结算记分：每日收盘数据入库后结算到期决策（P0）
    try:
        from apscheduler.triggers.cron import CronTrigger

        from app.services.settlement_service import run_settlement_job
        from app.worker.scheduler_setup import add_resilient_job

        add_resilient_job(
            apscheduler,
            run_settlement_job,
            CronTrigger(hour=20, minute=30, timezone=settings.TIMEZONE),
            id="decision_settlement_daily",
            name="决策结算记分",
        )
        logger.info("决策结算 job 已注册（每日 20:30）")
    except Exception as e:
        logger.warning(f"决策结算 job 注册失败（不阻塞应用）: {e}", exc_info=True)

    # 数据新鲜度巡检（catchup 兜底）：启动延迟巡检一次 + 周期巡检。
    # cron 的 misfire 过期即丢弃，停机期间错过的交易日由巡检发现落后并补数。
    if getattr(settings, "DATA_FRESHNESS_PATROL_ENABLED", True):
        try:
            from app.core.task_registry import task_registry
            from app.data.scheduler.freshness_patrol import (
                patrol_loop,
                startup_patrol,
            )

            task_registry.register(
                startup_patrol(delay_seconds=120),
                name="data_freshness_startup_patrol",
                critical=False,
            )
            task_registry.register(
                patrol_loop(),
                name="data_freshness_patrol",
                critical=False,
            )
            logger.info("✅ 数据新鲜度巡检已启动（启动兜底 + 周期巡检）")
        except Exception as e:
            logger.warning(f"⚠️ 数据新鲜度巡检启动失败（不阻塞应用）: {e}", exc_info=True)

    # 按需刷新队列消费器：打通 reader(stale) → Redis 队列 → 按需增量刷新闭环。
    # 此前队列只有生产者（点开 K 线图触发），消费侧缺失导致刷新消息永不执行。
    try:
        from app.data.scheduler.refresh_consumer import start_refresh_consumer

        start_refresh_consumer()
        logger.info("✅ 按需刷新队列消费器已启动")
    except Exception as e:
        logger.warning(f"⚠️ 刷新队列消费器启动失败（不阻塞应用）: {e}", exc_info=True)

    return apscheduler


async def _init_mcp(logger):
    """初始化 MCP 连接（新层 app/llm/mcp）和健康检查任务"""
    from app.llm.mcp import service as mcp_service
    from app.core.task_registry import task_registry

    logger.info("🔧 初始化 MCP 连接管理器（新层 MCPManager）...")
    connected = await mcp_service.startup()

    async def mcp_health_check_loop():
        while True:
            try:
                for name in list(mcp_service.enabled_server_configs()):
                    await mcp_service.ping_server(name)
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"MCP 健康检查失败: {e}", exc_info=True)
                await asyncio.sleep(30)

    # 通过 task_registry 注册（critical=False：shutdown 时直接 cancel）
    task_registry.register(
        mcp_health_check_loop(),
        name="mcp_health_check",
        critical=False,
    )
    logger.info(f"✅ MCP 连接已初始化（{connected} 个 server），健康检查任务已启动")
    return None


def _check_default_secrets(logger: logging.Logger):
    """启动时检测是否使用了默认密钥。

    - 生产模式（DEBUG=false）：检测到默认占位符直接 raise RuntimeError，阻止启动
    - 开发模式：仅输出醒目警告

    使用 ``app.core.config.is_using_default_secret`` 共享函数，避免与
    ``startup_validator.py`` 的逻辑漂移。
    """
    from app.core.config import is_using_default_secret, settings as _settings

    is_production = not bool(getattr(_settings, "DEBUG", True))
    for env_key in ("JWT_SECRET", "CSRF_SECRET"):
        if not is_using_default_secret(env_key):
            continue
        if is_production:
            logger.warning(
                f"{'!' * 70}\n"
                f"  FATAL: {env_key} 使用了默认/示例值，生产环境禁止启动！\n"
                f"  请在 .env 中设置强随机密钥后重试。\n"
                f"{'!' * 70}"
            )
            raise RuntimeError(f"{env_key} 在生产模式下使用了不安全默认值，启动被拒绝")
        logger.warning(
            f"{'!' * 70}\n"
            f"  SECURITY WARNING: {env_key} is using a default/docker value!\n"
            f"  This is insecure for production. Please set a strong secret in .env.\n"
            f"{'!' * 70}"
        )


def _setup_async_runtime(logger):
    """设置默认异步线程池上限（影响 asyncio.to_thread / run_in_executor 默认池）。"""
    try:
        import asyncio as _asyncio
        from concurrent.futures import ThreadPoolExecutor
        from app.core.config import settings as _settings

        loop = _asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=_settings.ASYNC_THREAD_POOL_SIZE))
        logger.info(f"🔧 默认异步线程池上限: {_settings.ASYNC_THREAD_POOL_SIZE}")
    except Exception as e:
        logger.warning(f"⚠️ 设置默认线程池上限失败: {e}")


def _validate_startup(logger):
    """启动配置校验 + 默认密钥安全检查。"""
    from app.core.startup_validator import validate_startup_config

    validate_startup_config()
    _check_default_secrets(logger)


def _register_main_loop(logger):
    """注册主事件循环（async_utils 桥与 token 用量记录器的跨线程写入依赖）。

    必须用 get_running_loop() 而非 get_event_loop()：lifespan 在已运行的
    loop 中执行，get_event_loop() 在 Python 3.12+ 抛 DeprecationWarning。
    """
    from app.core.async_utils import set_main_loop

    set_main_loop(asyncio.get_running_loop())

    from app.services.token_usage_recorder import token_usage_recorder

    token_usage_recorder.set_server_loop(asyncio.get_running_loop())


def _sync_workflow_seeds(logger):
    """工作流/智能体种子同步（幂等；失败不阻断——读取路径自带本地种子降级）。"""
    try:
        from app.engine.orchestrator.workflow import seeder as workflow_seeder

        workflow_seeder.sync_all()
    except Exception as e:
        logger.warning(f"⚠️ 工作流种子同步失败（读取将降级本地种子）: {e}", exc_info=True)


def _start_source_health_monitor(logger):
    """启动数据源健康监控（每 30s 刷入 MongoDB），返回实例供 shutdown 停止。"""
    from app.data.monitoring.source_health import SourceHealthMonitor

    monitor = SourceHealthMonitor()
    monitor.start()
    logger.info("✅ 数据源健康监控已启动（每 30s 刷入 MongoDB）")
    return monitor


async def _ensure_skill_dependencies(logger):
    """Skill 依赖启动时重装（幂等；容器重启后 site-packages 会丢失）。

    自动安装可在 settings.SKILL_AUTO_INSTALL=false 时关闭。
    """
    try:
        from app.engine.tools.skill.dependency_installer import (
            ensure_all_skills_dependencies,
        )

        result = await ensure_all_skills_dependencies()
        logger.info(
            f"✅ Skill 依赖检查完成: total={result['total']}, "
            f"installed={result['installed']}, "
            f"failed={result['failed']}, skipped={result['skipped']}"
        )
    except Exception as e:
        logger.warning(f"⚠️  Skill 依赖启动安装失败（不阻塞启动）: {e}")


async def _shutdown_backend(logger, scheduler, health_monitor):
    """关闭时清理（顺序：先停止产生新任务的服务 → 等待 task_registry 完成 → 关闭 DB）。"""
    # 0a. 停止 Redis 自愈协程
    try:
        from app.middleware.rate_limit import stop_redis_recovery_loop

        stop_redis_recovery_loop()
    except Exception as e:
        logger.warning(f"Redis 自愈协程停止失败: {e}")

    # 0. 停止数据源健康监控
    try:
        health_monitor.stop()
        logger.info("🛑 数据源健康监控已停止")
    except Exception as e:
        logger.warning(f"数据源健康监控停止失败: {e}")

    # 1. MCP 健康检查任务由 task_registry.shutdown 统一 cancel（见下方 4.5）
    # 这里仅关闭 MCP 连接
    try:
        from app.llm.mcp import service as mcp_service

        await mcp_service.shutdown()
        logger.info("🛑 MCP 连接已关闭")
    except Exception as e:
        logger.warning(f"MCP 连接关闭失败: {e}")

    # 3. 停止调度监控（必须在调度器之前停止）
    try:
        from app.data.scheduler.monitors import SchedulerMonitor

        monitor = SchedulerMonitor()
        monitor.stop()
        logger.info("🛑 调度任务监控已停止")
    except Exception as e:
        logger.warning(f"调度任务监控停止失败: {e}")

    # 3.1 停止调度器
    if scheduler:
        try:
            scheduler.shutdown(wait=True)
            logger.info("🛑 Scheduler stopped")
        except Exception as e:
            logger.warning(f"Scheduler shutdown error: {e}")

    # 4. 关闭分析服务线程池
    try:
        from app.services.analysis import get_analysis_service

        svc = get_analysis_service()
        svc._shutdown_pool(wait=True)
        logger.info("🛑 Analysis service thread pool stopped")
    except Exception as e:
        logger.warning(f"Analysis service thread pool shutdown error: {e}")

    # 4.5 等待 task_registry 中所有 critical 后台任务完成（如操作日志 flush）
    # 必须在 close_db 之前，否则 critical 任务写入会失败
    try:
        from app.core.task_registry import task_registry

        await task_registry.shutdown(timeout=5.0)
        stats = task_registry.get_stats()
        logger.info(
            f"🛑 TaskRegistry shutdown 完成: created={stats['total_created']} "
            f"completed={stats['total_completed']} failed={stats['total_failed']}"
        )
    except Exception as e:
        logger.warning(f"TaskRegistry shutdown 失败: {e}")

    # 5. 关闭数据库连接（先失效数据侧桥接缓存，防重连后指向已关闭实例）
    try:
        from app.data.core.interface import DataInterface

        DataInterface.get_instance().reset_connections()
    except Exception as e:
        logger.debug(f"数据侧连接缓存重置失败（可能未初始化）: {e}")
    await close_db()
    logger.info("TradingAgents FastAPI backend stopped")


async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    setup_logging()
    logger = logging.getLogger("app.main")

    _setup_async_runtime(logger)
    _validate_startup(logger)

    await _init_database(logger)
    await _wire_module_injections(logger)
    _register_main_loop(logger)

    await _init_secrets(logger)
    await _init_system_defaults(logger)

    _sync_workflow_seeds(logger)

    await _migrate_protocol_to_providers(logger)
    await _init_config_bridge(logger)
    await _apply_dynamic_settings(logger)

    # 启动 Redis 自愈协程（限流中间件依赖）
    from app.middleware.rate_limit import start_redis_recovery_loop

    start_redis_recovery_loop()

    # 显示配置摘要
    await _print_config_summary(logger)

    logger.info("TradingAgents FastAPI backend started")

    # 启动定时任务
    scheduler = None
    try:
        scheduler = await _init_scheduler(logger)
    except Exception as e:
        logger.error(f"❌ 调度器启动失败: {e}", exc_info=True)
        raise  # 抛出异常，阻止应用启动

    # ==================== MCP 连接初始化 ====================
    # 健康检查任务通过 task_registry 管理，shutdown 时由 task_registry 统一 cancel
    try:
        await _init_mcp(logger)
    except Exception as e:
        logger.error(f"❌ MCP 初始化失败: {e}", exc_info=True)
        logger.warning("⚠️  应用将在 MCP 功能不可用的情况下继续运行")

    health_monitor = _start_source_health_monitor(logger)

    await _ensure_skill_dependencies(logger)

    try:
        yield
    finally:
        await _shutdown_backend(logger, scheduler, health_monitor)


# 创建FastAPI应用
app = FastAPI(
    title="TradingAgents-CN API",
    description="股票分析与批量队列系统 API",
    version=get_version(),
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    lifespan=lifespan,
)

# 安全中间件
if not settings.DEBUG:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)

# CORS中间件
# 安全说明：allow_headers 使用显式白名单而非 ["*"]，避免与 allow_credentials=True
# 组合时被部分浏览器解释为反射任意 Origin 头，从而弱化 CSRF 防护。
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Requested-With",
        "X-CSRF-Token",
        "X-Request-ID",
    ],
)


# CSRF 双提交 Cookie 校验中间件
# 必须在 OperationLogMiddleware 之前注册（CSRF 失败的请求不应被记录为业务操作）
from app.middleware.csrf import CSRFMiddleware  # noqa: E402

app.add_middleware(CSRFMiddleware)

# 操作日志中间件
app.add_middleware(OperationLogMiddleware)

# 速率限制中间件（在操作日志之后注册 = 在操作日志之前执行）
from app.middleware.rate_limit import RateLimitMiddleware, QuotaMiddleware  # noqa: E402

app.add_middleware(QuotaMiddleware)
app.add_middleware(RateLimitMiddleware)


# 请求ID/Trace-ID 中间件（需作为最外层，放在函数式中间件之后）
from app.middleware.request_id import RequestIDMiddleware  # noqa: E402

app.add_middleware(RequestIDMiddleware)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """全局异常处理器，提供异常分类和标准化错误响应"""
    request_id = getattr(request.state, "request_id", None)

    if isinstance(exc, ValueError):
        logging.warning(f"Validation error: {exc}")
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": safe_error_message(exc, "请求参数无效"),
                    "request_id": request_id,
                }
            },
        )

    if isinstance(exc, PermissionError):
        logging.warning(f"Permission denied: {exc}")
        return JSONResponse(
            status_code=403,
            content={"error": {"code": "PERMISSION_DENIED", "message": "权限不足", "request_id": request_id}},
        )

    if isinstance(exc, FileNotFoundError):
        logging.warning(f"Resource not found: {exc}")
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "RESOURCE_NOT_FOUND", "message": "请求的资源不存在", "request_id": request_id}},
        )

    logging.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "Internal server error occurred",
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(_jwt.ExpiredSignatureError)
async def jwt_expired_handler(request: Request, exc: _jwt.ExpiredSignatureError):
    """JWT Token 过期处理"""
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=401,
        content={"error": {"code": "TOKEN_EXPIRED", "message": "登录已过期，请重新登录", "request_id": request_id}},
    )


@app.exception_handler(_jwt.InvalidTokenError)
async def jwt_invalid_handler(request: Request, exc: _jwt.InvalidTokenError):
    """JWT Token 无效处理"""
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=401,
        content={"error": {"code": "TOKEN_INVALID", "message": "认证信息无效", "request_id": request_id}},
    )


@app.exception_handler(RuntimeError)
async def runtime_error_handler(request: Request, exc: RuntimeError):
    """运行时错误处理"""
    request_id = getattr(request.state, "request_id", None)
    logging.error(f"Runtime error: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "RUNTIME_ERROR",
                "message": safe_error_message(exc, "服务暂时不可用"),
                "request_id": request_id,
            }
        },
    )


# 注册路由
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(analysis.router)
app.include_router(reports.router)
app.include_router(screening.router)
app.include_router(favorites.router)
app.include_router(stocks_router.router)
app.include_router(tags.router)
app.include_router(config.router)
app.include_router(model_capabilities.router)
app.include_router(usage_statistics.router)
app.include_router(database.router)
app.include_router(cache.router)
app.include_router(operation_logs.router)
app.include_router(logs.router)
# 系统配置只读摘要
from app.routers import system_config as system_config_router  # noqa: E402

app.include_router(system_config_router.router)
app.include_router(mcp.router)
# 统一工具清单
app.include_router(tools.router)
# AI 问答选股助手
app.include_router(chat_router.router)
# 按阶段编辑智能体配置
app.include_router(agent_configs.router)
app.include_router(workflows_router.router)
app.include_router(agents_router.router)
# 智能体身份注册表（显示名单单一来源）
app.include_router(registry_router.router)

# Skill 管理
app.include_router(skills_router.router)
app.include_router(knowledge.router)

# 通知模块（REST）
app.include_router(notifications_router.router)

# 决策结算记分卡
from app.routers import settlement as settlement_router  # noqa: E402

app.include_router(settlement_router.router)

# 预测验证与复盘（方向四）
from app.routers import verification as verification_router  # noqa: E402

app.include_router(verification_router.router)

# 学习进化：复盘记录与改进动作（方向五）
from app.routers import review as review_router  # noqa: E402

app.include_router(review_router.router)

# WebSocket 通知模块
app.include_router(websocket_notifications_router.router)

# 定时任务管理
app.include_router(scheduler_router.router)

app.include_router(news_data.router)

# 三市场标准化数据路由（CN / HK / US 各 2 个文件：data + sync）
from app.routers.cn import data as cn_data, sync as cn_sync  # noqa: E402
from app.routers.hk import data as hk_data, sync as hk_sync  # noqa: E402
from app.routers.us import data as us_data, sync as us_sync  # noqa: E402

app.include_router(cn_data.router)
app.include_router(cn_sync.router)
app.include_router(hk_data.router)
app.include_router(hk_sync.router)
app.include_router(us_data.router)
app.include_router(us_sync.router)


@app.get("/")
async def root():
    """根路径，返回API信息"""
    logging.getLogger("app.main").debug("Root path accessed")
    return {
        "name": "TradingAgents-CN API",
        "version": get_version(),
        "status": "running",
        "docs_url": "/docs" if settings.DEBUG else None,
    }


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        log_config=None,  # 禁用 uvicorn 默认 log config，由 app.core.logging_config 统一接管
        log_level="info",
        reload_dirs=["app"] if settings.DEBUG else None,
        reload_excludes=["__pycache__", "*.pyc", "*.pyo", "*.pyd", ".git", ".pytest_cache", "*.log", "*.tmp"]
        if settings.DEBUG
        else None,
        reload_includes=["*.py"] if settings.DEBUG else None,
    )
