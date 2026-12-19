"""工具层防前视（as-of）隔离测试。

真实 I/O：连 Docker 的真实 MongoDB（独立测试库），经生产同款
「asyncio.to_thread + run_async 桥」调用同步数据源工具。每个用例在测试库
种入「基准日前可见」与「基准日之后」的记录，断言历史基准日调用只返回
基准日前可见数据（财务按公告日、资金流/两融/大宗按 trade_date、新闻按
publish_time、指数按基准日或之前最近交易日且不走实时板块）。

涉及测试的股票代码统一用 9003xx 段，测试前后清理，避免与其它用例互相污染。
"""

import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.data.storage.mongo.collections import get_collection_name

AS_OF = "2026-01-15"
SYMS = ["900301", "900302", "900303", "900304", "900305"]
INDEX_SYMS = ["000001.SH", "399001.SZ", "399006.SZ", "000001", "399001", "399006"]
SECTOR_CODES = ["BKS901", "BKS902", "BKS903", "BKS904", "BKS905"]
_SEED_DOMAINS = (
    "financial_data", "money_flow", "margin_trading", "block_trade",
    "dragon_tiger", "news", "index_quotes", "market_quotes", "daily_quotes",
    "sector_quotes",
)


@pytest.fixture
async def tool_db(mongodb_available):
    """真实 MongoDB（独立测试库）+ 主循环注册，复现分析流水线的取数链路。"""
    from app.core.async_utils import set_main_loop
    from app.core.database import close_database, init_database
    from app.data.storage.mongo.client import get_motor_db, reset_client

    reset_client()
    await init_database()
    set_main_loop(asyncio.get_running_loop())
    db = get_motor_db()

    async def _cleanup():
        for domain in _SEED_DOMAINS:
            for market in ("CN", "HK", "US"):
                await db[get_collection_name(domain, market)].delete_many(
                    {"symbol": {"$in": SYMS + INDEX_SYMS + SECTOR_CODES}}
                )

    await _cleanup()
    try:
        yield db
    finally:
        await _cleanup()
        set_main_loop(None)
        await close_database()
        reset_client()


def _parse(out: str) -> dict:
    parsed = json.loads(out)
    assert isinstance(parsed, dict) and "status" in parsed, out[:300]
    return parsed


# ============================================================
# 注册表：分析基准日注入
# ============================================================


@pytest.mark.asyncio
async def test_evidence_identifies_only_the_injected_historical_daily_quotes(tool_db):
    """调用真实注册的日线工具，引用与摘要都不能看到截止日后的价格。"""
    from app.data.core.interface import database_reads_only
    from app.engine.orchestrator.agents import build_tool_data
    from app.engine.tools.datasources.registry import get_spec_by_id

    symbol = SYMS[0]
    coll = tool_db[get_collection_name("daily_quotes", "CN")]
    await coll.insert_many([
        {"symbol": symbol, "trade_date": day, "close": close, "data_source": "fixture"}
        for day, close in [(AS_OF, 18.36), ("2026-01-16", 93.48)]
    ])
    spec = get_spec_by_id("daily_quotes")
    assert spec is not None
    evidence = []
    with database_reads_only():
        content = await build_tool_data(
            "市场分析", [spec], [], {"ticker": symbol, "trade_date": AS_OF}, evidence=evidence
        )
    assert len(evidence) == 1
    entry = evidence[0]
    assert entry["as_of"] == AS_OF and entry["symbol"] == symbol
    assert f"[{entry['ref']}]" in content
    assert "18.36" in entry["excerpt"] and "18.36" in content
    assert "93.48" not in content and "93.48" not in entry["excerpt"]
    assert "2026-01-16" not in content and "2026-01-16" not in entry["excerpt"]


