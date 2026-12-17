"""数据层 MCP 查询服务契约测试（真实 MongoDB 测试库，无 mock）。

验证：
1. MCP 工具注册齐全（list_data_domains / query_data）。
2. 模块只依赖 DataInterface，不 import 数据源 SDK 或数据层内部实现。
3. query_data 走标准数据层读取契约：as_of 过滤、limit 截断、结果字段完整。
"""

import ast
from pathlib import Path

import pytest

from app.llm.mcp.data_server import create_server, list_data_domains, query_data

pytestmark = pytest.mark.requires_db

_SERVER_FILE = (
    Path(__file__).parent.parent.parent / "app" / "llm" / "mcp" / "data_server.py"
)
_FORBIDDEN_PREFIXES = (
    "app.data.sources",
    "app.data.processor",
    "app.data.storage",
    "app.data.core.reader",
)
_FORBIDDEN_SDKS = {"akshare", "tushare", "baostock", "yfinance", "finnhub", "alpha_vantage"}


def _imported_modules(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tops, froms = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                tops.add(alias.name.split(".")[0])
                froms.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            tops.add(node.module.split(".")[0])
            froms.append(node.module)
    return tops, froms


def test_mcp_data_server_only_depends_on_data_interface():
    tops, froms = _imported_modules(_SERVER_FILE)
    assert not (tops & _FORBIDDEN_SDKS)
    for mod in froms:
        assert not mod.startswith(_FORBIDDEN_PREFIXES), f"越层 import: {mod}"


@pytest.mark.asyncio
async def test_mcp_server_registers_data_query_tools():
    tools = await create_server().list_tools()
    names = {t.name for t in tools}
    assert {"list_data_domains", "query_data"} <= names


@pytest.mark.asyncio
async def test_list_data_domains_returns_capability_domains():
    out = await list_data_domains("cn")
    assert out["market"] == "CN"
    assert "daily_quotes" in out["domains"]
    assert "financial_data" in out["domains"]


@pytest.mark.asyncio
async def test_query_data_reads_standard_store_with_as_of_and_limit(real_mongo_db):
    from app.data.storage.mongo.collections import get_collection_name

    coll = real_mongo_db[get_collection_name("daily_quotes", "CN")]
    symbol = "999901"
    docs = [
        {
            "symbol": symbol,
            "market": "CN",
            "data_source": "test",
            "trade_date": "2026-12-03",
            "open": 10.0,
            "high": 10.5,
            "low": 9.8,
            "close": 10.2,
            "pre_close": 10.0,
            "change": 0.2,
            "pct_chg": 2.0,
            "volume": 1000.0,
            "amount": 10200.0,
        },
        {
            "symbol": symbol,
            "market": "CN",
            "data_source": "test",
            "trade_date": "2026-12-10",
            "open": 10.2,
            "high": 10.8,
            "low": 10.1,
            "close": 10.6,
            "pre_close": 10.2,
            "change": 0.4,
            "pct_chg": 3.92,
            "volume": 1200.0,
            "amount": 12720.0,
        },
    ]
    await coll.insert_many([dict(d) for d in docs])
    try:
        full = await query_data(
            market="CN", domain="daily_quotes", symbol=symbol,
            start_date="2026-12-01", end_date="2026-12-31",
        )
        assert full["domain"] == "daily_quotes"
        assert full["symbol"] == symbol
        assert [row["trade_date"] for row in full["data"]] == ["2026-12-03", "2026-12-10"]
        assert full["returned"] == 2 and full["truncated"] is False
        assert full["data_cutoff"] == "2026-12-10"

        as_of = await query_data(
            market="CN", domain="daily_quotes", symbol=symbol,
            start_date="2026-12-01", end_date="2026-12-31", as_of="2026-12-05",
        )
        assert [row["trade_date"] for row in as_of["data"]] == ["2026-12-03"]
        assert as_of["as_of"] == "2026-12-05"

        limited = await query_data(
            market="CN", domain="daily_quotes", symbol=symbol, limit=1,
        )
        assert len(limited["data"]) == 1
        assert limited["returned"] == 1
        assert limited["truncated"] is True
    finally:
        await coll.delete_many({"symbol": symbol})
