"""/api/screening HTTP 契约测试（真实 MongoDB + FastAPI ASGI 客户端）。

覆盖：字段元数据、/run（嵌套条件/排序/分页/旧格式/响应新字段）、非法输入 422、
/strategies 说明字段、自定义策略 CRUD 与运行、runs 列表/详情/CSV+JSON 导出。
"""

from datetime import date, timedelta

import pytest

pytestmark = pytest.mark.requires_db

SYMS = [
    "TESTAPI01", "TESTAPI02", "TESTAPI03", "TESTAPI04",
    "TESTAPI05", "TESTAPI06",
]
_SLUG_PREFIX = "test_api_custom_"


async def _seed(db):
    await db["stock_basic_info"].insert_many([
        {"symbol": "TESTAPI01", "name": "银行甲", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTAPI02", "name": "软件乙", "industry": "软件", "area": "上海",
         "market": "创业板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTAPI03", "name": "医药丙", "industry": "医药", "area": "深圳",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTAPI04", "name": "ST测试", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTAPI05", "name": "停牌丁", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTAPI06", "name": "新股戊", "industry": "电子", "area": "北京",
         "market": "创业板", "list_date": "2026-12-14", "data_source": "tushare"},
    ])
    await db["stock_daily_indicators"].insert_many([
        {"symbol": "TESTAPI01", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 0.9,
         "total_mv": 120e8, "circ_mv": 100e8, "turnover_rate": 1.5,
         "volume_ratio": 1.1, "roe": 10.0, "data_source": "tushare"},
        {"symbol": "TESTAPI02", "trade_date": "2026-12-17", "pe_ttm": 80.0, "pb": 9.0,
         "total_mv": 300e8, "circ_mv": 250e8, "turnover_rate": 5.0,
         "volume_ratio": 2.0, "roe": 8.0, "data_source": "tushare"},
        {"symbol": "TESTAPI03", "trade_date": "2026-12-17", "pe_ttm": 15.0, "pb": 2.0,
         "total_mv": 80e8, "circ_mv": 70e8, "turnover_rate": 2.5,
         "volume_ratio": 1.3, "roe": 9.0, "data_source": "tushare"},
        {"symbol": "TESTAPI04", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.0,
         "total_mv": 50e8, "circ_mv": 45e8, "turnover_rate": 1.0,
         "volume_ratio": 1.0, "roe": 5.0, "data_source": "tushare"},
        {"symbol": "TESTAPI05", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.0,
         "total_mv": 60e8, "circ_mv": 55e8, "turnover_rate": 0.1,
         "volume_ratio": 0.5, "roe": 6.0, "data_source": "tushare"},
        {"symbol": "TESTAPI06", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.2,
         "total_mv": 40e8, "circ_mv": 35e8, "turnover_rate": 3.0,
         "volume_ratio": 1.5, "roe": 9.0, "data_source": "tushare"},
    ])
    await db["market_quotes"].insert_many([
        {"symbol": "TESTAPI01", "close": 12.0, "pct_chg": 1.0, "amount": 1.2e8,
         "volume": 1_000_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTAPI02", "close": 50.0, "pct_chg": 6.0, "amount": 5.0e8,
         "volume": 2_000_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTAPI03", "close": 20.0, "pct_chg": 2.0, "amount": 2.0e8,
         "volume": 500_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTAPI04", "close": 12.0, "pct_chg": 1.0, "amount": 1.0e8,
         "volume": 800_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTAPI05", "close": 10.0, "pct_chg": 0.0, "amount": 0.0,
         "volume": 0, "trade_date": "2026-12-17"},
        {"symbol": "TESTAPI06", "close": 12.0, "pct_chg": 1.5, "amount": 1.0e8,
         "volume": 900_000, "trade_date": "2026-12-17"},
    ])
    await db["stock_financial_data"].insert_many([
        {"symbol": "TESTAPI01", "report_period": "2025Q4", "roe": 18.0,
         "gross_margin": 40.0, "debt_ratio": 30.0, "data_source": "tushare"},
        {"symbol": "TESTAPI02", "report_period": "2025Q4", "roe": 7.0,
         "gross_margin": 25.0, "debt_ratio": 55.0, "data_source": "tushare"},
        {"symbol": "TESTAPI03", "report_period": "2025Q4", "roe": 12.0,
         "gross_margin": 60.0, "debt_ratio": 40.0, "data_source": "tushare"},
        {"symbol": "TESTAPI04", "report_period": "2025Q4", "roe": 5.0,
         "gross_margin": 20.0, "debt_ratio": 70.0, "data_source": "tushare"},
        {"symbol": "TESTAPI05", "report_period": "2025Q4", "roe": 6.0,
         "gross_margin": 30.0, "debt_ratio": 50.0, "data_source": "tushare"},
        {"symbol": "TESTAPI06", "report_period": "2025Q4", "roe": 9.0,
         "gross_margin": 35.0, "debt_ratio": 45.0, "data_source": "tushare"},
    ])
    await db["stock_factor_scores"].insert_many([
        {"symbol": "TESTAPI01", "trade_date": "2026-12-17", "name": "银行甲",
         "industry": "银行", "bias_ma20": 3.0, "turnover_amp": 2.0,
         "macd_golden_days": 3, "main_inflow_5d": 1e8, "ret_5d": 5.0,
         "score_short_term": 95.0, "score_balanced": 80.0, "score_value": 60.0,
         "data_source": "computed"},
        {"symbol": "TESTAPI02", "trade_date": "2026-12-17", "name": "软件乙",
         "industry": "软件", "bias_ma20": 1.0, "turnover_amp": 1.6,
         "macd_golden_days": 2, "main_inflow_5d": 5e7, "ret_5d": -2.0,
         "score_short_term": 88.0, "score_balanced": 70.0, "score_value": 50.0,
         "data_source": "computed"},
        {"symbol": "TESTAPI03", "trade_date": "2026-12-17", "name": "医药丙",
         "industry": "医药", "bias_ma20": -1.0, "turnover_amp": 3.0,
         "macd_golden_days": 4, "main_inflow_5d": 2e8, "ret_5d": 3.0,
         "score_short_term": 80.0, "score_balanced": 75.0, "score_value": 70.0,
         "data_source": "computed"},
    ])
    await db["stock_daily_quotes"].insert_many([
        {"symbol": s, "trade_date": "2026-12-17", "period": "daily",
         "open": 12.0, "high": 12.0, "low": 12.0, "close": 12.0,
         "pre_close": 12.0, "pct_chg": 1.0, "volume": 1_000_000,
         "amount": 1.2e7, "data_source": "tushare"}
        for s in ("TESTAPI01", "TESTAPI02", "TESTAPI03")
    ])
    base = date(2026, 9, 1)
    cal_docs = []
    for i in range(108):
        d = base + timedelta(days=i)
        if d > date(2026, 12, 17):
            break
        cal_docs.append({
            "exchange": "TESTCALAPI", "cal_date": d.isoformat(), "is_open": True,
            "data_source": "test",
        })
    await db["trade_calendar"].insert_many(cal_docs)


