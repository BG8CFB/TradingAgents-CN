"""AKShare 概念题材 API（东财概念板块列表 + 板块成分股）。

- ``stock_board_concept_name_em`` 返回概念列表（板块代码/板块名称/最新价/涨跌幅等）
- ``stock_board_concept_cons_em(symbol=概念代码或名称)`` 返回成分股（代码/名称/最新价等）

本模块在拉取结果上统一注入 ``板块代码``、``板块名称`` 与 ``trade_date``（当日快照
日期），供 adapter 归一为标准 schema。
"""
import asyncio
import logging
from datetime import datetime
from typing import List, Optional

import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.market import get_market_timezone
from app.data.sources.base.exceptions import (
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)
from app.data.sources.base.mappers import is_empty_result
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "concepts"


def _today_cn() -> str:
    return datetime.now(get_market_timezone("CN")).strftime("%Y-%m-%d")


def _resolve_snapshot_day(trade_date: Optional[str]) -> str:
    day = normalize_day(trade_date) if trade_date else None
    if trade_date and not day:
        raise DataFormatError("akshare", _DOMAIN, f"非法快照日期: {trade_date!r}")
    return day or _today_cn()


async def _call_board_name_list() -> pd.DataFrame:
    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_board_concept_name_em")

    try:
        return await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"概念列表获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"概念列表: {exc}") from exc


async def fetch_concept_list(trade_date: Optional[str] = None) -> pd.DataFrame:
    """获取概念板块列表（注入 trade_date 快照日期）。"""
    day = _resolve_snapshot_day(trade_date)
    df = await _call_board_name_list()
    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, "概念板块列表为空")
    df = df.copy()
    df["trade_date"] = day
    return df


async def fetch_concept_constituents(
    symbol: str,
    concept_name: Optional[str] = None,
    trade_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取单个概念板块成分股（symbol 接受概念代码 BKxxxx 或概念名称）。

    输出在原始成分列基础上注入 板块代码 / 板块名称 / trade_date。
    """
    key = str(symbol or "").strip()
    if not key:
        raise DataFormatError("akshare", _DOMAIN, "概念成分需指定概念代码或名称")
    day = _resolve_snapshot_day(trade_date)
    concept_code = ""
    concept_name_out = concept_name

    if key.upper().startswith("BK"):
        concept_code = key.upper()
    else:
        listing = await _call_board_name_list()
        if is_empty_result(listing):
            raise EmptyResultError("akshare", _DOMAIN, f"概念列表为空，无法解析 {key}")
        if "板块名称" in listing.columns and "板块代码" in listing.columns:
            hit = listing[listing["板块名称"].astype(str) == key]
        else:
            hit = listing.iloc[0:0]
        if hit.empty:
            raise EmptyResultError("akshare", _DOMAIN, f"未找到概念: {key}")
        concept_code = str(hit.iloc[0]["板块代码"]).strip()
        concept_name_out = str(hit.iloc[0]["板块名称"]).strip()

    def _fetch() -> pd.DataFrame:
        from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

        wait_rate_limit()
        return call_akshare("stock_board_concept_cons_em", symbol=concept_code)

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise NetworkError("akshare", _DOMAIN, f"概念成分获取超时/断连: {exc}") from exc
    except Exception as exc:
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"symbol={concept_code}: {exc}"
        ) from exc

    if is_empty_result(df):
        raise EmptyResultError("akshare", _DOMAIN, f"概念 {concept_code} 无成分股")
    df = df.copy()
    df["板块代码"] = concept_code
    if concept_name_out:
        df["板块名称"] = concept_name_out
    df["trade_date"] = day
    return df


async def fetch_concepts(
    symbol: Optional[str] = None,
    trade_date: Optional[str] = None,
) -> pd.DataFrame:
    """获取概念成分数据：symbol 为空/__all__ 时全市场（概念列表 + 逐概念成分）。

    全市场模式下单个概念拉取失败记警告并跳过；全部失败抛源不可用。
    """
    day = _resolve_snapshot_day(trade_date)
    if symbol not in (None, "", "__all__", "all"):
        return await fetch_concept_constituents(symbol, trade_date=day)

    listing = await fetch_concept_list(day)
    if "板块代码" not in listing.columns or "板块名称" not in listing.columns:
        raise DataFormatError("akshare", _DOMAIN, "概念列表缺少 板块代码/板块名称 列")

    frames: List[pd.DataFrame] = []
    errors: List[str] = []
    for _, row in listing.iterrows():
        code = str(row.get("板块代码") or "").strip()
        name = str(row.get("板块名称") or "").strip()
        if not code:
            continue

        def _fetch(code=code) -> pd.DataFrame:
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

            wait_rate_limit()
            return call_akshare("stock_board_concept_cons_em", symbol=code)

        try:
            cons = await asyncio.to_thread(_fetch)
        except Exception as exc:  # noqa: BLE001 - 单概念失败继续其余概念
            errors.append(f"{code}: {exc}")
            logger.warning(f"AKShare 概念成分 {code}({name}) 获取失败: {exc}")
            continue
        if is_empty_result(cons):
            continue
        cons = cons.copy()
        cons["板块代码"] = code
        cons["板块名称"] = name
        cons["trade_date"] = day
        frames.append(cons)

    if not frames:
        detail = "; ".join(errors) or "无概念成分数据"
        if errors:
            raise DataSourceUnavailableError("akshare", _DOMAIN, detail)
        raise EmptyResultError("akshare", _DOMAIN, detail)
    df = pd.concat(frames, ignore_index=True)
    logger.debug(f"AKShare 概念成分全市场: {len(df)} 条 ({day})")
    return df
