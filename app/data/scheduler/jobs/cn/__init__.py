"""A 股调度任务注册。"""

import logging

from app.data.scheduler.jobs.base.compute_job import ComputeJob
from app.data.scheduler.jobs.base.sync_job import BaseSyncJob

logger = logging.getLogger(__name__)


class CNTradeCalendarJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "trade_calendar")
    def get_cron(self) -> str:
        return "0 0 * * *"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNBasicInfoJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "basic_info")
    def get_cron(self) -> str:
        return "0 9 * * *"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNDailyQuotesJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "daily_quotes")
    def get_cron(self) -> str:
        return "15 16 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNDailyIndicatorsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "daily_indicators")
    def get_cron(self) -> str:
        return "45 16 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNIndexQuotesJob(BaseSyncJob):
    """指数日线同步 — 固定基准宇宙（index_universe），不查 basic_info 股票池。"""
    def __init__(self):
        super().__init__("CN", "index_quotes")
    def get_cron(self) -> str:
        return "25 16 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"
    async def _get_symbols(self) -> list:
        from app.data.core.index_universe import get_index_symbols

        return get_index_symbols("CN")


class CNAdjFactorsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "adj_factors")
    def get_cron(self) -> str:
        return "0 17 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNFinancialDataJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "financial_data")
    def get_cron(self) -> str:
        return "0 20 * * *"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNMarketQuotesJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "market_quotes")
    def get_cron(self) -> str:
        return "5 15 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNNewsJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "news")
    def get_cron(self) -> str:
        return "0 */2 * * *"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNIntradayQuotesJob(BaseSyncJob):
    """分钟级行情同步 — 仅同步热门标的或按需触发。"""
    def __init__(self):
        super().__init__("CN", "intraday_quotes")
        self.force_sync = True
    def get_cron(self) -> str:
        return "*/30 9-14 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNMoneyFlowJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "money_flow")
    def get_cron(self) -> str:
        return "30 16 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNMarginTradingJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "margin_trading")
    def get_cron(self) -> str:
        return "0 17 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNDragonTigerJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "dragon_tiger")
    def get_cron(self) -> str:
        return "0 18 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


class CNBlockTradeJob(BaseSyncJob):
    def __init__(self):
        super().__init__("CN", "block_trade")
    def get_cron(self) -> str:
        return "30 18 * * 1-5"
    def get_timezone(self) -> str:
        return "Asia/Shanghai"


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
        try:
            result["backfill"] = await engine.backfill_missing("CN")
        except Exception as e:  # noqa: BLE001 - 补算失败不阻断当日批算
            logger.warning("因子分缺口补算失败: %s", e)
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
    CNFactorScoreJob,
]


def register_cn_jobs(registry) -> None:
    for job_cls in _CN_JOBS:
        job = job_cls()
        registry.register(job.domain, "CN", job_cls)
