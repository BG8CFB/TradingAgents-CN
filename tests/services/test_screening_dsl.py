"""条件筛选 DSL、排除规则、两路径对拍与排序分页测试（真实 MongoDB）。

- 纯 DSL 解析/校验/求值单测（无 DB）
- DB 四阶段路径：嵌套 AND/OR/NOT、字段比较、$expr 翻译、排除规则、缺失字段
- DB 路径 vs 传统 K 线路径同一条件对拍
- 排序 / offset / limit 与因子字段排序
"""

import asyncio
from datetime import date, timedelta

import pytest

pytestmark = pytest.mark.requires_db

from app.data.query.screening_query import ScreeningQueryService
from app.models import screening_dsl as dsl
from app.models.screening_dsl import ScreeningDSLError
from app.services.enhanced_screening_service import EnhancedScreeningService

SYMS = [
    "TESTSX01", "TESTSX02", "TESTSX03", "TESTSX04",
    "TESTSX05", "TESTSX06", "TESTSX07",
]
_COLLS = (
    "stock_basic_info", "stock_daily_indicators", "market_quotes",
    "stock_financial_data", "stock_factor_scores", "stock_daily_quotes",
    "stock_adj_factors",
)


# ── 纯 DSL 单测 ─────────────────────────────────────────────

def _nested_condition():
    return {
        "logic": "AND",
        "children": [
            {"field": "pe_ttm", "operator": "between", "value": [5, 30]},
            {"logic": "OR", "children": [
                {"field": "roe", "operator": ">=", "value": 15},
                {"field": "industry", "operator": "in", "value": ["银行", "公用事业"]},
            ]},
            {"field": "close", "operator": ">", "target_field": "ma20"},
        ],
    }


def test_parse_nested_and_validate():
    node = dsl.parse_and_validate(_nested_condition())
    assert node["type"] == "group"
    assert node["logic"] == "AND"
    assert len(dsl.leaves(node)) == 4
    assert dsl.collect_fields(node) == ["pe_ttm", "roe", "industry", "close", "ma20"]
    # 旧格式 op / right_field 兼容
    legacy = {"logic": "AND", "children": [
        {"field": "market_cap", "op": "gte", "value": 100},
        {"field": "close", "op": "cross_up", "right_field": "ma20"},
    ]}
    node2 = dsl.parse_and_validate(legacy)
    leaves = dsl.leaves(node2)
    assert leaves[0]["field"] == "total_mv"
    assert leaves[0]["operator"] == ">="
    assert leaves[1]["target_field"] == "ma20"


def test_validate_rejects_invalid_inputs():
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"field": "not_a_field", "operator": ">", "value": 1})
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"field": "pe_ttm", "operator": "~", "value": 1})
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"logic": "XOR", "children": [
            {"field": "pe_ttm", "operator": ">", "value": 1}]})
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"field": "pe_ttm", "operator": "between", "value": [1]})
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"field": "close", "operator": "cross_up"})
    with pytest.raises(ScreeningDSLError):
        dsl.parse_and_validate({"field": "industry", "operator": "in", "value": "银行"})


def test_validate_depth_and_leaf_limits():
    leaf = {"field": "pe_ttm", "operator": ">", "value": 1}
    ok_node = leaf
    for _ in range(5):
        ok_node = {"logic": "AND", "children": [ok_node]}
    dsl.validate_tree(dsl.normalize_tree(ok_node))

    too_deep = {"logic": "AND", "children": [ok_node]}
    with pytest.raises(ScreeningDSLError):
        dsl.validate_tree(dsl.normalize_tree(too_deep))

    leaves_100 = {"logic": "AND", "children": [dict(leaf) for _ in range(100)]}
    dsl.validate_tree(dsl.normalize_tree(leaves_100))
    leaves_101 = {"logic": "AND", "children": [dict(leaf) for _ in range(101)]}
    with pytest.raises(ScreeningDSLError):
        dsl.validate_tree(dsl.normalize_tree(leaves_101))


