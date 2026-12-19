"""筛选响应 data_status 构建 — 经 DataInterface 读取各数据域库内最新记录。

只经 DataInterface.screen 读取，不直连 MongoDB；单域读取失败标记为 error，
不影响筛选主流程。
"""

import logging
from typing import Any, Dict, List, Optional

from app.data.core.interface import DataInterface
from app.models.screening import DATA_DOMAIN_FRESHNESS

logger = logging.getLogger(__name__)

# 筛选涉及的数据域及用于定位库内最新记录的日期字段
_SCREENING_DOMAINS = [
    ("basic_info", "updated_at"),
    ("daily_quotes", "trade_date"),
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


def _source_part(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    s = value.strip()
    return s or None


def screening_date_filter(field: str, as_of: Optional[str]) -> Dict[str, Any]:
    """按标准库日期字段裁剪候选范围，空日期和非标准字符串不参与历史排序。"""
    if as_of is None:
        return {}
    return {field: {"$regex": r"^\d{4}-\d{2}-\d{2}$", "$lte": as_of}}


async def get_data_status(
    market: str = "CN", *, as_of: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """返回各数据域的库内最新记录状态。

    每项字段：domain、freshness、latest_date、status、data_source。
    status 取值：available（有日期）、undated（有记录但无日期）、
    empty（无记录）、error（读取失败）。data_source 只取该域最新一条
    真实记录的 data_source，不代表筛选命中股票的实际来源。
    历史查询不展示当前快照或最新基础资料；财报截止于公告日。
    """
    di = DataInterface.get_instance()
    entries: List[Dict[str, Any]] = []
    for domain, date_field in _SCREENING_DOMAINS:
        if as_of is not None:
            if domain in ("basic_info", "market_quotes"):
                continue
            if domain == "financial_data":
                date_field = "announce_date"
        latest: Optional[str] = None
        data_source: Optional[str] = None
        status = "error"
        try:
            projection: Dict[str, int] = {date_field: 1, "data_source": 1}
            if domain == "market_quotes":
                projection["updated_at"] = 1
            res = await di.screen(
                market, domain, filters=screening_date_filter(date_field, as_of), projection=projection,
                sort=[(date_field, -1)], limit=1, include_total=False,
            )
            items = res.get("items") or []
            if not items:
                status = "empty"
            else:
                doc = items[0]
                latest = _date_part(doc.get(date_field))
                if latest is None and domain == "market_quotes":
                    latest = _date_part(doc.get("updated_at"))
                data_source = _source_part(doc.get("data_source"))
                status = "available" if latest is not None else "undated"
        except Exception as e:  # 单域失败不影响筛选响应
            logger.debug("读取数据域 %s 最新记录失败: %s", domain, e)
        entries.append({
            "domain": domain,
            "freshness": DATA_DOMAIN_FRESHNESS.get(domain, ""),
            "latest_date": latest,
            "status": status,
            "data_source": data_source,
        })
    return entries
