"""A 股调度任务注册。"""

import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import Optional

import yaml

from app.data.config.update_strategy import get_update_strategy
from app.data.core.as_of import normalize_day
from app.data.core.market import get_market_timezone
from app.data.scheduler.jobs.base.compute_job import ComputeJob
from app.data.scheduler.jobs.base.sync_job import BaseSyncJob

logger = logging.getLogger(__name__)

# 调度时间表的单一事实源是同目录 schedule.yaml（SchedulerEngine 从它注册
# cron 与 depends_on）。Job 类的 get_cron/get_timezone 委托该文件读取，
# 避免在 Python 里再维护一份时刻表而产生漂移。
_SCHEDULE_PATH = os.path.join(os.path.dirname(__file__), "schedule.yaml")
_schedule_cache: dict = {}


def _schedule_conf(domain: str) -> dict:
    """读取 schedule.yaml 中某域的配置（进程内缓存一次）。"""
    if not _schedule_cache:
        with open(_SCHEDULE_PATH, "r", encoding="utf-8") as f:
            _schedule_cache.update(yaml.safe_load(f) or {})
    return _schedule_cache.get(domain) or {}


def _cron_from_schedule(domain: str) -> str:
    conf = _schedule_conf(domain)
    if "cron" not in conf:
        raise KeyError(
            f"schedule.yaml 未配置 {domain} 的 cron；定时排程以 schedule.yaml 为"
            "单一事实源，新域须先在 yaml 登记"
        )
    return conf["cron"]


def _tz_from_schedule(domain: str) -> str:
    return _schedule_conf(domain).get("timezone", "Asia/Shanghai")


class CNTradeCalendarJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "trade_calendar")
    def get_cron(self) -> str:
        return _cron_from_schedule("trade_calendar")
    def get_timezone(self) -> str:
        return _tz_from_schedule("trade_calendar")


class CNBasicInfoJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "basic_info")
    def get_cron(self) -> str:
        return _cron_from_schedule("basic_info")
    def get_timezone(self) -> str:
        return _tz_from_schedule("basic_info")


class CNDailyQuotesJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "daily_quotes")
    def get_cron(self) -> str:
        return _cron_from_schedule("daily_quotes")
    def get_timezone(self) -> str:
        return _tz_from_schedule("daily_quotes")


class CNDailyIndicatorsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "daily_indicators")
    def get_cron(self) -> str:
        return _cron_from_schedule("daily_indicators")
    def get_timezone(self) -> str:
        return _tz_from_schedule("daily_indicators")


class CNIndexQuotesJob(BaseSyncJob):
    """指数日线同步 — 固定基准宇宙（index_universe），不查 basic_info 股票池。"""
    def __init__(self):
        super().__init__("CN", "index_quotes")
    def get_cron(self) -> str:
        return _cron_from_schedule("index_quotes")
    def get_timezone(self) -> str:
        return _tz_from_schedule("index_quotes")
    async def _get_symbols(self) -> list:
        from app.data.core.index_universe import get_index_symbols

        return get_index_symbols("CN")


class CNAdjFactorsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "adj_factors")
    def get_cron(self) -> str:
        return _cron_from_schedule("adj_factors")
    def get_timezone(self) -> str:
        return _tz_from_schedule("adj_factors")


class CNFinancialDataJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "financial_data")
    def get_cron(self) -> str:
        return _cron_from_schedule("financial_data")
    def get_timezone(self) -> str:
        return _tz_from_schedule("financial_data")


class CNMarketQuotesJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "market_quotes")
    def get_cron(self) -> str:
        return _cron_from_schedule("market_quotes")
    def get_timezone(self) -> str:
        return _tz_from_schedule("market_quotes")


class CNNewsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "news")
    def get_cron(self) -> str:
        return _cron_from_schedule("news")
    def get_timezone(self) -> str:
        return _tz_from_schedule("news")


