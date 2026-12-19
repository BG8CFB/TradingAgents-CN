"""
BaoStock 日线行情 API
"""

import asyncio
import logging
from typing import Optional

import pandas as pd

from app.data.sources.base.exceptions import (
    EmptyResultError,
    SymbolNotFoundError,
    DataFormatError,
    DataNotFoundError,
    DataSourceUnavailableError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result, map_network_exception
from .connection import baostock_session, bs

logger = logging.getLogger(__name__)

_DOMAIN_DAILY = "daily_quotes"
_DOMAIN_ADJ = "adj_factors"
# 复权因子全历史的起点：A 股 1990 年 12 月才开市，全历史从这个日期起取即可
_ADJ_FACTOR_HISTORY_START = "1990-01-01"


def _to_baostock_code(symbol: str) -> str:
    """将纯数字代码转为 baostock 格式: sh.600000 / sz.000001

    BaoStock 不支持北交所（4xx/8xx/92x 开头），抛 SymbolNotFoundError。
    domain 参数由调用方上下文决定。
    """
    code = str(symbol).zfill(6)
    if code.startswith(("4", "8", "92")):
        logger.warning(f"北交所股票 {code} 不被 BaoStock 支持")
        raise SymbolNotFoundError("baostock", code)
    if code.startswith(("60", "68", "90")):
        return f"sh.{code}"
    return f"sz.{code}"


def _check_rs_error(rs, source: str, domain: str, hint: str) -> None:
    """检查 BaoStock ResultSet 错误码，非 0 抛 DataSourceUnavailableError。

    BaoStock 的 rs.error_code 是字符串 '0' 表示成功，其他数字（6xxxx 系列多为
    网络/系统错误）按系统错误处理。
    """
    if rs is None:
        raise DataSourceUnavailableError(source, domain, f"{hint}: no response")
    err_code = getattr(rs, "error_code", "0")
    if err_code != "0":
        err_msg = getattr(rs, "error_msg", "") or ""
        raise DataSourceUnavailableError(
            source,
            domain,
            f"{hint}: error_code={err_code} {err_msg}".rstrip(),
        )


async def fetch_daily_quotes(
    code: str, start_date: str, end_date: str
) -> Optional[pd.DataFrame]:
    """获取日线行情（不复权）

    复权约定（与 Tushare 批量路径一致）：库里只存不复权价（adjustflag="3"），
    复权由消费方用 adj_factors 域的累计复权因子现算。adjustflag="1" / "2"
    会把后复权 / 前复权价当不复权价入库，除权日的 preclose 也被抹平。

    异常分类：
    - asyncio.TimeoutError / ConnectionError / TimeoutError → NetworkError
    - rs.error_code != '0' → DataSourceUnavailableError
    - 空结果 → EmptyResultError
    - DataFrame 组装异常 → DataFormatError
    - 其他 → DataSourceUnavailableError
    """
    bs_code = _to_baostock_code(code)
    # BaoStock 要求 yyyy-mm-dd（带连字符），传 yyyyMMdd 会报“日期格式不正确”
    start, end = start_date, end_date
    hint = f"code={code}"

    def _fetch():
        rs = bs.query_history_k_data_plus(
            bs_code,
            "date,code,open,high,low,close,preclose,volume,amount,turn,pctChg",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        _check_rs_error(rs, "baostock", _DOMAIN_DAILY, hint)
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        # 翻页循环因错误提前终止时补查错误码，避免返回不完整数据
        _check_rs_error(rs, "baostock", _DOMAIN_DAILY, hint)
        if not rows:
            return None
        return pd.DataFrame(rows, columns=rs.fields)

    try:
        async with baostock_session():
            try:
                df = await asyncio.to_thread(_fetch)
            except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
                raise map_network_exception(exc, "baostock", _DOMAIN_DAILY)
            except (KeyError, ValueError, AttributeError) as exc:
                raise DataFormatError("baostock", _DOMAIN_DAILY, f"{hint}: {exc}")

        if is_empty_result(df):
            logger.warning(f"BaoStock {_DOMAIN_DAILY} 返回空: {hint}")
            raise EmptyResultError("baostock", _DOMAIN_DAILY, f"{hint} 无数据")

        logger.info(f"BaoStock 行情: {code} {len(df)} 条")
        return df

    except (
        NetworkError,
        DataNotFoundError,
        DataSourceUnavailableError,
        DataFormatError,
    ):
        # 已分类的异常向上抛出，不再吞掉
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "baostock", _DOMAIN_DAILY, f"{hint}: {exc}"
        ) from exc


def _expand_adj_factors_daily(
    daily_df: pd.DataFrame, sparse_df: Optional[pd.DataFrame], bs_code: str
) -> pd.DataFrame:
    """把除权除息日的稀疏复权因子展开为逐交易日一行（纯函数，供离线测试）。

    形状契约（与 AKShare / Tushare 路径一致）：任一源入库必须是「逐交易日
    一行 + 累计复权因子（后复权基准）」——首个除权事件之前为 1.0，从未
    除权的股票全为 1.0。下游按 (symbol, trade_date) 等值取因子时，稀疏序列
    会让窗口内无除权的股票一行都取不到。

    Args:
        daily_df: 该股区间内交易日序列（query_history_k_data_plus 的返回，
            含 ``date`` 列；停牌日无行，与 daily_quotes 域天然对齐）。
        sparse_df: query_adjust_factor 的返回（仅除权除息操作日有行，
            ``dividOperateDate`` 为生效日）；可为 None / 空（从未除权）。
        bs_code: BaoStock 代码（如 sh.600000），写入输出 ``code`` 列。

    Returns:
        列 ``[date, code, backAdjustFactor, foreAdjustFactor]`` 的逐交易日
        DataFrame；adapter 按列名映射入库（date → trade_date，
        backAdjustFactor → adj_factor）。
    """
    # 两侧日期统一 datetime64[ns]：pandas 对 merge 键 dtype 严格一致，
    # to_datetime 的空/非空序列会分别落在秒/微秒精度上导致 MergeError
    dates = (
        pd.to_datetime(daily_df["date"], errors="coerce")
        .dropna()
        .astype("datetime64[ns]")
        .sort_values()
        .reset_index(drop=True)
    )
    left = dates.to_frame("date")

    if sparse_df is None or sparse_df.empty:
        right = pd.DataFrame(
            {
                "date": pd.Series([], dtype="datetime64[ns]"),
                "backAdjustFactor": pd.Series([], dtype="float64"),
                "foreAdjustFactor": pd.Series([], dtype="float64"),
            }
        )
    else:
        right = pd.DataFrame(
            {
                "date": pd.to_datetime(
                    sparse_df["dividOperateDate"], errors="coerce"
                ).astype("datetime64[ns]"),
                "backAdjustFactor": pd.to_numeric(
                    sparse_df["backAdjustFactor"], errors="coerce"
                ),
                "foreAdjustFactor": pd.to_numeric(
                    sparse_df["foreAdjustFactor"], errors="coerce"
                ),
            }
        ).dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

    merged = pd.merge_asof(left, right, on="date", direction="backward")
    # 首个除权事件之前的交易日：尚无除权事件，累计因子为基准 1.0。
    # fore_adj_factor 为附属参考列，缺事件基准时同样填 1.0 保持形状完整
    merged["backAdjustFactor"] = merged["backAdjustFactor"].fillna(1.0)
    merged["foreAdjustFactor"] = merged["foreAdjustFactor"].fillna(1.0)
    merged["code"] = bs_code
    merged["date"] = merged["date"].dt.strftime("%Y-%m-%d")
    return merged


async def fetch_adj_factors(
    code: str, start_date: str, end_date: str
) -> Optional[pd.DataFrame]:
    """获取复权因子（逐交易日一行，累计复权因子·后复权基准）。

    BaoStock query_adjust_factor 只在除权除息操作日（dividOperateDate）
    有行，且按入参区间过滤操作日——只传目标区间会丢掉区间起点之前的
    除权事件，展开后区间首日的因子会错误地回到 1.0。因此因子一律拉全
    历史（1990 年起，A 股开市前），再用该股同区间的日线交易日序列
    （query_history_k_data_plus，adjustflag="3"）展开为逐交易日一行：
    首个除权事件之前为 1.0，从未除权的股票全为 1.0。

    异常分类同 fetch_daily_quotes；区间内无交易日（退市/区间错误）按
    业务性空结果处理。
    """
    bs_code = _to_baostock_code(code)
    # BaoStock 要求 yyyy-mm-dd（带连字符），传 yyyyMMdd 会报“日期格式不正确”
    start, end = start_date, end_date
    hint = f"code={code}"

    def _fetch_factors() -> Optional[pd.DataFrame]:
        rs = bs.query_adjust_factor(
            code=bs_code,
            start_date=_ADJ_FACTOR_HISTORY_START,
            end_date=end,
        )
        _check_rs_error(rs, "baostock", _DOMAIN_ADJ, hint)
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        # 翻页循环因错误提前终止时补查错误码，避免返回不完整数据
        _check_rs_error(rs, "baostock", _DOMAIN_ADJ, hint)
        if not rows:
            return None
        return pd.DataFrame(rows, columns=rs.fields)

    def _fetch_daily_dates() -> Optional[pd.DataFrame]:
        rs = bs.query_history_k_data_plus(
            bs_code,
            "date,code",
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        _check_rs_error(rs, "baostock", _DOMAIN_ADJ, hint)
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        # 翻页循环因错误提前终止时补查错误码，避免返回不完整数据
        _check_rs_error(rs, "baostock", _DOMAIN_ADJ, hint)
        if not rows:
            return None
        return pd.DataFrame(rows, columns=rs.fields)

    try:
        async with baostock_session():
            try:
                sparse_df = await asyncio.to_thread(_fetch_factors)
                daily_df = await asyncio.to_thread(_fetch_daily_dates)
            except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
                raise map_network_exception(exc, "baostock", _DOMAIN_ADJ)
            except (KeyError, ValueError, AttributeError) as exc:
                raise DataFormatError("baostock", _DOMAIN_ADJ, f"{hint}: {exc}")

        if is_empty_result(daily_df):
            logger.debug(f"BaoStock {_DOMAIN_ADJ} 区间内无交易日: {hint}")
            raise EmptyResultError(
                "baostock", _DOMAIN_ADJ, f"{hint} 区间内无交易日"
            )

        df = _expand_adj_factors_daily(daily_df, sparse_df, bs_code)
        logger.info(f"BaoStock 复权因子: {code} {len(df)} 条（逐交易日）")
        return df

    except (
        NetworkError,
        DataNotFoundError,
        DataSourceUnavailableError,
        DataFormatError,
    ):
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "baostock", _DOMAIN_ADJ, f"{hint}: {exc}"
        ) from exc
