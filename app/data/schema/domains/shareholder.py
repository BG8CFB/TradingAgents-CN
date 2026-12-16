from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class ShareholderSchema(CommonFields):
    """股东股本 — 十大股东/十大流通股东/股东户数。

    唯一键为 symbol + report_period + holder_type + holder_name
    （holder_count 类型固定 holder_name="__count__"）。
    单位：hold_amount/change_amount 为股；hold_ratio/change_ratio 为百分比。
    """

    holder_type: Optional[str] = None        # top10_holder / top10_float_holder / holder_count
    report_period: Optional[str] = None      # 报告期 YYYY-MM-DD
    holder_name: Optional[str] = None        # 股东名称（holder_count 固定 __count__）
    hold_amount: Optional[float] = None      # 持股数（股）
    hold_ratio: Optional[float] = None       # 持股比例（%）
    change_amount: Optional[float] = None    # 持股变动数（股，可空）
    change_ratio: Optional[float] = None     # 持股变动比例（%，可空）
    holder_count: Optional[int] = None       # 股东户数（仅 holder_count 类型）
    announce_date: Optional[str] = None      # 公告日（可空）