def test_evaluate_detail_not_missing_and_ops():
    node = dsl.normalize_tree({
        "logic": "NOT",
        "children": [
            {"field": "pe_ttm", "operator": ">", "value": 10},
            {"field": "industry", "operator": "==", "value": "银行"},
        ],
    })
    assert dsl.evaluate_tree(node, lambda f: {"pe_ttm": 5, "industry": "医药"}.get(f))
    assert not dsl.evaluate_tree(node, lambda f: {"pe_ttm": 15, "industry": "医药"}.get(f))

    # 缺失字段：不满足叶子；OR 另一分支为真仍命中并标注缺失
    or_node = dsl.normalize_tree({"logic": "OR", "children": [
        {"field": "pe_ttm", "operator": ">", "value": 90},
        {"field": "industry", "operator": "==", "value": "银行"},
    ]})
    detail = dsl.evaluate_detail(or_node, lambda f: {"industry": "银行"}.get(f))
    assert detail["matched"] is True
    assert detail["missing_fields"] == ["pe_ttm"]
    assert detail["hits"][0]["field"] == "industry"

    # 字段比较与各操作符
    assert dsl.evaluate_tree(
        dsl.normalize_tree({"field": "close", "operator": ">", "target_field": "ma20"}),
        lambda f: {"close": 12, "ma20": 10}.get(f),
    )
    assert dsl.evaluate_detail(
        dsl.normalize_tree({"field": "pe_ttm", "operator": "!=", "value": 5}),
        lambda f: {}.get(f),
    )["matched"] is False
    assert dsl.evaluate_tree(
        dsl.normalize_tree({"field": "name", "operator": "contains", "value": "银行"}),
        lambda f: {"name": "某银行股份"}.get(f),
    )
    assert dsl.evaluate_tree(
        dsl.normalize_tree({"field": "industry", "operator": "not_in", "value": ["银行"]}),
        lambda f: {"industry": "医药"}.get(f),
    )
    assert not dsl.evaluate_tree(
        dsl.normalize_tree({"field": "industry", "operator": "not_in", "value": ["银行"]}),
        lambda f: {}.get(f),
    )


def test_prune_tree():
    node = dsl.normalize_tree({"logic": "AND", "children": [
        {"field": "industry", "operator": "==", "value": "银行"},
        {"field": "close", "operator": ">", "value": 10},
    ]})
    pruned = dsl.prune_tree(node, {"industry", "pe"})
    assert dsl.collect_fields(pruned) == ["industry"]
    assert dsl.prune_tree(node, {"pe"}) is None


def test_format_summary():
    text = dsl.format_summary(dsl.parse_and_validate(_nested_condition()))
    assert "pe_ttm between [5, 30]" in text
    assert "roe >= 15" in text
    assert "close > ma20" in text


# ── 真实 MongoDB 夹具 ───────────────────────────────────────

async def _cleanup(db):
    for name in _COLLS:
        await db[name].delete_many({"symbol": {"$in": SYMS}})
    await db["trade_calendar"].delete_many({"exchange": "TESTCAL"})


