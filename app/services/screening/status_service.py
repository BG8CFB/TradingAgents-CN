"""筛选响应 data_status 构建 — 经 DataInterface 读取各数据域最新日期与时效说明。

不直连 MongoDB；任一域读取失败时该域 latest_date 为 None，不影响筛选主流程。
"""

import logging
from typing import Any, Dict, List, Optional

from app.data.core.interface import DataInterface
from app.models.screening import DATA_DOMAIN_FRESHNESS

logger = logging.getLogger(__name__)

# 筛选涉及的数据域及最新日期字段
_SCREENING_DOMAINS = [
    ("basic_info", "updated_at"),
    ("daily_indicators", "trade_date"),
    ("market_quotes", "trade_date"),
    ("financial_data", "report_period"),
    ("factor_scores", "trade_date"),
]


def _date_part(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    return s[:10]


async def get_data_status(market: str = "CN") -> List[Dict[str, Any]]:
    """返回 [{domain, freshness, latest_date}]。"""
    di = DataInterface.get_instance()
    entries: List[Dict[str, Any]] = []
    for domain, date_field in _SCREENING_DOMAINS:
        latest: Optional[str] = None
        try:
            sort_field = date_field
            projection = {date_field: 1}
            if domain == "market_quotes":
                projection = {"trade_date": 1, "updated_at": 1}
            res = await di.screen(
                market, domain, filters={}, projection=projection,
                sort=[(sort_field, -1)], limit=1,
            )
            items = res.get("items") or []
            if items:
                doc = items[0]
                latest = _date_part(doc.get(date_field))
                if latest is None and domain == "market_quotes":
                    latest = _date_part(doc.get("updated_at"))
        except Exception as e:  # 单域失败不影响筛选响应
            logger.debug("读取数据域 %s 最新日期失败: %s", domain, e)
        entries.append({
            "domain": domain,
            "freshness": DATA_DOMAIN_FRESHNESS.get(domain, ""),
            "latest_date": latest,
        })
    return entries
