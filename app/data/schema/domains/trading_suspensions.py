from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class TradingSuspensionSchema(CommonFields):
    """停复牌 — 个股停牌/复牌事件及原因。

    唯一键为 symbol + suspend_date + suspend_type（见 index_definitions.py）。
    suspend_type 取值：停牌 / 复牌 / 其他；resume_date 为预计复牌日（可空），
    reason 为停牌原因（可空）。
    """

    suspend_date: Optional[str] = None       # 停牌/复牌日期 YYYY-MM-DD
    resume_date: Optional[str] = None        # 预计复牌日期 YYYY-MM-DD（可空）
    suspend_type: Optional[str] = None       # 停牌 / 复牌 / 其他
    reason: Optional[str] = None             # 停牌原因（可空）
