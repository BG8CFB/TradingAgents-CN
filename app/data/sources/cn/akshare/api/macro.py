"""AKShare 宏观指标 API（东方财富宏观数据：GDP/CPI/PPI/PMI/货币供应量）。

各接口均无参数、返回全量历史 DataFrame，列名为东财中文口径；本模块只负责
拉取并注入 ``_macro_indicator`` 标记指标族，列映射与 period 归一在 adapter 完成。
"""
import asyncio
import logging
from typing import List, Optional

import pandas as pd

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "macro"

_MACRO_FAMILIES = {
    "gdp": "macro_china_gdp",
    "cpi": "macro_china_cpi",
    "ppi": "macro_china_ppi",
    "pmi": "macro_china_pmi",
    "m2": "macro_china_money_supply_em",
}
_DEFAULT_FAMILIES = ("gdp", "cpi", "ppi", "pmi", "m2")


def resolve_macro_families(indicator: Optional[str]) -> List[str]:
    """把 symbol/indicator 归一为要拉取的指标族列表（__all__/空 → 全部已接入族）。

    支持完整 indicator_code（如 gdp_yoy、cpi_mom、m2_yoy）按前缀归族。
    """
    if indicator in (None, "", "__all__", "all"):
        return list(_DEFAULT_FAMILIES)
    key = str(indicator).strip().lower()
    if key in _MACRO_FAMILIES:
        return [key]
    for family in _MACRO_FAMILIES:
        if key.startswith(family):
            return [family]
    if key.startswith(("m0", "m1", "money")):
        return ["m2"]
    raise DataFormatError("akshare", _DOMAIN, f"未知宏观指标: {indicator!r}")


async def fetch_macro(
    indicator: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取宏观指标原始 DataFrame（全量历史，按需过滤指标族）。

    每个指标族调用一次 AKShare 接口并在结果上注入 ``_macro_indicator`` 列
    （gdp/cpi/ppi/pmi/m2）。单族失败不影响其余族；全部失败抛源不可用。
    start_date/end_date 仅作调用签名兼容，宏观接口无区间参数（全量很小）。
    """
    families = resolve_macro_families(indicator)

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        frames: List[pd.DataFrame] = []
        errors: List[str] = []
        for family in families:
            func_name = _MACRO_FAMILIES[family]
            try:
                wait_rate_limit()
                raw = call_akshare(func_name)
                if raw is None or raw.empty:
                    continue
                df = raw.copy()
                df["_macro_indicator"] = family
                frames.append(df)
            except Exception as exc:  # noqa: BLE001 - 单族失败继续其余族
                errors.append(f"{func_name}: {exc}")
                logger.warning(f"AKShare 宏观 {func_name} 获取失败: {exc}")
        if not frames:
            if errors:
                raise DataSourceUnavailableError("akshare", _DOMAIN, "; ".join(errors))
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"宏观指标获取超时/断连: {exc}") from exc
    except (DataFormatError, DataSourceUnavailableError):
        raise
    except Exception as exc:
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"families={families}: {exc}"
        ) from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"families={families} 无宏观数据")
    logger.debug(f"AKShare 宏观指标: {len(df)} 行 ({families})")
    return df
