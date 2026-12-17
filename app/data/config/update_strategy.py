"""更新策略配置访问层（update_strategy.yaml）。

结构：全局 defaults → 市场 defaults → 市场域配置，逐层深合并。
供 BaseSyncJob 取重试/退避策略，供管理 API 展示域更新策略。
"""

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List

from app.data.config import load_yaml

_CONFIG_FILE = "update_strategy.yaml"


@dataclass(frozen=True)
class RetryPolicy:
    """单域同步失败重试策略：最多尝试 max_attempts 次，第 i 次重试前等待 backoff_seconds[i-1]。"""

    max_attempts: int = 3
    backoff_seconds: List[float] = field(default_factory=lambda: [30.0, 120.0])

    def delay_before(self, next_attempt: int) -> float:
        """第 next_attempt（从 2 起）次尝试前的等待秒数，超出列表取最后一项。"""
        if not self.backoff_seconds:
            return 0.0
        idx = min(max(next_attempt - 2, 0), len(self.backoff_seconds) - 1)
        return max(0.0, float(self.backoff_seconds[idx]))


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def get_update_strategy(market: str, domain: str) -> Dict[str, Any]:
    """返回合并后的域更新策略；配置文件缺失时返回空 dict 的兜底（调用方用默认值）。"""
    cfg = load_yaml(_CONFIG_FILE) or {}
    merged = copy.deepcopy(cfg.get("defaults") or {})
    mcfg = (cfg.get("markets") or {}).get(str(market).upper()) or {}
    merged = _deep_merge(merged, mcfg.get("defaults") or {})
    domain_cfg = (mcfg.get("domains") or {}).get(domain) or {}
    return _deep_merge(merged, domain_cfg)


def parse_retry_policy(strategy: Dict[str, Any]) -> RetryPolicy:
    """从策略 dict 解析重试策略（非法值回退默认）。"""
    retry = strategy.get("retry") if isinstance(strategy, dict) else None
    if not isinstance(retry, dict):
        return RetryPolicy()
    attempts = retry.get("max_attempts", 3)
    try:
        max_attempts = max(1, int(attempts))
    except (TypeError, ValueError):
        max_attempts = 3
    raw_backoff = retry.get("backoff_seconds")
    backoff: List[float] = []
    if isinstance(raw_backoff, (list, tuple)):
        for b in raw_backoff:
            try:
                val = float(b)
            except (TypeError, ValueError):
                continue
            if val >= 0:
                backoff.append(val)
    return RetryPolicy(max_attempts=max_attempts, backoff_seconds=backoff or [30.0, 120.0])


def get_retry_policy(market: str, domain: str) -> RetryPolicy:
    return parse_retry_policy(get_update_strategy(market, domain))


def is_revision_audit_enabled(market: str, domain: str) -> bool:
    """该域是否开启字段级更正审计（data_revisions）。"""
    strategy = get_update_strategy(market, domain)
    return bool(strategy.get("revision_audit"))


def is_trading_day_only(market: str, domain: str, default: bool = False) -> bool:
    """该域是否只在交易日执行；配置缺失或非布尔时回退到 default。"""
    strategy = get_update_strategy(market, domain)
    value = strategy.get("trading_day_only") if isinstance(strategy, dict) else None
    if isinstance(value, bool):
        return value
    return bool(default)