class CNIntradayQuotesJob(BaseSyncJob):
    """分钟级行情同步 — 仅同步热门标的或按需触发（不排定时）。"""
    def __init__(self):
        super().__init__("CN", "intraday_quotes")
        self.force_sync = True
    def get_cron(self) -> str:
        # 该域按需手动触发，schedule.yaml 不登记（登记即会被引擎排定时）
        raise NotImplementedError("intraday_quotes 不排定时，仅按需触发")
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNMoneyFlowJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "money_flow")
    def get_cron(self) -> str:
        return _cron_from_schedule("money_flow")
    def get_timezone(self) -> str:
        return _tz_from_schedule("money_flow")


class CNMarginTradingJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "margin_trading")
    def get_cron(self) -> str:
        return _cron_from_schedule("margin_trading")
    def get_timezone(self) -> str:
        return _tz_from_schedule("margin_trading")


class CNDragonTigerJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "dragon_tiger")
    def get_cron(self) -> str:
        return _cron_from_schedule("dragon_tiger")
    def get_timezone(self) -> str:
        return _tz_from_schedule("dragon_tiger")


class CNBlockTradeJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "block_trade")
    def get_cron(self) -> str:
        return _cron_from_schedule("block_trade")
    def get_timezone(self) -> str:
        return _tz_from_schedule("block_trade")


class CNCorporateActionsJob(BaseSyncJob):
    """按除权日检查 A 股全市场，检查点代表成功检查的自然日，允许窗口内无事件。"""

    def __init__(self):
        super().__init__("CN", "corporate_actions")

    def get_cron(self) -> str:
        return _cron_from_schedule(self.domain)

    def get_timezone(self) -> str:
        return _tz_from_schedule(self.domain)

    def _needs_symbol_list(self) -> bool:
        return False

    def _batch_timeout(self) -> float:
        """全部重试共享预算，至少预留四分之一租期给取消、持久化和释放锁。"""
        strategy = get_update_strategy(self.market, self.domain)
        requested = max(1, int(strategy.get("batch_timeout_seconds", 2700)))
        return min(requested, self.lock_ttl_seconds * 0.75)

    async def _execute_unlocked(self) -> dict:
        budget = self._batch_timeout()
        try:
            return await asyncio.wait_for(super()._execute_unlocked(), timeout=budget)
        except TimeoutError:
            message = f"公司行动同步超过 {budget:g} 秒，未完成的窗口待补采"
            logger.warning(message)
            await self._metadata.insert_event({
                "event_type": "SYNC_FAILED",
                "market": self.market,
                "domain": self.domain,
                "error": message,
                "latency_ms": int(budget * 1000),
            })
            return {"status": "failed", "error": message}

    async def _start_date(self, checkpoint: Optional[str], symbol: Optional[str] = None) -> str:
        strategy = get_update_strategy(self.market, self.domain)
        today = datetime.now(get_market_timezone(self.market)).date()
        checked = normalize_day(checkpoint)
        if self.sync_mode == "full" or not checked or checked > today.isoformat():
            window = max(1, int(strategy.get("initial_days", 14)))
            return (today - timedelta(days=window - 1)).isoformat()
        # 实施公告可能晚于作业触发时间。补扫已查日期，也不跳过停机期间。
        days = max(1, int(strategy.get("overlap_days", 7)))
        return min(checked, (today - timedelta(days=days - 1)).isoformat())


class CNSectorQuotesJob(BaseSyncJob):
    """行业/概念板块行情快照同步 — 市场级批量（不查股票列表）。"""
    def __init__(self):
        super().__init__("CN", "sector_quotes")
    def get_cron(self) -> str:
        return _cron_from_schedule("sector_quotes")
    def get_timezone(self) -> str:
        return _tz_from_schedule("sector_quotes")