async def _seed(db):
    await _cleanup(db)
    await db["stock_basic_info"].insert_many([
        {"symbol": "TESTSX01", "name": "银行甲", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTSX02", "name": "软件乙", "industry": "软件", "area": "上海",
         "market": "创业板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTSX03", "name": "医药丙", "industry": "医药", "area": "深圳",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTSX04", "name": "ST测试", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTSX05", "name": "停牌丁", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
        {"symbol": "TESTSX06", "name": "新股戊", "industry": "电子", "area": "北京",
         "market": "创业板", "list_date": "2026-12-14", "data_source": "tushare"},
        {"symbol": "TESTSX07", "name": "缺指标己", "industry": "银行", "area": "北京",
         "market": "主板", "list_date": "2020-01-01", "data_source": "tushare"},
    ])
    await db["stock_daily_indicators"].insert_many([
        {"symbol": "TESTSX01", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 0.9,
         "total_mv": 120e8, "circ_mv": 100e8, "turnover_rate": 1.5,
         "volume_ratio": 1.1, "roe": 10.0, "data_source": "tushare"},
        {"symbol": "TESTSX02", "trade_date": "2026-12-17", "pe_ttm": 80.0, "pb": 9.0,
         "total_mv": 300e8, "circ_mv": 250e8, "turnover_rate": 5.0,
         "volume_ratio": 2.0, "roe": 8.0, "data_source": "tushare"},
        {"symbol": "TESTSX03", "trade_date": "2026-12-17", "pe_ttm": 15.0, "pb": 2.0,
         "total_mv": 80e8, "circ_mv": 70e8, "turnover_rate": 2.5,
         "volume_ratio": 1.3, "roe": 9.0, "data_source": "tushare"},
        {"symbol": "TESTSX04", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.0,
         "total_mv": 50e8, "circ_mv": 45e8, "turnover_rate": 1.0,
         "volume_ratio": 1.0, "roe": 5.0, "data_source": "tushare"},
        {"symbol": "TESTSX05", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.0,
         "total_mv": 60e8, "circ_mv": 55e8, "turnover_rate": 0.1,
         "volume_ratio": 0.5, "roe": 6.0, "data_source": "tushare"},
        {"symbol": "TESTSX06", "trade_date": "2026-12-17", "pe_ttm": 8.0, "pb": 1.2,
         "total_mv": 40e8, "circ_mv": 35e8, "turnover_rate": 3.0,
         "volume_ratio": 1.5, "roe": 7.0, "data_source": "tushare"},
        # TESTSX07 无指标行（缺失字段测试）
    ])
    await db["market_quotes"].insert_many([
        {"symbol": "TESTSX01", "close": 12.0, "pct_chg": 1.0, "amount": 1.2e8,
         "volume": 1_000_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX02", "close": 50.0, "pct_chg": 6.0, "amount": 5.0e8,
         "volume": 2_000_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX03", "close": 20.0, "pct_chg": 2.0, "amount": 2.0e8,
         "volume": 500_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX04", "close": 12.0, "pct_chg": 1.0, "amount": 1.0e8,
         "volume": 800_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX05", "close": 10.0, "pct_chg": 0.0, "amount": 0.0,
         "volume": 0, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX06", "close": 12.0, "pct_chg": 1.5, "amount": 1.0e8,
         "volume": 900_000, "trade_date": "2026-12-17"},
        {"symbol": "TESTSX07", "close": 30.0, "pct_chg": 1.0, "amount": 1.0e8,
         "volume": 1_000_000, "trade_date": "2026-12-17"},
    ])
    await db["stock_financial_data"].insert_many([
        {"symbol": "TESTSX01", "report_period": "2025Q4", "roe": 18.0,
         "gross_margin": 40.0, "debt_ratio": 30.0, "data_source": "tushare"},
        {"symbol": "TESTSX02", "report_period": "2025Q4", "roe": 7.0,
         "gross_margin": 25.0, "debt_ratio": 55.0, "data_source": "tushare"},
        {"symbol": "TESTSX03", "report_period": "2025Q4", "roe": 12.0,
         "gross_margin": 60.0, "debt_ratio": 40.0, "data_source": "tushare"},
        {"symbol": "TESTSX04", "report_period": "2025Q4", "roe": 5.0,
         "gross_margin": 20.0, "debt_ratio": 70.0, "data_source": "tushare"},
        {"symbol": "TESTSX05", "report_period": "2025Q4", "roe": 6.0,
         "gross_margin": 30.0, "debt_ratio": 50.0, "data_source": "tushare"},
        {"symbol": "TESTSX06", "report_period": "2025Q4", "roe": 7.0,
         "gross_margin": 35.0, "debt_ratio": 45.0, "data_source": "tushare"},
    ])
    await db["stock_factor_scores"].insert_many([
        {"symbol": "TESTSX01", "trade_date": "2026-12-17", "name": "银行甲",
         "industry": "银行", "ret_5d": 5.0, "score_short_term": 95.0,
         "score_balanced": 80.0, "score_value": 60.0, "data_source": "computed"},
        {"symbol": "TESTSX02", "trade_date": "2026-12-17", "name": "软件乙",
         "industry": "软件", "ret_5d": -2.0, "score_short_term": 70.0,
         "score_balanced": 65.0, "score_value": 50.0, "data_source": "computed"},
        {"symbol": "TESTSX03", "trade_date": "2026-12-17", "name": "医药丙",
         "industry": "医药", "ret_5d": 3.0, "score_short_term": 88.0,
         "score_balanced": 75.0, "score_value": 70.0, "data_source": "computed"},
    ])
    # 传统路径 K 线数据（与 market_quotes 口径一致）
    daily_quotes = []
    for sym, close, pct, vol in [
        ("TESTSX01", 12.0, 1.0, 1_000_000),
        ("TESTSX02", 50.0, 6.0, 2_000_000),
        ("TESTSX03", 20.0, 2.0, 500_000),
        ("TESTSX07", 30.0, 1.0, 1_000_000),
    ]:
        daily_quotes.append({
            "symbol": sym, "trade_date": "2026-12-17", "period": "daily",
            "open": close, "high": close, "low": close, "close": close,
            "pre_close": close, "pct_chg": pct, "volume": vol,
            "amount": close * vol, "data_source": "tushare",
        })
    await db["stock_daily_quotes"].insert_many(daily_quotes)
    # 交易日历：约 3.5 个月连续日期，供新股规则计算
    base = date(2026, 9, 1)
    cal_docs = []
    for i in range(108):
        d = base + timedelta(days=i)
        if d > date(2026, 12, 17):
            break
        cal_docs.append({
            "exchange": "TESTCAL", "cal_date": d.isoformat(), "is_open": True,
            "data_source": "test",
        })
    await db["trade_calendar"].insert_many(cal_docs)


@pytest.fixture
async def screening_db(real_mongo_db):
    db = real_mongo_db
    await _seed(db)
    yield db
    await _cleanup(db)


async def _run(conditions, **kwargs):
    svc = EnhancedScreeningService()
    defaults = dict(market="CN", limit=50, offset=0)
    defaults.update(kwargs)
    return await svc.screen_stocks(conditions=conditions, **defaults)


# ── DB 路径测试 ─────────────────────────────────────────────

async def test_nested_and_or_and_exclusions(screening_db):
    cond = {"logic": "AND", "children": [
        {"field": "pe_ttm", "operator": "between", "value": [5, 30]},
        {"logic": "OR", "children": [
            {"field": "roe", "operator": ">=", "value": 15},
            {"field": "industry", "operator": "in", "value": ["银行", "医药"]},
        ]},
    ]}
    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03",
                            "TESTSX04", "TESTSX05", "TESTSX06"]}
    result = await _run(cond, universe=universe)
    assert result["optimization_used"] == "database"
    assert result["total"] == 2
    assert {it["symbol"] for it in result["items"]} == {"TESTSX01", "TESTSX03"}
    assert result["exclusions"] == {"st": 1, "suspended": 1, "new": 1, "missing": 0}
    for it in result["items"]:
        assert it["hits"], "命中项应带 hits 解释"
        assert it["missing_fields"] == []
    assert any(s["domain"] == "factor_scores" for s in result["data_status"])

    # 关闭规则后全部 6 只进入候选：TESTSX02 pe 超区间、TESTSX04/05/06 各自不满足 pe+OR
    relaxed = await _run(cond, universe=universe, exclude_st=False,
                         exclude_suspended=False, exclude_new_days=0)
    assert relaxed["exclusions"]["st"] == 0
    assert relaxed["exclusions"]["suspended"] == 0
    assert relaxed["exclusions"]["new"] == 0


