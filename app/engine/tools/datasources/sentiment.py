"""
情绪分析工具 - 股票市场情绪分析数据
"""

import logging
from typing import Callable

from app.utils.time_utils import now_utc
from app.engine.tools.common.tool_result import success_result, error_result, format_tool_result, ErrorCodes
from app.engine.tools.common.date_window import normalize_day
from app.core.async_utils import run_async

logger = logging.getLogger(__name__)

# 情绪统计口径。评分 =（正面 − 负面）/ 总数，取值 −1 ~ 1。
_NEWS_SAMPLE_SIZE = 20  # 参与统计的最近新闻条数
_BULLISH_SCORE_THRESHOLD = 0.2  # 评分高于此值判「乐观」
_BEARISH_SCORE_THRESHOLD = -0.2  # 评分低于此值判「悲观」
_HIGH_CONFIDENCE_MIN_SAMPLES = 10  # 样本数超过此值才标「置信度: 高」


def _render_news_sentiment(symbol: str, current_date: str, market_name: str, fetch: Callable[[], list]) -> str:
    """渲染 A 股 / 港股的新闻情绪段（统计新闻 sentiment 标签的分布，不做实时 NLP）。

    三种结果互斥，同一段里不会既写失败又写无记录：

    - 取到新闻：情绪统计段；
    - 空列表：「无记录」段（该股无新闻，正常状态）；
    - ``fetch`` 抛异常：「获取失败」段并带原因。故障不降格成「无记录」，
      否则模型会把接口故障写成「没有新闻」的事实性结论。

    Args:
        symbol: 股票代码
        current_date: 当前日期，格式 YYYY-MM-DD
        market_name: 市场名称，写进段首
        fetch: 取新闻列表的零参函数，每条新闻带 ``sentiment`` 标签
            （positive / negative，其余按中性计）

    Returns:
        段落的 Markdown 文本
    """
    try:
        news_list = fetch()
    except Exception as e:
        logger.warning(f"[新闻情绪统计] {symbol} 新闻数据获取失败: {e}", exc_info=True)
        return f"## 新闻舆情情绪\n获取失败: {e}"

    if not news_list:
        return "## 新闻舆情情绪\n无记录：该股无新闻数据，无法统计情绪（无新闻属正常状态，非接口故障）"

    positive = 0
    negative = 0
    neutral = 0

    for news in news_list:
        s = news.get("sentiment", "neutral")
        if s == "positive":
            positive += 1
        elif s == "negative":
            negative += 1
        else:
            neutral += 1

    total = positive + negative + neutral
    score = (positive - negative) / total if total > 0 else 0
    mood = "乐观" if score > _BULLISH_SCORE_THRESHOLD else "悲观" if score < _BEARISH_SCORE_THRESHOLD else "中性"
    confidence = "高" if total > _HIGH_CONFIDENCE_MIN_SAMPLES else "低"

    return f"""## 中文市场情绪分析

**股票**: {symbol} ({market_name})
**分析日期**: {current_date}
**分析周期**: 近期新闻

📊 综合情绪评估:
市场情绪: {mood} (评分: {score:.2f}, 置信度: {confidence})

📰 财经新闻情绪:
- 情绪评分: {score:.2f}
- 正面: {positive} 条
- 负面: {negative} 条
- 中性: {neutral} 条
- 数据来源: {news_list[0].get("source", "Unknown")} 等

"""


def get_stock_sentiment(
    symbol: str,
    current_date: str,
) -> str:
    """
    获取股票新闻情绪统计。

    统计近期新闻的情感标签分布（正面/负面/中性），计算情绪评分。
    注意：此工具基于新闻数据中已有的 sentiment 字段进行统计，不执行实时NLP分析。

    读取失败不抛到顶层：段内写「获取失败: 原因」，顶层 status 保持 success
    （组合视图口径，以段内文案为准）；预加载分类遇到全段失败会按 error 记。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"AAPL"(美股)、"00700.HK"(港股)
        current_date: 当前日期，格式 YYYY-MM-DD

    Returns:
        JSON 格式的 ToolResult
    """
    logger.info(f"[新闻情绪统计] 分析股票: {symbol}")
    start_time = now_utc()

    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)
        is_china = market_info["is_china"]
        is_hk = market_info["is_hk"]
        market_info["is_us"]

        result_data = []

        if is_china or is_hk:
            from app.engine.tools.datasources.news import _fetch_news_data, _filter_news_asof

            as_of = normalize_day(current_date)
            result_data.append(
                _render_news_sentiment(
                    symbol,
                    current_date,
                    market_info["market_name"],
                    lambda: _filter_news_asof(
                        _fetch_news_data(symbol, _NEWS_SAMPLE_SIZE, as_of), as_of,
                    ),
                )
            )

        else:
            try:
                from app.data.core.interface import DataInterface
                from app.engine.tools.datasources.news import _filter_news_asof

                as_of = normalize_day(current_date)
                _di = DataInterface.get_instance()
                _r = run_async(
                    _di.read("US", "news", symbol=symbol.upper(), as_of=as_of)
                )
                reddit_info = _r.get("data")
                if isinstance(reddit_info, list):
                    reddit_info = _filter_news_asof(
                        [
                            {**d, "publish_time": d.get("publish_time", d.get("published_time"))}
                            for d in reddit_info
                            if isinstance(d, dict)
                        ],
                        as_of or "",
                    )
                if reddit_info:
                    result_data.append(f"## 美股新闻舆情\n{reddit_info}")
                else:
                    result_data.append("## 市场情绪分析\n无记录：该股无美股新闻数据")
            except Exception as e:
                logger.warning(f"获取美股新闻数据失败: {e}", exc_info=True)
                result_data.append(f"## 市场情绪分析\n获取失败: {e}")

        execution_time = (now_utc() - start_time).total_seconds()

        combined_result = f"""# {symbol} 市场情绪分析

**股票类型**: {market_info["market_name"]}
**分析日期**: {current_date}
**执行时间**: {execution_time:.2f}秒

{chr(10).join(result_data)}

---
*数据来源: 新闻舆情数据（基于新闻 sentiment 标签统计，非实时 NLP 分析）*
"""
        return format_tool_result(success_result(combined_result))

    except Exception as e:
        logger.error(f"get_stock_sentiment failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))
