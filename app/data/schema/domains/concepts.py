from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class ConceptsSchema(CommonFields):
    """概念题材与成分 — 东财概念板块与对应成分股映射。

    唯一键为 concept_code + symbol（见 index_definitions.py）：概念成分按最新
    快照覆盖写入；trade_date 记录该快照的市场本地日期（可空）。symbol 为
    成分股 6 位代码，用作 CommonFields 占位与成分归属维度。
    """

    concept_code: Optional[str] = None       # 东财概念代码，如 BK0475
    concept_name: Optional[str] = None       # 概念名称
    trade_date: Optional[str] = None         # 快照日期 YYYY-MM-DD（可空）
