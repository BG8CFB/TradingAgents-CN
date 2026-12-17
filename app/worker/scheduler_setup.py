"""
定时任务注册模块

从 app/main.py lifespan 中提取，统一管理所有 APScheduler 定时任务。
使用新架构 SchedulerEngine 管理三市场域级同步。
"""

import asyncio
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.config import settings

logger = logging.getLogger("app.scheduler_setup")


def add_resilient_job(sched: AsyncIOScheduler, func, trigger, **kwargs):
    """添加具有容错能力的定时任务。"""
    defaults = {
        "max_instances": 1,
        "misfire_grace_time": 600,
        "coalesce": True,
        "replace_existing": True,
    }
    defaults.update(kwargs)
    sched.add_job(func, trigger, **defaults)


async def register_jobs(scheduler: AsyncIOScheduler, basics_sync_service, run_basics_sync_func):
    """
    注册所有定时任务。

    使用 SchedulerEngine 管理三市场域级同步，同时在主调度器上
    注册基础信息同步和实时行情入库等非域级任务。

    Args:
        scheduler: APScheduler AsyncIOScheduler 实例
        basics_sync_service: MultiSourceBasicsSyncService 实例
        run_basics_sync_func: 模块级基础信息同步函数
    """
    tz = settings.TIMEZONE

    # ── 启动新架构 SchedulerEngine（三市场域级同步）──
    _start_scheduler_engine(scheduler)

    # ── Basics sync（多数据源基础信息同步）──
    preferred_sources = None
    # 检查 Tushare 是否可用（DB 优先，.env 兜底；A 股优先 TUSHARE_CN_TOKEN，回退 TUSHARE_TOKEN）
    try:
        from app.utils.ds_key_utils import get_datasource_api_key
        tushare_available = bool(get_datasource_api_key("tushare"))
    except Exception:
        tushare_available = bool(
            settings.TUSHARE_ENABLED
            and (settings.TUSHARE_CN_TOKEN or settings.TUSHARE_TOKEN)
        )

    if tushare_available:
        preferred_sources = ["tushare", "akshare", "baostock"]
        logger.info("股票基础信息同步优先数据源: Tushare > AKShare > BaoStock")
    else:
        preferred_sources = ["akshare", "baostock"]
        logger.info("股票基础信息同步优先数据源: AKShare > BaoStock")

    _startup_sync_lock = asyncio.Lock()

    async def _run_startup_sync():
        if _startup_sync_lock.locked():
            logger.info("启动期同步已被锁定（可能正在执行），跳过")
            return
        async with _startup_sync_lock:
            await run_basics_sync_func(force=False, preferred_sources=preferred_sources)

    # 启动期同步任务走 task_registry（critical=False：shutdown 时统一 cancel，
    # 与 task_registry 文档注释的 _startup_sync 设计一致），完成后回调记录结果
    from app.core.task_registry import task_registry

    _sync_task = task_registry.register(
        _run_startup_sync(), name="basics_startup_sync", critical=False
    )
    _sync_task.add_done_callback(_handle_basics_sync_task_result)

    if settings.SYNC_STOCK_BASICS_ENABLED:
        sync_kwargs = {"force": False, "preferred_sources": preferred_sources}
        if settings.SYNC_STOCK_BASICS_CRON:
            add_resilient_job(
                scheduler, run_basics_sync_func,
                CronTrigger.from_crontab(settings.SYNC_STOCK_BASICS_CRON, timezone=tz),
                id="basics_sync_service",
                name="股票基础信息同步（多数据源）",
                kwargs=sync_kwargs,
            )
            logger.info(f"Stock basics sync scheduled by CRON: {settings.SYNC_STOCK_BASICS_CRON} ({tz})")
        else:
            hh, mm = (settings.SYNC_STOCK_BASICS_TIME or "06:30").split(":")
            add_resilient_job(
                scheduler, run_basics_sync_func,
                CronTrigger(hour=int(hh), minute=int(mm), timezone=tz),
                id="basics_sync_service",
                name="股票基础信息同步（多数据源）",
                kwargs=sync_kwargs,
            )
            logger.info(f"Stock basics sync scheduled daily at {settings.SYNC_STOCK_BASICS_TIME} ({tz})")

    # ── Quotes ingestion（实时行情入库）──
    if settings.QUOTES_INGEST_ENABLED:
        from app.data.sync.quotes_ingestion_service import QuotesIngestionService

        quotes_ingestion = QuotesIngestionService()
        await quotes_ingestion.ensure_indexes()
        add_resilient_job(
            scheduler, quotes_ingestion.run_once,
            IntervalTrigger(seconds=settings.QUOTES_INGEST_INTERVAL_SECONDS, timezone=tz),
            id="quotes_ingestion_service",
            name="实时行情入库服务",
        )
        logger.info(f"实时行情入库任务已启动: 每 {settings.QUOTES_INGEST_INTERVAL_SECONDS}s")

    # ── A 股数据完整性检查 ──
    add_resilient_job(
        scheduler, _run_cn_integrity_check,
        CronTrigger(hour=17, minute=0, timezone=tz),
        id="cn_integrity_check",
        name="A股数据完整性检查",
    )
    logger.info("A股完整性检查已配置: 每日 17:00")

    # ── 知识库增量索引（stock_news 向量化；独立 cron，与结算链路解耦） ──
    if settings.KB_INDEX_ENABLED:
        add_resilient_job(
            scheduler, _run_kb_incremental_index,
            IntervalTrigger(minutes=settings.KB_INDEX_INTERVAL_MINUTES, timezone=tz),
            id="kb_news_index",
            name="知识库增量索引",
        )
        logger.info(f"知识库增量索引已启动: 每 {settings.KB_INDEX_INTERVAL_MINUTES} 分钟")

    # ── 选股每日推荐（20:15 factor_scores 批算完成后）──
    add_resilient_job(
        scheduler, _run_screening_daily_recommendations,
        CronTrigger(hour=20, minute=47, timezone=tz),
        id="screening_daily_recommendations",
        name="选股每日推荐生成",
    )
    logger.info("选股每日推荐任务已注册: 每交易日 20:47")

    # ── 验证任务到期自动对照评分（排在 main.py 20:30 决策结算 job 之后）──
    if getattr(settings, "VERIFICATION_AUTO_SCORE_ENABLED", True):
        add_resilient_job(
            scheduler, _run_verification_auto_score,
            CronTrigger(hour=21, minute=0, timezone=tz),
            id="verification_auto_score_daily",
            name="验证任务到期自动评分",
        )
        logger.info("验证到期自动评分已配置: 每日 21:00")

    # ── 港股全量同步（通过 SchedulerEngine 已自动注册，此处仅注册状态检查等辅助任务）──
    _register_hk_auxiliary_jobs(scheduler)
    _register_us_auxiliary_jobs(scheduler)


