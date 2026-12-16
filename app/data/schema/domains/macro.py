from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class MacroSchema(CommonFields):
    """宏观指标 — 中国 GDP/CPI/PPI/PMI/M2 等月度/季度统计指标。

    symbol 以 indicator_code 占位（市场级指标无个股维度）；唯一键为
    indicator_code + period（见 index_definitions.py）。period 按指标实际
    口径：GDP 为 ``YYYYQn``，月度指标为 ``YYYY-MM``，日频指标为 ``YYYY-MM-DD``。
    value 为数值，unit 为口径单位（%、亿元、指数等）；publish_date 可空。
    """

    indicator_code: Optional[str] = None    # gdp / gdp_yoy / cpi / ppi / pmi / m2 ...
    indicator_name: Optional[str] = None
    period: Optional[str] = None             # 2026Q3 / 2026-09 / 2026-10-31
    value: Optional[float] = None
    unit: Optional[str] = None               # % / 亿元 / 指数 等
    publish_date: Optional[str] = None       # 发布日期（可空）
