from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class ResearchReportSchema(CommonFields):
    """研报评级 — 机构研究报告与评级信息。

    唯一键为 symbol + report_id（上游无稳定 ID 时由 symbol/publish_date/
    institution/title 确定性派生）。target_price 为元，可空。
    """

    report_id: Optional[str] = None
    title: Optional[str] = None
    institution: Optional[str] = None        # 机构
    rating: Optional[str] = None             # 评级
    target_price: Optional[float] = None     # 目标价（元，可空）
    publish_date: Optional[str] = None       # 发布日期（as_of 业务日期）
    author: Optional[str] = None             # 作者（可空）
    url: Optional[str] = None                # 研报链接（可空）
    summary: Optional[str] = None            # 摘要（可空）