def _start_scheduler_engine(scheduler: AsyncIOScheduler):
    """启动新架构 SchedulerEngine，将域级同步任务注册到主调度器上。

    engine.start() 幂等：内部有 scheduler.running 与 _jobs_registered 双重
    防重（main._init_scheduler 已先行 start 过时此处为 no-op），避免重复
    注册与重复加载 schedule.yaml。
    """
    try:
        from app.data.scheduler.engine import SchedulerEngine

        engine = SchedulerEngine(scheduler=scheduler)
        engine.start()

        SchedulerEngine._instance = engine
        logger.info("SchedulerEngine 已集成到主调度器")
    except Exception as e:
        logger.error(f"SchedulerEngine 启动失败: {e}", exc_info=True)


def get_scheduler_engine():
    """获取全局 SchedulerEngine 实例。"""
    from app.data.scheduler.engine import SchedulerEngine
    return SchedulerEngine.get_instance()


def _handle_basics_sync_task_result(task: asyncio.Task) -> None:
    if task.cancelled():
        logger.warning("启动期基础信息同步任务已取消")
        return
    try:
        task.result()
    except Exception as exc:
        logger.error(f"启动期基础信息同步任务失败: {exc}", exc_info=True)


def _register_hk_auxiliary_jobs(sched: AsyncIOScheduler):
    """注册港股辅助任务（基础信息同步 + 日线同步 + 状态检查，默认暂停）。"""
    from app.data.sync.hk_sync_service import (
        run_hk_basic_info_sync, run_hk_daily_quotes_sync, run_hk_status_check,
    )
    tz = settings.TIMEZONE

    add_resilient_job(
        sched, run_hk_basic_info_sync,
        CronTrigger.from_crontab(settings.HK_BASIC_INFO_SYNC_CRON, timezone=tz),
        id="hk_basic_info_sync",
        name="港股基础信息同步",
        kwargs={"force_update": False},
    )
    if not (settings.HK_UNIFIED_ENABLED and settings.HK_BASIC_INFO_SYNC_ENABLED):
        sched.pause_job("hk_basic_info_sync")

    add_resilient_job(
        sched, run_hk_daily_quotes_sync,
        CronTrigger.from_crontab(settings.HK_DAILY_QUOTES_SYNC_CRON, timezone=tz),
        id="hk_daily_quotes_sync",
        name="港股日线行情同步",
        kwargs={"incremental": True},
    )
    if not (settings.HK_UNIFIED_ENABLED and settings.HK_DAILY_QUOTES_SYNC_ENABLED):
        sched.pause_job("hk_daily_quotes_sync")

    add_resilient_job(
        sched, run_hk_status_check,
        CronTrigger.from_crontab(settings.HK_STATUS_CHECK_CRON, timezone=tz),
        id="hk_status_check",
        name="港股数据源状态检查",
    )
    if not (settings.HK_UNIFIED_ENABLED and settings.HK_STATUS_CHECK_ENABLED):
        sched.pause_job("hk_status_check")


