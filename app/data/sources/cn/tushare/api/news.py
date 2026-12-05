"""
Tushare 新闻 API

多策略获取：news 快讯 → major_news 长篇通讯 → cctv_news 新闻联播
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from app.data.sources.base.exceptions import (
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.mappers import map_network_exception, map_tushare_code
from app.utils.time_utils import now_config_tz

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_DOMAIN = "news"


class _StrategyNotApplicable(Exception):
    """子策略对当前参数不适用（如无 symbol 时的个股定向策略）。

    既非成功也非失败：编排层跳过该策略，不计入「成功通道」——否则一个
    恒为空的首策略会让「全部子策略失败」永远不可达，故障被伪装成空结果。
    """

NEWS_SOURCES = [
    "eastmoney", "sina", "10jqka", "wallstreetcn",
    "cls", "yicai", "jinrongjie", "yuncaijing", "fenghuang",
]

SOURCE_NAMES = {
    "sina": "新浪财经", "eastmoney": "东方财富", "10jqka": "同花顺",
    "wallstreetcn": "华尔街见闻", "cls": "财联社", "yicai": "第一财经",
    "jinrongjie": "金融界", "yuncaijing": "云财经", "fenghuang": "凤凰新闻",
}


def _as_datetime_range(start_date: Optional[str], end_date: Optional[str]) -> tuple:
    """把日期输入规整为 tushare news/major_news 要求的 datetime 串。

    接受 YYYY-MM-DD / YYYYMMDD（可带 HH:MM:SS 后缀）。这两个接口按
    **datetime** 过滤，只给日期串（"2026-09-20"）会返回空集；纯 YYYYMMDD
    必须先展开成 YYYY-MM-DD，否则会拼出 "20260920 00:00:00" 这类
    上游无法解析的格式并静默返回空集；cctv_news 则相反，只接受
    YYYYMMDD 的 date 参数。
    """
    def _one(value: Optional[str], end: bool = False) -> Optional[str]:
        if not value:
            return None
        text = str(value).strip()
        if " " in text or ":" in text:
            return text
        digits = text.replace("-", "")
        if len(digits) == 8 and digits.isdigit():
            text = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
        return f"{text} {'23:59:59' if end else '00:00:00'}"

    return _one(start_date, end=False), _one(end_date, end=True)


async def _strategy_targeted(conn, symbol, limit, fetch_start, fetch_end, src=None):
    """策略 0：个股定向新闻（东方财富公告直连通道）。

    无 symbol 时抛 _StrategyNotApplicable（不适用，不计成功也不计失败）；
    通道失败按通道契约上抛（计为策略失败）。
    """
    if not symbol:
        raise _StrategyNotApplicable("无 symbol：个股定向策略不适用")
    return await _fetch_targeted_news(symbol, limit)


async def _strategy_fast(conn, symbol, limit, fetch_start, fetch_end, src=None):
    """策略 1：快讯接口（eastmoney 源有 title）。

    源级失败与源级成功但空区分：至少一个源成功调用（哪怕无匹配）即视为
    本策略成功；全部源失败 → 抛不可用（由编排层记为策略失败）。
    """
    sources = [src] if src and src in NEWS_SOURCES else NEWS_SOURCES[:3]
    all_news: List[Dict[str, Any]] = []
    last_error: Optional[Exception] = None
    succeeded_sources = 0

    # 预获取股票名称（async 安全），避免 _is_relevant 在事件循环线程中
    # 触发 get_stock_name_sync → run_async 嵌套死锁（R13-DS-03）。
    stock_name: Optional[str] = None
    if symbol:
        try:
            from app.data.sources.cn.stock_name_utils import get_stock_name

            clean = symbol.replace(".SH", "").replace(".SZ", "").replace(".BJ", "").zfill(6)
            stock_name = await get_stock_name(clean)
        except Exception as e:
            logger.debug(f"预获取股票名称失败: {e}")

    for source in sources:
        try:
            q_start, q_end = _as_datetime_range(fetch_start, fetch_end)
            df = await asyncio.to_thread(
                conn.api.news, src=source, start_date=q_start, end_date=q_end
            )
        except Exception as e:
            # 逐源失败属过程细节（全源失败时本策略整体抛不可用）：DEBUG
            last_error = e
            logger.debug(f"获取新闻数据失败（源 {source}，跳过）: {e}")
            continue
        succeeded_sources += 1
        if df is not None and not df.empty:
            all_news.extend(_process_news(df, source, symbol, limit, stock_name))
        await asyncio.sleep(0.2)

    if succeeded_sources == 0 and last_error is not None:
        raise DataSourceUnavailableError(
            "tushare", _DOMAIN, f"快讯源全部调用失败: {last_error}"
        )
    return all_news


async def _strategy_major(conn, symbol, limit, fetch_start, fetch_end, src=None):
    """策略 2：长篇通讯（带 title/url）。失败抛异常（= 策略失败），成功空返回 []。"""
    m_start, m_end = _as_datetime_range(fetch_start, fetch_end)
    df = await asyncio.to_thread(
        conn.api.major_news, start_date=m_start, end_date=m_end
    )
    if df is None or df.empty:
        return []

    items = []
    for _, row in df.head(limit).iterrows():
        title = str(row.get("title", ""))
        if not title:
            continue
        pub_time = _parse_time(row.get("pub_time", ""))
        items.append({
            "title": title,
            "content": title,
            "summary": title,
            "url": str(row.get("url", "")),
            "source": str(row.get("src", "tushare_major")),
            "publish_time": pub_time,
            "category": "major_news",
            "sentiment": "neutral",
            "importance": "high",
            "keywords": [],
            "data_source": "tushare",
            "original_source": "major_news",
            # 全市场通讯，不挂个股：news 域契约 symbol 缺失为 ""
            "symbol": "",
        })
    return items


async def _strategy_cctv(conn, symbol, limit, fetch_start, fetch_end, src=None):
    """策略 3：新闻联播（权威来源）。失败抛异常（= 策略失败），成功空返回 []。"""
    today = now_config_tz().strftime("%Y%m%d")
    df = await asyncio.to_thread(conn.api.cctv_news, date=today)
    if df is None or df.empty:
        return []

    items = []
    for _, row in df.head(limit).iterrows():
        title = str(row.get("title", ""))
        if not title:
            continue
        items.append({
            "title": title,
            "content": str(row.get("content", "")),
            "summary": str(row.get("content", ""))[:200],
            "url": "",
            "source": "央视新闻联播",
            "publish_time": _parse_time(row.get("date", "")),
            "category": "cctv_news",
            "sentiment": "neutral",
            "importance": "high",
            "keywords": [],
            "data_source": "tushare",
            "original_source": "cctv_news",
            # 新闻联播为全市场语料，不挂个股
            "symbol": "",
        })
    return items


def _default_strategies():
    """默认四级策略链（可被 fetch_news 的 strategies 参数整体替换，供测试注入）。"""
    return [
        ("targeted", _strategy_targeted),
        ("fast", _strategy_fast),
        ("major", _strategy_major),
        ("cctv", _strategy_cctv),
    ]


async def fetch_news(
    conn: TushareConnection,
    symbol: str = None,
    limit: int = 10,
    hours_back: int = 24,
    src: str = None,
    start_date: str = None,
    end_date: str = None,
    strategies=None,
) -> Optional[List[Dict[str, Any]]]:
    """获取股票/市场新闻（多策略回退）

    策略链（子策略契约：成功返回 list——可为空；失败抛异常；不适用抛
    _StrategyNotApplicable）：
    0. 个股公告/定向新闻（东方财富公告 API，按 symbol 精确匹配；无 symbol
       时不适用，不计成功也不计失败）
    1. news 快讯（全市场，支持按 symbol 文本匹配）
    2. major_news 长篇通讯（带标题和 URL，质量更高）
    3. cctv_news 新闻联播（权威来源兜底）

    空结果的判定（契约 2）：
    - 全部子策略失败 → DataSourceUnavailableError（WARNING，源故障，熔断感知）
    - 至少一个子策略成功但整体无新闻（该股该时段确实没有新闻）→
      EmptyResultError（DEBUG，业务常态，不计失败）

    日期范围参数语义：
    - 未提供 start_date/end_date：默认按 ``hours_back``（24h）拉取"最近 N 小时"的新闻。
    - 显式提供 start_date/end_date：视为闭区间 [start_date, end_date] 过滤，覆盖
      ``hours_back`` 行为；区间内新闻按 ``publish_time`` 字段做内存过滤。

    日期格式：``YYYY-MM-DD``（可带时间后缀 ``YYYY-MM-DD HH:MM:SS``）。

    Args:
        strategies: 可选的 ``[(名称, async 子策略函数)]`` 列表，整体替换默认
            策略链（测试注入用）；子策略签名为
            ``(conn, symbol, limit, fetch_start, fetch_end, src) -> list``。
    """
    if not conn.is_available():
        # 未配置 / 连接不可用属源故障：返回 None 会被路由当业务空结果豁免熔断
        raise DataSourceUnavailableError(
            "tushare", _DOMAIN, "Tushare 未配置或连接不可用"
        )
    try:
        # 显式日期范围覆盖 hours_back；未提供时维持"最近 N 小时"默认行为。
        # 窗口基准用配置时区（北京时间）：上游 datetime 字段是北京时间，
        # 用 UTC 会把窗口整体偏移 8 小时
        date_range_filter = bool(start_date or end_date)
        end_time = now_config_tz()
        start_time = end_time - timedelta(hours=hours_back)
        fetch_start = start_date or start_time.strftime("%Y-%m-%d %H:%M:%S")
        fetch_end = end_date or end_time.strftime("%Y-%m-%d %H:%M:%S")

        all_news: List[Dict[str, Any]] = []
        seen_titles: set = set()
        failures: List[tuple] = []
        succeeded = 0

        for name, strategy_fn in strategies or _default_strategies():
            try:
                items = await strategy_fn(
                    conn, symbol, limit, fetch_start, fetch_end, src
                )
            except _StrategyNotApplicable:
                # 参数不适用：跳过且不计入成功（见类 docstring）
                continue
            except Exception as exc:
                failures.append((name, exc))
                logger.debug(f"新闻子策略 {name} 失败: {exc}")
                continue
            succeeded += 1
            for item in items:
                if item["title"] not in seen_titles:
                    seen_titles.add(item["title"])
                    all_news.append(item)
            if len(all_news) >= limit:
                return _finalize(all_news, limit, date_range_filter, start_date, end_date)

        if not all_news:
            if succeeded == 0:
                # 全部子策略失败：源故障（快讯源连不上/积分不足等），
                # 按不可用上抛让回退链切换源并计入熔断
                last_name, last_exc = failures[-1] if failures else ("?", None)
                logger.warning(
                    f"Tushare 新闻子策略全部失败（共 {len(failures)} 个）: {last_exc}"
                )
                raise DataSourceUnavailableError(
                    "tushare", _DOMAIN,
                    f"新闻策略链全部失败（最后失败: {last_name}: {last_exc}）",
                )
            # 至少一个子策略成功但确实无新闻：业务常态，不刷 WARNING
            logger.debug("Tushare 新闻：调用成功但无匹配新闻")
            raise EmptyResultError(
                "tushare", _DOMAIN,
                f"无匹配新闻（{succeeded} 个子策略成功但为空）",
            )

        return _finalize(all_news, limit, date_range_filter, start_date, end_date)

    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        # 编排逻辑中触发的网络异常：透传给上层 retry_policy
        raise map_network_exception(exc, "tushare", _DOMAIN)
    except DataSourceError:
        # 编排层已分类的异常（EmptyResult / Unavailable 等）原样透传，
        # 不得被下方兜底重新包装成 Unavailable 而丢失空结果语义
        raise
    except Exception as exc:
        # 致命业务异常（鉴权/积分等）：透传给上层
        error_code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
        mapped = map_tushare_code(error_code, "tushare", _DOMAIN, str(exc))
        if mapped is not None:
            raise mapped
        # 子策略失败已在编排层记录；到这里通常是编排逻辑本身出错
        raise DataSourceUnavailableError("tushare", _DOMAIN, str(exc))


def _finalize(
    news_list: List[Dict[str, Any]],
    limit: int,
    date_range_filter: bool,
    start_date: Optional[str],
    end_date: Optional[str],
) -> List[Dict[str, Any]]:
    """按日期范围过滤（若启用）后去重排序。"""
    if not date_range_filter:
        return _deduplicate_and_sort(news_list, limit)
    filtered = [
        n for n in news_list
        if n.get("_targeted") or _publish_time_in_range(n.get("publish_time"), start_date, end_date)
    ]
    return _deduplicate_and_sort(filtered, limit)


def _publish_time_in_range(
    publish_time: Any, start_date: Optional[str], end_date: Optional[str]
) -> bool:
    """判断 publish_time 是否落在 [start_date, end_date] 闭区间内。

    publish_time 可能是 datetime 或字符串；start/end_date 接受 YYYY-MM-DD
    或带时间后缀，统一取 date 部分做比较。
    """
    if publish_time is None:
        return False
    if isinstance(publish_time, datetime):
        pt_date = publish_time.date()
    else:
        pt_date = _strict_date(publish_time)
        if pt_date is None:
            return False
    if start_date:
        sd = _strict_date(start_date)
        if sd and pt_date < sd:
            return False
    if end_date:
        ed = _strict_date(end_date)
        if ed and pt_date > ed:
            return False
    return True


def _strict_date(value: Any) -> Optional[Any]:
    """严格解析日期；解析失败返回 None（不 fallback 到当前时间）。

    支持格式：``YYYY-MM-DD``、``YYYY-MM-DD HH:MM:SS``、``YYYYMMDD``。
    返回 ``date`` 对象。
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