class _CNManualDomainJob(BaseSyncJob):
    """投研扩展域的手动/按需同步任务：不排定时，仅经管理 API/界面手动触发。

    这些域在 update_strategy.yaml 中标记为 manual / on_demand_before_analysis；
    全市场拉取口径（symbol="__all__"）支持一次性拉取，逐股场景走
    DataInterface.refresh(symbol=...) 按需刷新路径。
    """
    def get_cron(self) -> str:
        # 不登记 schedule.yaml（登记即会被引擎排定时）
        raise NotImplementedError(f"{self.domain} 不排定时，仅手动/按需触发")
    def get_timezone(self) -> str:
        return "Asia/Shanghai"
    def _needs_symbol_list(self) -> bool:
        return False


class CNDividendJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "dividend")


class CNAnnouncementsJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "announcements")


class CNMacroJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "macro")


class CNConceptsJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "concepts")


class CNTradingSuspensionsJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "trading_suspensions")


class CNEarningsForecastJob(_CNManualDomainJob):
    def __init__(self):
        super().__init__("CN", "earnings_forecast")


def _backfill_alert(backfill) -> Optional[dict]:
    """因子补算结果 → 告警明细；无需告警返回 None。

    引擎契约：backfill 含 status（ok/partial/failed）与 failed（补算失败
    日期列表）。status != "ok" 或 failed 非空时调度侧必须让失败可见，
    不能把任务记成完全成功。
    """
    if not isinstance(backfill, dict):
        return None
    failed = backfill.get("failed") or []
    status = backfill.get("status")
    if status == "ok" and not failed:
        return None
    return {
        "backfill_status": status or ("failed" if failed else "unknown"),
        "backfill_failed": list(failed),
        "backfill_missing": list(backfill.get("missing") or []),
    }


class CNFactorScoreJob(ComputeJob):
    """A 股 L0 因子批算任务 — 每交易日收盘数据齐备后跑全市场因子计算。"""
    market = "CN"
    domain = "factor_scores"

    async def compute(self) -> dict:
        from app.data.factors.engine import FactorScoreEngine

        engine = FactorScoreEngine()
        result = await engine.compute_and_store("CN")
        # 补算缺口交易日：引擎只算「最新单日」，若某交易日跑批时当日行情尚未入库，
        # 那天会被永久跳过（下次跑直接算更新的日期）→ 这里检测并补算回来。
        # 补算失败不阻断当日批算（当日分已入库），但必须在监控/事件里可见。
        try:
            result["backfill"] = await engine.backfill_missing("CN")
        except Exception as e:  # noqa: BLE001 - 补算失败不阻断当日批算
            logger.warning("因子分缺口补算失败: %s", e, exc_info=True)
            result["backfill"] = {"status": "failed", "error": str(e)}
        alert = _backfill_alert(result.get("backfill"))
        if alert is not None:
            logger.warning("因子分补算未完全成功: %s", alert)
            from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

            await MetadataRepo().insert_event({
                "event_type": "SYNC_PARTIAL",
                "market": self.market,
                "domain": self.domain,
                **alert,
            })
            result.update(alert)
        return result


_CN_JOBS = [
    CNTradeCalendarJob,
    CNBasicInfoJob,
    CNDailyQuotesJob,
    CNIndexQuotesJob,
    CNDailyIndicatorsJob,
    CNAdjFactorsJob,
    CNFinancialDataJob,
    CNMarketQuotesJob,
    CNNewsJob,
    CNIntradayQuotesJob,
    CNMoneyFlowJob,
    CNMarginTradingJob,
    CNDragonTigerJob,
    CNBlockTradeJob,
    CNCorporateActionsJob,
    CNSectorQuotesJob,
    CNDividendJob,
    CNAnnouncementsJob,
    CNMacroJob,
    CNConceptsJob,
    CNTradingSuspensionsJob,
    CNEarningsForecastJob,
    CNFactorScoreJob,
]


def register_cn_jobs(registry) -> None:
    for job_cls in _CN_JOBS:
        job = job_cls()
        registry.register(job.domain, "CN", job_cls)