def _register_us_auxiliary_jobs(sched: AsyncIOScheduler):
    """注册美股辅助任务（基础信息同步 + 日线同步 + 状态检查，默认暂停）。"""
    from app.data.sync.us_sync_service import (
        run_us_basic_info_sync, run_us_daily_quotes_sync, run_us_status_check,
    )
    tz = settings.TIMEZONE

    add_resilient_job(
        sched, run_us_basic_info_sync,
        CronTrigger.from_crontab(settings.US_BASIC_INFO_SYNC_CRON, timezone=tz),
        id="us_basic_info_sync",
        name="美股基础信息同步",
        kwargs={"force_update": False},
    )
    if not (settings.US_UNIFIED_ENABLED and settings.US_BASIC_INFO_SYNC_ENABLED):
        sched.pause_job("us_basic_info_sync")

    add_resilient_job(
        sched, run_us_daily_quotes_sync,
        CronTrigger.from_crontab(settings.US_DAILY_QUOTES_SYNC_CRON, timezone=tz),
        id="us_daily_quotes_sync",
        name="美股日线行情同步",
        kwargs={"incremental": True},
    )
    if not (settings.US_UNIFIED_ENABLED and settings.US_DAILY_QUOTES_SYNC_ENABLED):
        sched.pause_job("us_daily_quotes_sync")

    add_resilient_job(
        sched, run_us_status_check,
        CronTrigger.from_crontab(settings.US_STATUS_CHECK_CRON, timezone=tz),
        id="us_status_check",
        name="美股数据源状态检查",
    )
    if not (settings.US_UNIFIED_ENABLED and settings.US_STATUS_CHECK_ENABLED):
        sched.pause_job("us_status_check")


# ── 辅助异步任务函数 ──

async def _run_kb_incremental_index():
    """知识库增量索引（未配置向量模型时各市场自动 skip）"""
    try:
        from app.data.knowledge import run_incremental

        summary = await run_incremental()
        logger.info("知识库增量索引完成: %s", summary)
    except Exception as e:
        logger.error(f"知识库增量索引失败: {e}", exc_info=True)


async def _run_verification_auto_score():
    """验证任务到期自动评分（失败只记日志，次日批次自然重试）。"""
    try:
        from app.services.verification_service import get_verification_service

        stats = await get_verification_service().score_due_tasks()
        if any(stats.values()):
            logger.info("验证到期自动评分完成: %s", stats)
    except Exception as e:
        logger.error(f"验证到期自动评分失败: {e}", exc_info=True)


async def _run_cn_integrity_check():
    """A股数据完整性检查"""
    try:
        from app.data.sync.cn_data_integrity_service import get_integrity_service
        service = get_integrity_service()
        report = await service.run_full_check()
        logger.info("完整性检查完成: errors=%d, warnings=%d", report.error_count, report.warning_count)
    except Exception as e:
        logger.error(f"完整性检查失败: {e}", exc_info=True)


async def _run_screening_daily_recommendations():
    """每日推荐生成（幂等覆盖；失败只记日志不重试——次日自然覆盖）。

    推荐 20:47 落库后，若用户开启 screening_daily_insight_enabled，
    串联一次 L1 自动研判（默认策略 Top-20）；研判失败不影响已落库的
    推荐列表（内层独立 try，insight_status=failed 仅作标注）。
    """
    try:
        from app.services.screening.strategy_service import StrategyService
        summary = await StrategyService().generate_daily_recommendations()
        logger.info("选股每日推荐完成: %s", summary)
    except Exception as e:
        logger.error(f"选股每日推荐生成失败: {e}", exc_info=True)
        return
    try:
        from app.services.screening.insight_service import (
            ScreeningInsightService,
        )
        outcome = await ScreeningInsightService().run_daily_auto_if_enabled()
        if outcome is not None:
            logger.info("每日自动研判完成: %s", outcome)
    except Exception as e:
        logger.error(f"每日自动研判异常: {e}", exc_info=True)
