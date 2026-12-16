from dataclasses import dataclass
from typing import Optional

from app.data.schema.base.common_fields import CommonFields


@dataclass
class AnnouncementSchema(CommonFields):
    """公告元数据 — 与 news 语料分开的公告索引。

    唯一键为 symbol + announcement_id（上游编码/URL art_code 缺失时由
    symbol/announce_date/title/url 确定性派生）。as_of 业务日期为 announce_date。
    """

    announcement_id: Optional[str] = None
    title: Optional[str] = None
    announce_date: Optional[str] = None      # 公告日期（as_of 业务日期）
    url: Optional[str] = None
    announce_type: Optional[str] = None      # 公告类型
    summary: Optional[str] = None            # 摘要（可空）