@pytest.mark.asyncio
async def test_build_tool_data_injects_numbered_daily_stats(tool_db):
    """历史任务使用真实日线工具，从同一证据为分析师生成复核表。"""
    from datetime import date, timedelta

    from app.data.core.interface import database_reads_only
    from app.engine.orchestrator.agents import build_tool_data
    from app.engine.tools.datasources.registry import get_spec_by_id

    symbol = SYMS[0]
    as_of = "2024-03-05"
    await tool_db[get_collection_name("daily_quotes", "CN")].insert_many([
        {
            "symbol": symbol, "period": "daily", "data_source": "fixture",
            "trade_date": (date(2024, 1, 1) + timedelta(days=idx)).isoformat(),
            "close": idx + 1.0, "volume": (idx + 1) * 100.0,
        }
        for idx in range(66)
    ])
    evidence = []
    with database_reads_only():
        content = await build_tool_data(
            "市场分析", [get_spec_by_id("daily_quotes")], [],
            {"ticker": symbol, "trade_date": as_of}, evidence=evidence,
        )
    assert len(evidence) == 1
    entry = evidence[0]
    assert [s["days"] for s in entry["daily_stats"]] == [3, 5, 10, 20, 60]
    assert "【日线量价复核表】" in content
    assert "2024-03-06" not in content
    ref = entry["ref"]
    assert f"| 1 | [{ref}] | 3日 | 2024-03-03~2024-03-05 | 64.0000 | 6400.0000 | 6500.0000 | 1.0156 |" in content
    assert f"| 5 | [{ref}] | 60日 | 2024-01-06~2024-03-05 | 35.5000 | 3550.0000 | 6500.0000 | 1.8310 |" in content
    assert "非分时量比" in content and "禁止凭空归因" in content
    assert "2024-03-02 @ 62.0000" in content and "+4.8387%" in content
    assert "2024-01-05 @ 5.0000" in content and "+1200.0000%" in content


def test_registry_injects_analysis_date_into_guarded_tools():
    from app.engine.orchestrator.agents import _resolve_inject_args
    from app.engine.tools.datasources.registry import get_spec_by_id

    for tool_id in ("financial_data", "money_flow", "margin_trade", "block_trade"):
        spec = get_spec_by_id(tool_id)
        assert spec is not None, tool_id
        assert spec.inject_args.get("current_date") == "trade_date", tool_id
        args = _resolve_inject_args(spec, {"ticker": "000001", "trade_date": AS_OF})
        assert args["current_date"] == AS_OF, tool_id


# ============================================================
# 财务：按公告日过滤 + 输出数据截止时间
# ============================================================


