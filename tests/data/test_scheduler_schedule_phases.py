"""CN schedule.yaml 相位元数据测试：每条目有合法 phase，调度引擎可正常加载。"""

import os

import yaml

SCHEDULE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "app", "data", "scheduler", "jobs", "cn", "schedule.yaml"
)
VALID_PHASES = {"pre_market", "intraday", "post_market", "maintenance"}


def _load_schedule() -> dict:
    with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def test_every_cn_entry_has_valid_phase():
    conf = _load_schedule()
    assert conf, "CN schedule.yaml 不应为空"
    for domain, entry in conf.items():
        assert entry.get("phase") in VALID_PHASES, f"{domain} phase 非法: {entry.get('phase')}"
        assert isinstance(entry.get("trading_day_only"), bool), f"{domain} 缺少 trading_day_only"
    # 四个相位都应有条目覆盖
    assert {entry["phase"] for entry in conf.values()} == VALID_PHASES


def test_cn_phase_assignment_by_execution_time():
    conf = _load_schedule()
    assert conf["trade_calendar"]["phase"] == "maintenance"
    assert conf["basic_info"]["phase"] == "maintenance"
    assert conf["margin_trading"]["phase"] == "pre_market"
    assert conf["news"]["phase"] == "intraday"
    for domain in (
        "market_quotes",
        "daily_quotes",
        "index_quotes",
        "money_flow",
        "sector_quotes",
        "daily_indicators",
        "adj_factors",
        "financial_data",
        "factor_scores",
        "dragon_tiger",
        "block_trade",
    ):
        assert conf[domain]["phase"] == "post_market", domain


def test_schedule_trading_day_only_matches_update_strategy():
    from app.data.config.update_strategy import get_update_strategy

    conf = _load_schedule()
    for domain, entry in conf.items():
        strategy = get_update_strategy("CN", domain)
        assert strategy["trading_day_only"] == entry["trading_day_only"], domain


def test_engine_loads_cn_schedule_with_phase_metadata(scheduler_engine):
    scheduler_engine.load_schedule("CN", SCHEDULE_PATH)
    conf = _load_schedule()

    job_ids = {job.id for job in scheduler_engine._scheduler.get_jobs()}
    assert job_ids == {f"cn_{domain}" for domain in conf}
    assert scheduler_engine._job_configs[("CN", "daily_quotes")]["phase"] == "post_market"
    assert scheduler_engine._job_configs[("CN", "margin_trading")]["phase"] == "pre_market"


def test_cn_job_get_cron_still_matches_schedule(scheduler_engine):
    from app.data.scheduler.job_registry import JobRegistry
    from app.data.scheduler.jobs.base.compute_job import ComputeJob
    from app.data.scheduler.jobs.base.sync_job import BaseSyncJob
    from app.data.scheduler.jobs.cn import register_cn_jobs

    conf = _load_schedule()
    registry = JobRegistry()
    register_cn_jobs(registry)
    for domain, entry in conf.items():
        job_entry = registry.get_job(domain, "CN")
        assert job_entry is not None, f"{domain} 未注册 Job"
        job = job_entry["class"]()
        if isinstance(job, BaseSyncJob):
            assert job.get_cron() == entry["cron"], domain
        else:
            assert isinstance(job, ComputeJob), domain


def test_market_quotes_snapshot_waits_for_after_hours_session():
    """2026 交易新规的盘后固定价格交易 15:30 才结束，快照不得提前到 15:05。"""
    snapshot = _load_schedule()["market_quotes"]
    assert snapshot["cron"] == "35 15 * * 1-5"
    assert snapshot["timezone"] == "Asia/Shanghai"
    assert snapshot["trading_day_only"] is True
    assert "15:35" in snapshot["description"]
