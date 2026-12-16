from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class DividendSchema(CommonFields):
    """分红送配 — 方案、每股派息/送转与关键实施日期。

    唯一键为 symbol + report_period + plan_id（见 index_definitions.py）。
    单位：cash_dividend 为每股派息（元，税前）；bonus_ratio 为每股送红股（股）；
    transfer_ratio 为每股转增（股）。plan_id 在上游无稳定方案 ID 时由
    symbol/report_period/日期/方案文本确定性派生，保证同方案重复写入可覆盖、
    缺 ex_date 的预案阶段记录也能入标准库。
    """

    report_period: Optional[str] = None      # 报告期 YYYY-MM-DD
    plan_id: Optional[str] = None            # 稳定方案标识
    plan_text: Optional[str] = None          # 分红方案说明
    cash_dividend: Optional[float] = None    # 每股派息（元，税前）
    bonus_ratio: Optional[float] = None      # 每股送红股（股）
    transfer_ratio: Optional[float] = None   # 每股转增（股）
    record_date: Optional[str] = None        # 股权登记日
    ex_date: Optional[str] = None            # 除权除息日
    pay_date: Optional[str] = None           # 派息日
    announce_date: Optional[str] = None      # 预案/方案公告日
    progress: Optional[str] = None           # 方案进度
