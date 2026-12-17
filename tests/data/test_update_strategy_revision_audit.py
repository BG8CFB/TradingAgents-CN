"""更正审计配置覆盖：历史/基本面/事件域默认开启，实时快照/流式新闻/重算派生域除外。"""

from app.data.config.update_strategy import is_revision_audit_enabled

CN_HISTORICAL_AUDITED = [
    "basic_info", "trade_calendar", "daily_quotes", "daily_indicators",
    "adj_factors", "index_quotes", "financial_data", "money_flow",
    "margin_trading", "dragon_tiger", "block_trade", "sector_quotes",
    "corporate_actions", "dividend", "shareholder", "research_reports",
    "announcements", "macro", "concepts", "trading_suspensions",
    "earnings_forecast",
]
CN_EXCLUDED = ["market_quotes", "news", "factor_scores"]


def test_historical_and_event_domains_enable_revision_audit():
    missing = [d for d in CN_HISTORICAL_AUDITED if not is_revision_audit_enabled("CN", d)]
    assert not missing, f"未开启更正审计的历史/事件域: {missing}"


def test_realtime_stream_and_derived_domains_exclude_revision_audit():
    enabled = [d for d in CN_EXCLUDED if is_revision_audit_enabled("CN", d)]
    assert not enabled, f"不应开启更正审计（高频观测/可重算派生）: {enabled}"


def test_hk_us_historical_domains_enable_revision_audit():
    for market in ("HK", "US"):
        for domain in ("basic_info", "trade_calendar", "daily_quotes",
                       "daily_indicators", "adj_factors", "financial_data"):
            assert is_revision_audit_enabled(market, domain), f"{market}/{domain} 未开启更正审计"