@pytest.fixture
async def api_env(user_client, isolated_mongo_db):
    """在当前登录用户使用的临时库中准备筛选输入。"""
    await _seed(isolated_mongo_db)
    return user_client, isolated_mongo_db


async def test_fields_metadata(api_env):
    client, _ = api_env
    resp = await client.get("/api/screening/fields")
    assert resp.status_code == 200
    data = resp.json()["data"]
    fields = data["fields"]
    assert fields["amount"]["display_name"] == "成交额"
    assert fields["amount"]["unit"] == "元"
    assert fields["volume"]["unit"] == "股"
    assert fields["volume_ratio"]["unit"] == "倍"
    assert fields["pe_ttm"]["data_domain"] == "daily_indicators"
    assert fields["pe_ttm"]["freshness"]
    assert fields["symbol"]["data_domain"] == "basic_info"
    assert fields["ret_5d"]["data_domain"] == "factor_scores"
    assert "factor" in data["categories"]
    assert "ma60" in data["categories"]["technical"]
    assert set(data["categories"]["technical"]).isdisjoint(data["categories"]["trading"])
    assert fields["ma60"]["data_domain"] == "daily_quotes"
    assert fields["ma60"]["freshness"] == fields["ma20"]["freshness"]
    assert fields["ma60"]["unit"] == "元"


