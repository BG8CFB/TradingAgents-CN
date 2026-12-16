"""
AKShare 复权因子 API — 新浪三接口合并为「逐交易日」累计复权因子。

形状契约（与 Tushare adj_factor 及全项目消费方一致）：
- 逐交易日一行 + 累计复权因子（后复权基准：首日为 1，只在除权除息日
  变动，历史值不随取数日期改变）；从没除权过的股票也要有行（全 1.0）。
- 新浪 factor 序列只在除权日有行（1900-01-01 为 hfq=1 的起点哨兵），
  直接入库会让窗口内无除权的股票整列缺因子（引擎等值合并 + ffill 填
  不出首值），必须先按该股不复权日线的交易日序列展开（merge_asof
  backward，哨兵 1 作为最初基准；停牌日与 daily_quotes 域天然对齐）。
- 东财 stock_zh_a_hist / stock_zh_a_hist_em 不支持 hfq-factor，且
  东财接口在部分网络环境被整体拒绝，故不走东财路。
"""
import asyncio
import logging

import pandas as pd

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.mappers import is_empty_result, map_network_exception
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "adj_factors"


def _to_sina_symbol(symbol: str) -> str:
    """标准代码 → 新浪格式 (sh600000 / sz000001 / bj430001)。"""
    code = str(symbol).zfill(6)
    if code.startswith(("60", "68", "90")):
        return f"sh{code}"
    elif code.startswith(("0", "3", "20")):
        return f"sz{code}"
    elif code.startswith(("4", "8", "92")):
        return f"bj{code}"
    return f"sh{code}"


def _expand_to_daily(daily_dates: pd.DataFrame, sparse: pd.DataFrame) -> pd.DataFrame:
    """稀疏除权日因子 → 逐交易日因子（纯函数）。

    Args:
        daily_dates: 含 ``date`` 列（datetime64[ns]，该股实际交易日，升序）。
        sparse: 含 ``date`` / ``hfq_factor`` / ``qfq_factor`` 列，仅除权日
            有行；首行通常为新浪 1900-01-01 哨兵（hfq=1，上市前基准），
            缺哨兵时首个除权日之前的行由本函数填 1.0（见下）。

    merge_asof backward：每个交易日取 ≤ 该日的最近一次除权值。

    两个 NaN 兜底：
    - qfq / hfq 两序列的除权日集合可能不一致，outer 合并后单侧缺失产生
      的**中部** NaN 会被 asof 带给其后所有交易日——先在稀疏表内 ffill，
      让它继承上一个除权日的值；
    - **头部** NaN（首个因子行之前，缺 1900 哨兵时的正常形态）视为
      「尚无除权事件」，填基准 1.0。qfq 同填 1.0：该列仅作附属参考
      （schema 注明不得用于跨日收益），缺哨兵时其真值不可还原。
    """
    left = daily_dates[["date"]].sort_values("date").reset_index(drop=True)
    right = sparse.sort_values("date").reset_index(drop=True)
    for col in ("hfq_factor", "qfq_factor"):
        if col in right.columns:
            right[col] = pd.to_numeric(right[col], errors="coerce").ffill()
    merged = pd.merge_asof(left, right, on="date", direction="backward")
    for col in ("hfq_factor", "qfq_factor"):
        if col in merged.columns:
            merged[col] = pd.to_numeric(merged[col], errors="coerce").fillna(1.0)
    return merged


async def fetch_adj_factors(
    symbol: str,
    start_date: str = None,
    end_date: str = None,
) -> pd.DataFrame:
    """获取 A 股逐交易日复权因子（adj_factor = 累计复权因子，后复权基准）。

    新浪三次调用：qfq-factor / hfq-factor（稀疏，仅除权日）+ 不复权日线
    （提供逐交易日日期序列），按交易日前向展开后输出
    symbol / trade_date / adj_factor / qfq_factor / hfq_factor。
    start/end 过滤在展开**之后**执行——区间首日仍能取到正确的前值
    （含基准 1.0），不会因过滤丢掉基准行。
    """
    try:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        sina_code = _to_sina_symbol(symbol)

        def _fetch(adjust: str):
            wait_rate_limit()
            # 旧名 stock_zh_a_daily，1.20.78 为 stock_zh_a_hist_sina；
            # 两个版本都支持 adjust=qfq-factor / hfq-factor
            df = call_akshare("stock_zh_a_daily", symbol=sina_code, adjust=adjust)
            if df is None:
                return None
            if df.index.name == "date":
                df = df.reset_index()
            # 新浪各接口 date 精度不一（秒/微秒），统一 ns 避免 merge_asof 报错
            df["date"] = pd.to_datetime(df["date"], errors="coerce").astype("datetime64[ns]")
            return df.dropna(subset=["date"])

        raw_df, qfq_df, hfq_df = await asyncio.gather(
            asyncio.to_thread(_fetch, ""),
            asyncio.to_thread(_fetch, "qfq-factor"),
            asyncio.to_thread(_fetch, "hfq-factor"),
        )
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        # 网络异常：可重试
        raise map_network_exception(exc, "akshare", _DOMAIN)
    except (KeyError, IndexError, AttributeError, ValueError) as exc:
        # 数据格式异常：AKShare 返回结构不符合预期，不可重试
        raise DataFormatError("akshare", _DOMAIN, f"symbol={symbol}: {exc}")
    except Exception as exc:
        # 其他未知异常
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"symbol={symbol}: {exc}")

    # 空结果：不复权日线为空 = 该股在新浪无行情（退市/代码错误）；
    # factor 序列为空 = 上游未提供复权数据。两者都是上游明确返回空
    if is_empty_result(raw_df) or is_empty_result(hfq_df) or is_empty_result(qfq_df):
        logger.warning(f"AKShare 复权因子为空: symbol={symbol}")
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 无复权因子")

    # 稀疏因子表：hfq 为基准列；qfq 仅附属参考（其历史值随最新除权漂移）
    sparse = (
        hfq_df[["date", "hfq_factor"]]
        .merge(qfq_df[["date", "qfq_factor"]], on="date", how="outer")
        .sort_values("date")
    )
    # hfq 全 NaN = 上游返回了行但因子值整列无效（非「无除权事件」——
    # 无事件时序列为空，已在上面 is_empty_result 分支处理）
    if not pd.to_numeric(sparse["hfq_factor"], errors="coerce").notna().any():
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 因子序列无有效值")

    daily = _expand_to_daily(raw_df, sparse)

    if daily.empty:
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 因子展开后为空")

    # 日期过滤（展开后执行：区间首日保留前值填充结果）
    daily["trade_date"] = daily["date"].dt.strftime("%Y%m%d")

    def _norm_date(s: str) -> str:
        return str(s).replace("-", "")

    if start_date:
        daily = daily[daily["trade_date"] >= _norm_date(start_date)]
    if end_date:
        daily = daily[daily["trade_date"] <= _norm_date(end_date)]

    if daily.empty:
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 区间内无交易日")

    daily = daily.copy()
    daily["symbol"] = str(symbol).zfill(6)
    daily["adj_factor"] = daily["hfq_factor"]

    logger.debug(f"AKShare 复权因子: {symbol} {len(daily)} 条（逐交易日）")
    return daily.reset_index(drop=True)[
        ["symbol", "trade_date", "adj_factor", "qfq_factor", "hfq_factor"]
    ]
