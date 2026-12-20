"""
定时任务注册模块

从 app/main.py lifespan 中提取，统一管理所有 APScheduler 定时任务。
使用新架构 SchedulerEngine 管理三市场域级同步。
"""

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.config import Settings, settings
from app.data.core.market import is_market_sync_enabled
from app.data.scheduler.cron import cron_trigger

logger = logging.getLogger(__name__)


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


async def register_jobs(scheduler: AsyncIOScheduler):
    """在已启动的调度器注册应用级任务，域同步及时间表只由 SchedulerEngine 管理。"""
    tz = settings.TIMEZONE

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

    _register_market_status_checks(scheduler)


def _register_market_status_checks(sched: AsyncIOScheduler, *, config: Settings = settings):
    """域同步由 SchedulerEngine 独占。独立状态任务只读取本地统计与健康信号。"""
    for market, label in (("HK", "港股"), ("US", "美股")):
        if not is_market_sync_enabled(market, config=config):
            continue
        enabled = getattr(config, f"{market}_STATUS_CHECK_ENABLED")
        expression = getattr(config, f"{market}_STATUS_CHECK_CRON")
        add_resilient_job(
            sched, _run_market_status_check, cron_trigger(expression, config.TIMEZONE),
            id=f"{market.lower()}_status_check", name=f"{label}数据源状态检查",
            kwargs={"market": market},
            **({} if enabled else {"next_run_time": None}),
        )


async def _run_market_status_check(market: str, *, config: Settings = settings) -> dict:
    """读取已启用市场的缓存统计和最近交易日，不探测上游或按熔断状态推断可用性。"""
    if not is_market_sync_enabled(market, config=config):
        return {"market": market, "status": "skipped", "reason": "market_disabled"}

    from app.data.core.interface import DataInterface

    di = DataInterface.get_instance()
    stats = await di.get_domain_stats(market, ["basic_info", "daily_quotes"])
    latest = await di.screen(
        market, "daily_quotes", filters={"period": {"$in": [None, "daily"]}},
        projection={"trade_date": 1}, sort=[("trade_date", -1)], limit=1, include_total=False,
    )
    health = await di.get_source_health(market)
    updated = stats["basic_info"]["last_updated"]
    fields = ("data_source", "domain", "circuit_state", "success_rate_1h", "total_calls")
    result = {
        "market": market,
        "basic_info_count": stats["basic_info"]["records"],
        "daily_quotes_count": stats["daily_quotes"]["records"],
        "latest_basic_info_update": str(updated) if updated else None,
        "latest_trade_date": latest["items"][0].get("trade_date") if latest["items"] else None,
        "source_health": [{key: row.get(key) for key in fields} for row in health],
    }
    logger.info("%s 状态检查完成，最近交易日=%s 源健康记录=%d", market, result["latest_trade_date"], len(health))
    return result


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
