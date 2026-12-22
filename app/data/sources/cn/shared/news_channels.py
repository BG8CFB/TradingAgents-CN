"""CN 个股新闻直连通道（跨源共享）。

背景：akshare 的个股新闻接口（stock_news_em 等）在当前环境下解析失败
（pyarrow 正则异常）、tushare news 受积分限制，因此个股公告/新闻依赖
以下直连 HTTP 通道。它们是整个 news 域的实际数据来源，被 akshare 与
tushare 两个 Provider 的 news API 共用——收拢在此避免各源重复实现。

通道：
1. 东方财富个股公告 API（np-anotice-stock）
2. 东方财富搜索 API（search-api-web，jsonp）
3. 新浪财经滚动搜索（feed.mix.sina）

通道契约（news 域空/故障约定）：HTTP 成功且响应可解析 → 返回 list
（可为空 = 该股确实无公告/无匹配新闻）；网络失败 / 非 2xx / 响应结构
解析失败 → 抛 DataSourceUnavailableError。调用方按「通道失败」记入
策略链故障——吞成空表会把坏通道伪装成「无新闻」，使熔断器漏掉故障。
"""

import asyncio
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from app.data.sources.base.exceptions import DataSourceError, DataSourceUnavailableError

logger = logging.getLogger(__name__)


def _em_notice_publish_time(notice: Dict[str, Any]) -> str:
    """东方财富公告用于 as-of 过滤的真实披露时间。

    ``notice_date`` 是公告归属交易日（例如盘后披露的公告常被标成次日
    00:00:00），不能当作实际发布时间；``display_time`` 才是披露时间
    （如 2026-12-21 18:53:06:386）。优先取 ``display_time`` 并规整到秒，
    缺失/无法解析时回退 ``notice_date``，保持旧行为。
    """
    for key in ("display_time", "notice_date"):
        raw = str(notice.get(key) or "").strip()
        if not raw:
            continue
        match = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", raw)
        if match:
            return match.group(1)
        if key == "notice_date":
            return raw
    return ""


async def fetch_em_notices(symbol: str, limit: int = 10) -> List[Dict[str, Any]]:
    """东方财富个股公告（精确匹配 symbol，含公告+新闻）。

    成功（含空列表）返回结果；失败抛 DataSourceUnavailableError（通道契约
    见模块 docstring）。
    """
    import requests as req

    def _fetch():
        url = "https://np-anotice-stock.eastmoney.com/api/security/ann"
        params = {
            "sr": "-1",
            "page_size": str(min(limit, 20)),
            "page_index": "1",
            "ann_type": "A",
            "client_source": "web",
            "f_node": "0",
            "s_node": "0",
            "stock_list": symbol,
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/136.0.0.0 Safari/537.36",
            "Referer": "https://data.eastmoney.com/notices/stock.html",
        }
        resp = req.get(url, params=params, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        notices = data.get("data", {}).get("list", [])
        results = []
        for notice in notices:
            art_code = notice.get("art_code", "")
            title = notice.get("title", "")
            results.append({
                "title": title,
                "content": title,
                "summary": title[:200],
                "url": f"https://data.eastmoney.com/notices/detail/{symbol}/{art_code}.html",
                "source": "东方财富公告",
                "publish_time": _em_notice_publish_time(notice),
                "data_source": "em_notice",
                "type": "announcement",
                "symbol": symbol,
            })
        return results

    try:
        results = await asyncio.to_thread(_fetch)
    except DataSourceError:
        raise
    except Exception as e:
        logger.debug(f"东方财富公告通道失败({symbol}): {e}")
        raise DataSourceUnavailableError(
            "eastmoney", "news", f"个股公告获取失败({symbol}): {e}"
        ) from e
    if results:
        logger.info(f"  个股公告 ({symbol}): {len(results)} 条")
    return results


def _em_search_payload(text: str, stock_name: str) -> Dict[str, Any]:
    """从东方财富搜索接口的 jsonp 响应体里取出 JSON 载荷（dict）。

    接口没有匹配时也回「回调名({...})」形式，所以响应里找不到可解析的载荷意味着
    它返回了别的东西（网关错误页、限流页）——按通道失败抛 DataSourceUnavailableError，
    不能当成「没有匹配的新闻」。
    """
    match = re.search(r"\((.+)\);?$", text, re.DOTALL)
    if not match:
        raise DataSourceUnavailableError(
            "eastmoney", "news",
            f"搜索响应不是 jsonp 载荷({stock_name})，前 120 字符: {text[:120]!r}",
        )
    return json.loads(match.group(1))


async def fetch_em_search(
    stock_name: str, symbol: str, limit: int = 10
) -> List[Dict[str, Any]]:
    """东方财富搜索（按股票名称搜索相关新闻）。

    成功（含空列表 = 没有匹配的新闻）返回结果；失败抛 DataSourceUnavailableError。
    接口没有匹配时也回「回调名({...})」形式的 jsonp，所以响应里找不到可解析的
    载荷意味着接口返回了别的东西（网关错误页、限流页），按通道失败处理。
    """
    import requests as req

    def _fetch():
        url = "https://search-api-web.eastmoney.com/search/jsonp"
        ts_ms = int(time.time() * 1000)
        cb = f"jQuery{ts_ms}"
        param = json.dumps({
            "uid": "",
            "keyword": stock_name,
            "type": ["cmsArticleWebOld"],
            "client": "web",
            "clientType": "web",
            "clientVersion": "curr",
            "param": {
                "cmsArticleWebOld": {
                    "searchScope": "default",
                    "sort": "default",
                    "pageIndex": 1,
                    "pageSize": limit,
                    "preTag": "",
                    "postTag": "",
                }
            },
        }, ensure_ascii=False)
        params = {"cb": cb, "param": param, "_": str(ts_ms)}
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/136.0.0.0 Safari/537.36",
            "Referer": f"https://so.eastmoney.com/news/s?keyword={stock_name}",
        }
        resp = req.get(url, params=params, headers=headers, timeout=15)
        resp.raise_for_status()
        text = resp.text
        data = _em_search_payload(text, stock_name)
        articles = data.get("result", {}).get("cmsArticleWebOld", {}).get("list", [])
        results = []
        for art in articles:
            title = art.get("title", "").replace("<em>", "").replace("</em>", "")
            content = art.get("content", "").replace("　", " ").replace("\r\n", " ")
            # 相关性过滤: 标题或内容包含股票名称
            full_text = f"{title} {content}"
            if stock_name not in full_text and symbol not in full_text:
                continue
            results.append({
                "title": title,
                "content": content,
                "summary": content[:200] if len(content) > 200 else content,
                "url": art.get("url", ""),
                "source": art.get("mediaName", "东方财富"),
                "publish_time": art.get("date", ""),
                "data_source": "em_search",
                "type": "news",
                "symbol": symbol,
            })
        return results

    try:
        results = await asyncio.to_thread(_fetch)
    except DataSourceError:
        raise
    except Exception as e:
        logger.debug(f"东方财富搜索通道失败({stock_name}): {e}")
        raise DataSourceUnavailableError(
            "eastmoney", "news", f"搜索获取失败({stock_name}): {e}"
        ) from e
    if results:
        logger.info(f"  东方财富搜索 ({stock_name}): {len(results)} 条")
    return results