async def _fetch_targeted_news(
    symbol: str, limit: int = 10
) -> List[Dict[str, Any]]:
    """策略 0: 个股定向新闻（东方财富公告直连通道，实现收拢在 cn/shared）"""
    from app.data.sources.cn.shared.news_channels import fetch_em_notices

    clean = symbol.replace(".SH", "").replace(".SZ", "").replace(".BJ", "").zfill(6)
    raw = await fetch_em_notices(clean, limit=limit)
    results = []
    for item in raw:
        results.append({
            "title": item.get("title", ""),
            "content": item.get("content", ""),
            "summary": item.get("summary", ""),
            "url": item.get("url", ""),
            "source": "东方财富公告",
            "publish_time": item.get("publish_time", ""),
            "category": "company_announcement",
            "sentiment": "neutral",
            "importance": "high",
            "keywords": [],
            "data_source": "tushare",
            "original_source": "em_notice",
            "symbol": clean,
            # 公告 API 返回的本来就是"该股最新 N 条公告"，发布日期由公司披露节奏决定，
            # 增量拉取的日期窗口（如近 7 天）会把历史公告全部误杀——标记跳过日期过滤。
            # 该字段仅进程内流转：adapter/normalizer 按白名单字段取列，不会写入 MongoDB。
            "_targeted": True,
        })

    if results:
        logger.info(f"  个股公告 ({symbol}): {len(results)} 条")
    return results