async def _seed_financial(db, symbol):
    await db[get_collection_name("financial_data", "CN")].insert_many([
        {"symbol": symbol, "report_period": "2025-02-28", "statement_type": "indicator",
         "announce_date": "2025-03-20", "revenue": 100.0, "roe": 5.0, "data_source": "test"},
        {"symbol": symbol, "report_period": "2025-06-30", "statement_type": "indicator",
         "announce_date": "2025-08-20", "revenue": 200.0, "roe": 6.0, "data_source": "test"},
        # 未来披露
        {"symbol": symbol, "report_period": "2025-09-30", "statement_type": "indicator",
         "announce_date": "2026-03-01", "revenue": 300.0, "roe": 7.0, "data_source": "test"},
        # 缺公告日
        {"symbol": symbol, "report_period": "2025-12-31", "statement_type": "indicator",
         "revenue": 400.0, "roe": 8.0, "data_source": "test"},
    ])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_company_performance_filters_by_announce_date(tool_db):
    from app.engine.tools.datasources.fundamentals import get_company_performance_unified

    await _seed_financial(tool_db, "900301")

    out = await asyncio.to_thread(
        get_company_performance_unified, "900301.SZ", "indicators", current_date=AS_OF,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    data = parsed["data"]
    assert "2025-02-28" in data and "2025-06-30" in data
    assert "2025-09-30" not in data
    assert "2025-12-31" not in data
    assert "数据截止" in data

    # 未来日期（end_date 晚于基准日）同样被截断
    out2 = await asyncio.to_thread(
        get_company_performance_unified, "900301.SZ", "indicators",
        start_date="20250101", end_date="20260301", current_date=AS_OF,
    )
    data2 = _parse(out2)["data"]
    assert "2025-09-30" not in data2
    assert "2025-12-31" not in data2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stock_fundamentals_filters_and_reports_cutoff(tool_db):
    from app.engine.tools.datasources.fundamentals import get_stock_fundamentals

    await _seed_financial(tool_db, "900301")

    out = await asyncio.to_thread(get_stock_fundamentals, "900301.SZ", AS_OF)
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    data = parsed["data"]
    assert "2025-06-30" in data
    assert "2025-09-30" not in data
    assert "2025-12-31" not in data
    assert "数据截止" in data
    assert "2025-08-20" in data


# ============================================================
# 资金流 / 两融 / 大宗交易：基准日作为窗口上界
# ============================================================


@pytest.mark.integration
@pytest.mark.asyncio
async def test_money_flow_excludes_future_rows(tool_db):
    from app.engine.tools.datasources.capital_flow import get_money_flow

    await tool_db[get_collection_name("money_flow", "CN")].insert_many([
        {"symbol": "900302", "trade_date": "2026-01-05", "main_net_inflow": 111.0,
         "data_source": "test"},
        {"symbol": "900302", "trade_date": "2026-02-10", "main_net_inflow": 999.0,
         "data_source": "test"},
    ])

    out = await asyncio.to_thread(
        get_money_flow, symbol="900302", current_date=AS_OF,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert "2026-01-05" in parsed["data"]
    assert "2026-02-10" not in parsed["data"]

    out2 = await asyncio.to_thread(
        get_money_flow, symbol="900302", end_date="20260301", current_date=AS_OF,
    )
    assert "2026-02-10" not in _parse(out2)["data"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_margin_trade_excludes_future_rows(tool_db):
    from app.engine.tools.datasources.capital_flow import get_margin_trade

    await tool_db[get_collection_name("margin_trading", "CN")].insert_many([
        {"symbol": "900303", "trade_date": "2026-01-08", "margin_balance": 1000.0,
         "data_source": "test"},
        {"symbol": "900303", "trade_date": "2026-02-05", "margin_balance": 2000.0,
         "data_source": "test"},
    ])

    out = await asyncio.to_thread(
        get_margin_trade, data_type="margin", symbol="900303", current_date=AS_OF,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert "2026-01-08" in parsed["data"]
    assert "2026-02-05" not in parsed["data"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_block_trade_excludes_future_rows(tool_db):
    from app.engine.tools.datasources.china_market import get_block_trade

    await tool_db[get_collection_name("block_trade", "CN")].insert_many([
        {"symbol": "900304", "trade_date": "2026-01-08", "price": 10.0,
         "volume": 100.0, "data_source": "test"},
        {"symbol": "900304", "trade_date": "2026-02-05", "price": 99.0,
         "volume": 900.0, "data_source": "test"},
    ])

    # 个股路径
    out = await asyncio.to_thread(
        get_block_trade, symbol="900304", current_date=AS_OF,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert "2026-01-08" in parsed["data"]
    assert "2026-02-05" not in parsed["data"]

    # 全市场路径：end_date 晚于基准日被截断
    out2 = await asyncio.to_thread(
        get_block_trade, start_date="20260101", end_date="20260301", current_date=AS_OF,
    )
    data2 = _parse(out2)["data"]
    assert "2026-01-08" in data2
    assert "2026-02-05" not in data2


# ============================================================
# 新闻 / 情绪：基准日后的新闻不可见，且不占用返回条数
# ============================================================


async def _seed_news(db, symbol):
    docs = [
        {"symbol": symbol, "title": "旧闻", "content": "old", "sentiment": "positive",
         "publish_time": "2026-01-10 09:00:00", "data_source": "test",
         "content_hash": f"{symbol}-old"},
    ]
    for i in range(3):
        docs.append({
            "symbol": symbol, "title": f"未来新闻{i}", "content": "future",
            "sentiment": "negative", "publish_time": f"2026-02-{10 + i:02d} 09:00:00",
            "data_source": "test", "content_hash": f"{symbol}-future-{i}",
        })
    await db[get_collection_name("news", "CN")].insert_many(docs)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sentiment_uses_as_of_filtered_news(tool_db):
    from app.engine.tools.datasources.sentiment import get_stock_sentiment

    await _seed_news(tool_db, "900305")

    out = await asyncio.to_thread(get_stock_sentiment, "900305.SZ", AS_OF)
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert "正面: 1 条" in parsed["data"]
    assert "负面: 0 条" in parsed["data"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_news_tool_filters_before_limit(tool_db):
    from app.engine.tools.datasources.news import get_stock_news

    await _seed_news(tool_db, "900305")

    out = await asyncio.to_thread(
        get_stock_news, "900305.SZ", 1, AS_OF,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert "旧闻" in parsed["data"]
    assert "未来新闻" not in parsed["data"]


# ============================================================
# 市场概览：历史基准日不走实时最新
# ============================================================


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_uses_historical_index_and_skips_realtime_sectors(tool_db):
    from app.engine.tools.datasources.china_market import get_china_market_overview

    idx = tool_db[get_collection_name("index_quotes", "CN")]
    await idx.insert_many([
        {"symbol": "000001.SH", "trade_date": "2026-01-05", "close": 3000.0,
         "data_source": "test"},
        {"symbol": "000001.SH", "trade_date": "2026-03-10", "close": 9999.0,
         "data_source": "test"},
        {"symbol": "399001.SZ", "trade_date": "2026-01-05", "close": 10000.0,
         "data_source": "test"},
        {"symbol": "399001.SZ", "trade_date": "2026-03-10", "close": 8888.0,
         "data_source": "test"},
        {"symbol": "399006.SZ", "trade_date": "2026-01-05", "close": 2001.0,
         "data_source": "test"},
    ])
    snap = tool_db[get_collection_name("market_quotes", "CN")]
    await snap.insert_many([
        # 个股 000001（平安银行）快照 <= 基准日：绝不能被当作上证指数兜底
        {"symbol": "000001", "trade_date": "2026-01-10", "last_price": 11.85,
         "data_source": "test"},
        {"symbol": "399006", "trade_date": "2026-01-10", "last_price": 2222.0,
         "data_source": "test"},
    ])

    out = await asyncio.to_thread(
        get_china_market_overview, "2026-01-15", True, True,
    )
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    data = parsed["data"]
    assert "3000.0" in data and "10000.0" in data and "2001.0" in data
    assert "9999" not in data and "8888" not in data
    assert "11.85" not in data and "2222" not in data
    assert "未使用实时板块行情" in data


# ============================================================
# 板块行情：标准域 sector_quotes 的历史基准日隔离与当日读取
# ============================================================


def _sector_doc(code, trade_date, name, pct_chg, amount=None, sector_type="industry"):
    doc = {
        "symbol": code, "market": "CN", "data_source": "test",
        "sector_code": code, "sector_name": name, "sector_type": sector_type,
        "trade_date": trade_date, "pct_chg": pct_chg, "latest_price": 1000.0,
    }
    if amount is not None:
        doc["amount"] = amount
    return doc


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_historical_sectors_reads_as_of_only(tool_db):
    from app.engine.tools.datasources.china_market import get_china_market_overview

    await tool_db[get_collection_name("sector_quotes", "CN")].insert_many([
        _sector_doc("BKS901", "2026-01-15", "历史领涨行业", 3.21, 1230000000.0),
        _sector_doc("BKS902", "2026-01-15", "历史领跌概念", -1.23, 0.0, "concept"),
        _sector_doc("BKS903", "2026-02-10", "未来板块", 9.99),
    ])

    out = await asyncio.to_thread(get_china_market_overview, AS_OF, False, True)
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    data = parsed["data"]
    assert "## 板块表现" in data
    assert "### 涨幅前5" in data and "### 跌幅前5" in data
    assert "历史领涨行业" in data and "3.21" in data
    assert "历史领跌概念" in data and "-1.23" in data
    assert "成交额 12.30 亿元" in data
    assert "成交额 0.00 亿元" in data  # 0 值保真
    assert "未来板块" not in data and "9.99" not in data
    assert "数据日期: 2026-01-15" in data


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_historical_sectors_uses_latest_le_date(tool_db):
    from app.engine.tools.datasources.china_market import get_china_market_overview

    await tool_db[get_collection_name("sector_quotes", "CN")].insert_many([
        _sector_doc("BKS904", "2026-01-14", "前日板块", 1.11),
        _sector_doc("BKS905", "2026-01-16", "次日板块", 2.22),
    ])

    out = await asyncio.to_thread(get_china_market_overview, AS_OF, False, True)
    data = _parse(out)["data"]
    assert "前日板块" in data and "1.11" in data
    assert "数据日期: 2026-01-14" in data
    assert "次日板块" not in data and "2.22" not in data


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_current_sectors_reads_db_without_refresh(tool_db):
    from app.engine.tools.datasources.china_market import get_china_market_overview

    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    await tool_db[get_collection_name("sector_quotes", "CN")].insert_many([
        _sector_doc("BKS903", today, "今日领涨行业", 5.55, 500000000.0),
    ])

    out = await asyncio.to_thread(get_china_market_overview, today, False, True)
    data = _parse(out)["data"]
    assert "今日领涨行业" in data and "5.55" in data
    assert "成交额 5.00 亿元" in data
    assert f"数据日期: {today}" in data
    assert "未使用实时板块行情" not in data


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_current_degrades_to_db_when_refresh_skipped(tool_db):
    """当日无数据且刷新被冷却跳过：不联网、降级展示库内最近交易日数据并给出说明。"""
    from app.data.core.refresh_service import _cooldown_cache
    from app.engine.tools.datasources.china_market import get_china_market_overview

    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    await tool_db[get_collection_name("sector_quotes", "CN")].insert_one(
        _sector_doc("BKS904", "2026-01-14", "库内旧快照板块", 1.11)
    )
    cooldown_key = "cooldown:CN:__all__:sector_quotes"
    _cooldown_cache.clear()
    _cooldown_cache.set(cooldown_key, True, ttl=300)
    try:
        out = await asyncio.to_thread(get_china_market_overview, today, False, True)
    finally:
        _cooldown_cache.clear()
    data = _parse(out)["data"]
    assert "库内旧快照板块" in data and "1.11" in data
    assert "当日板块行情暂未入库，以下为库内最近交易日数据" in data
    assert "数据日期: 2026-01-14" in data


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_overview_snapshot_filters_invalid_and_future_rows(tool_db):
    from app.engine.tools.datasources.china_market import get_china_market_overview

    idx = tool_db[get_collection_name("index_quotes", "CN")]
    await idx.insert_many([
        {"symbol": "000001.SH", "trade_date": "2026-01-05", "close": 3000.0,
         "data_source": "test-source_1"},
        {"symbol": "000001.SH", "trade_date": "2026-03-10", "close": 9999.0,
         "data_source": "test"},
        {"symbol": "399001.SZ", "trade_date": "2026-01-04", "close": 10000.0,
         "data_source": "test"},
        {"symbol": "399001.SZ", "trade_date": "2026-01-10", "close": 0.0,
         "data_source": "test"},
        {"symbol": "399006.SZ", "trade_date": "2026-01-05", "close": 2001.0,
         "data_source": "bad source"},
    ])
    await tool_db[get_collection_name("market_quotes", "CN")].insert_one(
        {"symbol": "000001", "trade_date": "2026-01-10", "last_price": 11.85,
         "data_source": "test"}
    )

    out = await asyncio.to_thread(get_china_market_overview, AS_OF, True, False)
    parsed = _parse(out)
    assert parsed["status"] == "success", parsed
    assert parsed["index_snapshot"] == [
        {"symbol": "000001.SH", "trade_date": "2026-01-05", "close": 3000.0,
         "data_source": "test-source_1"},
        {"symbol": "399001.SZ", "trade_date": "2026-01-04", "close": 10000.0,
         "data_source": "test"},
    ]
    data = parsed["data"]
    assert "2026-01-05" in data and "2026-01-04" in data
    assert "9999" not in data and "2001.0" not in data and "11.85" not in data

    empty = await asyncio.to_thread(get_china_market_overview, "2024-01-01", True, False)
    empty_parsed = _parse(empty)
    assert empty_parsed["status"] == "success"
    assert "index_snapshot" not in empty_parsed


@pytest.mark.integration
@pytest.mark.asyncio
async def test_china_market_evidence_uses_only_stable_index_snapshot(tool_db):
    from app.data.core.interface import database_reads_only
    from app.engine.orchestrator.agents import build_tool_data
    from app.engine.tools.datasources.registry import get_spec_by_id

    idx = tool_db[get_collection_name("index_quotes", "CN")]
    await idx.insert_many([
        {"symbol": "000001.SH", "trade_date": "2026-01-05", "close": 3000.0,
         "data_source": "test"},
        {"symbol": "399006.SZ", "trade_date": "2026-01-05", "close": 2458.562,
         "data_source": "test"},
    ])
    spec = get_spec_by_id("china_market")
    assert spec is not None
    assert spec.domains == ["index_quotes", "sector_quotes"]

    first, second = [], []
    with database_reads_only():
        content_a = await build_tool_data(
            "市场分析", [spec], [], {"ticker": SYMS[0], "trade_date": AS_OF}, evidence=first,
        )
        content_b = await build_tool_data(
            "市场分析", [spec], [], {"ticker": SYMS[1], "trade_date": AS_OF}, evidence=second,
        )
    assert len(first) == 1 and len(second) == 1
    entry_a, entry_b = first[0], second[0]
    assert entry_a["label"] == "市场概览·指数行情"
    assert entry_a["sha256"] == entry_b["sha256"]
    assert "| symbol | trade_date | close | data_source |" in entry_a["excerpt"]
    assert "2458.562" in entry_a["excerpt"]
    assert "执行时间" not in entry_a["excerpt"]
    assert "中国A股市场概览" in content_a
    assert f"[{entry_a['ref']}]" in content_a and f"[{entry_b['ref']}]" in content_b
