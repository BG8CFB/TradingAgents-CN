"""
AKShare 新闻 API（个股定向获取）

策略链（按优先级）：
1. 东方财富个股公告 → 精确匹配 symbol
2. 东方财富搜索（按股票名称）→ 相关新闻
3. 新浪财经搜索（按股票名称）→ 兜底

空/故障口径（与 tushare news 一致）：全部通道失败 → DataSourceUnavailableError
（源故障，熔断感知）；至少一个通道成功但无新闻（该股确实没有新闻，业务
常态）→ EmptyResultError（不计失败）。
"""
import asyncio
import logging
from typing import Any, Callable, Dict, List, Optional

from app.data.sources.base.exceptions import (
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
)

from app.data.sources.cn.stock_name_utils import get_stock_name, get_stock_name_sync
from app.data.sources.cn.akshare.api.compat import call_akshare
# 直连通道实现收拢在 cn/shared，本模块只做策略编排
from app.data.sources.cn.shared.news_channels import (
    fetch_em_notices as _fetch_em_notices,
    fetch_em_search as _fetch_em_search,
    fetch_sina_news as _fetch_sina_news,
)

logger = logging.getLogger(__name__)

_DOMAIN = "news"


def _get_stock_name_sync(symbol: str) -> Optional[str]:
    """兼容层 — 委托给共享工具函数。"""
    return get_stock_name_sync(symbol)


async def _get_stock_name(symbol: str) -> Optional[str]:
    """异步获取股票名称 — 使用 async 版本，避免在事件循环线程中
    通过 to_thread 调用 get_stock_name_sync 触发 run_async 嵌套死锁（R13-DS-03）。"""
    return await get_stock_name(symbol)


async def fetch_news(
    symbol: str = None,
    limit: int = 10,
    channel_fns: Optional[Dict[str, Callable[[], Any]]] = None,
) -> List[Dict[str, Any]]:
    """获取个股新闻（优先获取与指定股票直接相关的新闻和公告）

    策略链:
    1. 东方财富个股公告（精确匹配 symbol）
    2. 东方财富搜索（按股票名称搜索相关新闻；名称解析失败时跳过）
    3. 新浪财经搜索（兜底；仅在前序结果不足 limit 时启用）

    Raises:
        EmptyResultError: 至少一个通道成功但整体无新闻（业务常态，不计失败）
        DataSourceUnavailableError: 全部通道失败（源故障，熔断感知）

    Args:
        channel_fns: 可选 ``{通道名: async () -> list}``，整体替换默认三通道
            （测试注入用）。默认通道中 em_search / sina 依赖股票名称解析，
            名称不可用时这两条通道不适用（跳过，不计成功也不计失败）。
    """
    if not symbol:
        # 市场级新闻（symbol=None）：抓全市场财经快讯，不依赖逐 symbol
        return await fetch_market_news(limit=limit)

    stock_name = await _get_stock_name(symbol)
    if channel_fns is None:
        channel_fns = {
            "em_notices": lambda: _fetch_em_notices(symbol, limit=limit),
            "em_search": lambda: _fetch_em_search(stock_name, symbol, limit=limit),
            "sina": lambda: _fetch_sina_news(stock_name, symbol, limit=limit),
        }

    all_news: List[Dict[str, Any]] = []
    seen_titles: set = set()
    failures: List[tuple] = []
    succeeded = 0

    async def _run_channel(name: str) -> None:
        """执行一条通道：成功（含空）合并去重结果并计成功；失败记入 failures。"""
        nonlocal succeeded
        try:
            items = await channel_fns[name]()
        except Exception as e:
            logger.debug(f"AKShare 个股新闻通道 {name} 失败({symbol}): {e}")
            failures.append((name, e))
            return
        succeeded += 1
        for item in items:
            if item["title"] not in seen_titles:
                seen_titles.add(item["title"])
                all_news.append(item)

    await _run_channel("em_notices")
    if stock_name:
        await _run_channel("em_search")
    if stock_name and len(all_news) < limit:
        await _run_channel("sina")

    if not all_news:
        if succeeded == 0:
            last_name, last_exc = failures[-1] if failures else ("?", None)
            logger.warning(
                f"AKShare 个股新闻: symbol={symbol} 全部通道失败"
                f"（{len(failures)} 个，最后: {last_name}: {last_exc}）"
            )
            raise DataSourceUnavailableError(
                "akshare", _DOMAIN,
                f"symbol={symbol} 新闻通道全部失败（最后: {last_name}: {last_exc}）",
            )
        logger.debug(f"AKShare 个股新闻: symbol={symbol} {succeeded} 个通道成功但无新闻")
        raise EmptyResultError(
            "akshare", _DOMAIN,
            f"symbol={symbol} 无相关新闻（{succeeded} 个通道成功但为空）",
        )

    logger.debug(f"AKShare 个股新闻 ({symbol}): 共 {len(all_news)} 条")
    return all_news


async def fetch_market_news(limit: int = 100) -> List[Dict[str, Any]]:
    """获取全市场财经快讯（市场级新闻，不依赖逐 symbol）。

    数据源：东方财富全球财经快讯（旧名 stock_info_global_em，1.20.78 为
    stock_news_global_em），返回 A 股/港股/美股全球财经快讯，字段为中文列名
    （标题/摘要/发布时间/链接），由 adapter 统一映射。

    Raises:
        EmptyResultError: 接口成功但无快讯
        DataSourceUnavailableError: 接口调用失败（网络/解析异常）
    """
    def _fetch_global() -> List[Dict[str, Any]]:
        df = call_akshare("stock_info_global_em")
        if df is None or df.empty:
            return []
        items = []
        for _, row in df.head(limit).iterrows():
            title = str(row.get("标题", "")).strip()
            if not title:
                continue
            items.append({
                "title": title,
                "content": str(row.get("摘要", "") or title),
                "publish_time": str(row.get("发布时间", "") or ""),
                "url": str(row.get("链接", "") or ""),
                "source": "东方财富",
                "category": "market_news",
                "data_source": "akshare",
                "original_source": "stock_info_global_em",
                # 全市场快讯，不挂个股：news 域契约 symbol 缺失为 ""
                "symbol": "",
            })
        return items

    try:
        results = await asyncio.to_thread(_fetch_global)
    except DataSourceError:
        raise
    except Exception as e:
        logger.debug(f"stock_info_global_em 调用失败: {e}")
        raise DataSourceUnavailableError(
            "akshare", _DOMAIN, f"市场级新闻获取失败: {e}"
        ) from e

    if not results:
        logger.debug("AKShare 市场级新闻: 接口成功但无数据")
        raise EmptyResultError("akshare", _DOMAIN, "市场级新闻无数据")

    logger.debug(f"AKShare 市场级新闻: 共 {len(results)} 条")
    return results