def _deduplicate_and_sort(
    news_list: List[Dict[str, Any]], limit: int
) -> List[Dict[str, Any]]:
    """去重并排序：个股相关的在前（按时间倒序），全市场的在后"""
    seen: set = set()
    unique = [n for n in news_list if n["title"] not in seen and not seen.add(n["title"])]

    def _sort_key(item):
        pt = item.get("publish_time", "")
        if isinstance(pt, datetime):
            time_val = pt
        elif isinstance(pt, str) and pt:
            try:
                time_val = datetime.strptime(pt, "%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                try:
                    time_val = datetime.strptime(pt, "%Y-%m-%d")
                except (ValueError, TypeError):
                    time_val = datetime.min
        else:
            time_val = datetime.min
        # 个股定向的排在前面（0），全市场的排在后面（1）
        is_targeted = 0 if item.get("original_source") in ("em_notice", "em_search", "sina") else 1
        return (is_targeted, -time_val.timestamp())

    return sorted(unique, key=_sort_key)[:limit]


def _process_news(
    df, source: str, symbol: str = None, limit: int = 10, stock_name: str = None
) -> List[Dict[str, Any]]:
    items = []
    clean = (
        symbol.replace(".SH", "").replace(".SZ", "").replace(".BJ", "").zfill(6)
        if symbol else ""
    )
    for _, row in df.head(limit * 2).iterrows():
        content = str(row.get("content", ""))
        raw_title = row.get("title", "")
        # eastmoney 源有 title，sina 等源 title 为 None
        title = str(raw_title) if raw_title else content[:50].rstrip("。") + "..."
        item = {
            "title": title,
            "content": content,
            "summary": content[:200] + "..." if len(content) > 200 else content,
            "url": "",
            "source": SOURCE_NAMES.get(source, source),
            "publish_time": _parse_time(row.get("datetime", "")),
            "category": _classify(row.get("channels", ""), content),
            "sentiment": _sentiment(content, title),
            "importance": _importance(content, title),
            "keywords": _keywords(content, title),
            "data_source": "tushare",
            "original_source": source,
            # 无标的查询时保持 ""：news 域契约 symbol 缺失为 ""（不能是 NaN，
            # 否则 DataFrame 转换后 str(NaN) 得到 "nan" 污染主键与检索）
            "symbol": clean,
        }
        if not symbol or _is_relevant(item, symbol, stock_name):
            items.append(item)
    return items


def _parse_time(time_str) -> Optional[str]:
    """上游时间 → 统一的 ``YYYY-MM-DD HH:MM:SS`` 北京时间字符串。

    库内 news 域的 publish_time 契约是字符串；返回 naive datetime 会在
    入库时被 Mongo 按 UTC 解释（差 8 小时）。解析失败回退当前北京时间。
    """
    def _fmt(dt: datetime) -> str:
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    if not time_str:
        return _fmt(now_config_tz())
    text = str(time_str).strip()
    try:
        return _fmt(datetime.strptime(text, "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        pass
    try:
        # 纯日期 / cctv_news 的 YYYYMMDD
        return _fmt(datetime.strptime(text, "%Y%m%d"))
    except ValueError:
        pass
    try:
        return _fmt(datetime.strptime(text, "%Y-%m-%d"))
    except ValueError as e:
        logger.warning(f"新闻时间格式无法解析，回退当前时间: {time_str!r} ({e})")
        return _fmt(now_config_tz())


def _classify(channels: str, content: str) -> str:
    text = f"{channels} {content}".lower()
    for kw, cat in [("公告|业绩|财报", "company_announcement"), ("政策|监管|央行", "policy_news"),
                     ("行业|板块", "industry_news"), ("市场|指数|大盘", "market_news")]:
        if any(k in text for k in kw.split("|")):
            return cat
    return "other"


def _sentiment(content: str, title: str) -> str:
    text = f"{title} {content}"
    pos = sum(1 for k in ["利好", "上涨", "增长", "盈利", "突破"] if k in text)
    neg = sum(1 for k in ["利空", "下跌", "亏损", "风险", "暴跌"] if k in text)
    return "positive" if pos > neg else ("negative" if neg > pos else "neutral")


def _importance(content: str, title: str) -> str:
    text = f"{title} {content}"
    if any(k in text for k in ["业绩", "财报", "重大", "公告", "监管", "并购"]):
        return "high"
    if any(k in text for k in ["分析", "预测", "行业", "市场"]):
        return "medium"
    return "low"


def _keywords(content: str, title: str) -> List[str]:
    text = f"{title} {content}"
    pool = ["股票", "公司", "市场", "投资", "业绩", "财报", "政策", "行业", "分析", "预测"]
    return [k for k in pool if k in text][:5]


def _is_relevant(item: Dict, symbol: str, stock_name: str = None) -> bool:
    clean = symbol.replace(".SH", "").replace(".SZ", "").replace(".BJ", "").zfill(6)
    text = f"{item.get('content', '')} {item.get('title', '')}"
    if clean in text or symbol in text:
        return True
    # 使用调用方预获取的股票名称匹配（避免在事件循环线程中触发 run_async 死锁）
    if stock_name and stock_name in text:
        return True
    return False
