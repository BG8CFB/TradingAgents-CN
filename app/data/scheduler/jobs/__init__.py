"""Scheduler jobs 基类和调度配置。"""

from typing import List


def registered_domains(market: str) -> List[str]:
    """返回指定市场已注册调度任务的数据域（与 JobRegistry 同源，防白名单漂移）。"""
    from app.data.scheduler.job_registry import JobRegistry

    registry = JobRegistry()
    m = (market or "").upper()
    if m == "CN":
        from app.data.scheduler.jobs.cn import register_cn_jobs

        register_cn_jobs(registry)
    elif m == "HK":
        from app.data.scheduler.jobs.hk import register_hk_jobs

        register_hk_jobs(registry)
    elif m == "US":
        from app.data.scheduler.jobs.us import register_us_jobs

        register_us_jobs(registry)
    return sorted(j["domain"] for j in registry.list_jobs(m))
