"""
Tushare 日线行情 API

fetch_daily_quotes 使用 ts.pro_bar 模块函数（非 pro_api 方法），
保留独立调用体；fetch_realtime_batch 的调用模板收敛在
app/data/sources/tushare_common/caller.py。

复权约定（与批量路径 fetch_daily_quotes_batch 一致）：库里只存不复权价，
前/后复权由消费方用 adj_factors 域的累计复权因子现算，pro_bar 不传 adj。
"""
import asyncio
import logging
from typing import Optional

import pandas as pd

from app.data.sources.base.exceptions import DataSourceUnavailableError, EmptyResultError
from app.data.sources.base.mappers import (
    is_empty_result,
    map_network_exception,
    map_tushare_code,
)
from app.data.sources.tushare_common.caller import call_tushare, call_tushare_paged
from app.utils.time_utils import now_config_tz, format_date_compact

from .connection import TushareConnection

logger = logging.getLogger(__name__)

try:
    import tushare as ts
except ImportError:
    ts = None

_DOMAIN = "daily_quotes"
_SOURCE = "tushare"

# daily 接口（未复权日线）按 trade_date 批量时的字段集：
# 与 pro_bar qfq 输出对齐（除复权价外字段同名），adapter 按既有
# adapt_daily_quotes 语义映射；amount 单位千元、vol 单位手。
_DAILY_TRADE_DATE_FIELDS = (
    "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount"
)


async def fetch_daily_quotes(
    conn: TushareConnection,
    ts_code: str,
    start_date: str,
    end_date: str,
    period: str = "daily",
) -> Optional[pd.DataFrame]:
    """获取日线/周线/月线行情（不复权；复权由消费方结合 adj_factors 计算）"""
    if not conn.is_available():
        # 未配置 / 连接不可用属源故障：返回 None 会被路由当业务空结果豁免熔断
        raise DataSourceUnavailableError(
            "tushare", "daily_quotes", "Tushare 未配置或连接不可用"
        )

    start_str = _format_compact(start_date)
    end_str = _format_compact(end_date) if end_date else format_date_compact(now_config_tz())

    freq_map = {"daily": "D", "weekly": "W", "monthly": "M"}
    freq = freq_map.get(period, "D")

    try:
        # 港股行情已独立为 tushare_hk 源（独立 Token/积分），CN 源不再处理 .HK 代码。
        # 不传 adj：pro_bar 默认返回不复权价，与批量路径（daily 接口）口径一致
        df = await asyncio.to_thread(
            ts.pro_bar,
            ts_code=ts_code,
            api=conn.api,
            start_date=start_str,
            end_date=end_str,
            freq=freq,
        )
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise map_network_exception(exc, _SOURCE, _DOMAIN)
    except Exception as exc:
        error_code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
        mapped = map_tushare_code(error_code, _SOURCE, _DOMAIN, str(exc))
        if mapped is not None:
            raise mapped
        raise DataSourceUnavailableError(
            _SOURCE, _DOMAIN, f"ts_code={ts_code}: {exc}"
        )

    if is_empty_result(df):
        logger.warning(f"Tushare 返回空行情: {ts_code} {start_str}-{end_str}")
        raise EmptyResultError(
            _SOURCE, _DOMAIN, f"ts_code={ts_code} {start_str}-{end_str} 无数据"
        )

    # 统一列名
    if "vol" in df.columns:
        df = df.rename(columns={"vol": "volume"})
    if "trade_time" in df.columns:
        df = df.sort_values("trade_time").reset_index(drop=True)

    logger.info(f"Tushare 获取行情: {ts_code} {len(df)} 条")
    return df


# rt_k 的 trade_time 非默认字段，显式指定时同时保留原默认列。
_RT_K_FIELDS = "ts_code,name,pre_close,high,open,low,close,vol,amount,num,trade_time"


async def fetch_realtime_batch(conn: TushareConnection) -> Optional[pd.DataFrame]:
    """批量获取全市场实时行情（rt_k 接口）"""
    return await call_tushare(
        conn,
        "rt_k",
        _SOURCE,
        "realtime_quotes",
        ts_code="3*.SZ,6*.SH,0*.SZ,9*.BJ",
        fields=_RT_K_FIELDS,
    )


async def fetch_daily_quotes_batch(
    conn: TushareConnection, trade_date: str
) -> Optional[pd.DataFrame]:
    """按交易日一次拉全市场未复权日线（daily 接口，分页）。

    与逐 symbol 的 pro_bar（复权价）互补：调度同步只需要原始 OHLCV，
    复权由 adj_factors 消费侧计算。5572 次/symbol 调用 → 2 页调用，
    在 500 次/分钟配额下从 11+ 分钟降到秒级。
    """
    date_str = str(trade_date).replace("-", "")
    return await call_tushare_paged(
        conn,
        "daily",
        _SOURCE,
        _DOMAIN,
        f"trade_date={trade_date}",
        trade_date=date_str,
        fields=_DAILY_TRADE_DATE_FIELDS,
    )


def _format_compact(date_str: str) -> str:
    """YYYY-MM-DD -> YYYYMMDD"""
    return str(date_str).replace("-", "")
