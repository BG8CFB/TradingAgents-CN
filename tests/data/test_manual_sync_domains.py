"""手动单域同步暴露测试：调度域注册表与路由白名单同源，新投研域可手动触发。"""

import pytest

from app.data.scheduler.jobs import registered_domains
from app.data.scheduler.jobs.cn import (
    CNAnnouncementsJob,
    CNConceptsJob,
    CNDividendJob,
    CNEarningsForecastJob,
    CNMacroJob,
    CNTradingSuspensionsJob,
)


def test_registered_domains_cover_scheduled_and_manual_cn_domains():
    cn = set(registered_domains("CN"))
    # 原有调度域
    assert {"trade_calendar", "basic_info", "daily_quotes", "daily_indicators",
            "adj_factors", "financial_data", "market_quotes", "news",
            "money_flow", "margin_trading", "dragon_tiger", "block_trade",
            "sector_quotes", "index_quotes", "intraday_quotes", "factor_scores"} <= cn
    # 手动/按需投研域
    assert {"dividend", "announcements", "macro", "concepts",
            "trading_suspensions", "earnings_forecast"} <= cn
    # 逐股域需指定 symbol，不暴露全市场域级同步
    assert "shareholder" not in cn and "research_reports" not in cn
    assert "daily_quotes" in registered_domains("HK")
    assert "pre_post_market" in registered_domains("US")


@pytest.mark.parametrize("job_cls, domain", [
    (CNDividendJob, "dividend"),
    (CNAnnouncementsJob, "announcements"),
    (CNMacroJob, "macro"),
    (CNConceptsJob, "concepts"),
    (CNTradingSuspensionsJob, "trading_suspensions"),
    (CNEarningsForecastJob, "earnings_forecast"),
])
def test_manual_domain_jobs_are_not_scheduled_but_use_market_wide_fetch(job_cls, domain):
    job = job_cls()
    assert job.market == "CN" and job.domain == domain
    assert job._needs_symbol_list() is False
    with pytest.raises(NotImplementedError):
        job.get_cron()
