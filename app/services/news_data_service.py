"""A 股新闻查询与按需刷新，统一通过数据层读写。"""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import List, Optional

from app.data.core.as_of import normalize_day, normalize_timestamp
from app.data.core.interface import DataInterface
from app.data.core.result import RefreshResult
from app.data.core.symbols import normalize_symbol



@dataclass
class NewsQueryParams:
    """新闻查询参数"""
    symbol: Optional[str] = None
    symbols: Optional[List[str]] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    category: Optional[str] = None
    sentiment: Optional[str] = None
    importance: Optional[str] = None
    data_source: Optional[str] = None
    keywords: Optional[List[str]] = None
    limit: int = 50
    skip: int = 0
    sort_by: str = "publish_time"
    sort_order: int = -1  # -1 for desc, 1 for asc
    include_announcements: bool = True


def news_refresh_receipt(result: RefreshResult) -> dict:
    """按新闻分域构造可对外返回的回执，避免汇总状态将 timeout 折叠成 failed。"""
    news = result.domains.get("news")
    state = news.status if news else "failed"
    data = {
        "market": "CN", "domain": "news", "sync_type": "stock", "symbol": result.symbol,
        "duration_ms": result.total_latency_ms, "triggered": False,
    }
    if news and state in ("refreshed", "fresh", "no_data"):
        data.update(triggered=True, records=news.record_count, data_source=news.source)
        detail = f"已写入 {news.record_count} 条" if news.record_count else "无新增数据"
        code, message = 200, f"股票 {result.symbol} 新闻同步完成，{detail}"
    elif news and state == "skipped" and news.error == "另一刷新正在进行":
        code, state, message = 200, "already_running", f"股票 {result.symbol} 新闻正在刷新，本次未执行"
    elif state == "timeout":
        code, message = 504, "个股新闻同步超时，请稍后重试"
    else:
        detail = "已跳过，本次未执行" if state == "skipped" else "失败"
        code, message = 503, f"个股新闻同步{detail}，请稍后重试"
    return {"code": code, "message": message, "data": {**data, "status": state}}


class NewsDataService:
    """按请求窗口读取统一新闻库，需要补数时保留数据层的真实结果。"""

    async def query_news(
        self, params: NewsQueryParams, *, include_total: bool = False,
    ) -> list[dict] | dict:
        """查询本地新闻。默认返回列表，需计数时返回同一查询的 items 和 total。库错误向上传递。"""
        query = {
            key: value for key in ("symbol", "category", "sentiment", "importance", "data_source")
            if (value := getattr(params, key))
        }
        if params.symbols:
            query["symbols"] = {"$in": params.symbols}
        if not params.include_announcements:
            query["type"] = {"$ne": "announcement"}
        if params.keywords:
            query["$text"] = {"$search": " ".join(params.keywords)}
        if params.start_time or params.end_time:
            query["publish_time"] = {
                op: value for op, value in (("$gte", params.start_time), ("$lte", params.end_time)) if value
            }
        result = await DataInterface.get_instance().screen(
            "CN", "news", filters=query, sort=[(params.sort_by, params.sort_order)],
            skip=params.skip, limit=params.limit, include_total=include_total,
        )
        return result if include_total else result["items"]

    async def refresh_stock_news(self, symbol: str) -> dict:
        """等待一次按股刷新并返回分域回执，整体等待预算包含争锁时间。"""
        result = await DataInterface.get_instance().refresh(
            "CN", symbol, domains=["news"], force=True, overall_timeout=30,
        )
        return news_refresh_receipt(result)

    async def query_stock_news(self, params: NewsQueryParams) -> dict:
        """查询指定个股。仅整个窗口无匹配时按需刷新，只有复查得到新闻才可标记实时来源。"""
        if not params.symbol:
            raise ValueError("个股新闻查询需要股票代码")
        params = replace(params, symbol=normalize_symbol(params.symbol, "CN"))
        page = await self.query_news(params, include_total=True)
        if page["total"]:
            return {**page, "code": 200, "message": "已读取本地新闻", "status": "database", "data_source": "database"}

        receipt = await self.refresh_stock_news(params.symbol)
        state = receipt["data"]["status"]
        source, message = None, receipt["message"]
        if state in ("refreshed", "fresh", "no_data"):
            if state != "no_data":
                page = await self.query_news(params, include_total=True)
            if page["total"]:
                source = "realtime" if state == "refreshed" else "database"
                state = "refreshed" if source == "realtime" else "database"
            else:
                state, message = "no_data", "当前条件下暂无新闻"
        return {**page, "code": receipt["code"], "status": state, "data_source": source, "message": message}

    async def stock_feed(self, params: NewsQueryParams) -> dict:
        """合并指定时间窗的 A 股新闻与本地公告索引。同一公告优先保留带正文及发布时间的语料。"""
        page = await self.query_stock_news(params)
        rows = page["items"]
        if params.include_announcements:
            # 公告索引仅有交易所日期，按北京时间日界取数，展示时不补造发布时间。
            result = await DataInterface.get_instance().read(
                "CN", "announcements", symbol=params.symbol,
                start_date=normalize_day(normalize_timestamp(params.start_time)),
                end_date=normalize_day(normalize_timestamp(params.end_time)),
                filters={"limit": params.limit}, auto_refresh=False,
            )
            rows = rows + (result.get("data") or [])

        items = []
        links, titles = set(), set()
        for row in rows:
            announcement = bool(row.get("announce_date")) or row.get("type") == "announcement"
            published = row.get("publish_time") or normalize_day(row.get("announce_date")) or ""
            url = row.get("url") or ""
            title = row.get("title") or row.get("summary") or ""
            if announcement:
                identity = (published[:10], title.strip())
                if (url and url in links) or (title and identity in titles):
                    continue
                links.add(url)
                titles.add(identity)
            items.append({
                "title": title, "time": published, "type": "announcement" if announcement else "news",
                "source": row.get("source") or row.get("data_source") or "",
                "url": url, "content": row.get("content") or "", "summary": row.get("summary") or "",
            })
        items.sort(key=lambda item: item["time"], reverse=True)
        if items and not page["data_source"]:
            page["data_source"] = "database"
            if page["code"] != 200:
                page.update(code=200, status="partial", message="新闻刷新失败，当前仅展示已入库的公告。")
        return {
            "items": items[:params.limit], "status": page["status"], "source": page["data_source"],
            "code": page["code"], "message": page["message"],
        }


news_data_service = NewsDataService()
