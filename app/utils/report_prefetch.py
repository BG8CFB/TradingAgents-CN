"""预取状态快照规范化的纯函数模块。

供网页报告读取与离线导出（Markdown / Word / PDF / JSON）共用，不依赖服务层或 I/O。
"""

from datetime import datetime
from typing import Any, Dict, Optional

from app.data.core.domain import DataDomain

_PREFETCH_DOMAINS = frozenset(domain.value for domain in DataDomain)
_PREFETCH_DOMAIN_STATUSES = {"refreshed", "fresh", "failed", "timeout", "no_data", "skipped"}
_PREFETCH_SUCCESS_STATUSES = {"refreshed", "fresh"}
_PREFETCH_DOMAIN_STATUS_TEXT = {
    "refreshed": "已刷新",
    "fresh": "已是最新",
    "failed": "上游刷新失败",
    "timeout": "刷新超时",
    "no_data": "未取得数据",
    "skipped": "未执行刷新",
    "unknown": "未能确认",
    "historical_skip": "历史模式跳过（不刷新当前快照）",
    "in_progress": "未执行（另一刷新正在进行）",
    "not_run": "未执行刷新",
}
_PREFETCH_GLOBAL_ERRORS = {
    "unconfirmed": "未能确认分析前数据刷新结果（缺少数据域记录）",
    "all_timeout": "请求的数据域均刷新超时",
    "all_failed": "请求的数据域均刷新失败",
    "no_result": "未取得有效的刷新结果",
}


def _prefetch_domain_reason(status: str, raw_error: Any) -> str:
    """把域结果归类为固定原因码，不向外透传原始异常文本。"""
    if status == "skipped":
        err = raw_error if isinstance(raw_error, str) else ""
        if "as_of" in err and ("跳过" in err or "无时点字段" in err):
            return "historical_skip"
        if "另一刷新正在进行" in err:
            return "in_progress"
        return "not_run"
    if status == "unknown":
        return "unknown"
    return status


def normalize_prefetch_status(raw: Any) -> Optional[Dict[str, Any]]:
    """按展示契约整理预取快照：保留旧字段名与类型，所有提示文本固定化。

    纯函数契约：
    - 输入：持久化的 prefetch_status 快照（任意类型，通常为 dict 或缺失）。
    - 输出：规范化后的字典，含 enabled / status / reason / error /
      checked_at / domains / degraded_domains；不修改入参，无副作用。
    - 缺项：raw 非 dict（含 None）返回 None，由调用方省略该字段，不为旧报告
      补造状态或日期；缺失或无法解析 checked_at 时输出空字符串。
    - 安全：只输出固定提示文本，不透传原始异常或内部错误内容。
    - 规则：启用预取却没有任何成功域（含已启用但 domains 为空的旧快照）
      一律不标为 completed。
    """
    if not isinstance(raw, dict):
        return None

    raw_enabled = raw.get("enabled")
    if isinstance(raw_enabled, bool):
        enabled = raw_enabled
    else:
        enabled = raw.get("status") != "skipped"

    domains: Dict[str, Dict[str, Any]] = {}
    raw_domains = raw.get("domains")
    if isinstance(raw_domains, dict):
        for domain, item in raw_domains.items():
            if domain not in _PREFETCH_DOMAINS:
                continue
            data = item if isinstance(item, dict) else {}
            raw_status = data.get("status")
            status = (
                raw_status
                if isinstance(raw_status, str) and raw_status in _PREFETCH_DOMAIN_STATUSES
                else "unknown"
            )
            reason = _prefetch_domain_reason(status, data.get("error"))
            try:
                record_count = max(0, int(data.get("record_count") or 0))
            except (TypeError, ValueError, OverflowError):
                record_count = 0
            domains[domain] = {
                "status": status,
                "record_count": record_count,
                "error": _PREFETCH_DOMAIN_STATUS_TEXT.get(
                    reason, _PREFETCH_DOMAIN_STATUS_TEXT[status]
                ),
                "reason": reason,
            }

    degraded = [
        domain
        for domain, item in domains.items()
        if item["status"] not in _PREFETCH_SUCCESS_STATUSES
    ]

    if not enabled:
        status = "skipped"
        reason = "disabled"
        error: Optional[str] = None
    elif not domains:
        status = "failed"
        reason = "unconfirmed"
        error = _PREFETCH_GLOBAL_ERRORS["unconfirmed"]
    elif not any(item["status"] in _PREFETCH_SUCCESS_STATUSES for item in domains.values()):
        status = "failed"
        statuses = [item["status"] for item in domains.values()]
        if all(s == "timeout" for s in statuses):
            reason = "all_timeout"
        elif all(s == "failed" for s in statuses):
            reason = "all_failed"
        else:
            reason = "no_result"
        error = _PREFETCH_GLOBAL_ERRORS[reason]
    else:
        status = "completed"
        reason = "partial_degraded" if degraded else "ok"
        error = None

    try:
        checked_at = datetime.fromisoformat(raw["checked_at"]).isoformat()
    except (KeyError, ValueError, TypeError):
        checked_at = ""

    return {
        "enabled": enabled,
        "status": status,
        "reason": reason,
        "error": error,
        "checked_at": checked_at,
        "domains": domains,
        "degraded_domains": degraded,
    }