async def test_not_logic_db_path(screening_db):
    cond = {"logic": "NOT", "children": [
        {"field": "industry", "operator": "==", "value": "银行"},
        {"field": "pe_ttm", "operator": ">", "value": 100},
    ]}
    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03"]}
    result = await _run(cond, universe=universe, exclude_st=False,
                        exclude_suspended=False, exclude_new_days=0)
    # 01 银行被 NOT 排除；02 pe80 不>100 且非银行 → 命中；03 医药 → 命中
    assert {it["symbol"] for it in result["items"]} == {"TESTSX02", "TESTSX03"}


async def test_field_compare_expr_and_missing(screening_db):
    q = ScreeningQueryService()
    tree = dsl.normalize_tree(
        {"field": "total_mv", "operator": ">", "target_field": "circ_mv"})
    mongo_filter = q.translate_tree_to_mongo(tree, "indicator")
    assert "$and" in mongo_filter and "$expr" in mongo_filter["$and"][0]
    assert "$gt" in mongo_filter["$and"][0]["$expr"]

    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03", "TESTSX07"]}
    result = await _run(
        {"field": "total_mv", "operator": ">", "target_field": "circ_mv"},
        universe=universe, exclude_st=False, exclude_suspended=False,
        exclude_new_days=0,
    )
    assert {it["symbol"] for it in result["items"]} == {
        "TESTSX01", "TESTSX02", "TESTSX03"}
    assert result["exclusions"]["missing"] == 1  # TESTSX07 无指标
    hits = result["items"][0]["hits"][0]
    assert hits["target_field"] == "circ_mv"
    assert hits["actual"] > hits["actual_target"]


