"""指数工具路由：真实主循环桥 + 隔离 MongoDB 验收。"""

import asyncio
import json
from uuid import uuid4

import pytest

from app.data.core.index_universe import infer_board, resolve_index_target
from app.data.core.interface import database_reads_only
from app.data.storage.mongo.collections import get_collection_name
from app.engine.agents.utils.toolkit_market import get_china_market_overview as legacy_overview
from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.datasources.china_market import get_china_market_overview
from app.engine.tools.datasources.market import get_index_data

AS_OF = "2026-01-15"
INDEX_COLL = get_collection_name("index_quotes", "CN")
SNAP_COLL = get_collection_name("market_quotes", "CN")


@pytest.fixture
async def iso_db(mongodb_available):
    """隔离真实 MongoDB 库 + 主循环桥。"""
    import app.core.database as database
    from app.core.async_utils import get_main_loop, set_main_loop
    from app.data.storage.mongo import client as mongo_client

    mongo_client.reset_client()
    await database.init_database()
    name = f"tradingagents_test_index_{uuid4().hex}"
    db = database.get_mongo_db().client[name]
    previous_db, previous_loop = mongo_client._motor_db, get_main_loop()
    mongo_client._motor_db = db
    set_main_loop(asyncio.get_running_loop())
    try:
        yield db
    finally:
        set_main_loop(previous_loop)
        mongo_client._motor_db = previous_db
        await db.client.drop_database(name)
        await database.close_database()
        mongo_client.reset_client()


def _parse(out):
    parsed = json.loads(out)
    assert isinstance(parsed, dict) and "status" in parsed, out[:300]
    return parsed


def _idx(symbol, items, **extra):
    return [{"symbol": symbol, "trade_date": d, "close": c, "data_source": "test", **extra} for d, c in items]


