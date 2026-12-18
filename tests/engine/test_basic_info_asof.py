"""basic_info 历史时点（as_of）工具链集成测试。

真实 I/O：连接容器内真实 MongoDB，经生产同款「to_thread + run_async 桥」
调用公司名解析与基本面工具。每个用例使用随机 symbol，只清理本用例插入的行。
"""

import ast
import asyncio
import json
import uuid
from pathlib import Path

import pytest

from app.data.storage.mongo.collections import get_collection_name

AS_OF = "2026-01-15"


@pytest.fixture
async def tool_db(mongodb_available):
    """真实 MongoDB + 主循环注册，复现分析流水线的跨线程取数链路。"""
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.core.database import close_database, init_database
    from app.data.storage.mongo.client import get_motor_db, reset_client

    reset_client()
    await init_database()
    old_loop = get_main_loop()
    set_main_loop(asyncio.get_running_loop())
    db = get_motor_db()
    try:
        yield db
    finally:
        set_main_loop(old_loop)
        await close_database()
        reset_client()


def _cn_symbols(count: int) -> list:
    """生成互不相同且不与真实标的冲突的 6 位 A 股代码。"""
    base = int(uuid.uuid4().hex[:6], 16) % 90000 + 10000
    return [f"9{(base + i) % 100000:05d}" for i in range(count)]


def _hk_symbol() -> str:
    """生成 5 位港股代码（工具调用时带 .HK 后缀）。"""
    return f"{int(uuid.uuid4().hex[:4], 16) % 100000:05d}"


def _cn_doc(symbol: str, name: str, updated_at: str, **extra) -> dict:
    doc = {
        "symbol": symbol,
        "market": "CN",
        "exchange": "SZ",
        "list_date": "2020-01-01",
        "name": name,
        "industry": f"行业-{name}",
        "pe_ttm": 12.5,
        "total_mv": 100000000.0,
        "list_status": "L",
        "updated_at": updated_at,
        "data_source": "test",
    }
    doc.update(extra)
    return doc


def _parse(out: str) -> dict:
    parsed = json.loads(out)
    assert isinstance(parsed, dict) and "status" in parsed, out[:300]
    return parsed


