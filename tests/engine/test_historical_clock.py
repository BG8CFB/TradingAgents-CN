"""历史分析时钟隔离测试：系统提示、自动日期窗口与新闻格式化不引入当前时间。"""

from datetime import timedelta

from app.engine.tools.datasources.news import (
    _filter_news_asof,
    _format_news_list,
    get_stock_news,
)
from app.engine.tools.datasources.registry import DatasourceSpec
from app.engine.orchestrator.agents import _build_context_prefix, _resolve_inject_args
from app.utils.time_utils import now_utc

AS_OF = "2024-06-10"


def _date_window_spec() -> DatasourceSpec:
    return DatasourceSpec(
        tool_id="historical_clock_window",
        display_name="日期窗口",
        domains=["news"],
        markets=["CN"],
        fn=get_stock_news,
        inject_args={"start_date": "start_date_7d"},
        description="测试用真实规格声明",
    )


def test_start_date_derives_from_explicit_trade_date():
    args = _resolve_inject_args(_date_window_spec(), {"ticker": "600000", "trade_date": AS_OF})
    assert args["start_date"] == "2024-06-03"


def test_start_date_keeps_current_clock_without_trade_date():
    before = (now_utc() - timedelta(days=7)).strftime("%Y-%m-%d")
    args = _resolve_inject_args(_date_window_spec(), {"ticker": "600000"})
    after = (now_utc() - timedelta(days=7)).strftime("%Y-%m-%d")
    assert args["start_date"] in {before, after}


def test_explicit_trade_date_prompt_hides_current_time():
    prefix = _build_context_prefix("600000", "浦发银行", AS_OF)
    assert f"分析日期：{AS_OF}" in prefix
    assert "可用信息不得超过该日" in prefix
    assert "当前时间" not in prefix
    assert now_utc().strftime("%Y-%m-%d") not in prefix


def test_missing_trade_date_prompt_keeps_current_time():
    before = now_utc().strftime("%Y-%m-%d")
    prefix = _build_context_prefix("600000", "浦发银行", "")
    after = now_utc().strftime("%Y-%m-%d")
    assert "当前时间：" in prefix
    assert before in prefix or after in prefix
    assert "不得超过该日" not in prefix


def test_format_news_uses_baseline_day_and_marks_missing_time_unknown():
    news = [
        {
            "title": "基准日前旧闻",
            "content": "old",
            "source": "db (DB)",
            "publish_time": "2024-06-09 08:00:00",
        },
        {
            "title": "缺时间新闻",
            "content": "unknown",
            "source": "db (DB)",
        },
    ]
    text = _format_news_list(news, "数据库缓存", AS_OF)
    assert f"查询时间: {AS_OF}" in text
    assert "**时间**: 未知" in text
    assert now_utc().strftime("%Y-%m-%d") not in text


def test_format_news_without_baseline_keeps_current_query_time():
    before = now_utc().strftime("%Y-%m-%d")
    text = _format_news_list([{"title": "新闻", "content": "c", "source": "db (DB)"}])
    after = now_utc().strftime("%Y-%m-%d")
    assert f"查询时间: {before}" in text or f"查询时间: {after}" in text
    assert "**时间**: 未知" not in text


def test_asof_filter_keeps_missing_publish_time_and_drops_future():
    items = [
        {"title": "无时间"},
        {"title": "未来", "publish_time": "2024-06-11 09:00:00"},
        {"title": "旧闻", "publish_time": "2024-06-09 09:00:00"},
    ]
    titles = [item["title"] for item in _filter_news_asof(items, AS_OF)]
    assert titles == ["无时间", "旧闻"]