@pytest.mark.parametrize("field", ["ma20", "ma60"])
async def test_technical_sort_without_technical_filter_runs_before_paging(api_env, threaded_mongo_db, field):
    """条件只用收盘价，仍须按日线技术值在全部命中股票间排序。"""
    client, db = api_env
    await db.stock_daily_quotes.insert_many([
        {"symbol": sym, "trade_date": "2026-12-16", "close": price, "period": "daily"}
        for sym, price in zip(SYMS[:2], [20, 60])
    ])
    response = await client.post("/api/screening/run", json={
        "conditions": [{"field": "close", "operator": ">", "value": 0}],
        "sort": [{"field": field, "direction": "desc"}], "limit": 1, "date": "2026-12-17",
        "universe": {"symbols": SYMS[:2]}, "exclude_new_days": 0,
    })
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["optimization_used"] == "traditional"
    assert data["total"] == 2
    assert [(it["symbol"], it[field]) for it in data["items"]] == [(SYMS[1], 36)]


@pytest.mark.parametrize("technical", [False, True])
async def test_volume_matches_100_shares_without_rescaling(api_env, threaded_mongo_db, technical):
    client, db = api_env
    await db.stock_daily_quotes.update_one({"symbol": SYMS[0]}, {"$set": {"volume": 100}})
    conditions = [{"field": "volume", "operator": "==", "value": 100}]
    if technical:
        conditions.append({"field": "ma60", "operator": ">", "value": 0})
    response = await client.post("/api/screening/run", json={
        "conditions": conditions, "date": "2026-12-17", "universe": {"symbols": SYMS[:2]},
        "exclude_new_days": 0,
    })
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["optimization_used"] == ("traditional" if technical else "database")
    assert [(it["symbol"], it["volume"]) for it in data["items"]] == [(SYMS[0], 100)]
    assert data["items"][0]["hits"][0]["actual"] == 100


