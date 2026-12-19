"""
分析任务Worker进程
消费队列中的分析任务，调用TradingAgents进行股票分析
"""

import asyncio
import logging
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Optional, Dict, Any

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from app.services.queue_service import get_queue_service  # noqa: E402 (intentional late import)
from app.services.analysis import get_analysis_service  # noqa: E402 (intentional late import)
from app.core.database import init_database, close_database  # noqa: E402 (intentional late import)
# Redis 连接由 init_database() 统一管理，不再单独初始化
from app.core.config import settings  # noqa: E402 (intentional late import)
from app.models.analysis import AnalysisParameters, SingleAnalysisRequest  # noqa: E402 (intentional late import)
from app.services.config_provider import provider as config_provider  # noqa: E402 (intentional late import)
from app.utils.timezone import now_utc, format_iso  # noqa: E402 (intentional late import)

logger = logging.getLogger(__name__)

# 工作循环异常告警节流：[上次全量告警时间戳]
_last_loop_error_ts = [0.0]


class AnalysisWorker:
    """分析任务Worker类"""

    def __init__(self, worker_id: Optional[str] = None):
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.queue_service = None
        self.running = False
        self.current_task = None

        # 配置参数（可由系统设置覆盖）
        self.heartbeat_interval = int(getattr(settings, 'WORKER_HEARTBEAT_INTERVAL', 30))
        self.max_retries = int(getattr(settings, 'QUEUE_MAX_RETRIES', 3))
        self.poll_interval = float(getattr(settings, 'QUEUE_POLL_INTERVAL_SECONDS', 1))  # 队列轮询间隔（秒）
        self.cleanup_interval = float(getattr(settings, 'QUEUE_CLEANUP_INTERVAL_SECONDS', 60))

    def _signal_handler(self, signum, frame):
        """信号处理器，优雅关闭"""
        logger.info(f"收到信号 {signum}，准备关闭Worker...")
        self.running = False

    async def start(self):
        """启动 Worker，只有真正运行的进程才接管关闭信号。"""
        signal.signal(signal.SIGINT, self._signal_handler)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, self._signal_handler)
        try:
            logger.info(f"🚀 启动分析Worker: {self.worker_id}")

            # 初始化数据库连接（Redis 由 database.py 统一管理）
            await init_database()

            # 读取系统设置（ENV 优先 → DB）
            try:
                effective_settings = await config_provider.get_effective_system_settings()
            except Exception as e:
                logger.debug(f"获取系统设置失败: {e}")
                effective_settings = {}

            # 获取队列服务
            self.queue_service = get_queue_service()

            self.running = True

            # 应用队列并发/超时配置 + Worker/轮询参数
            # 并发上限的 fallback 统一从 settings 读取（唯一数据源）。
            # 动态配置项语义：
            #   - max_concurrent_tasks_per_user：单用户并发上限
            #   - max_concurrent_tasks：全局并发上限（粗粒度）
            # 历史问题：旧实现把 max_concurrent_tasks 同时用于 user 和 global，
            # 导致两者永远相等，user 级限制形同虚设。这里拆分为两个独立配置项。
            try:
                self.queue_service.user_concurrent_limit = int(
                    effective_settings.get(
                        "max_concurrent_tasks_per_user",
                        settings.DEFAULT_USER_CONCURRENT_LIMIT,
                    )
                )
                self.queue_service.global_concurrent_limit = int(
                    effective_settings.get(
                        "max_concurrent_tasks",
                        settings.GLOBAL_CONCURRENT_LIMIT,
                    )
                )
                self.queue_service.visibility_timeout = int(
                    effective_settings.get(
                        "default_analysis_timeout",
                        settings.QUEUE_VISIBILITY_TIMEOUT,
                    )
                )
                # Worker intervals
                self.heartbeat_interval = int(effective_settings.get("worker_heartbeat_interval_seconds", self.heartbeat_interval))
                self.poll_interval = float(effective_settings.get("queue_poll_interval_seconds", self.poll_interval))
                self.cleanup_interval = float(effective_settings.get("queue_cleanup_interval_seconds", self.cleanup_interval))
            except Exception as e:
                logger.debug(f"解析工作线程配置失败: {e}")
                pass
            # 启动心跳任务
            heartbeat_task = asyncio.create_task(self._heartbeat_loop())

            # 启动清理任务
            cleanup_task = asyncio.create_task(self._cleanup_loop())

            # 主工作循环
            await self._work_loop()

            # 取消后台任务
            heartbeat_task.cancel()
            cleanup_task.cancel()

            try:
                await heartbeat_task
                await cleanup_task
            except asyncio.CancelledError:
                pass

        except Exception as e:
            logger.error(f"Worker启动失败: {e}", exc_info=True)
            raise
        finally:
            await self._cleanup()

    async def _work_loop(self):
        """主工作循环"""
        logger.info(f"✅ Worker {self.worker_id} 开始工作")

        while self.running:
            try:
                # 从队列获取任务
                task_data = await self.queue_service.dequeue_task(self.worker_id)

                if task_data:
                    await self._process_task(task_data)
                else:
                    # 没有任务，短暂休眠
                    await asyncio.sleep(self.poll_interval)

            except Exception as e:
                # 节流：循环异常首次全量记录，之后 60 秒内只记一条，避免持续故障刷屏
                now = time.time()
                if now - _last_loop_error_ts[0] >= 60:
                    _last_loop_error_ts[0] = now
                    logger.error(f"工作循环异常: {e}", exc_info=True)
                await asyncio.sleep(5)  # 异常后等待5秒再继续

        logger.info(f"🔄 Worker {self.worker_id} 工作循环结束")

    async def _process_task(self, task_data: Dict[str, Any]):
        """处理单个任务：取得执行资格后按租约运行执行器，并按实际布尔结果确认。"""
        task_id = task_data.get("id")
        stock_code = task_data.get("symbol")
        user_id = task_data.get("user")
        lease_id = str(task_data.get("lease_id") or "")

        # 单任务超时时间（秒），默认 600 秒（10 分钟）
        task_timeout = self.queue_service.task_timeout

        logger.info(f"📊 开始处理任务: {task_id} - {stock_code} (超时: {task_timeout}s)")

        self.current_task = task_id
        success = False
        prepared = False

        try:
            # 补录记录并校验 Mongo 归属与 Redis 持权；未取得资格不调用执行器
            prepared = await self.queue_service.prepare_execution(task_data)
            if not prepared:
                # 任务可能在 Redis 领取后、Mongo 认领前已取消；同步现有终态不影响后续领取。
                await self.queue_service.sync_terminal(task_id, lease_id)
                logger.info(f"任务未取得执行资格，跳过执行: {task_id}")
                return

            parameters_dict = task_data.get("parameters") or {}
            if isinstance(parameters_dict, str):
                import json
                parameters_dict = json.loads(parameters_dict)
            parameters_dict = dict(parameters_dict)
            # workflow_slug 随参数快照入队，需还原到请求顶层字段再交给执行器
            workflow_slug = parameters_dict.pop("workflow_slug", None)
            if workflow_slug is None:
                workflow_slug = task_data.get("workflow_slug")

            single_request = SingleAnalysisRequest(
                symbol=stock_code,
                workflow_slug=workflow_slug,
                parameters=AnalysisParameters(**parameters_dict)
            )

            success = await self._execute_with_lease(
                task_id=task_id,
                user_id=user_id,
                request=single_request,
                lease_id=lease_id,
                task_timeout=task_timeout,
            )
            if success:
                logger.info(f"✅ 任务完成: {task_id} - {stock_code}")
            else:
                logger.warning(f"⚠️ 任务未成功完成: {task_id} - {stock_code}")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"❌ 任务执行失败: {task_id} - {e}", exc_info=True)
            success = False

        finally:
            # 仅在已取得资格后确认；结果按执行器实际返回值上报
            if prepared:
                try:
                    await self.queue_service.ack_task(task_id, success, lease_id=lease_id)
                except Exception as e:
                    logger.error(f"确认任务失败: {task_id} - {e}", exc_info=True)

            self.current_task = None

    async def _execute_with_lease(
        self,
        task_id: str,
        user_id: str,
        request: SingleAnalysisRequest,
        lease_id: str,
        task_timeout: int,
    ) -> bool:
        """以领取号运行执行器，处理期间独立续租；租约丢失时中止本次执行。"""
        execution = asyncio.create_task(
            get_analysis_service().execute_analysis_background(
                task_id,
                user_id,
                request,
                run_id=lease_id,
            )
        )
        visibility_timeout = int(
            getattr(self.queue_service, "visibility_timeout", 0)
            or getattr(settings, "QUEUE_VISIBILITY_TIMEOUT", 300)
        )
        renew_interval = visibility_timeout / 3
        renewer = asyncio.create_task(
            self._renew_lease_loop(task_id, lease_id, execution, renew_interval)
        )
        try:
            try:
                result = await asyncio.wait_for(execution, timeout=task_timeout)
                return bool(result)
            except asyncio.TimeoutError:
                logger.error(
                    f"❌ 任务超时: {task_id} (超过 {task_timeout} 秒)",
                    exc_info=True,
                )
                return False
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                logger.info(f"⏹️ 任务执行已中止: {task_id}")
                return False
        finally:
            renewer.cancel()
            await asyncio.gather(renewer, return_exceptions=True)
            if not execution.done():
                execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)

    async def _renew_lease_loop(
        self,
        task_id: str,
        lease_id: str,
        execution: asyncio.Task,
        interval: float,
    ) -> None:
        """处理期间按不超过可见性三分之一的间隔续租，丢失租约即取消执行。"""
        while not execution.done():
            await asyncio.sleep(interval)
            if execution.done():
                return
            try:
                held = await self.queue_service.renew_lease(task_id, lease_id)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"任务续租异常，按丢失租约处理: {task_id} - {e}", exc_info=True)
                held = False
            if execution.done():
                return
            if not held:
                logger.warning(f"任务租约丢失，中止本次执行: {task_id}")
                execution.cancel()
                return

    def _progress_callback(self, progress: int, message: str):
        """进度回调函数"""
        logger.debug(f"任务进度 {self.current_task}: {progress}% - {message}")

    async def _heartbeat_loop(self):
        """心跳循环"""
        while self.running:
            try:
                await self._send_heartbeat()
                await asyncio.sleep(self.heartbeat_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"心跳异常: {e}", exc_info=True)
                await asyncio.sleep(5)

    async def _send_heartbeat(self):
        """发送心跳"""
        try:
            from app.core.redis_client import get_redis_service
            redis_service = get_redis_service()

            heartbeat_data = {
                "worker_id": self.worker_id,
                "timestamp": format_iso(now_utc()),
                "current_task": self.current_task,
                "status": "active" if self.running else "stopping"
            }

            heartbeat_key = f"worker:{self.worker_id}:heartbeat"
            await redis_service.set_json(heartbeat_key, heartbeat_data, ttl=self.heartbeat_interval * 2)

        except Exception as e:
            logger.error(f"发送心跳失败: {e}", exc_info=True)

    async def _cleanup_loop(self):
        """清理循环，定期清理过期任务"""
        while self.running:
            try:
                await asyncio.sleep(self.cleanup_interval)  # 清理间隔（秒），可配
                if self.queue_service:
                    await self.queue_service.cleanup_expired_tasks()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"清理任务异常: {e}", exc_info=True)

    async def _cleanup(self):
        """清理资源"""
        logger.info(f"🧹 清理Worker资源: {self.worker_id}")

        try:
            # 清理心跳记录
            from app.core.redis_client import get_redis_service
            redis_service = get_redis_service()
            heartbeat_key = f"worker:{self.worker_id}:heartbeat"
            await redis_service.redis.delete(heartbeat_key)
        except Exception as e:
            logger.error(f"清理心跳记录失败: {e}", exc_info=True)

        try:
            # 关闭数据库连接（Redis 由 database.py 统一管理）
            await close_database()
        except Exception as e:
            logger.error(f"关闭数据库连接失败: {e}", exc_info=True)


async def main():
    """主函数"""
    # 统一日志入口：独立 worker 进程也走 logging_config（日志落 worker.log）
    from app.core.logging_config import setup_logging
    setup_logging()

    # 工作流/智能体种子同步（幂等；失败不阻断——store 读取自带种子降级）
    try:
        from app.engine.orchestrator.workflow import seeder as workflow_seeder

        workflow_seeder.sync_all()
    except Exception as e:
        logger.warning(f"⚠️ 工作流种子同步失败（读取将降级本地种子）: {e}", exc_info=True)

    # 创建并启动Worker
    worker = AnalysisWorker()

    try:
        await worker.start()
    except KeyboardInterrupt:
        logger.info("收到中断信号，正在关闭...")
    except Exception as e:
        logger.error(f"Worker异常退出: {e}", exc_info=True)
        sys.exit(1)

    logger.info("Worker已安全退出")


if __name__ == "__main__":
    asyncio.run(main())
