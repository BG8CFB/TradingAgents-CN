from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class AdjFactorsSchema(CommonFields):
    """复权因子。

    基准约定：adj_factor 统一为累计复权因子（后复权基准——序列起点为 1，
    只在除权除息日变动，历史值不随取数日期改变）。Tushare 的 adj_factor、
    AKShare（新浪）的 hfq_factor 均为此基准。消费侧用法：
    后复权价 = 不复权价 × adj_factor；前复权价按最新因子归一现算。
    注意各源的复权公式细节不同，同一 symbol 的 adj_factor 不可跨源混用。
    """

    trade_date: Optional[str] = None
    adj_factor: Optional[float] = None       # 累计复权因子（后复权基准）
    fore_adj_factor: Optional[float] = None  # 前复权因子（最新日为 1，历史值随除权漂移）
    back_adj_factor: Optional[float] = None  # 后复权因子（与 adj_factor 同基准）
