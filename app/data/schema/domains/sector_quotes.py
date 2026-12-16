from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class SectorQuotesSchema(CommonFields):
    """板块行情快照 — 行业/概念板块涨跌、成交额与领涨股。

    symbol 与 sector_code 同值（板块代码，如 BK0475），作为 CommonFields 占位；
    唯一键为 sector_code + trade_date（见 index_definitions.py）。单位：成交额
    为元，涨跌幅/换手率为百分比，latest_price 为板块指数点位。
    """

    sector_code: Optional[str] = None
    sector_name: Optional[str] = None
    sector_type: Optional[str] = None  # industry / concept
    trade_date: Optional[str] = None
    pct_chg: Optional[float] = None
    latest_price: Optional[float] = None
    amount: Optional[float] = None
    turnover_rate: Optional[float] = None
    up_count: Optional[int] = None
    down_count: Optional[int] = None
    leading_stock: Optional[str] = None
    leading_pct_chg: Optional[float] = None
