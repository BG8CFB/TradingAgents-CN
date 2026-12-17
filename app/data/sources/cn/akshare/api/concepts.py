"""AKShare 概念题材 API（东财概念板块列表 + 板块成分股）。

- ``stock_board_concept_name_em`` 返回概念列表（板块代码/板块名称/最新价/涨跌幅等）
- ``stock_board_concept_cons_em(symbol=概念代码或名称)`` 返回成分股（代码/名称/最新价等）

本模块在拉取结果上统一注入 ``板块代码``、``板块名称`` 与 ``trade_date``（当日快照
日期），供 adapter 归一为标准 schema。
"""
import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional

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


def _direct_clist_rows(fs: str, fields: str, page_size: int = 200) -> List[Dict]:
    """直接请求东方财富 push2delay 板块列表接口（akshare push2 主机被限流时的源内兜底）。

    返回 diff 行列表（最多翻 20 页，防止异常分页死循环）。网络/解析失败抛
    DataSourceUnavailableError，由调用方决定是否继续回退。
    """
    import json
    from app.data.sources.cn.eastmoney.direct import (
        get_anti_scraping_session,
        get_em_rate_limiter,
        get_random_ua,
    )

    session = get_anti_scraping_session()
    limiter = get_em_rate_limiter()
    url = "https://push2delay.eastmoney.com/api/qt/clist/get"
    headers = {
        "User-Agent": get_random_ua(),
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://quote.eastmoney.com/",
    }
    rows: List[Dict] = []
    for pn in range(1, 21):
        params = {
            "pn": str(pn),
            "pz": str(page_size),
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f12",
            "fs": fs,
            "fields": fields,
        }
        try:
            limiter.acquire()
            resp = session.get(url, params=params, headers=headers, timeout=15)
            if resp.status_code != 200:
                raise DataSourceUnavailableError(
                    "eastmoney", _DOMAIN, f"push2delay 返回 HTTP {resp.status_code}"
                )
            data = resp.json() if hasattr(resp, "json") else json.loads(resp.text)
        except DataSourceUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一转成数据源异常
            raise DataSourceUnavailableError(
                "eastmoney", _DOMAIN, f"push2delay 请求失败: {exc}"
            ) from exc
        payload = data.get("data") if isinstance(data, dict) else None
        diff = payload.get("diff") if isinstance(payload, dict) else None
        if not diff:
            break
        if isinstance(diff, dict):
            diff = list(diff.values())
        rows.extend(diff)
        total = payload.get("total") or 0
        if len(rows) >= int(total) or len(diff) < page_size:
            break
    if not rows:
        raise EmptyResultError("eastmoney", _DOMAIN, "push2delay 返回空板块列表")
    return rows


def _direct_concept_list(trade_date: Optional[str]) -> pd.DataFrame:
    """push2delay 概念板块列表 → DataFrame(板块代码, 板块名称, trade_date)。"""
    rows = _direct_clist_rows("m:90+t:3+f:!50", "f12,f14")
    df = pd.DataFrame(
        [
            {"板块代码": str(r.get("f12") or "").strip(), "板块名称": str(r.get("f14") or "").strip()}
            for r in rows
        ]
    )
    df = df[(df["板块代码"] != "") & (df["板块名称"] != "")].reset_index(drop=True)
    df["trade_date"] = _resolve_snapshot_day(trade_date)
    return df


def _direct_concept_constituents(
    concept_code: str, concept_name: Optional[str], trade_date: Optional[str]
) -> pd.DataFrame:
    """push2delay 单个概念成分股 → DataFrame(与 akshare 成分路径同列)。"""
    rows = _direct_clist_rows(f"b:{concept_code} f:!50", "f12,f14")
    df = pd.DataFrame(
        [
            {
                "股票代码": str(r.get("f12") or "").strip(),
                "股票名称": str(r.get("f14") or "").strip(),
                "板块代码": concept_code,
                "板块名称": concept_name or "",
                "trade_date": _resolve_snapshot_day(trade_date),
            }
            for r in rows
            if str(r.get("f12") or "").strip()
        ]
    )
    if df.empty:
        raise EmptyResultError("eastmoney", _DOMAIN, f"概念 {concept_code} 无成分股")
    return df


def _ths_concept_list(trade_date: Optional[str]) -> pd.DataFrame:
    """同花顺概念板块列表（东财 push2/push2delay 均不可用时的第二兜底）。"""
    from app.data.sources.cn.akshare.api.compat import call_akshare

    try:
        raw = call_akshare("stock_board_concept_name_ths")
    except Exception as exc:  # noqa: BLE001 - 统一转数据源异常
        raise DataSourceUnavailableError(
            "ths", _DOMAIN, f"同花顺概念板块列表失败: {exc}"
        ) from exc
    if is_empty_result(raw):
        raise EmptyResultError("ths", _DOMAIN, "同花顺概念板块列表为空")
    df = pd.DataFrame(
        [
            {"板块代码": str(r["code"]).strip(), "板块名称": str(r["name"]).strip()}
            for _, r in raw.iterrows()
            if str(r.get("code") or "").strip()
        ]
    )
    df["trade_date"] = _resolve_snapshot_day(trade_date)
    return df


