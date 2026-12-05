"""
Tushare 大宗交易 API

接口: block_trade (大宗交易明细)
要求: >= 120 积分；单次请求上限 1000 行，按日全市场需分页

调用模板收敛在 app/data/sources/tushare_common/caller.py。
"""
import logging
from typing import Optional

import pandas as pd

from app.data.sources.tushare_common.caller import call_tushare, call_tushare_paged

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_DOMAIN = "block_trade"
_SOURCE = "tushare"


async def fetch_block_trade(
    conn: TushareConnection,
    ts_code: str = None,
    trade_date: str = None,
    start_date: str = None,
    end_date: str = None,
    limit: int = 500,
) -> Optional[pd.DataFrame]:
    """获取大宗交易数据。

    官方契约：ts_code 与日期（trade_date/start_date+end_date）至少一个。
    传 trade_date（不传 ts_code）= 按交易日拉当日全市场，单次上限 1000
    行，走分页；传 ts_code = 单标的区间查询。
    """
    kwargs = {}
    if ts_code:
        kwargs["ts_code"] = ts_code
    if trade_date:
        kwargs["trade_date"] = str(trade_date).replace("-", "")
    if start_date:
        kwargs["start_date"] = str(start_date).replace("-", "")
    if end_date:
        kwargs["end_date"] = str(end_date).replace("-", "")
    if not start_date and not end_date and not ts_code and not trade_date:
        kwargs["limit"] = limit

    context = f"ts_code={ts_code}" if ts_code else f"trade_date={trade_date or (start_date, end_date)}"
    if not ts_code:
        # 全市场（按日或区间）：单次上限 1000 行，多日累计同样可能超限，
        # 一律走分页。page_size 必须显式对齐 1000：call_tushare_paged 默认
        # 4000，而本接口单页最多返回 1000 行——首页不满页会被当成末页，
        # 静默丢掉第 1000 行之后的记录
        return await call_tushare_paged(
            conn, "block_trade", _SOURCE, _DOMAIN, context,
            page_size=1000, **kwargs,
        )
    return await call_tushare(conn, "block_trade", _SOURCE, _DOMAIN, context, **kwargs)
