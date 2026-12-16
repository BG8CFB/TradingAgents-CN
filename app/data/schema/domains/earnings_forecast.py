from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class EarningsForecastSchema(CommonFields):
    """业绩预告 — 定期报告披露前的业绩预告类型与净利润变动区间。

    唯一键为 symbol + report_period + forecast_type（见 index_definitions.py）。
    net_profit_min/net_profit_max 单位为元（上游万元/亿元口径已在 adapter 换算）；
    change_pct_min/change_pct_max 为业绩变动幅度百分比（可空）；
    announce_date 为公告日，as_of 以其判定可见性（缺失时 as_of 下不返回）。
    """

    report_period: Optional[str] = None     # 报告期 YYYY-MM-DD
    forecast_type: Optional[str] = None     # 预增/预减/扭亏/首亏 等
    net_profit_min: Optional[float] = None  # 预告净利润下限（元）
    net_profit_max: Optional[float] = None  # 预告净利润上限（元）
    change_pct_min: Optional[float] = None  # 业绩变动幅度下限（%）
    change_pct_max: Optional[float] = None  # 业绩变动幅度上限（%）
    announce_date: Optional[str] = None     # 公告日期（as_of 业务日期）
    summary: Optional[str] = None           # 业绩变动摘要（可空）