def _fetch_ths_page(session, url: str) -> str:
    import time
    import requests

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        ),
        "Referer": "http://q.10jqka.com.cn/gn/",
    }
    last_exc: Optional[Exception] = None
    for _ in range(2):
        try:
            resp = session.get(url, headers=headers, timeout=15)
            if resp.status_code == 200:
                resp.encoding = "gbk"
                return resp.text
            last_exc = DataSourceUnavailableError(
                "ths", _DOMAIN, f"HTTP {resp.status_code}"
            )
        except requests.RequestException as exc:
            last_exc = exc
        time.sleep(0.4)
    raise DataSourceUnavailableError(
        "ths", _DOMAIN, f"概念成分页获取失败: {last_exc}"
    )


def _ths_concept_constituents(
    concept_code: str, concept_name: Optional[str], trade_date: Optional[str]
) -> pd.DataFrame:
    """同花顺概念成分页解析（分页路径 /order/desc/page/N/，无 hexin-v 依赖）。"""
    import re
    import time
    import requests
    from bs4 import BeautifulSoup

    day = _resolve_snapshot_day(trade_date)
    session = requests.Session()
    rows: List[Dict] = []
    total_pages = 1
    page = 1
    while page <= total_pages and page <= 30:
        url = f"http://q.10jqka.com.cn/gn/detail/code/{concept_code}/"
        if page > 1:
            url += f"order/desc/page/{page}/"
        html = _fetch_ths_page(session, url)
        if page == 1:
            m = re.search(r'page_info">\d+/(\d+)', html)
            total_pages = min(int(m.group(1)), 30) if m else 1
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one("table")
        if table is None:
            raise DataSourceUnavailableError(
                "ths", _DOMAIN, f"概念 {concept_code} 页面缺少成分表（可能被反爬拦截）"
            )
        for tr in table.select("tbody tr"):
            tds = tr.find_all("td")
            if len(tds) < 3:
                continue
            a = tds[1].find("a")
            b = tds[2].find("a")
            if not (a and b and re.fullmatch(r"\d{6}", a.get_text(strip=True))):
                continue
            rows.append(
                {
                    "股票代码": a.get_text(strip=True),
                    "股票名称": b.get_text(strip=True),
                    "板块代码": concept_code,
                    "板块名称": concept_name or "",
                    "trade_date": day,
                }
            )
        page += 1
        time.sleep(0.12)
    if not rows:
        raise EmptyResultError("ths", _DOMAIN, f"概念 {concept_code} 无成分股")
    return pd.DataFrame(rows)


async def fetch_concept_list(trade_date: Optional[str] = None) -> pd.DataFrame:
    """获取概念板块列表（注入 trade_date 快照日期）。

    先走 akshare；push2 主机被限流/断开时回退到 push2delay 直连（同源兜底）。
    """
    day = _resolve_snapshot_day(trade_date)
    try:
        df = await _call_board_name_list()
    except (DataSourceUnavailableError, NetworkError, EmptyResultError) as exc:
        logger.warning(f"概念列表 akshare 失败，回退 push2delay: {exc}")
        try:
            df = await asyncio.to_thread(_direct_concept_list, trade_date)
        except Exception as direct_exc:  # noqa: BLE001 - 第三兜底同花顺
            logger.warning(f"概念列表 push2delay 失败，回退同花顺: {direct_exc}")
            df = await asyncio.to_thread(_ths_concept_list, trade_date)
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

    async def _fallback_chain(primary_exc: object) -> pd.DataFrame:
        try:
            return await asyncio.to_thread(
                _direct_concept_constituents, concept_code, concept_name_out, day
            )
        except Exception as direct_exc:  # noqa: BLE001 - 第三兜底同花顺
            logger.warning(f"概念成分 {concept_code} push2delay 失败，回退同花顺: {direct_exc}")
            try:
                return await asyncio.to_thread(
                    _ths_concept_constituents, concept_code, concept_name_out, day
                )
            except Exception as ths_exc:
                raise DataSourceUnavailableError(
                    "akshare",
                    _DOMAIN,
                    f"symbol={concept_code}: {primary_exc}; {direct_exc}; {ths_exc}",
                ) from ths_exc

    try:
        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        logger.warning(f"概念成分 {concept_code} akshare 超时，回退 push2delay/同花顺: {exc}")
        df = await _fallback_chain(exc)
    except Exception as exc:
        logger.warning(f"概念成分 {concept_code} akshare 失败，回退 push2delay/同花顺: {exc}")
        df = await _fallback_chain(exc)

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

        is_em_code = code.upper().startswith("BK")
        try:
            if is_em_code:
                def _fetch(code=code) -> pd.DataFrame:
                    from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit

                    wait_rate_limit()
                    return call_akshare("stock_board_concept_cons_em", symbol=code)

                try:
                    cons = await asyncio.to_thread(_fetch)
                except Exception:  # noqa: BLE001 - 单概念失败转 push2delay 兜底
                    try:
                        cons = await asyncio.to_thread(
                            _direct_concept_constituents, code, name, day
                        )
                    except Exception:  # noqa: BLE001 - 再转同花顺
                        cons = await asyncio.to_thread(
                            _ths_concept_constituents, code, name, day
                        )
            else:
                cons = await asyncio.to_thread(
                    _ths_concept_constituents, code, name, day
                )
        except Exception as exc:  # noqa: BLE001 - 单概念失败继续其余概念
            errors.append(f"{code}: {exc}")
            logger.warning(f"概念成分 {code}({name}) 获取失败: {exc}")
            continue
        if is_empty_result(cons):
            continue
        cons = cons.copy()
        if "板块代码" not in cons.columns:
            cons["板块代码"] = code
        if "板块名称" not in cons.columns:
            cons["板块名称"] = name
        if "trade_date" not in cons.columns:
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
