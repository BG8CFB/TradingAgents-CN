"""数据预取（自 analysis_service.py 拆分）。

职责：分析执行前把该股票在该市场的全部支持数据域拉取入 MongoDB，
保证分析过程数据命中标准库；含符号规范化（与 schema normalize_symbol 一致）。
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from functools import partial
from typing import Any, Dict, List

from app.data.core.interface import DataInterface

logger = logging.getLogger(__name__)


def summarize_prefetch_result(
    result: Any, *, enabled: bool = True, error: str | None = None
) -> Dict[str, Any]:
    """把 DataInterface.refresh 结果整理为可落库/展示的分析前数据刷新状态快照。

    状态：skipped（用户关闭）/ failed（刷新整体异常）/ completed；
    domains 记录每域 status/record_count/error，degraded_domains 列出失败、超时、跳过和无数据项，
    供报告与任务详情展示「哪些域没有取到新鲜数据」。
    """
    domains: Dict[str, Dict[str, Any]] = {}
    degraded: List[str] = []
    if result is not None and getattr(result, "domains", None):
        for domain, dr in result.domains.items():
            status = getattr(dr, "status", "failed")
            item = {
                "status": status,
                "record_count": int(getattr(dr, "record_count", 0) or 0),
                "error": getattr(dr, "error", None),
            }
            domains[domain] = item
            if status in ("failed", "timeout", "no_data", "skipped"):
                degraded.append(domain)
    if not enabled:
        status = "skipped"
    elif error is not None or not domains:
        status = "failed"
        error = error or "未取得刷新结果，请检查数据同步状态"
    elif all(d["status"] in ("timeout", "failed") for d in domains.values()):
        status = "failed"
        error = "请求的数据域均刷新失败或超时"
    else:
        status = "completed"
    return {
        "enabled": enabled,
        "status": status,
        "error": error,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "domains": domains,
        "degraded_domains": degraded,
    }


class PrefetchMixin:
    """数据预取 mixin：分析前的全域数据拉取。"""

    @staticmethod
    def _normalize_symbol_for_data(symbol: str, market: str) -> str:
        """规范化股票代码以匹配数据库存储格式（与 schema normalize_symbol 一致）"""
        symbol = (symbol or "").strip()
        if market == "CN":
            return symbol.replace(".SZ", "").replace(".SH", "").replace(".BJ", "").zfill(6)
        if market == "HK":
            return symbol.replace(".HK", "").replace(".hk", "").zfill(5)
        return symbol.upper()

    def _prefetch_stock_data(
        self,
        market: str,
        symbol: str,
        *,
        include_details: bool = False,
        as_of: str | None = None,
        guard: Callable[[Callable[[], Awaitable[Any]]], Awaitable[Any]] | None = None,
    ):
        """预拉取该股票在该市场的所有支持数据域到 MongoDB。

        拉取 DataRefreshService 支持的全部按需刷新域（不依赖分析师选择），
        确保分析过程中所有数据都从 MongoDB 命中。

        Args:
            market: 市场标识 (CN/HK/US)
            symbol: 股票代码
            include_details: 为 True 时返回 (domain_statuses, RefreshResult)
            as_of: 历史基准日（YYYY-MM-DD）。给定时预拉取区间与写入均截断到该时点，
                避免历史日期分析首次预取写入晚于基准日的数据；None 按当前行为拉取。
            guard: 有任务时在主循环中检查执行权，只在可用时启动刷新，并负责取消收尾。

        Returns:
            各域的刷新状态 {domain: status}
        """
        from app.core.async_utils import run_async

        # 传入 domains=None，由 DataRefreshService 拉取全部支持的域
        di = DataInterface.get_instance()
        refresh = partial(
            di.refresh, market, symbol,
            domains=None, force=False, timeout=60, as_of=as_of,
            overall_timeout=55,  # 线程桥最多等 60 秒，预留取消、解锁与汇总时间
        )
        result = run_async(guard(refresh) if guard else refresh(), cancel_on_timeout=True)
        # 记录结果摘要
        domain_statuses = {}
        for domain, dr in result.domains.items():
            domain_statuses[domain] = dr.status
            if dr.status == "failed":
                logger.warning(f"📊 [数据预拉取] {domain} 失败: {dr.error}")
            else:
                logger.info(f"📊 [数据预拉取] {domain}: {dr.status} ({dr.record_count} 条, {dr.latency_ms}ms)")

        refreshed = sum(1 for s in domain_statuses.values() if s == "refreshed")
        fresh = sum(1 for s in domain_statuses.values() if s == "fresh")
        failed = sum(1 for s in domain_statuses.values() if s in ("failed", "timeout"))
        logger.info(f"📊 [数据预拉取] 完成: {refreshed} 个域刷新, {fresh} 个域已是最新, {failed} 个域失败")

        if include_details:
            return domain_statuses, result
        return domain_statuses