async def test_nested_or_missing_fields_annotation(screening_db):
    cond = {"logic": "OR", "children": [
        {"field": "pe_ttm", "operator": ">", "value": 90},
        {"field": "industry", "operator": "==", "value": "银行"},
    ]}
    universe = {"symbols": ["TESTSX02", "TESTSX07"]}
    result = await _run(cond, universe=universe, exclude_st=False,
                        exclude_suspended=False, exclude_new_days=0)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["symbol"] == "TESTSX07"
    assert "pe_ttm" in item["missing_fields"]
    assert any(h["field"] == "industry" for h in item["hits"])

    # 缺失导致不满足：计入 exclusions.missing
    result2 = await _run(
        {"field": "pe_ttm", "operator": ">", "value": 0},
        universe=universe, exclude_st=False, exclude_suspended=False,
        exclude_new_days=0,
    )
    assert result2["total"] == 1
    assert result2["exclusions"]["missing"] == 1


async def test_factor_field_and_cross_dataset_tree(screening_db):
    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03"]}
    r1 = await _run({"field": "ret_5d", "operator": ">", "value": 0},
                    universe=universe)
    assert {it["symbol"] for it in r1["items"]} == {"TESTSX01", "TESTSX03"}

    cond = {"logic": "AND", "children": [
        {"field": "ret_5d", "operator": ">", "value": 4},
        {"field": "close", "operator": "<", "value": 100},
    ]}
    r2 = await _run(cond, universe=universe)
    assert [it["symbol"] for it in r2["items"]] == ["TESTSX01"]


async def test_db_vs_traditional_path_equivalence(screening_db):
    cond = {"logic": "AND", "children": [
        {"field": "close", "operator": ">", "value": 10},
        {"logic": "OR", "children": [
            {"field": "pct_chg", "operator": ">", "value": 3},
            {"field": "industry", "operator": "==", "value": "医药"},
        ]},
    ]}
    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03", "TESTSX07"]}
    # 基础资料没有可核查的时点时，只允许行情条件命中，代码中的 ST 也不是风险警示标志。
    incomplete = await _run(cond, universe=universe, date="2026-12-17")
    assert [row["symbol"] for row in incomplete["items"]] == ["TESTSX02"]
    assert incomplete["items"][0].get("industry") is None
    await screening_db.stock_basic_info.update_one(
        {"symbol": "TESTSX03"}, {"$set": {"updated_at": "2026-12-17T08:00:00+00:00"}}
    )
    db_result = await _run(cond, universe=universe, date="2026-12-17")

    from app.core.async_utils import set_main_loop
    loop = asyncio.get_running_loop()
    set_main_loop(loop)
    try:
        trad_result = await _run(
            cond, universe=universe, date="2026-12-17",
            use_database_optimization=False,
        )
    finally:
        set_main_loop(None)

    assert trad_result["optimization_used"] == "traditional"
    db_syms = [it["symbol"] for it in db_result["items"]]
    trad_syms = [it["symbol"] for it in trad_result["items"]]
    assert set(db_syms) == set(trad_syms) == {"TESTSX02", "TESTSX03"}
    assert db_result["total"] == trad_result["total"] == 2


async def test_sort_offset_limit_and_factor_sort(screening_db):
    universe = {"symbols": ["TESTSX01", "TESTSX02", "TESTSX03", "TESTSX07"]}
    r = await _run(None, universe=universe, exclude_st=False,
                   exclude_suspended=False, exclude_new_days=0,
                   order_by=[{"field": "pe_ttm", "direction": "asc"}])
    assert r["total"] == 4
    assert [it["symbol"] for it in r["items"]] == [
        "TESTSX01", "TESTSX03", "TESTSX02", "TESTSX07"]  # None 排最后

    page = await _run(None, universe=universe, exclude_st=False,
                      exclude_suspended=False, exclude_new_days=0,
                      order_by=[{"field": "pe_ttm", "direction": "asc"}],
                      offset=1, limit=2)
    assert page["total"] == 4
    assert [it["symbol"] for it in page["items"]] == ["TESTSX03", "TESTSX02"]

    factor_sorted = await _run(
        None, universe={"symbols": ["TESTSX01", "TESTSX02", "TESTSX03"]},
        order_by=[{"field": "ret_5d", "direction": "desc"}],
    )
    assert [it["symbol"] for it in factor_sorted["items"]] == [
        "TESTSX01", "TESTSX03", "TESTSX02"]