def test_registry_basic_info_injects_trade_date():
    from app.engine.orchestrator.agents import _resolve_inject_args
    from app.engine.tools.datasources.registry import get_spec_by_id

    spec = get_spec_by_id("basic_info")
    assert spec is not None
    assert spec.inject_args.get("current_date") == "trade_date"
    args = _resolve_inject_args(spec, {"ticker": "900321", "trade_date": AS_OF})
    assert args == {"symbol": "900321", "current_date": AS_OF}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_resolve_company_uses_trade_date_as_of(tool_db):
    from app.engine.orchestrator.agents import _resolve_company

    coll = tool_db[get_collection_name("basic_info", "CN")]
    future_sym, allowed_sym, future_listed_sym, unknown_sym = _cn_symbols(4)
    inserted = await coll.insert_many(
        [
            _cn_doc(
                future_sym,
                "未来快照名",
                "2026-06-01T00:00:00+00:00",
                delist_date="2026-06-01",
            ),
            _cn_doc(allowed_sym, "历史快照名", "2026-01-14T00:00:00+00:00"),
            _cn_doc(
                future_listed_sym,
                "未来上市名",
                "2026-01-14T00:00:00+00:00",
                list_date="2026-03-01",
            ),
        ]
    )
    try:

        def worker_historical(sym: str) -> str:
            return asyncio.run(_resolve_company(sym, AS_OF))

        def worker_current(sym: str) -> str:
            return asyncio.run(_resolve_company(sym))

        assert await asyncio.to_thread(worker_historical, future_sym) == future_sym
        assert await asyncio.to_thread(worker_current, future_sym) == "未来快照名"
        assert await asyncio.to_thread(worker_historical, allowed_sym) == "历史快照名"
        assert await asyncio.to_thread(worker_historical, future_listed_sym) == future_listed_sym
        assert await asyncio.to_thread(worker_historical, unknown_sym) == unknown_sym
    finally:
        await coll.delete_many({"_id": {"$in": inserted.inserted_ids}})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stock_basic_info_tool_as_of(tool_db):
    from app.engine.tools.datasources.fundamentals import get_stock_basic_info

    coll = tool_db[get_collection_name("basic_info", "CN")]
    future_sym, allowed_sym, future_listed_sym, unknown_sym = _cn_symbols(4)
    inserted = await coll.insert_many(
        [
            _cn_doc(future_sym, "未来快照名", "2026-06-01T00:00:00+00:00"),
            _cn_doc(allowed_sym, "历史快照名", "2026-01-14T00:00:00+00:00"),
            _cn_doc(
                future_listed_sym,
                "未来上市名",
                "2026-01-14T00:00:00+00:00",
                list_date="2026-03-01",
            ),
        ]
    )
    try:
        allowed_out = _parse(await asyncio.to_thread(get_stock_basic_info, allowed_sym, AS_OF))
        assert allowed_out["status"] == "success", allowed_out
        assert "历史快照名" in allowed_out["data"]
        assert "行业-历史快照名" in allowed_out["data"]

        future_out = _parse(await asyncio.to_thread(get_stock_basic_info, future_sym, AS_OF))
        assert future_out["status"] == "success", future_out
        body = future_out["data"]
        assert future_sym in body
        assert "未来快照名" not in body
        assert "行业-未来快照名" not in body
        assert "pe_ttm" not in body and "total_mv" not in body and "industry" not in body

        assert _parse(await asyncio.to_thread(get_stock_basic_info, future_listed_sym, AS_OF))["status"] == "no_data"
        assert _parse(await asyncio.to_thread(get_stock_basic_info, unknown_sym, AS_OF))["status"] == "no_data"

        current_out = _parse(await asyncio.to_thread(get_stock_basic_info, future_sym))
        assert current_out["status"] == "success", current_out
        assert "未来快照名" in current_out["data"]
        invalid = _parse(await asyncio.to_thread(get_stock_basic_info, future_sym, "2026-02-30"))
        assert invalid["status"] == "error"
        assert "未来快照名" not in str(invalid)
    finally:
        await coll.delete_many({"_id": {"$in": inserted.inserted_ids}})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_hk_fundamentals_omits_latest_valuation_in_historical_mode(tool_db):
    from app.engine.tools.datasources.fundamentals import get_stock_fundamentals

    coll = tool_db[get_collection_name("basic_info", "HK")]
    symbol = _hk_symbol()
    ticker = f"{symbol}.HK"
    inserted = await coll.insert_one(
        {
            "symbol": symbol,
            "market": "HK",
            "exchange": "HKEX",
            "list_date": "2020-01-01",
            "name": "历史港股",
            "industry": "测试行业",
            "market_cap": 8888000000.0,
            "pe": 77.7,
            "dividend_yield": 1.25,
            "updated_at": "2026-01-14T00:00:00+00:00",
            "data_source": "test",
        }
    )
    try:
        historical = _parse(await asyncio.to_thread(get_stock_fundamentals, ticker, AS_OF))
        assert historical["status"] == "success", historical
        data = historical["data"]
        assert "历史港股" in data and "测试行业" in data
        assert "**市值**" not in data
        assert "**市盈率(PE)**" not in data
        assert "**周息率**" not in data

        current = _parse(await asyncio.to_thread(get_stock_fundamentals, ticker))
        assert current["status"] == "success", current
        assert "**市值**" in current["data"]
        assert "**市盈率(PE)**" in current["data"]
        assert "**周息率**" in current["data"]
    finally:
        await coll.delete_one({"_id": inserted.inserted_id})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stage2_resolve_company_name_historical_and_current_bridge(tool_db):
    """第二阶段生产链路：工作线程事件循环 + 主循环桥，历史按基准日、当日看最新快照。"""
    from app.engine.agents.utils.agent_config import resolve_company_name
    from app.utils.stock_utils import StockUtils

    coll = tool_db[get_collection_name("basic_info", "CN")]
    future_sym, allowed_sym, future_listed_sym, unknown_sym = _cn_symbols(4)
    inserted = await coll.insert_many(
        [
            _cn_doc(
                future_sym,
                "未来快照名",
                "2026-06-01T00:00:00+00:00",
                delist_date="2026-06-01",
            ),
            _cn_doc(allowed_sym, "历史快照名", "2026-01-14T00:00:00+00:00"),
            _cn_doc(
                future_listed_sym,
                "未来上市名",
                "2026-01-14T00:00:00+00:00",
                list_date="2026-03-01",
            ),
        ]
    )
    try:

        def worker_historical(sym: str) -> str:
            return asyncio.run(resolve_company_name(sym, StockUtils.get_market_info(sym), AS_OF))

        def worker_current(sym: str) -> str:
            return asyncio.run(resolve_company_name(sym, StockUtils.get_market_info(sym)))

        # 有上市身份但无法还原当时名称，时点投影以代码作显示名。未上市则整行不可见。
        assert await asyncio.to_thread(worker_historical, future_sym) == future_sym
        assert await asyncio.to_thread(worker_current, future_sym) == "未来快照名"
        assert (
            await resolve_company_name(future_sym, StockUtils.get_market_info(future_sym), "bad-date")
            == f"股票代码{future_sym}"
        )
        assert await asyncio.to_thread(worker_historical, allowed_sym) == "历史快照名"
        assert await asyncio.to_thread(worker_historical, future_listed_sym) == f"股票代码{future_listed_sym}"
        assert await asyncio.to_thread(worker_historical, unknown_sym) == f"股票代码{unknown_sym}"
    finally:
        await coll.delete_many({"_id": {"$in": inserted.inserted_ids}})


def test_all_stage_nodes_pass_state_trade_date_to_resolve_company_name():
    """静态核验：所有生产阶段节点调用 resolve_company_name 都传入 state 的 trade_date。"""
    root = Path(__file__).resolve().parents[2] / "app" / "engine" / "agents"
    expected = {
        "generic_node.py": 1,
        "debaters/generic.py": 2,
        "stage_2/research_manager.py": 1,
        "stage_2/researcher_factory.py": 1,
        "stage_3/risk_manager.py": 1,
        "stage_3/debator_factory.py": 1,
    }
    found = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == "utils/agent_config.py":
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name != "resolve_company_name":
                continue
            found[rel] = found.get(rel, 0) + 1
            date_node = (
                node.args[2]
                if len(node.args) >= 3
                else next((kw.value for kw in node.keywords if kw.arg == "trade_date"), None)
            )
            assert date_node is not None, f"{rel}:{node.lineno} 未传 trade_date"
            segment = ast.get_source_segment(source, date_node) or ""
            assert "trade_date" in segment, f"{rel}:{node.lineno} 传入的不是 state 的 trade_date: {segment}"
    assert found == expected, found


def test_trader_system_prompt_hides_current_time_in_historical_task():
    from app.engine.agents.stage_2.trader import build_trader_system_context
    from app.utils.stock_utils import StockUtils

    market_info = StockUtils.get_market_info("000001")
    historical = build_trader_system_context("000001", market_info, AS_OF)
    assert f"分析日期：{AS_OF}" in historical
    assert "信息约束" in historical
    assert "当前时间" not in historical
    assert "计价货币" in historical

    current = build_trader_system_context("000001", market_info)
    assert "当前时间：" in current
    assert "分析日期" not in current
