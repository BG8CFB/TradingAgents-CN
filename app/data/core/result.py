"""刷新结果数据结构。"""

from dataclasses import dataclass, field
from typing import Dict, Optional

from app.data.schema.base.enums import RefreshStatus


@dataclass
class DomainRefreshResult:
    """单域刷新结果。"""
    domain: str
    status: str  # fresh / refreshed / no_data / failed / timeout / skipped
    record_count: int = 0
    source: Optional[str] = None
    fallback_from: Optional[str] = None
    error: Optional[str] = None
    latency_ms: int = 0
    trade_count: Optional[int] = None  # CN 大宗交易的接收笔数，区别于变化的分组文档数


@dataclass
class RefreshResult:
    """多域刷新汇总结果。"""
    status: str = RefreshStatus.FAILED  # 整体状态
    symbol: str = ""
    market: str = ""
    domains: Dict[str, DomainRefreshResult] = field(default_factory=dict)
    source_used: Optional[str] = None
    fallback_from: Optional[str] = None
    total_latency_ms: int = 0
    error: Optional[str] = None

    def compute_status(self) -> str:
        """根据各域结果计算整体状态。

        ``skipped`` 表示该域因锁被另一刷新占用而未执行、``no_data`` 表示
        源正常但该标的在此域无记录——两者都不计入成败判定。若全部域都是
        skipped / no_data，整体状态取该状态；混合时按其余域的结果计算
        （skipped / no_data 不拉低整体判定）。
        """
        if not self.domains:
            return RefreshStatus.FAILED

        statuses = [d.status for d in self.domains.values()]

        # 排除 skipped / no_data 域，仅用剩余域做整体判定
        non_skipped = [s for s in statuses if s != RefreshStatus.SKIPPED]
        effective = [s for s in non_skipped if s != "no_data"]
        if not non_skipped:
            self.status = RefreshStatus.SKIPPED
            return self.status
        if not effective:
            self.status = "no_data"
            return self.status

        all_fresh = all(s == "fresh" for s in effective)
        all_success = all(s in ("fresh", "refreshed") for s in effective)
        any_failed = "failed" in effective
        any_timeout = "timeout" in effective

        if all_fresh:
            self.status = RefreshStatus.FRESH
        elif all_success:
            self.status = RefreshStatus.REFRESHED
        elif any_failed or any_timeout:
            if any(s in ("fresh", "refreshed") for s in effective):
                self.status = RefreshStatus.PARTIAL
            else:
                self.status = RefreshStatus.FAILED
        else:
            self.status = RefreshStatus.FAILED
        return self.status