async def test_run_nested_sort_paging_and_response_fields(api_env):
    client, _ = api_env
    conditions = {"logic": "AND", "children": [
        {"field": "pe_ttm", "operator": "between", "value": [5, 30]},
        {"logic": "OR", "children": [
            {"field": "roe", "operator": ">=", "value": 15},
            {"field": "industry", "operator": "in", "value": ["银行", "医药"]},
        ]},
    ]}
    universe = {"symbols": SYMS}
    resp = await client.post("/api/screening/run", json={
        "conditions": conditions,
        "order_by": [{"field": "pe_ttm", "direction": "desc"}],
        "universe": universe,
        "limit": 1,
        "offset": 0,
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 2
    assert data["optimization_used"] == "database"
    assert data["source"] == "mongodb"
    assert data["items"][0]["symbol"] == "TESTAPI03"  # pe 15 > 8
    assert len(data["items"]) == 1
    assert data["exclusions"] == {"st": 1, "suspended": 1, "new": 1, "missing": 0}
    assert data["run_id"]
    assert isinstance(data["data_status"], list)
    assert {"domain", "freshness", "latest_date"} <= set(data["data_status"][0])
    assert data["items"][0]["hits"]
    assert data["items"][0]["missing_fields"] == []
    assert data["took_ms"] is not None

    page2 = await client.post("/api/screening/run", json={
        "conditions": conditions, "order_by": [{"field": "pe_ttm", "direction": "desc"}],
        "universe": universe, "limit": 1, "offset": 1,
    })
    assert page2.json()["data"]["items"][0]["symbol"] == "TESTAPI01"

    # 旧格式（market_cap 万元 → 亿元）+ op 别名仍兼容
    legacy = await client.post("/api/screening/run", json={
        "conditions": {"logic": "AND", "children": [
            {"field": "market_cap", "op": "between",
             "value": [500000, 20000000]},
        ]},
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
    })
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["data"]["total"] == 3


def _deep_condition(depth: int = 6):
    node = {"field": "pe_ttm", "operator": ">", "value": 1}
    for _ in range(depth):
        node = {"logic": "AND", "children": [node]}
    return node


def _many_leaves(n: int = 101):
    return {"logic": "AND", "children": [
        {"field": "pe_ttm", "operator": ">", "value": 1} for _ in range(n)
    ]}


@pytest.mark.parametrize("body", [
    {"conditions": {"field": "unknown_field", "operator": ">", "value": 1}},
    {"conditions": {"field": "pe_ttm", "operator": "~", "value": 1}},
    {"conditions": {"logic": "XOR", "children": [
        {"field": "pe_ttm", "operator": ">", "value": 1}]}},
    {"conditions": {"field": "pe_ttm", "operator": "between", "value": [1]}},
    {"conditions": {"field": "close", "operator": "cross_up"}},
    {"conditions": _deep_condition(6)},
    {"conditions": _many_leaves(101)},
    {"conditions": {}, "order_by": [{"field": "not_a_field", "direction": "desc"}]},
    {"conditions": {}, "universe": {"unknown_key": []}},
])
async def test_run_invalid_inputs_return_422(api_env, body):
    client, _ = api_env
    resp = await client.post("/api/screening/run", json=body)
    assert resp.status_code == 422, resp.text


async def test_strategies_include_description_fields(api_env):
    client, _ = api_env
    resp = await client.get("/api/screening/strategies")
    assert resp.status_code == 200
    strategies = resp.json()["data"]["strategies"]
    assert len(strategies) == 6
    for s in strategies:
        assert s["risks"]
        assert s["applicable_scene"]
        assert isinstance(s["data_domains"], list) and s["data_domains"]
        assert all("domain" in d and "freshness" in d for d in s["data_domains"])
        assert s["is_custom"] is False


async def test_custom_strategy_crud_and_run(api_env, normal_user_data):
    client, db = api_env
    slug = f"{_SLUG_PREFIX}1"
    create_payload = {
        "slug": slug,
        "name": "自定义动量",
        "description": "5日动量正收益",
        "style": "short_term",
        "risks": "动量反转风险",
        "applicable_scene": "趋势行情",
        "conditions": {"logic": "AND", "children": [
            {"field": "ret_5d", "operator": ">", "value": 0},
        ]},
        "top_n": 10,
    }
    created = await client.post("/api/screening/strategies/custom", json=create_payload)
    assert created.status_code == 200, created.text
    tpl = created.json()["data"]
    assert tpl["id"].startswith("tpl_")
    assert tpl["slug"] == slug
    assert tpl["is_custom"] is True
    assert tpl["created_by"] == normal_user_data["id"]

    listed = await client.get("/api/screening/strategies/custom")
    assert any(t["slug"] == slug for t in listed.json()["data"]["strategies"])

    updated = await client.put(
        f"/api/screening/strategies/custom/{tpl['id']}",
        json={"description": "更新后的描述", "top_n": 5},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["description"] == "更新后的描述"
    assert updated.json()["data"]["top_n"] == 5

    # 重复 slug → 409；非法 style / 字段 → 422
    dup = await client.post("/api/screening/strategies/custom", json=create_payload)
    assert dup.status_code == 409
    bad_style = await client.post("/api/screening/strategies/custom", json={
        **create_payload, "slug": f"{_SLUG_PREFIX}bad1", "style": "unknown"})
    assert bad_style.status_code == 422
    bad_cond = await client.post("/api/screening/strategies/custom", json={
        **create_payload, "slug": f"{_SLUG_PREFIX}bad2",
        "conditions": {"field": "close", "operator": ">", "value": 1}})
    assert bad_cond.status_code == 422

    # 用自定义 slug 运行（与内置策略同路径）
    run = await client.post("/api/screening/run", json={
        "strategy_id": slug,
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
    })
    assert run.status_code == 200, run.text
    data = run.json()["data"]
    assert data["total"] == 2
    assert [it["symbol"] for it in data["items"]] == ["TESTAPI01", "TESTAPI03"]
    assert data["items"][0]["hits"]
    assert data["run_id"]
    assert data["as_of"] == "2026-12-17"
    # 自定义策略运行结果已落库
    run_doc = await db["screening_runs"].find_one({"run_id": data["run_id"]})
    assert run_doc and run_doc["kind"] == "strategy"

    deleted = await client.delete(f"/api/screening/strategies/custom/{tpl['id']}")
    assert deleted.status_code == 200
    after = await client.get("/api/screening/strategies/custom")
    assert all(t["slug"] != slug for t in after.json()["data"]["strategies"])

    # 删除后运行 → 404
    missing = await client.post("/api/screening/run", json={"strategy_id": slug})
    assert missing.status_code == 404


async def test_runs_list_detail_export_csv_json(api_env):
    client, db = api_env
    # 策略运行（volume_breakout 命中 TESTAPI01/02）
    run_resp = await client.post("/api/screening/run", json={
        "strategy_id": "volume_breakout",
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
    })
    assert run_resp.status_code == 200, run_resp.text
    run_data = run_resp.json()["data"]
    assert run_data["total"] == 2
    assert [it["symbol"] for it in run_data["items"]] == ["TESTAPI01", "TESTAPI02"]
    assert run_data["items"][0]["hits"]
    run_id = run_data["run_id"]
    assert run_id

    listed = await client.get("/api/screening/runs?limit=10&offset=0")
    assert listed.status_code == 200
    runs = listed.json()["data"]
    assert runs["total"] >= 1
    assert any(r["run_id"] == run_id for r in runs["items"])
    assert all("items" not in r for r in runs["items"])

    detail = await client.get(f"/api/screening/runs/{run_id}")
    assert detail.status_code == 200
    doc = detail.json()["data"]
    assert doc["run_id"] == run_id
    assert doc["kind"] == "strategy"
    assert doc["strategy_id"] == "volume_breakout"
    assert "volume_breakout" in doc["conditions_summary"]
    assert len(doc["items"]) == 2
    assert doc["rule_flags"]["exclude_st"] is True

    export_json = await client.get(f"/api/screening/runs/{run_id}/export?format=json")
    assert export_json.status_code == 200
    payload = export_json.json()["data"]
    assert payload["run_id"] == run_id
    assert payload["conditions_summary"] == doc["conditions_summary"]
    assert len(payload["items"]) == 2

    export_csv = await client.get(f"/api/screening/runs/{run_id}/export?format=csv")
    assert export_csv.status_code == 200
    assert export_csv.headers["content-type"].startswith("text/csv")
    lines = [ln for ln in export_csv.text.splitlines() if ln]
    assert len(lines) == 3  # 表头 + 2 条明细
    header = lines[0].split(",")
    for col in ("run_id", "conditions_summary", "strategy_id", "symbol", "name", "hits"):
        assert col in header
    assert "TESTAPI01" in lines[1] or "TESTAPI01" in lines[2]
    assert "策略 volume_breakout" in export_csv.text

    # 自定义筛选运行同样可导出
    screen_resp = await client.post("/api/screening/run", json={
        "conditions": {"field": "close", "operator": ">", "value": 10},
        "order_by": [{"field": "close", "direction": "desc"}],
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
    })
    assert screen_resp.status_code == 200
    screen_data = screen_resp.json()["data"]
    assert screen_data["total"] == 3
    assert screen_data["optimization_used"] == "database"
    screen_run_id = screen_data["run_id"]
    screen_json = await client.get(f"/api/screening/runs/{screen_run_id}/export?format=json")
    screen_payload = screen_json.json()["data"]
    assert screen_payload["conditions"]["field"] == "close"
    assert "close > 10" in screen_payload["conditions_summary"]
    screen_csv = await client.get(f"/api/screening/runs/{screen_run_id}/export?format=csv")
    assert screen_csv.status_code == 200
    assert "close > 10" in screen_csv.text

    bad_fmt = await client.get(f"/api/screening/runs/{run_id}/export?format=xml")
    assert bad_fmt.status_code == 422
    not_found = await client.get("/api/screening/runs/nonexistent_run_id")
    assert not_found.status_code == 404
    nf_export = await client.get("/api/screening/runs/nonexistent_run_id/export")
    assert nf_export.status_code == 404

    await db["screening_recommendations"].update_one(
        {"strategy_id": "volume_breakout", "trade_date": "2026-12-17"},
        {"$set": {
            "strategy_id": "volume_breakout", "trade_date": "2026-12-17",
            "strategy_name": "放量突破主升初期", "style": "short_term",
            "total": 2, "items": run_data["items"], "insight_status": "none",
            "generated_at": "2026-12-17T10:00:00+08:00",
            "data_source": "computed",
        }},
        upsert=True,
    )
    daily_csv = await client.get(
        "/api/screening/daily/export?format=csv&strategy_id=volume_breakout")
    assert daily_csv.status_code == 200, daily_csv.text
    assert daily_csv.headers["content-type"].startswith("text/csv")
    assert "每日推荐" in daily_csv.text and "TESTAPI01" in daily_csv.text
    daily_json = await client.get(
        "/api/screening/daily/export?format=json&strategy_id=volume_breakout")
    assert daily_json.status_code == 200
    assert daily_json.json()["data"]["trade_date"] == "2026-12-17"
    bad_daily_fmt = await client.get("/api/screening/daily/export?format=xml")
    assert bad_daily_fmt.status_code == 422


# ── 自定义条件 + 多因子打分（score_style）─────────────────────────────────


async def test_custom_conditions_score_style_matches_strategy_path(api_env):
    client, db = api_env
    slug = f"{_SLUG_PREFIX}score"
    created = await client.post("/api/screening/strategies/custom", json={
        "slug": slug,
        "name": "打分对拍策略",
        "style": "short_term",
        "conditions": {"logic": "AND", "children": [
            {"field": "ret_5d", "operator": ">=", "value": -5},
        ]},
        "top_n": 10,
    })
    assert created.status_code == 200, created.text

    universe = {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]}
    strategy_run = await client.post("/api/screening/run", json={
        "strategy_id": slug, "score_style": "short_term", "universe": universe,
    })
    assert strategy_run.status_code == 200, strategy_run.text
    strategy_items = strategy_run.json()["data"]["items"]

    cond = {"logic": "AND", "children": [
        {"field": "ret_5d", "operator": ">=", "value": -5},
    ]}
    resp = await client.post("/api/screening/run", json={
        "conditions": cond, "score_style": "short_term", "universe": universe,
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["score_style"] == "short_term"
    assert data["total"] == 3
    assert [it["symbol"] for it in data["items"]] == ["TESTAPI01", "TESTAPI02", "TESTAPI03"]
    by_sym = {it["symbol"]: it for it in data["items"]}
    for s in strategy_items:
        item = by_sym[s["symbol"]]
        assert item["score"] == s["score"]
        assert item["score_short_term"] == s["score_short_term"]
        assert item["score_balanced"] == s["score_balanced"]
        assert item["score_value"] == s["score_value"]
        assert item["factors"] == s["factors"]
    assert by_sym["TESTAPI01"]["score"] == 95.0
    assert by_sym["TESTAPI02"]["score"] == 88.0
    assert by_sym["TESTAPI03"]["score"] == 80.0
    # 不同风格取对应分组分并按其排序
    value_run = await client.post("/api/screening/run", json={
        "conditions": cond, "score_style": "value", "universe": universe,
    })
    assert value_run.status_code == 200, value_run.text
    value_items = value_run.json()["data"]["items"]
    assert [it["symbol"] for it in value_items] == ["TESTAPI03", "TESTAPI01", "TESTAPI02"]
    assert value_items[0]["score"] == 70.0
    # 落库运行记录保留 score_style
    run_doc = await db["screening_runs"].find_one({"run_id": data["run_id"]})
    assert run_doc and run_doc["score_style"] == "short_term"

    await client.delete(f"/api/screening/strategies/custom/{created.json()['data']['id']}")


async def test_custom_conditions_score_style_sorts_globally_before_paging(api_env):
    client, _ = api_env
    body = {
        "conditions": {"logic": "AND", "children": [
            {"field": "pe_ttm", "operator": ">", "value": 0},
        ]},
        "score_style": "short_term",
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
        "limit": 1,
    }
    first = await client.post("/api/screening/run", json={**body, "offset": 0})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["total"] == 3
    assert [it["symbol"] for it in first.json()["data"]["items"]] == ["TESTAPI01"]
    second = await client.post("/api/screening/run", json={**body, "offset": 1})
    assert second.status_code == 200, second.text
    assert [it["symbol"] for it in second.json()["data"]["items"]] == ["TESTAPI02"]
    third = await client.post("/api/screening/run", json={**body, "offset": 2})
    assert [it["symbol"] for it in third.json()["data"]["items"]] == ["TESTAPI03"]


async def test_custom_conditions_score_style_missing_factor_row(api_env):
    client, db = api_env
    # 删除 TESTAPI03 的因子行：不得伪造得分，按缺失标注并排在末尾
    await db["stock_factor_scores"].delete_many({"symbol": "TESTAPI03"})
    resp = await client.post("/api/screening/run", json={
        "conditions": {"logic": "AND", "children": [
            {"field": "pe_ttm", "operator": ">", "value": 0},
        ]},
        "score_style": "short_term",
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
        "limit": 10,
    })
    assert resp.status_code == 200, resp.text
    items = resp.json()["data"]["items"]
    assert [it["symbol"] for it in items] == ["TESTAPI01", "TESTAPI02", "TESTAPI03"]
    missing = items[-1]
    assert missing["score"] is None
    assert missing["score_short_term"] is None
    assert "score_short_term" in missing["missing_fields"]
    assert missing["factors"] == {}


async def test_custom_conditions_without_score_style_unchanged(api_env):
    client, db = api_env
    resp = await client.post("/api/screening/run", json={
        "conditions": {"logic": "AND", "children": [
            {"field": "pe_ttm", "operator": ">", "value": 0},
        ]},
        "universe": {"symbols": ["TESTAPI01", "TESTAPI02", "TESTAPI03"]},
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 3
    assert "score_style" not in data
    assert all("score" not in it for it in data["items"])
    run_doc = await db["screening_runs"].find_one({"run_id": data["run_id"]})
    assert run_doc and run_doc["score_style"] is None


async def test_custom_conditions_invalid_score_style_422(api_env):
    client, _ = api_env
    resp = await client.post("/api/screening/run", json={
        "conditions": {"logic": "AND", "children": [
            {"field": "pe_ttm", "operator": ">", "value": 0},
        ]},
        "score_style": "unknown",
        "universe": {"symbols": ["TESTAPI01"]},
    })
    assert resp.status_code == 422, resp.text
