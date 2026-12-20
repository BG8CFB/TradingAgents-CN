"""AKShare A 股快照。全市场走东财和新浪，小批代码可优先使用腾讯。"""

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

import pandas as pd

from app.data.core.symbols import normalize_symbol
from app.data.sources.base.exceptions import DataFormatError, DataSourceUnavailableError
from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
from app.data.sources.cn.akshare.api.compat import resolve_interface

logger = logging.getLogger(__name__)

_DOMAIN = "market_quotes"
_SPOT_VOLUME_UNITS = {
    "stock_zh_a_spot_em": "手",
    "stock_zh_a_spot": "股",
    "stock_zh_a_spot_sina": "股",
}


def _code6(value: Any) -> str:
    """拒绝非 A 股代码，避免截断、误去港美后缀或把空值匹配为股票。"""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if text.upper().endswith((".HK", ".N", ".O", ".P")):
        return ""
    code = normalize_symbol(text, "CN")
    return code if len(code) == 6 and code.isascii() and code.isdigit() and code != "000000" else ""


def _spot_rows(df: pd.DataFrame, codes: list[str], interface: str) -> dict[str, dict]:
    """东财与新浪均返回全市场。空列表不过滤，原行情时间、量额留给适配器。"""
    if df is None or df.empty:
        return {}
    volume_unit = _SPOT_VOLUME_UNITS[interface]
    selected = set(codes)
    result = {}
    for row in df.to_dict(orient="records"):
        code = _code6(row.get("代码"))
        if code and (not selected or code in selected):
            row.update(original_source=interface, _volume_unit=volume_unit, _amount_unit="元")
            result[code] = row
    return result


def _quote_request(codes: Iterable[str] | None) -> tuple[list[str], tuple[str, ...]]:
    """先去重校验，再选源。无效代码不能被丢弃后放大为全市场请求。"""
    if isinstance(codes, str):
        codes = [codes]
    selected = list(dict.fromkeys(_code6(code) for code in codes)) if codes is not None else []
    if "" in selected:
        raise DataFormatError("akshare", _DOMAIN, "无效的 A 股行情代码")

    # 腾讯单次请求上限 50；超过时内部会连续分批，无法逐批限频。
    # 仅沪深 A 股号段走腾讯，北交所与未知号段交给正式全市场快照匹配。
    snapshots = ("eastmoney", "sina")
    if 0 < len(selected) <= 50 and all(code.startswith(("00", "30", "60", "68")) for code in selected):
        return selected, ("tencent_batch", *snapshots)
    return selected, snapshots


def _fetch_quotes(strategy: str, codes: list[str]) -> dict[str, dict]:
    """同一工作线程内完成限频、同步请求和快照过滤。"""
    wait_rate_limit()
    if strategy == "tencent_batch":
        from app.data.sources.cn.eastmoney.direct import fetch_tencent_spot_batch

        rows = fetch_tencent_spot_batch(codes)
        return {
            code: dict(rows[code], original_source=strategy, _volume_unit="手", _amount_unit="万元")
            for code in codes if code in rows
        }

    interface, fetch = (
        resolve_interface("stock_zh_a_spot_em") if strategy == "eastmoney" else resolve_interface("stock_zh_a_spot")
    )
    return _spot_rows(fetch(), codes, interface)


async def fetch_batch_quotes(codes: Iterable[str] | None = None) -> dict[str, dict]:
    """按代码返回快照。None 和空列表取全市场，显式非法代码在请求前拒绝。

    所有可用策略均无结果时抛出 DataSourceUnavailableError，供上层熔断与回退。
    """
    selected, strategies = _quote_request(codes)
    last_error = None
    for strategy_name in strategies:
        try:
            result = await asyncio.to_thread(_fetch_quotes, strategy_name, selected)
            if result:
                logger.debug("AKShare 批量行情: %s 返回 %d 只", strategy_name, len(result))
                return result
        except Exception as exc:
            last_error = exc
            logger.debug(f"AKShare 批量行情 {strategy_name} 失败: {type(exc).__name__}")

    logger.warning("AKShare 批量行情: 所有策略失败 codes_count=%d", len(selected))
    raise DataSourceUnavailableError(
        "akshare", _DOMAIN, f"所有策略链均失败 (codes={len(selected)})"
    ) from last_error
