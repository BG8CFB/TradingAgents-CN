from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class CorporateActionsSchema(CommonFields):
    """公司行为 — 分红/拆股/红股/供股。"""

    ex_date: Optional[str] = None           # 除权除息日
    record_date: Optional[str] = None       # 登记日
    pay_date: Optional[str] = None          # 派发日
    action_type: Optional[str] = None       # cash_dividend / stock_split / bonus_issue 等
    amount: Optional[float] = None          # 现金分红金额（每股，原币种）
    currency: Optional[str] = None          # 分红币种
    amount_hkd: Optional[float] = None      # 折算 HKD（港股）
    ratio_from: Optional[float] = None      # 拆股/红股/供股前基数
    ratio_to: Optional[float] = None        # 拆股/红股/供股后对应数
    rights_price: Optional[float] = None    # 供股价（rights_issue）
    announce_date: Optional[str] = None     # 公告日期
    # A 股公司行动分项明细（现金分红/送股/转增），每项为 dict：
    # report_period（报告期）、distribution（分配类型）、announce_date（实施公告日）、
    # per_share（每股分量，float：现金为税前元/股，送转为股/股），
    # 必要时含 record_date、pay_date。港股/美股旧记录可缺省该字段。
    components: Optional[List[Dict[str, Any]]] = None