async def _call(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


@pytest.mark.parametrize(
    ("raw", "board", "benchmark"),
    [
        ("000001", "主板", "000300.SH"),
        ("300750", "创业板", "399006.SZ"),
        ("sz300750", "创业板", "399006.SZ"),
        ("SH600519", "主板", "000300.SH"),
        ("bj920001", "北交所", "899050.BJ"),
        ("688981", "科创板", "000688.SH"),
        ("830799", "北交所", "899050.BJ"),
        ("920001", "北交所", "899050.BJ"),
    ],
)
def test_board_mapping(raw, board, benchmark):
    assert infer_board(raw) == board
    assert resolve_index_target(raw) == ("CN", benchmark)


def test_collision_targets_and_invalid_inputs():
    assert resolve_index_target("000001.SH") == ("CN", "000001.SH")
    assert resolve_index_target("000001") == ("CN", "000300.SH")
    assert resolve_index_target("HSI") == ("HK", "HSI")
    assert resolve_index_target("SPX") == ("US", "SPX")
    assert all(resolve_index_target(b) is None for b in ("", "   ", "000001.XX", "上证指数", "AAPL1"))


@pytest.mark.integration
async def test_index_tool_routing_cutoff_and_validation(iso_db):
    docs = (
        _idx("000300.SH", [("2025-01-01", 1111.0), ("2026-01-15", 4050.0), ("2026-01-16", 9999.0)])
        + _idx("000300.SH", [("2026-01-14", 4000.0)], open=3990.0, high=4010.0, low=3980.0, volume=1000.0, amount=2e8)
        + _idx("000001.SH", [(AS_OF, 3000.0)])
        + _idx("399006.SZ", [("2010-05-31", 1.0), ("2010-06-01", 2001.0), ("2010-06-02", 2500.0)])
    )
    await iso_db[INDEX_COLL].insert_many(docs)
    await iso_db[SNAP_COLL].insert_one(
        {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"}
    )
    with database_reads_only():
        stock = _parse(await _call(get_index_data, "000001", current_date=AS_OF))
        index = _parse(await _call(get_index_data, "000001.SH", current_date=AS_OF))
        clipped = _parse(await _call(get_index_data, "399006.SZ", "2010-01-01", "2010-06-30", "2010-06-01"))
        early = _parse(await _call(get_index_data, "399006.SZ", current_date="2010-05-31"))
        bad_symbol = _parse(await _call(get_index_data, "", current_date=AS_OF))
        unknown = _parse(await _call(get_index_data, "000001.XX", current_date=AS_OF))
        bad_window = _parse(await _call(get_index_data, "399006.SZ", "20100630", "20100601", "2010-06-30"))
        for invalid in ("2026-01-15x", "2026-1-5", "20260230", "2026-01-15T00:00:00"):
            result = _parse(await _call(get_index_data, "000001", current_date=invalid))
            assert result["status"] == "error"
    assert stock["status"] == "success" and stock["index_symbol"] == "000300.SH"
    rows = stock["data"]
    assert isinstance(rows, list) and [r["trade_date"] for r in rows] == ["2026-01-14", "2026-01-15"]
    assert all(r["symbol"] == "000300.SH" and "_id" not in r for r in rows)
    assert rows[0]["close"] == 4000.0 and rows[0]["data_source"] == "test"
    assert {"open", "high", "low", "volume", "amount"} <= rows[0].keys()
    assert all(t not in json.dumps(stock, ensure_ascii=False) for t in ("11.85", "9999.0", "1111.0"))
    assert index["index_symbol"] == "000001.SH" and [r["trade_date"] for r in index["data"]] == [AS_OF]
    assert index["data"][0]["close"] == 3000.0 and "4050.0" not in json.dumps(index)
    assert clipped["status"] == "success" and clipped["index_symbol"] == "399006.SZ"
    assert [r["trade_date"] for r in clipped["data"]] == ["2010-06-01"]
    assert clipped["data"][0]["close"] == 2001.0
    assert early["status"] == "no_data" and "399006.SZ" in early["data"]
    assert bad_symbol["status"] == "error" and unknown["status"] == "error" and bad_window["status"] == "error"


@pytest.mark.integration
async def test_evidence_binds_canonical_index_and_rejects_mixed_missing_future(iso_db):
    await iso_db[INDEX_COLL].insert_many(
        _idx(
            "000001.SH",
            [("2026-01-14", 2999.0), (AS_OF, 3000.0), ("2026-01-16", 9999.0)],
        )
    )
    await iso_db[SNAP_COLL].insert_one(
        {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"}
    )

    def evidence(payload, day=AS_OF, requested="000001.SH"):
        return build_data_evidence(
            tool_id="market_quotes",
            display_name="指数行情",
            symbol=requested,
            as_of=day,
            payload=payload,
        )

    with database_reads_only():
        payload = await _call(get_index_data, "000001.SH", "20260114", "20260115", AS_OF)
        future_payload = await _call(get_index_data, "000001.SH", "20260115", "20260116", "2026-01-16")
        missing = await _call(get_index_data, "399001.SZ", current_date=AS_OF)
        bad_symbol = await _call(get_index_data, "000001.XX", current_date=AS_OF)
    # 同号股票的自动基准是沪深300，不能把上证指数证据借给该请求。
    assert evidence(payload, requested="000001") is None
    entry = evidence(payload)
    assert entry is not None and entry["symbol"] == "000001.SH" and entry["as_of"] == AS_OF
    assert "3000.0" in entry["excerpt"] and all(t not in entry["excerpt"] for t in ("11.85", "9999"))
    mixed = json.loads(payload)
    mixed["data"][0]["symbol"] = "000001"
    assert evidence(future_payload, day="2026-01-14") is None
    assert evidence(json.dumps(mixed)) is None
    assert evidence(missing) is None and evidence(bad_symbol) is None


@pytest.mark.integration
async def test_legacy_overview_matches_new_three_index_view(iso_db):
    docs = (
        _idx("000001.SH", [(AS_OF, 3000.0), ("2026-03-10", 9999.0)])
        + _idx("399001.SZ", [(AS_OF, 10000.0), ("2026-03-10", 8888.0)])
        + _idx("399006.SZ", [(AS_OF, 2001.0)])
    )
    await iso_db[INDEX_COLL].insert_many(docs)
    await iso_db[SNAP_COLL].insert_many(
        [
            {"symbol": "000001", "trade_date": AS_OF, "last_price": 11.85, "data_source": "test"},
            {"symbol": "399006", "trade_date": AS_OF, "last_price": 2222.0, "data_source": "test"},
        ]
    )
    with database_reads_only():
        new = _parse(await _call(get_china_market_overview, AS_OF, True, False))
        old = await _call(legacy_overview, AS_OF)
    assert new["status"] == "success"
    assert sorted(r["symbol"] for r in new["index_snapshot"]) == ["000001.SH", "399001.SZ", "399006.SZ"]
    old_text = old if isinstance(old, str) else json.dumps(old, ensure_ascii=False)
    for text in (new["data"], old_text):
        assert all(token in text for token in ("3000.0", "10000.0", "2001.0", AS_OF))
        assert all(token not in text for token in ("9999", "8888", "11.85", "2222"))


# ── 同次分析预加载一致性（analyst_preload_scope） ──────────────────────────

TICKER = "300750"
BENCHMARK = "399006.SZ"
DAILY_COLL = get_collection_name("daily_quotes", "CN")
PRELOAD_DAYS = ("2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15")
PRELOAD_TOOLS = ("daily_quotes", "market_quotes")


async def _write_market(db, stock_base=100.0, index_base=2000.0):
    """按真实集合结构写入 300750 日线与 399006.SZ 基准日线。"""
    for collection, symbol, base, daily in (
        (DAILY_COLL, TICKER, stock_base, True),
        (INDEX_COLL, BENCHMARK, index_base, False),
    ):
        await db[collection].delete_many({"symbol": symbol})
        records = []
        for i, day in enumerate(PRELOAD_DAYS):
            price = base + i
            row = {
                "symbol": symbol,
                "data_source": "test",
                "trade_date": day,
                "open": price,
                "high": price + 1,
                "low": price - 1,
                "close": price,
                "volume": (1000.0 if daily else 2000.0) * (i + 1),
                "amount": (100000.0 if daily else 2000000.0) * (i + 1),
            }
            if daily:
                row.update(period="daily", pre_close=price - 0.5, pct_chg=0.5, turnover_rate=1.0)
            records.append(row)
        await db[collection].insert_many(records)


async def _preload_for(slug, trade_date=AS_OF):
    """按真实种子与注册表装配分析师预加载工具，收集本节点证据。"""
    from app.engine.orchestrator.agents import build_tool_data
    from app.engine.orchestrator.workflow.seeds import agent_seed_by_slug
    from app.engine.tools.datasources.registry import get_spec_by_id

    tools = agent_seed_by_slug()[slug]["spec"]["data_tools"]
    present = [tool_id for tool_id in PRELOAD_TOOLS if tool_id in tools]
    assert present == list(PRELOAD_TOOLS), (slug, tools)
    specs = [get_spec_by_id(tool_id) for tool_id in present]
    assert all(spec is not None for spec in specs)
    evidence = []
    content = await build_tool_data(
        slug, specs, [], {"ticker": TICKER, "trade_date": trade_date}, evidence=evidence
    )
    return content, evidence


def _evidence_sig(evidence):
    return sorted((e["tool_id"], e["ref"], e["sha256"], e["as_of"]) for e in evidence)


def test_agent_seeds_offer_daily_and_benchmark_tools_for_both_analysts():
    from app.engine.orchestrator.workflow.seeds import agent_seed_by_slug

    seeds = agent_seed_by_slug()
    market_tools = seeds["market-analyst"]["spec"]["data_tools"]
    short_tools = seeds["short-term-capital-analyst"]["spec"]["data_tools"]
    assert {"daily_quotes", "intraday_quotes", "market_quotes", "daily_indicators"} <= set(
        market_tools
    )
    assert {
        "daily_quotes",
        "intraday_quotes",
        "market_quotes",
        "money_flow",
        "margin_trade",
        "dragon_tiger",
        "block_trade",
        "china_market",
    } <= set(short_tools)


@pytest.mark.integration
async def test_preload_scope_reuses_first_record_for_both_analysts_until_new_scope(iso_db):
    from app.engine.orchestrator.agents import analyst_preload_scope

    await _write_market(iso_db)
    with database_reads_only():
        with analyst_preload_scope():
            market_content, market_ev = await _preload_for("market-analyst")
            assert {e["tool_id"] for e in market_ev} == set(PRELOAD_TOOLS)
            first_sig = _evidence_sig(market_ev)
            by_tool = {e["tool_id"]: e for e in market_ev}
            assert "103.0" in by_tool["daily_quotes"]["excerpt"]
            assert "2003.0" in by_tool["market_quotes"]["excerpt"]

            await _write_market(iso_db, stock_base=300.0, index_base=5000.0)
            short_content, short_ev = await _preload_for("short-term-capital-analyst")
            assert _evidence_sig(short_ev) == first_sig
            assert all(e["ref"] in short_content and e["ref"] in market_content for e in short_ev)
            assert all("303.0" not in e["excerpt"] and "5003.0" not in e["excerpt"] for e in short_ev)
            assert short_ev is not market_ev
            market_by_tool = {e["tool_id"]: e for e in market_ev}
            for entry in short_ev:
                assert entry is not market_by_tool[entry["tool_id"]]
                entry["excerpt"] += "<mutated>"
            assert all("<mutated>" not in e["excerpt"] for e in market_ev)

        fresh_content, fresh_ev = await _preload_for("market-analyst")
    assert _evidence_sig(fresh_ev) != first_sig
    by_tool = {e["tool_id"]: e for e in fresh_ev}
    assert "303.0" in by_tool["daily_quotes"]["excerpt"]
    assert "5003.0" in by_tool["market_quotes"]["excerpt"]
    assert all(e["ref"] in fresh_content for e in fresh_ev)


@pytest.mark.integration
async def test_preload_scope_shares_concurrent_and_subtask_loads(iso_db):
    from app.engine.orchestrator.agents import analyst_preload_scope

    await _write_market(iso_db)
    with database_reads_only():
        with analyst_preload_scope():
            (content_a, ev_a), (content_b, ev_b) = await asyncio.gather(
                _preload_for("market-analyst"),
                _preload_for("short-term-capital-analyst"),
            )
            assert _evidence_sig(ev_a) == _evidence_sig(ev_b)
            assert content_a and content_b
            assert ev_a is not ev_b and all(x is not y for x, y in zip(ev_a, ev_b))
            first_sig = _evidence_sig(ev_a)

            await _write_market(iso_db, stock_base=300.0, index_base=5000.0)
            subtask_content, subtask_ev = await asyncio.create_task(
                _preload_for("short-term-capital-analyst")
            )
            assert _evidence_sig(subtask_ev) == first_sig
            assert all(
                "303.0" not in e["excerpt"] and "5003.0" not in e["excerpt"] for e in subtask_ev
            )
            assert all(e["ref"] in subtask_content for e in subtask_ev)


@pytest.mark.integration
async def test_preload_scope_retries_after_no_data_is_filled(iso_db):
    from app.engine.orchestrator.agents import analyst_preload_scope

    with database_reads_only():
        with analyst_preload_scope():
            empty_content, empty_ev = await _preload_for("market-analyst")
            assert empty_ev == []
            assert "no_data" in empty_content
            await _write_market(iso_db)
            filled_content, filled_ev = await _preload_for("short-term-capital-analyst")
            assert {e["tool_id"] for e in filled_ev} == set(PRELOAD_TOOLS)
            assert filled_content != empty_content


@pytest.mark.integration
async def test_preload_scope_separates_cache_by_cutoff_date(iso_db):
    from app.engine.orchestrator.agents import analyst_preload_scope

    await _write_market(iso_db)
    with database_reads_only():
        with analyst_preload_scope():
            _, day15_ev = await _preload_for("market-analyst", trade_date=AS_OF)
            _, day14_ev = await _preload_for("short-term-capital-analyst", trade_date="2026-01-14")
            assert len(day15_ev) == len(day14_ev) == len(PRELOAD_TOOLS)
            assert _evidence_sig(day15_ev) != _evidence_sig(day14_ev)
            assert all(e["as_of"] == AS_OF and "2026-01-15" in e["excerpt"] for e in day15_ev)
            assert all(
                e["as_of"] == "2026-01-14" and "2026-01-15" not in e["excerpt"] for e in day14_ev
            )


@pytest.mark.integration
async def test_preload_scope_restores_outer_after_inner_exception(iso_db):
    from app.engine.orchestrator.agents import analyst_preload_scope

    await _write_market(iso_db)
    with database_reads_only():
        with analyst_preload_scope():
            _, outer_ev = await _preload_for("market-analyst")
            outer_sig = _evidence_sig(outer_ev)
            await _write_market(iso_db, stock_base=700.0, index_base=8000.0)
            with pytest.raises(RuntimeError, match="preload boom"):
                with analyst_preload_scope():
                    raise RuntimeError("preload boom")
            _, still_outer_ev = await _preload_for("short-term-capital-analyst")
            assert _evidence_sig(still_outer_ev) == outer_sig
        _, fresh_ev = await _preload_for("market-analyst")
    assert _evidence_sig(fresh_ev) != outer_sig
    by_tool = {e["tool_id"]: e for e in fresh_ev}
    assert "703.0" in by_tool["daily_quotes"]["excerpt"]
    assert "8003.0" in by_tool["market_quotes"]["excerpt"]


@pytest.mark.integration
async def test_cancelled_waiter_does_not_disturb_a_completed_preload(iso_db):
    """同次任务有等待方退出时，既有证据仍可复用，下次任务重新取数。"""
    from app.engine.orchestrator.agents import _PRELOAD_CACHE, analyst_preload_scope

    await _write_market(iso_db)
    with database_reads_only():
        with analyst_preload_scope():
            _, first = await _preload_for("market-analyst")
            cache = _PRELOAD_CACHE.get()
            assert len(first) == len(cache) == len(PRELOAD_TOOLS)
            daily = next(entry for key, entry in cache.items() if key[0] == "daily_quotes")
            # 用实际缓存条目的锁保持读取挂起，外层期限触发真实协程取消。
            async with daily.lock:
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(_preload_for("short-term-capital-analyst"), 0.1)
            await _write_market(iso_db, stock_base=600.0)
            _, cached = await asyncio.wait_for(_preload_for("market-analyst"), 2)
            assert _evidence_sig(cached) == _evidence_sig(first)
        with analyst_preload_scope():
            _, fresh = await _preload_for("market-analyst")
            assert len(fresh) == len(first)
            assert _evidence_sig(fresh) != _evidence_sig(first)