def _sina_publish_time(ctime: Any) -> str:
    """新浪接口的 ctime（Unix 秒）转成北京时间的 ``YYYY-MM-DD HH:MM:SS`` 字符串；无效值返回空串。

    news 域的 publish_time 统一是北京时间的钟面字符串。Unix 时间戳换算必须显式
    指定北京时区：容器与 CI 的系统时区通常是 UTC，按宿主机时区换算会差 8 小时。
    """
    try:
        dt = datetime.fromtimestamp(int(ctime), tz=ZoneInfo("Asia/Shanghai"))
    except (ValueError, TypeError, OSError, OverflowError):
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


async def fetch_sina_news(
    stock_name: str, symbol: str, limit: int = 10
) -> List[Dict[str, Any]]:
    """新浪财经滚动搜索（兜底通道）。

    成功（含空列表 = 无匹配）返回结果；失败抛 DataSourceUnavailableError。
    """
    import requests as req

    def _fetch():
        url = "https://feed.mix.sina.com.cn/api/roll/get"
        params = {
            "pageid": "153",
            "lid": "2516",
            "k": stock_name,
            "num": str(limit),
            "page": "1",
        }
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/136.0.0.0 Safari/537.36",
        }
        resp = req.get(url, params=params, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        items = data.get("result", {}).get("data", [])
        results = []
        for item in items:
            title = str(item.get("title", ""))
            intro = str(item.get("intro", ""))
            full_text = f"{title} {intro}"
            # 相关性过滤
            if stock_name not in full_text and symbol not in full_text:
                continue
            publish_time = _sina_publish_time(item.get("ctime", ""))
            results.append({
                "title": title,
                "content": intro or title,
                "summary": intro[:200] if intro else title,
                "url": str(item.get("url", "")),
                "source": str(item.get("media_name", "新浪财经")),
                "publish_time": publish_time,
                "data_source": "sina",
                "type": "news",
                "symbol": symbol,
            })
        return results

    try:
        results = await asyncio.to_thread(_fetch)
    except DataSourceError:
        raise
    except Exception as e:
        logger.debug(f"新浪搜索通道失败({stock_name}): {e}")
        raise DataSourceUnavailableError(
            "sina", "news", f"滚动搜索失败({stock_name}): {e}"
        ) from e
    if results:
        logger.info(f"  新浪搜索 ({stock_name}): {len(results)} 条")
    return results
