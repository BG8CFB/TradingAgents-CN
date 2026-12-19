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
    assert "daily_quotes" in registered_domains("US")


@pytest.mark.asyncio
async def test_us_extended_hours_are_read_only(isolated_mongo_db):
    """保留已有盘前盘后行情的时点查询，禁止向用户宣传未实现的上游同步。"""
    from app.data.core.interface import DataInterface
    from app.data.core.registry.capability import CapabilityRegistry
    from app.data.core.registry.priority import PriorityConfig
    from app.data.storage.mongo.collections import get_collection_name

    domain = "pre_post_market"
    await isolated_mongo_db[get_collection_name(domain, "US")].insert_many([
        {"symbol": "TEST", "trade_date": day, "session_type": "pre", "price": price}
        for day, price in [("2026-01-05", 20), ("2026-01-06", 30)]
    ])
    resp = await DataInterface().read("US", domain, "TEST", as_of="2026-01-05")
    assert [row["price"] for row in resp["data"]] == [20]
    assert not resp["auto_refreshed"]
    assert domain not in registered_domains("US")
    assert CapabilityRegistry().get_sources("US", domain) == []
    assert PriorityConfig().get_default_sources("US", domain) == []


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
