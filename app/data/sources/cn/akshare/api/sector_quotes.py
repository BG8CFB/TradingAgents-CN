"""AKShare 东方财富板块行情 API（行业 + 概念板块快照）。

数据源顺序：AKShare ``stock_board_industry_name_em`` /
``stock_board_concept_name_em`` 优先，异常或空结果时源内回退东方财富直接 API
（``fetch_em_board_direct``）。板块名称接口只提供当日快照，历史日期不可查：
``end_date`` 早于当日时抛 NOT_SUPPORTED（由回退路由按不支持处理）。

输出统一列（adapter 消费）：板块代码/板块名称/最新价/涨跌幅/换手率/成交额/
上涨家数/下跌家数/领涨股票/领涨股票-涨跌幅，外加 sector_type、trade_date
与 ``_amount_unit``（成交额单位，统一为元）。
"""
import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from app.data.core.as_of import normalize_day
from app.data.core.market import get_market_timezone
from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import (
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "sector_quotes"
_DEFAULT_SECTOR_TYPES: Tuple[str, ...] = ("industry", "concept")


def _em_rows_to_frame(rows: Iterable[Dict[str, Any]], sector_type: str) -> pd.DataFrame:
    """东方财富直接 API 原始行（f2/f3/f6/f8/f12/f14/...）→ 统一中文列 DataFrame。"""
    records: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        records.append({
            "板块代码": row.get("f12"),
            "板块名称": row.get("f14"),
            "最新价": row.get("f2"),
            "涨跌幅": row.get("f3"),
            "换手率": row.get("f8"),
            "成交额": row.get("f6"),
            "上涨家数": row.get("f104"),
            "下跌家数": row.get("f105"),
            "领涨股票": row.get("f128"),
            "领涨股票-涨跌幅": row.get("f136"),
            "_amount_unit": "元",  # 东财 clist f6 单位为元
            "sector_type": sector_type,
        })
    return pd.DataFrame(records)


def _prepare_akshare_frame(
    raw: Any, sector_type: str, trade_date: str
) -> pd.DataFrame:
    """给 AKShare 板块名称 DataFrame 注入 sector_type 与快照日期等标准列。"""
    if raw is None:
        return pd.DataFrame()
    df = raw.copy() if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
    if df.empty:
        return df
    df["sector_type"] = sector_type
    df["trade_date"] = trade_date
    if "成交额" not in df.columns:
        df["成交额"] = float("nan")
    if "_amount_unit" not in df.columns:
        df["_amount_unit"] = "元"
    return df


def _fetch_akshare_board(sector_type: str) -> Any:
    """按类型调用 AKShare 板块接口（逻辑名已在 compat.INTERFACE_CANDIDATES 登记）。"""
    from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

    wait_rate_limit()
    if sector_type == "concept":
        return call_akshare("stock_board_concept_name_em")
    return call_akshare("stock_board_industry_name_em")


async def fetch_sector_quotes(
    trade_date: Optional[str] = None,
    end_date: Optional[str] = None,
    sector_types: Tuple[str, ...] = _DEFAULT_SECTOR_TYPES,
) -> pd.DataFrame:
    """获取行业/概念板块当日行情快照。

    Args:
        trade_date: 快照日期（YYYY-MM-DD），缺省取 A 股市场本地当日。
        end_date: 请求区间上界；早于当日说明请求历史快照，抛 NOT_SUPPORTED
            （板块名称接口无历史参数）。
    """
    today = datetime.now(get_market_timezone("CN")).strftime("%Y-%m-%d")
    snapshot_date = normalize_day(trade_date) if trade_date else today
    if end_date:
        end_day = normalize_day(end_date)
        if end_day and end_day < today:
            raise DataSourceError(
                DataErrorCode.NOT_SUPPORTED,
                "akshare",
                _DOMAIN,
                f"板块行情仅支持当日快照: end_date={end_date}",
            )

    frames: List[pd.DataFrame] = []
    errors: List[str] = []
    for sector_type in sector_types:
        # 1) AKShare 优先
        try:
            raw = await asyncio.to_thread(_fetch_akshare_board, sector_type)
            prepared = _prepare_akshare_frame(raw, sector_type, snapshot_date)
            if not prepared.empty:
                frames.append(prepared)
                continue
            errors.append(f"akshare {sector_type} 返回空")
        except Exception as exc:  # noqa: BLE001 - 进入东财直连兜底
            errors.append(f"akshare {sector_type}: {exc}")
            logger.warning(f"AKShare 板块行情({sector_type})获取失败，回退东财直连: {exc}")

        # 2) 东财直连兜底（同数据层内部路径）
        try:
            from app.data.sources.cn.eastmoney.direct import fetch_em_board_direct

            rows = await asyncio.to_thread(fetch_em_board_direct, sector_type)
            prepared = _prepare_akshare_frame(
                _em_rows_to_frame(rows or [], sector_type),
                sector_type,
                snapshot_date,
            )
            if not prepared.empty:
                frames.append(prepared)
                continue
            errors.append(f"eastmoney {sector_type} 返回空")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"eastmoney {sector_type}: {exc}")
            logger.warning(f"东财直连板块行情({sector_type})获取失败: {exc}")

    if not frames:
        detail = "; ".join(errors) or "无板块数据"
        if any("返回空" not in e for e in errors):
            raise DataSourceUnavailableError("akshare", _DOMAIN, detail)
        raise EmptyResultError("akshare", _DOMAIN, detail)

    df = pd.concat(frames, ignore_index=True)
    logger.debug(f"板块行情快照: {len(df)} 条 ({snapshot_date})")
    return df
