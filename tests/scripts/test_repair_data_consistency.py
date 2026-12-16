"""scripts/repair_data_consistency.py 的行为（真实 MongoDB I/O）。

契约：默认演练只读不写、不取数；执行模式修完通过后置校验；取数失败的标的不动
原数据。重新取数经参数注入确定性取数函数（依赖注入），测试不访问外网；
因子重算另有一条用真实引擎的端到端用例（读库计算，无外网）。

所有证券数据均为明显编造的数值（价格 20 元上下、因子 10/1.02 量级），
仅用于构造与开发库同形态的脏数据。
"""
import importlib.util
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pytest

from app.data.schema.domains.stock_news import StockNewsSchema
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

# ── 编造的标的与日期 ──────────────────────────────────────────
# AKShare 旧行与开发库同形态：adj_factor 列是前复权因子（用错了列），同一行里的
# back_adj_factor 才是累计复权因子。下面的行元组是 (日期, 来源, adj_factor[, back])
ADJ_MIXED = "600001"    # tushare + akshare 混存 → 整只换成单一来源的全量序列
ADJ_REFETCH = "600002"  # 纯 akshare + 有日线历史 → 就地改正后整只换成全量序列
ADJ_FAIL = "600003"     # 纯 akshare + 有日线历史，重拉失败 → 保留就地改正后的行
ADJ_IN_PLACE = "600004"  # 纯 akshare + 无日线 → 只做就地改正
ADJ_UNCONVERTIBLE = "600007"  # 纯 akshare + 没有合法的累计因子 + 无日线 → 作废
DQ_OK = "600101"        # 长历史前复权 → 重拉不复权价并补昨收
DQ_SHORT = "600103"     # 行数 <= min_rows → 不进候选
DQ_FAIL = "600102"      # 重拉行数不足 → 原数据不动
ALL_SYMBOLS = [ADJ_MIXED, ADJ_REFETCH, ADJ_FAIL, ADJ_IN_PLACE, ADJ_UNCONVERTIBLE,
               DQ_OK, DQ_FAIL, DQ_SHORT]

# 600001：tushare 累计因子 10.x，中间夹两行 akshare（混存尖峰形态）
ADJ_MIXED_ROWS = [
    ("2024-01-02", "tushare", 10.0),
    ("2024-01-03", "tushare", 10.0),
    ("2024-01-04", "tushare", 10.0),
    ("2024-01-05", "tushare", 10.5),
    ("2024-01-08", "tushare", 10.5),
    ("2024-01-09", "akshare", 1.02, 10.55),
    ("2024-01-10", "akshare", 1.03, 10.58),
    ("2024-01-11", "tushare", 10.6),
    ("2024-01-12", "tushare", 10.6),
]
ADJ_MIXED_REPLACED = [  # 整只替换后：与库内其余标的同一套算法的累计因子
    ("2024-01-02", 10.1), ("2024-01-03", 10.1), ("2024-01-04", 10.1),
    ("2024-01-05", 10.6), ("2024-01-08", 10.6), ("2024-01-09", 10.6),
    ("2024-01-10", 10.6), ("2024-01-11", 10.7), ("2024-01-12", 10.7),
]
ADJ_REFETCH_ROWS = [
    ("2024-02-01", "akshare", 1.01, 1.0),
    ("2024-02-02", "akshare", 1.02, 1.5),
    ("2024-02-05", "akshare", 1.03, 2.0),
]
ADJ_FAIL_ROWS = [  # 02-05 因子阶跃 = 除权日，落在该标的的日线区间内（供复权形态判定）
    ("2024-02-02", "akshare", 1.05, 1.3),
    ("2024-02-05", "akshare", 1.06, 1.6),
]
ADJ_IN_PLACE_ROWS = [
    ("2024-04-01", "akshare", 1.04, 3.0),
    ("2024-04-02", "akshare", 1.05, 3.2),
]
ADJ_UNCONVERTIBLE_ROWS = [("2024-05-01", "akshare", 1.07, None)]  # 没有累计因子，换算不了
ADJ_REFETCHED = [  # 整只替换得到的逐交易日累计因子
    ("2024-02-01", 1.0),
    ("2024-02-02", 1.5),
    ("2024-02-05", 2.0),
]
CONVERTIBLE_ROWS = len(ADJ_MIXED_ROWS[5:7]) + len(ADJ_REFETCH_ROWS) + len(ADJ_FAIL_ROWS) + len(ADJ_IN_PLACE_ROWS)
# 600002/600003 的短日线（仅为让它们进入 adj 重拉提示集：行数 > min_rows=3）
DQ_EXTRA_DATES = ["2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06"]
DQ_EXTRA_PRIOR = ("2024-01-31", 9.9)  # 前一交易日（供首行 pre_close）
DQ_EXTRA_CLOSES = [10.0, 10.1, 10.2, 10.3]

DQ_DATES = ["2024-03-01", "2024-03-04", "2024-03-05", "2024-03-06", "2024-03-07", "2024-03-08"]
# 前复权形态：每日 pre_close == 前一日 close（除权日 2024-03-06 也无缺口）
DQ_DIRTY_CLOSES = [20.0, 19.9, 19.8, 19.7, 19.6, 19.5]
DQ_DIRTY_PRE = [20.05, 20.0, 19.9, 19.8, 19.7, 19.6]
# 不复权形态：除权日 2024-03-06 昨收为除权参考价 18.0，与前日 close 19.8 有缺口
DQ_CLEAN_CLOSES = [20.0, 19.9, 19.8, 18.05, 18.1, 18.15]
DQ_CLEAN_PRE = [20.05, 20.0, 19.9, 18.0, 18.05, 18.1]
# 600101 的复权因子：2024-03-06 步进（除权除息日）
ADJ_DQ_ROWS = [
    ("2024-03-01", 1.0), ("2024-03-04", 1.0), ("2024-03-05", 1.0),
    ("2024-03-06", 1.2), ("2024-03-07", 1.2), ("2024-03-08", 1.2),
]

FS_OK_DATE = "2026-01-05"
FS_FAIL_DATE = "2026-01-08"

NEWS_TAG = "repair-news-test"


@pytest.fixture
async def real_mongo_db():
    """连接真实 MongoDB（与 tests/data/conftest.py 同实现；该 conftest 只覆盖 tests/data/）。"""
    import app.core.database as db_module
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    from app.data.core.interface import DataInterface

    await DataInterface.get_instance().ensure_indexes()
    yield db_module.get_mongo_db()
    await db_module.db_manager.close_connections()
    db_module.mongo_client = None
    db_module.mongo_db = None
    reset_client()


def _load_repair_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "repair_data_consistency.py"
    spec = importlib.util.spec_from_file_location("repair_data_consistency", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("repair_data_consistency", module)
    spec.loader.exec_module(module)
    return module


def _coll(db, domain: str):
    return db[get_collection_name(domain, "CN")]


# ── 注入的确定性取数 / 计算函数（依赖注入，非 mock） ──────────

def _legacy_rows(symbol, rows):
    """旧行：元组带第 4 个元素时写入 back_adj_factor（可以是 None，表示没有累计因子）。"""
    out = []
    for trade_date, source, adj_factor, *rest in rows:
        row = {"symbol": symbol, "trade_date": trade_date,
               "adj_factor": adj_factor, "data_source": source}
        if rest:
            row["back_adj_factor"] = rest[0]
        out.append(row)
    return out


async def _adj_fetcher(symbol, start_date, end_date):
    if symbol == ADJ_FAIL:
        raise RuntimeError("模拟取数失败")
    if symbol == ADJ_MIXED:
        # 与 AKShare adapter 的输出同形：累计因子同时落在 adj_factor / back_adj_factor
        return "akshare", [
            {"symbol": symbol, "trade_date": d, "adj_factor": f, "back_adj_factor": f,
             "hfq_factor": f, "data_source": "akshare"}
            for d, f in ADJ_MIXED_REPLACED
        ]
    if symbol != ADJ_REFETCH:
        raise RuntimeError(f"未预置标的 {symbol}")
    return "akshare", [
        {"symbol": symbol, "trade_date": d, "adj_factor": f,
         "qfq_factor": 1.0, "hfq_factor": f, "data_source": "akshare"}
        for d, f in ADJ_REFETCHED
    ]


DQ_CALLS: list = []


async def _dq_fetcher(symbol, start_date, end_date):
    """确定性日线取数：不带 pre_close（AKShare 真实形态），由修复公式补。

    取数窗口被向前扩展时（start_date 早于窗口首日）多返回一个前一交易日，
    供首行 pre_close 计算；调用参数记录进 DQ_CALLS 供断言。
    """
    DQ_CALLS.append((symbol, start_date, end_date))
    if symbol == DQ_FAIL:
        return "akshare", [
            {"symbol": symbol, "trade_date": DQ_DATES[0], "period": "daily",
             "open": 20.0, "high": 20.1, "low": 19.9, "close": 20.0,
             "volume": 1000, "data_source": "akshare"}
        ]
    if symbol in (ADJ_REFETCH, ADJ_FAIL):
        first = DQ_EXTRA_DATES[0]
        rows = []
        if start_date < first:
            d, c = DQ_EXTRA_PRIOR
            rows.append(_dq_row(symbol, d, c))
        rows.extend(_dq_row(symbol, d, c)
                    for d, c in zip(DQ_EXTRA_DATES, DQ_EXTRA_CLOSES))
        return "akshare", rows
    if symbol != DQ_OK:
        raise RuntimeError(f"未预置标的 {symbol}")
    first = DQ_DATES[0]
    rows = []
    if start_date < first:
        rows.append(_dq_row(symbol, "2024-02-28", 20.1))  # 前一交易日
    rows.extend(_dq_row(symbol, d, c)
                for d, c in zip(DQ_DATES, DQ_CLEAN_CLOSES))
    return "akshare", rows


def _dq_row(symbol, trade_date, close):
    return {"symbol": symbol, "trade_date": trade_date, "period": "daily",
            "open": close - 0.05, "high": close + 0.1, "low": close - 0.1,
            "close": close, "volume": 1000, "data_source": "akshare"}


async def _forbidden_fetcher(symbol, start_date, end_date):
    raise AssertionError("演练模式不得调用取数函数")


# ── 种子 fixture ──────────────────────────────────────────────

@pytest.fixture
async def repair_seed(real_mongo_db):
    db = real_mongo_db
    suffix = uuid.uuid4().hex[:8]

    adj = _coll(db, "adj_factors")
    for sym, rows in (
        (ADJ_MIXED, ADJ_MIXED_ROWS),
        (ADJ_REFETCH, ADJ_REFETCH_ROWS),
        (ADJ_FAIL, ADJ_FAIL_ROWS),
        (ADJ_IN_PLACE, ADJ_IN_PLACE_ROWS),
        (ADJ_UNCONVERTIBLE, ADJ_UNCONVERTIBLE_ROWS),
    ):
        await adj.insert_many(_legacy_rows(sym, rows))
    # 除权日步进的因子行（供缺口校验用；DQ_FAIL 也种，未修复时缺口校验应如实暴露）
    await adj.insert_many([
        {"symbol": sym, "trade_date": d, "adj_factor": f,
         "data_source": "tushare"}
        for sym in (DQ_OK, DQ_FAIL) for d, f in ADJ_DQ_ROWS
    ])

    quotes = _coll(db, "daily_quotes")

    async def _seed_quotes(symbol, closes, pre_closes, dates):
        await quotes.insert_many([
            {"symbol": symbol, "trade_date": d, "period": "daily",
             "open": c - 0.05, "high": c + 0.1, "low": c - 0.1, "close": c,
             "pre_close": p, "volume": 1000, "data_source": "tushare"}
            for d, c, p in zip(dates, closes, pre_closes)
        ])

    await _seed_quotes(DQ_OK, DQ_DIRTY_CLOSES, DQ_DIRTY_PRE, DQ_DATES)
    await _seed_quotes(DQ_FAIL, DQ_DIRTY_CLOSES, DQ_DIRTY_PRE, DQ_DATES)
    await _seed_quotes(DQ_SHORT, DQ_DIRTY_CLOSES[:2], DQ_DIRTY_PRE[:2], DQ_DATES[:2])
    # 600002/600003 的日线（让它们进入 adj 重拉提示集，同时也会被日线重拉覆盖）
    await _seed_quotes(ADJ_REFETCH, DQ_EXTRA_CLOSES, [9.9] + DQ_EXTRA_CLOSES[:3],
                       DQ_EXTRA_DATES)
    await _seed_quotes(ADJ_FAIL, DQ_EXTRA_CLOSES, [9.9] + DQ_EXTRA_CLOSES[:3],
                       DQ_EXTRA_DATES)

    news = _coll(db, "news")

    async def _seed_news(symbol, publish_time, title):
        pt_str = (publish_time.strftime("%Y-%m-%d %H:%M:%S")
                  if isinstance(publish_time, datetime) else str(publish_time))
        await news.insert_one({
            "symbol": symbol,
            "publish_time": publish_time,
            "title": title,
            "content_hash": StockNewsSchema.compute_hash(title, pt_str, symbol),
            "data_source": "tushare",
            "test_tag": f"{NEWS_TAG}-{suffix}",
        })

    # n1: symbol="nan"；n2: Date 型时间；n3: 两类重叠；n4: 干净行
    await _seed_news("nan", "2026-11-20 09:00:00", f"测试新闻甲-{suffix}")
    await _seed_news("000001", datetime(2026, 11, 20, 9, 0, 0), f"测试新闻乙-{suffix}")
    await _seed_news("nan", datetime(2026, 11, 21, 1, 30, 0), f"测试新闻丙-{suffix}")
    await _seed_news("000002", "2026-11-20 10:00:00", f"测试新闻丁-{suffix}")
    # n5/n6: 同标题同时间，n5 修复后的新哈希会撞 n6 的唯一索引 → 按重复删除
    await _seed_news("nan", "2026-11-22 08:00:00", f"重复新闻标题-{suffix}")
    await _seed_news("", "2026-11-22 08:00:00", f"重复新闻标题-{suffix}")

    fs = _coll(db, "factor_scores")
    await fs.insert_many([
        {"symbol": "600001", "trade_date": FS_OK_DATE, "market": "CN",
         "pe_ttm_percentile": 999.0, "volume_ratio": 888.0, "data_source": "test"},
        {"symbol": "600001", "trade_date": FS_FAIL_DATE, "market": "CN",
         "pe_ttm_percentile": 777.0, "volume_ratio": 666.0, "data_source": "test"},
    ])

    yield {"db": db, "suffix": suffix}

    await adj.delete_many({"symbol": {"$in": ALL_SYMBOLS}})
    await quotes.delete_many({"symbol": {"$in": ALL_SYMBOLS}})
    await news.delete_many({"test_tag": f"{NEWS_TAG}-{suffix}"})
    await fs.delete_many({"symbol": "600001", "trade_date": {"$in": [FS_OK_DATE, FS_FAIL_DATE]}})


# ── 演练模式 ──────────────────────────────────────────────────

async def test_dry_run_reads_only_and_never_fetches(repair_seed, caplog):
    db = repair_seed["db"]
    module = _load_repair_module()
    adj_before = await _coll(db, "adj_factors").count_documents({"symbol": {"$in": ALL_SYMBOLS}})
    news_before = await _coll(db, "news").count_documents(
        {"$or": [{"symbol": "nan"}, {"publish_time": {"$type": "date"}}]})

    with caplog.at_level("INFO"):
        report = await module.run_repair(
            db, execute=False, min_rows=3,
            fetch_adj=_forbidden_fetcher, fetch_quotes=_forbidden_fetcher,
        )

    # 演练不进入执行分支（repair / validation 键不存在），不触发取数
    for cat in ("adj-factors", "daily-quotes", "news", "factor-scores"):
        assert "repair" not in report[cat], f"{cat} 演练模式不得执行修复"
    assert "演练模式" in caplog.text

    assert await _coll(db, "adj_factors").count_documents(
        {"symbol": {"$in": ALL_SYMBOLS}}) == adj_before
    assert await _coll(db, "news").count_documents(
        {"$or": [{"symbol": "nan"}, {"publish_time": {"$type": "date"}}]}) == news_before

    # 计划统计与种子形态一致
    adj_plan = report["adj-factors"]["plan"]
    assert adj_plan["mixed_symbols"] == [ADJ_MIXED]
    assert set(adj_plan["replace_symbols"]) == {ADJ_MIXED, ADJ_REFETCH, ADJ_FAIL}, \
        "混存标的与有日线历史的纯 AKShare 标的才整只换成全量序列"
    assert adj_plan["in_window_symbols"] == [], "日线区间内落有除权日的短历史标的（本例无）"
    assert adj_plan["purge_symbols"] == [ADJ_UNCONVERTIBLE], "换算不了的旧行作废"
    assert adj_plan["in_place_rows"] == CONVERTIBLE_ROWS, "能换算的旧行全部进就地改正"
    dq_plan = report["daily-quotes"]["plan"]
    assert {c["symbol"] for c in dq_plan["candidates"]} == {
        DQ_OK, DQ_FAIL, ADJ_REFETCH, ADJ_FAIL,
    }
    news_plan = report["news"]["plan"]
    assert news_plan["nan_symbol_rows"] == 3
    assert news_plan["date_type_rows"] == 2
    assert news_plan["overlap_rows"] == 1
    fs_plan = report["factor-scores"]["plan"]
    assert [d["date"] for d in fs_plan["dates"]] == [FS_OK_DATE, FS_FAIL_DATE]


# ── 执行模式 ──────────────────────────────────────────────────

async def test_execute_repairs_all_categories(repair_seed):
    db = repair_seed["db"]
    suffix = repair_seed["suffix"]
    module = _load_repair_module()
    fs_coll = _coll(db, "factor_scores")
    DQ_CALLS.clear()

    async def compute(as_of):
        if as_of == FS_FAIL_DATE:
            raise RuntimeError("模拟引擎异常")
        await fs_coll.update_one(
            {"symbol": "600001", "trade_date": as_of},
            {"$set": {"pe_ttm_percentile": 1.25, "volume_ratio": 1.1}},
        )
        return {"status": "ok", "written": 1, "trade_date": as_of}

    report = await module.run_repair(
        db, execute=True, min_rows=3,
        fetch_adj=_adj_fetcher, fetch_quotes=_dq_fetcher, compute_fn=compute,
    )

    # ── adj-factors ──
    adj = _coll(db, "adj_factors")
    assert await adj.distinct("data_source", {"symbol": ADJ_MIXED}) == ["akshare"], \
        "混存标的整只换成单一来源的全量序列"
    assert await adj.count_documents({"symbol": ADJ_MIXED}) == len(ADJ_MIXED_REPLACED)
    assert (await adj.find_one({"symbol": ADJ_MIXED, "trade_date": "2024-01-05"}))["adj_factor"] == 10.6
    for d, f in ADJ_REFETCHED:
        doc = await adj.find_one({"symbol": ADJ_REFETCH, "trade_date": d})
        assert doc and doc["adj_factor"] == f, "整只替换标的应为逐交易日的累计因子"
    fixed = {
        doc["trade_date"]: doc["adj_factor"]
        for doc in await adj.find({"symbol": ADJ_FAIL}).to_list(None)
    }
    assert fixed == {"2024-02-02": 1.3, "2024-02-05": 1.6}, "重拉失败的标的保留就地改正后的行"
    in_place = {
        doc["trade_date"]: doc["adj_factor"]
        for doc in await adj.find({"symbol": ADJ_IN_PLACE}).to_list(None)
    }
    assert in_place == {"2024-04-01": 3.0, "2024-04-02": 3.2}, \
        "没有日线的标的只做就地改正：adj_factor 换成同一行里的 back_adj_factor，一行不丢"
    assert await adj.count_documents({"symbol": ADJ_UNCONVERTIBLE}) == 0, "换算不了的旧行作废"
    adj_repair = report["adj-factors"]["repair"]
    assert {u["symbol"] for u in adj_repair["unfixed"]} == {ADJ_FAIL}, "重拉失败标的进未修复清单"
    assert [r["symbol"] for r in adj_repair["replaced"]] == [ADJ_MIXED, ADJ_REFETCH]
    assert adj_repair["kept_source"] == []
    assert adj_repair["in_place_rows"] == CONVERTIBLE_ROWS
    assert adj_repair["purged_rows"] == 1
    validation = report["adj-factors"]["validation"]
    assert validation["ok"] is True
    assert validation["multi_source_symbols"] == []
    assert validation["inconsistent_akshare_rows"] == 0
    assert validation["invalid_rows"] == 0

    # ── daily-quotes ──
    quotes = _coll(db, "daily_quotes")
    ex_div = await quotes.find_one({"symbol": DQ_OK, "trade_date": "2024-03-06"})
    assert ex_div["close"] == 18.05, "除权日应重写为不复权收盘价"
    assert ex_div["pre_close"] == 16.5, (
        "昨收按 前日close × 前日因子/当日因子 补：19.8 × 1.0/1.2"
    )
    first = await quotes.find_one({"symbol": DQ_OK, "trade_date": "2024-03-01"})
    assert first["pre_close"] == 20.1, "窗口首行用扩展段前一交易日收盘补昨收"
    prior = await quotes.find_one({"symbol": DQ_OK, "trade_date": "2024-03-05"})
    assert abs(ex_div["pre_close"] - prior["close"]) > 1e-9, "除权日缺口存在"
    refetched_gap = await quotes.find_one(
        {"symbol": ADJ_REFETCH, "trade_date": "2024-02-02"})
    assert refetched_gap["pre_close"] == 6.67, "另一标的：10.0 × 1.0/1.5"
    dq_ok_starts = [s for sym, s, _ in DQ_CALLS if sym == DQ_OK]
    assert dq_ok_starts and all(
        s < DQ_DATES[0] for s in dq_ok_starts), "取数窗口应向前扩展以取到前一交易日"
    dq_repair = report["daily-quotes"]["repair"]
    assert {u["symbol"] for u in dq_repair["unfixed"]} == {DQ_FAIL}, "重取行数不足标的不动"
    assert await quotes.count_documents({"symbol": DQ_FAIL}) == 6, "失败标的原数据不动"
    assert await quotes.count_documents({"symbol": DQ_SHORT}) == 2, "短历史标的不在候选"
    dq_val = report["daily-quotes"]["validation"]
    assert dq_val["pre_close_drop"] == [], "重拉后 pre_close 非空率不得下降"
    assert DQ_OK not in dq_val["missing_gap"], "修复后的除权日应有缺口"
    assert DQ_FAIL in dq_val["missing_gap"], "未修复标的的脏数据应被校验如实暴露"
    assert dq_val["row_shrink"] == []
    assert dq_val["checked_gaps"] >= 3

    # ── news ──
    news = _coll(db, "news")
    assert await news.count_documents({"symbol": "nan"}) == 0
    assert await news.count_documents({"publish_time": {"$type": "date"}}) == 0
    n1 = await news.find_one({"title": f"测试新闻甲-{suffix}"})
    assert n1["symbol"] == ""
    n2 = await news.find_one({"title": f"测试新闻乙-{suffix}"})
    assert n2["publish_time"] == "2026-11-20 09:00:00", (
        "Date 型按钟面转字符串：库里的数值本身就是北京时间，不做时区换算"
    )
    assert n2["content_hash"] == StockNewsSchema.compute_hash(
        n2["title"], n2["publish_time"], n2["symbol"]), "哈希随字段重算"
    n3 = await news.find_one({"title": f"测试新闻丙-{suffix}"})
    assert n3["symbol"] == "" and n3["publish_time"] == "2026-11-21 01:30:00"
    n4 = await news.find_one({"title": f"测试新闻丁-{suffix}"})
    assert n4["symbol"] == "000002" and n4["publish_time"] == "2026-11-20 10:00:00", "干净行不动"
    kept = await news.count_documents({"title": f"重复新闻标题-{suffix}"})
    assert kept == 1, "哈希撞唯一索引的重复行只保留一份"
    assert report["news"]["validation"]["ok"] is True

    # ── factor-scores ──
    ok_doc = await fs_coll.find_one({"symbol": "600001", "trade_date": FS_OK_DATE})
    assert ok_doc["pe_ttm_percentile"] == 1.25, "历史日按注入引擎覆盖"
    fail_doc = await fs_coll.find_one({"symbol": "600001", "trade_date": FS_FAIL_DATE})
    assert fail_doc["pe_ttm_percentile"] == 777.0, "引擎异常日不动原数据"
    fs_repair = report["factor-scores"]["repair"]
    assert [f["date"] for f in fs_repair["failed"]] == [FS_FAIL_DATE]
    assert report["factor-scores"]["validation"]["ok"] is True


async def test_dirty_data_fails_gap_validation(repair_seed):
    """修复前的前复权数据（除权日无缺口）必须被缺口校验检出。"""
    db = repair_seed["db"]
    module = _load_repair_module()
    plan = await module.plan_daily_quotes(db, min_rows=3)
    val = await module.validate_daily_quotes(db, plan["candidates"])
    assert val["ok"] is False
    assert DQ_OK in val["missing_gap"]
    assert "2024-03-06" in val["missing_gap"][DQ_OK]


async def test_dirty_mixed_basis_fails_validation(repair_seed):
    """修复前的两种基准混存形态必须被后置校验检出（混源、AKShare 行口径不一致）。"""
    db = repair_seed["db"]
    module = _load_repair_module()
    val = await module.validate_adj_factors(db)
    assert val["ok"] is False
    assert ADJ_MIXED in val["multi_source_symbols"]
    assert val["inconsistent_akshare_rows"] == CONVERTIBLE_ROWS


async def test_adj_replace_failure_keeps_in_place_fixed_rows(real_mongo_db):
    """整只替换取数失败的纯 AKShare 标的：保留就地改正后的行，只进未修复清单。"""
    db = real_mongo_db
    module = _load_repair_module()
    adj = _coll(db, "adj_factors")
    await adj.delete_many({"symbol": ADJ_FAIL})
    await adj.insert_many(_legacy_rows(ADJ_FAIL, ADJ_FAIL_ROWS))
    try:
        plan = await module.plan_adj_factors(db, symbols=[ADJ_FAIL], refetch_hint=[ADJ_FAIL])
        assert plan["replace_symbols"] == [ADJ_FAIL]
        result = await module.repair_adj_factors(db, plan, _adj_fetcher, symbols=[ADJ_FAIL])
        assert [u["symbol"] for u in result["unfixed"]] == [ADJ_FAIL]
        assert "模拟取数失败" in result["unfixed"][0]["reason"]
        assert await adj.count_documents({"symbol": ADJ_FAIL}) == len(ADJ_FAIL_ROWS)
        doc = await adj.find_one({"symbol": ADJ_FAIL, "trade_date": "2024-02-02"})
        assert doc["adj_factor"] == 1.3, "取数失败也不妨碍就地改正"
    finally:
        await adj.delete_many({"symbol": ADJ_FAIL})


async def test_mixed_symbol_keeps_original_source_when_refetch_fails(repair_seed):
    """混存标的换不成单一来源的全量序列：删掉 AKShare 行、保留原来源（仍是单一来源）。"""
    db = repair_seed["db"]
    module = _load_repair_module()
    adj = _coll(db, "adj_factors")
    plan = await module.plan_adj_factors(db, symbols=[ADJ_MIXED], refetch_hint=[], quote_windows={})
    assert plan["mixed_symbols"] == [ADJ_MIXED]

    async def failing_fetcher(symbol, start_date, end_date):
        raise RuntimeError("取数失败")

    result = await module.repair_adj_factors(db, plan, failing_fetcher, symbols=[ADJ_MIXED])

    assert [k["symbol"] for k in result["kept_source"]] == [ADJ_MIXED]
    assert result["unfixed"] == [], "退而保留原来源是有意为之，不算失败"
    assert await adj.distinct("data_source", {"symbol": ADJ_MIXED}) == ["tushare"]
    assert await adj.count_documents({"symbol": ADJ_MIXED}) == 7


async def test_mixed_symbol_replaced_even_when_long_history_rule_does_not_apply(repair_seed):
    """混存标的即使日线历史不长，也整只换成单一来源（各数据源的累计因子算法不同）。"""
    db = repair_seed["db"]
    module = _load_repair_module()
    plan = await module.plan_adj_factors(
        db, symbols=[ADJ_MIXED], refetch_hint=[], quote_windows={})
    assert plan["replace_symbols"] == [ADJ_MIXED]
    result = await module.repair_adj_factors(db, plan, _adj_fetcher, symbols=[ADJ_MIXED])
    assert [r["symbol"] for r in result["replaced"]] == [ADJ_MIXED]
    assert await _coll(db, "adj_factors").distinct("data_source", {"symbol": ADJ_MIXED}) == ["akshare"]


async def test_news_hash_collision_deletes_redundant_row(repair_seed):
    db = repair_seed["db"]
    module = _load_repair_module()
    result = await module.repair_news(db)
    assert result["dedup_deleted"] >= 1
    assert result["errors"] == []
    await module.validate_news(db)


def test_check_mongodump_available_on_real_container():
    module = _load_repair_module()
    if shutil.which("docker") is None:
        pytest.skip("本机无 docker CLI")
    ok, reason = module.check_mongodump_available("tradingagents-dev-mongodb")
    assert ok is True, f"运行中的容器内应有 mongodump: {reason}"


def test_check_mongodump_reports_missing_container():
    module = _load_repair_module()
    if shutil.which("docker") is None:
        pytest.skip("本机无 docker CLI")
    ok, reason = module.check_mongodump_available("no-such-container-repair-test")
    assert ok is False
    assert reason


# ── 候选判定与失败安全（独立评审发现后的加固） ────────────────
# 以下用例用 6090xx 这类不与其它用例冲突的代码，自种自清。

async def _seed_flat_quotes(quotes, symbol, dates, closes, pre_closes, source="tushare"):
    await quotes.insert_many([
        {"symbol": symbol, "trade_date": d, "period": "daily", "close": c,
         "pre_close": p, "volume": 1000, "data_source": source}
        for d, c, p in zip(dates, closes, pre_closes)
    ])


async def test_adj_refetch_decision_uses_quote_window(real_mongo_db):
    """日线区间内落有除权日的短历史标的要重拉；区间内没有除权日的只删不重拉。

    AKShare 的旧行是除权日上的稀疏行，承载着阶跃信息；夜间批量同步只有 Tushare
    能补因子，删了不补，跨该除权日的涨跌幅就少一次阶跃。
    """
    db = real_mongo_db
    module = _load_repair_module()
    adj, quotes = _coll(db, "adj_factors"), _coll(db, "daily_quotes")
    in_win, out_win = "609005", "609006"
    window = ["2024-05-02", "2024-05-03", "2024-05-06", "2024-05-07"]
    try:
        await adj.insert_many(_legacy_rows(in_win, [
            ("2024-05-03", "akshare", 1.03, 1.5),
            ("2023-08-18", "akshare", 1.10, 1.4),
        ]) + _legacy_rows(out_win, [("2023-08-18", "akshare", 1.08, 1.3)]))
        await _seed_flat_quotes(quotes, in_win, window, [10.0] * 4, [10.0] * 4)
        await _seed_flat_quotes(quotes, out_win, window, [10.0] * 4, [10.0] * 4)

        dq_plan = await module.plan_daily_quotes(db, min_rows=10, symbols=[in_win, out_win])
        assert dq_plan["candidates"] == [], "行数不超过阈值：不靠日线历史进替换集"
        plan = await module.plan_adj_factors(
            db, symbols=[in_win, out_win], refetch_hint=[],
            quote_windows=dq_plan["quote_windows"],
        )

        assert plan["replace_symbols"] == [in_win]
        assert plan["in_window_symbols"] == [in_win]
        assert plan["purge_symbols"] == [], "都能换算：out_win 只做就地改正"
        assert plan["in_place_rows"] == 3
    finally:
        await adj.delete_many({"symbol": {"$in": [in_win, out_win]}})
        await quotes.delete_many({"symbol": {"$in": [in_win, out_win]}})


async def test_unadjusted_long_history_is_not_a_candidate(real_mongo_db):
    """长历史但除权日有缺口（已是不复权价）的标的不进候选：脚本可以重复执行，
    批量同步累积出的正确数据也不会被重拉。"""
    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    sym = "609104"
    dates = ["2024-06-03", "2024-06-04", "2024-06-05", "2024-06-06"]
    try:
        # 2024-06-05 除权：昨收 9.0，前一日收盘 10.0，有缺口
        await _seed_flat_quotes(quotes, sym, dates, [10.0, 10.0, 9.5, 9.6],
                                [9.9, 10.0, 9.0, 9.5])
        await adj.insert_many([
            {"symbol": sym, "trade_date": d, "adj_factor": f, "data_source": "tushare"}
            for d, f in zip(dates, [1.0, 1.0, 1.1, 1.1])
        ])

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])

        assert plan["candidates"] == []
        assert plan["skipped"] == {sym: "unadjusted"}
        assert plan["quote_windows"] == {sym: (dates[0], dates[-1])}
    finally:
        await quotes.delete_many({"symbol": sym})
        await adj.delete_many({"symbol": sym})


async def test_mixed_series_counts_as_candidate(real_mongo_db):
    """「早期前复权历史 + 近期批量同步写入的不复权行」的混合序列也是候选。

    只看「有没有缺口」会漏掉它：近期的不复权行在除权日有缺口，早期的前复权历史
    没有。开发库里多数长历史标的都是这种形态。证据要看除权日——只要有一个除权日
    没有缺口，序列里就含复权价。
    """
    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    sym = "609106"
    try:
        # 前四天（含除权日 03-06）是前复权形态：昨收都等于前一日收盘
        # 后两天是不复权形态：03-07 的昨收 15.0，与前一日收盘 19.7 之间有缺口
        await _seed_flat_quotes(quotes, sym, DQ_DATES, DQ_DIRTY_CLOSES,
                                [20.05, 20.0, 19.9, 19.8, 15.0, 19.6])
        await adj.insert_many([
            {"symbol": sym, "trade_date": d, "adj_factor": f, "data_source": "tushare"}
            for d, f in ADJ_DQ_ROWS
        ])

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])

        assert [c["symbol"] for c in plan["candidates"]] == [sym]
        assert plan["candidates"][0]["exdiv_without_gap"] == 1
        assert plan["candidates"][0]["exdiv_events"] == 1
    finally:
        await quotes.delete_many({"symbol": sym})
        await adj.delete_many({"symbol": sym})


async def test_refetch_narrower_than_stored_range_leaves_original(real_mongo_db):
    """重取的日期范围比存量窄（行数却够 80%）：拒绝写入，原数据一行不动。

    只覆盖中间一段的话，两端留下的旧行（前复权价）会和写进去的不复权价在同一
    标的内混存两种口径，而后置校验要等写完才报、不会回滚。
    """
    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    sym = "609102"
    try:
        await _seed_flat_quotes(quotes, sym, DQ_DATES, DQ_DIRTY_CLOSES, DQ_DIRTY_PRE)
        await adj.insert_many([
            {"symbol": sym, "trade_date": d, "adj_factor": f, "data_source": "tushare"}
            for d, f in ADJ_DQ_ROWS
        ])
        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])
        assert [c["symbol"] for c in plan["candidates"]] == [sym]

        async def narrow_fetcher(symbol, start_date, end_date):
            # 少掉第一天：行数 5/6 ≥ 80%，但没有覆盖存量的首日
            return "akshare", [
                _dq_row(symbol, d, c)
                for d, c in zip(DQ_DATES[1:], DQ_CLEAN_CLOSES[1:])
            ]

        result = await module.repair_daily_quotes(db, plan, narrow_fetcher)

        assert result["repaired"] == []
        assert [u["symbol"] for u in result["unfixed"]] == [sym]
        assert "没有覆盖存量" in result["unfixed"][0]["reason"]
        assert await quotes.count_documents({"symbol": sym}) == 6, "原数据一行不动"
        first = await quotes.find_one({"symbol": sym, "trade_date": DQ_DATES[0]})
        assert first["close"] == DQ_DIRTY_CLOSES[0] and first["data_source"] == "tushare"
    finally:
        await quotes.delete_many({"symbol": sym})
        await adj.delete_many({"symbol": sym})


async def test_fill_pre_close_uses_base_factor_before_first_exdiv(real_mongo_db):
    """首个因子行之前按基准 1.0：首个除权日的昨收带上缺口。

    因子行若只在首个除权日起才有（稀疏形态），此前按「缺因子退化为前日收盘」
    处理的话，这一天的昨收会等于前日收盘 10.0，缺口被抹平；正确值是 5.0。
    """
    db = real_mongo_db
    module = _load_repair_module()
    adj = _coll(db, "adj_factors")
    sym = "609105"
    try:
        await adj.insert_many([
            {"symbol": sym, "trade_date": d, "adj_factor": f, "data_source": "akshare"}
            for d, f in (("2024-07-02", 2.0), ("2024-07-03", 2.0))
        ])
        records = [
            {"symbol": sym, "trade_date": "2024-07-01", "close": 10.0},
            {"symbol": sym, "trade_date": "2024-07-02", "close": 11.0},
            {"symbol": sym, "trade_date": "2024-07-03", "close": 12.0},
        ]

        filled = await module._fill_pre_close(adj, sym, records)

        assert filled == 2
        assert "pre_close" not in records[0], "窗口首行没有前一交易日，不编昨收"
        assert records[1]["pre_close"] == 5.0, "10.0 × 基准 1.0 ÷ 当日因子 2.0"
        assert records[2]["pre_close"] == 11.0
    finally:
        await adj.delete_many({"symbol": sym})


async def test_factor_recompute_with_real_engine(real_mongo_db):
    """端到端：默认引擎（修复后按 as_of 截断）覆盖带未来数据标记的历史行。"""
    from datetime import date

    from tests.data.conftest import (
        SEED_FACTOR_SYMBOLS,
        _cleanup_factor_seeds,
        _default_factor_seed_cfg,
        _factor_trade_dates,
        _seed_factor_stocks,
    )

    db = real_mongo_db
    dates = _factor_trade_dates(130, date(2026, 9, 11))
    await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)
    await _seed_factor_stocks(db, _default_factor_seed_cfg(), dates)
    fs = _coll(db, "factor_scores")
    hist = dates[-3]
    try:
        await fs.update_one(
            {"symbol": "TESTF001", "trade_date": hist},
            {"$set": {"symbol": "TESTF001", "trade_date": hist, "market": "CN",
                      "pe_ttm_percentile": 999.0, "volume_ratio": 888.0,
                      "data_source": "test"}},
            upsert=True,
        )
        module = _load_repair_module()
        plan = await module.plan_factor_scores(db)
        assert [d["date"] for d in plan["dates"]] == [hist]
        result = await module.repair_factor_scores(db, plan)  # compute_fn=None → 真实引擎
        assert result["failed"] == [] and result["skipped"] == []
        val = await module.validate_factor_scores(db, plan)
        assert val["ok"] is True
        doc = await fs.find_one({"symbol": "TESTF001", "trade_date": hist})
        assert doc is not None
        assert doc.get("pe_ttm_percentile") != 999.0, "未来数据标记应被引擎重算覆盖"
    finally:
        await _cleanup_factor_seeds(db, SEED_FACTOR_SYMBOLS)


# ── 判定口径（开发库全量修复时被后置校验点名的三只股票） ──────────────
# 以下用例用 6093xx 这类不与其它用例冲突的代码，自种自清。

async def _seed_factors(adj, symbol, pairs, source="tushare"):
    await adj.insert_many([
        {"symbol": symbol, "trade_date": d, "adj_factor": f, "data_source": source}
        for d, f in pairs
    ])


def test_material_step_threshold():
    """舍入抖动、几分钱的现金分红不算除权日阶跃；常规分红送转算，因子下移也算。"""
    module = _load_repair_module()
    assert module._is_material_step(4.064, 4.0639) is False, "000004：第 4 位小数的舍入抖动"
    assert module._is_material_step(3.112, 3.119) is False, "000004：0.22% 的现金分红"
    assert module._is_material_step(1.0, 1.0123) is True
    assert module._is_material_step(8.19, 1.0175) is True, "600381：重整后因子整体下移"
    assert module._in_no_ex_right_window("2006-08-21") is True
    assert module._in_no_ex_right_window("2008-12-31") is True
    assert module._in_no_ex_right_window("2002-06-25") is False
    assert module._in_no_ex_right_window("2014-06-27") is False


async def test_no_gap_step_in_share_reform_window_is_not_evidence(real_mongo_db):
    """股权分置改革期间的阶跃：交易所不做除权，不复权数据的昨收同样等于前一日收盘，
    不能当作复权价证据；同样的无缺口阶跃落在窗口之外照常算证据。"""
    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    in_window, outside = "609301", "609302"
    try:
        # 000004 的形态：2006-08-21 因子 ×1.25，跌停价 3.54 = 3.73 × 0.95（按前收盘计算）
        reform_dates = ["2006-08-18", "2006-08-21", "2006-08-22", "2006-08-23"]
        await _seed_flat_quotes(
            quotes, in_window, reform_dates, [3.73, 3.54, 3.72, 3.70],
            [5.2, 3.73, 3.54, 3.72],
        )
        await _seed_factors(adj, in_window, zip(reform_dates, [1.0, 1.25, 1.25, 1.25]))
        later_dates = ["2014-06-26", "2014-06-27", "2014-06-30", "2014-07-01"]
        await _seed_flat_quotes(
            quotes, outside, later_dates, [8.0, 8.1, 8.0, 7.9],
            [8.05, 8.0, 8.1, 8.0],
        )
        await _seed_factors(adj, outside, zip(later_dates, [8.19, 1.0175, 1.0175, 1.0175]))

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[in_window, outside])

        assert [c["symbol"] for c in plan["candidates"]] == [outside], \
            "窗口内的无缺口阶跃不是复权价证据，窗口之外的才是"
        assert in_window in plan["skipped"]
        assert plan["candidates"][0]["exdiv_without_gap"] == 1
    finally:
        await quotes.delete_many({"symbol": {"$in": [in_window, outside]}})
        await adj.delete_many({"symbol": {"$in": [in_window, outside]}})


async def test_gapless_long_history_with_only_tiny_steps_is_not_candidate(real_mongo_db):
    """只有几分钱现金分红的不复权长历史：全程没有缺口，也没有可判定的除权日，
    无从判断、不重拉。

    旧口径「长历史里一个缺口都没有就是复权价」会把它判成候选，而重拉后依旧没有
    缺口，每次执行都再报一次未修复。
    """
    from datetime import date, timedelta

    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    sym = "609303"
    day, dates = date(2023, 1, 2), []
    while len(dates) < 301:
        if day.weekday() < 5:
            dates.append(day.isoformat())
        day += timedelta(days=1)
    try:
        await _seed_flat_quotes(quotes, sym, dates, [20.0] * 301, [20.0] * 301)
        await _seed_factors(adj, sym, zip(
            dates, [3.112] * 100 + [3.119] * 100 + [3.126] * 101,
        ))

        plan = await module.plan_daily_quotes(db, symbols=[sym])  # min_rows 取默认 150

        assert plan["candidates"] == []
        assert plan["skipped"] == {sym: "undetermined"}
    finally:
        await quotes.delete_many({"symbol": sym})
        await adj.delete_many({"symbol": sym})


async def test_factor_series_stepping_down_towards_its_base_is_valid(real_mongo_db):
    """600381 的形态：单一来源的累计因子逐次送转升到 8.19，破产重整后整体按 0.124 下移。

    这是数据源的真实口径（东方财富降到 1.0175、BaoStock 降到 0.893），后置校验不得按
    曲线形状判成混存，也不能拿 1 当累计因子的下界。
    """
    db = real_mongo_db
    module = _load_repair_module()
    adj = _coll(db, "adj_factors")
    eastmoney, baostock = "609304", "609305"
    steps = [1.0, 2.0191, 2.6249, 3.2129, 4.8193, 8.1928]
    try:
        for sym, source, rows in (
            (eastmoney, "akshare", steps + [1.0175]),
            (baostock, "baostock", [round(f * 0.8931 / 1.0175, 6) for f in steps] + [0.893104]),
        ):
            await adj.insert_many([
                {"symbol": sym, "trade_date": f"20{y:02d}-01-04", "adj_factor": f,
                 "back_adj_factor": f, "data_source": source}
                for y, f in enumerate(rows, start=1)
            ])

        val = await module.validate_adj_factors(db, symbols=[eastmoney, baostock])

        assert val == {"ok": True, "multi_source_symbols": [],
                       "inconsistent_akshare_rows": 0, "invalid_rows": 0}
    finally:
        await adj.delete_many({"symbol": {"$in": [eastmoney, baostock]}})
    assert module._valid_hfq_record({"adj_factor": 0.893104}) is True
    assert module._valid_hfq_record({"adj_factor": 0}) is False
    assert module._valid_hfq_record({"adj_factor": None}) is False


async def test_per_day_factor_series_is_not_replaced_again(real_mongo_db):
    """已经换成逐交易日全量序列的标的，即使行落在日线区间内也不再进重拉清单：脚本可以
    重复执行。逐交易日序列按相邻两行的间隔识别（不超过 10 个自然日的占半数以上）。"""
    from datetime import date, timedelta

    db = real_mongo_db
    module = _load_repair_module()
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    per_day = "609306"
    day, dates = date(2023, 1, 2), []
    while len(dates) < 200:
        if day.weekday() < 5:
            dates.append(day.isoformat())
        day += timedelta(days=1)
    try:
        await _seed_flat_quotes(quotes, per_day, dates, [20.0] * 200, [20.0] * 200)
        await adj.insert_many(_legacy_rows(per_day, [(d, "akshare", f, f) for d, f in zip(dates, [1.0] * 200)]))

        dq_plan = await module.plan_daily_quotes(db, symbols=[per_day])
        plan = await module.plan_adj_factors(
            db, symbols=[per_day], refetch_hint=[per_day],
            quote_windows=dq_plan["quote_windows"],
        )

        assert per_day in dq_plan["quote_windows"]
        assert plan["replace_symbols"] == [] and plan["in_window_symbols"] == []
    finally:
        await quotes.delete_many({"symbol": per_day})
        await adj.delete_many({"symbol": per_day})


# ── 存量历史早于数据源起点 ──────────────────────────────────────
# 形态取自 001872：吸收合并后的证券，数据源只从 2018-12-26（上市日）起提供行情，
# 库里更早的前身历史是旧行情路径写入的前复权价，无从重取。

TRUNC_EARLY = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08", "2024-01-09"]
TRUNC_KEPT = ["2024-03-01", "2024-03-04", "2024-03-05", "2024-03-06", "2024-03-07", "2024-03-08"]
TRUNC_CLEAN_CLOSES = [20.0, 19.9, 19.8, 18.05, 18.1, 18.15]
TRUNC_FACTOR_PAIRS = list(zip(TRUNC_KEPT, [1.0, 1.0, 1.0, 1.2, 1.2, 1.2]))


async def _seed_predecessor_history(db, symbol):
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    await _seed_flat_quotes(quotes, symbol, TRUNC_EARLY + TRUNC_KEPT, [20.0] * 12, [20.0] * 12)
    await adj.insert_many(_legacy_rows(symbol, [
        ("2024-01-02", "akshare", 1.0, 1.0),
        ("2024-03-06", "akshare", 1.1, 1.2),
    ]))


def _fetch_from_listing(adj_pairs, quote_dates):
    """数据源只提供上市日（2024-03-01）起行情的确定性取数函数，取数窗口之外不补行。"""

    async def _adj(symbol, start_date, end_date):
        return "akshare", [
            {"symbol": symbol, "trade_date": d, "adj_factor": f, "back_adj_factor": f,
             "hfq_factor": f, "data_source": "akshare"}
            for d, f in adj_pairs
        ]

    async def _quotes(symbol, start_date, end_date):
        closes = TRUNC_CLEAN_CLOSES[:len(quote_dates)]
        return "akshare", [_dq_row(symbol, d, c) for d, c in zip(quote_dates, closes)]

    return _adj, _quotes


async def _cleanup(db, *symbols):
    for domain in ("adj_factors", "daily_quotes"):
        await _coll(db, domain).delete_many({"symbol": {"$in": list(symbols)}})


async def test_uncovered_history_is_left_alone_without_opt_in(real_mongo_db):
    """默认不删数据源覆盖不到的早期历史：日线与因子都记未修复，原数据一行不动。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609311"
    try:
        await _seed_predecessor_history(db, sym)
        fetch_adj, fetch_quotes = _fetch_from_listing(TRUNC_FACTOR_PAIRS, TRUNC_KEPT)

        report = await module.run_repair(
            db, execute=True, only=["adj-factors", "daily-quotes"], symbols=[sym], min_rows=3,
            fetch_adj=fetch_adj, fetch_quotes=fetch_quotes,
        )

        adj_unfixed = {u["symbol"]: u["reason"] for u in report["adj-factors"]["repair"]["unfixed"]}
        dq_unfixed = {u["symbol"]: u["reason"] for u in report["daily-quotes"]["repair"]["unfixed"]}
        assert "整只替换被拒" in adj_unfixed[sym]
        assert "没有覆盖存量" in dq_unfixed[sym]
        assert report["adj-factors"]["repair"]["replaced"] == []
        assert report["daily-quotes"]["repair"]["repaired"] == []
        assert await _coll(db, "daily_quotes").count_documents({"symbol": sym}) == 12
        assert await _coll(db, "adj_factors").count_documents({"symbol": sym}) == 2
    finally:
        await _cleanup(db, sym)


async def test_opt_in_truncates_history_the_source_cannot_provide(real_mongo_db, caplog):
    """加开关后：先删早期历史再写入，日线与因子都只剩数据源给的区间，后置校验通过，
    汇总里报出删除行数、退出码为 0。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609312"
    try:
        await _seed_predecessor_history(db, sym)
        fetch_adj, fetch_quotes = _fetch_from_listing(TRUNC_FACTOR_PAIRS, TRUNC_KEPT)

        with caplog.at_level("WARNING"):
            report = await module.run_repair(
                db, execute=True, only=["adj-factors", "daily-quotes"], symbols=[sym], min_rows=3,
                fetch_adj=fetch_adj, fetch_quotes=fetch_quotes, allow_truncation=True,
            )
            exit_code = module._summarize(report)

        adj_repair = report["adj-factors"]["repair"]
        assert [r["history_truncated"] for r in adj_repair["replaced"]] == [1]
        assert adj_repair["unfixed"] == []
        dq_repair = report["daily-quotes"]["repair"]
        assert [r["history_truncated"] for r in dq_repair["repaired"]] == [6]
        assert dq_repair["unfixed"] == []
        assert sorted(await _coll(db, "adj_factors").distinct("trade_date", {"symbol": sym})) == TRUNC_KEPT
        assert await _coll(db, "daily_quotes").count_documents({"symbol": sym}) == 6
        ex_div = await _coll(db, "daily_quotes").find_one({"symbol": sym, "trade_date": "2024-03-06"})
        assert ex_div["pre_close"] == 16.5, "19.8 × 1.0 ÷ 1.2"
        assert report["adj-factors"]["validation"]["ok"] is True
        assert report["daily-quotes"]["validation"]["ok"] is True
        assert exit_code == 0
        assert "adj-factors 1 行" in caplog.text and "daily-quotes 6 行" in caplog.text, \
            "汇总里要报出按开关删除的行数"
    finally:
        await _cleanup(db, sym)


async def test_truncation_never_accepts_a_short_end(real_mongo_db):
    """新序列连存量末日都没覆盖时，开关也不生效：那是上游数据缺失，不是上市边界。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609313"
    try:
        await _seed_predecessor_history(db, sym)
        fetch_adj, fetch_quotes = _fetch_from_listing(TRUNC_FACTOR_PAIRS[:3], TRUNC_KEPT[:5])

        report = await module.run_repair(
            db, execute=True, only=["adj-factors", "daily-quotes"], symbols=[sym], min_rows=3,
            fetch_adj=fetch_adj, fetch_quotes=fetch_quotes, allow_truncation=True,
        )

        adj_unfixed = {u["symbol"]: u["reason"] for u in report["adj-factors"]["repair"]["unfixed"]}
        dq_unfixed = {u["symbol"]: u["reason"] for u in report["daily-quotes"]["repair"]["unfixed"]}
        assert "整只替换被拒" in adj_unfixed[sym]
        assert "没有覆盖存量" in dq_unfixed[sym]
        assert await _coll(db, "daily_quotes").count_documents({"symbol": sym}) == 12
        assert await _coll(db, "adj_factors").count_documents({"symbol": sym}) == 2
    finally:
        await _cleanup(db, sym)

# ── 除权日落在停牌期间（000017 / 000020：旧路径写入的前复权价，阶跃日当天没有行情行） ──
# 000017：2007-01 停牌，2010-03-18 复牌当日除权（因子 ×1.515），库内没有这一天的行情行。

SUSPEND_DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-02-05", "2024-02-06", "2024-02-07"]
SUSPEND_STEP = "2024-01-25"  # 除权日：前后两段行情之间，当天没有行情行
SUSPEND_RAW = [15.0, 15.1, 15.2, 30.0, 30.1, 30.2]  # 数据源的不复权价（重组后复牌，价格上了一个台阶）
SUSPEND_ADJUSTED = [12.0, 12.1, 12.2, 30.0, 30.1, 30.2]  # 前复权价：除权日之前按最新因子缩放
SUSPEND_FACTORS = [
    ("2024-01-02", 1.0), ("2024-01-04", 1.0), (SUSPEND_STEP, 1.25), ("2024-02-05", 1.25),
]


async def _seed_suspended_step(db, symbol, closes, resumed_pre_close):
    """昨收：首行随意、其余等于前一日收盘，只有复牌首日的昨收由用例指定。"""
    pre_closes = [99.0] + closes[:-1]
    pre_closes[3] = resumed_pre_close
    quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
    await _seed_flat_quotes(quotes, symbol, SUSPEND_DATES, closes, pre_closes)
    await _seed_factors(adj, symbol, SUSPEND_FACTORS)


async def _raw_fetcher(symbol, start_date, end_date):
    """数据源的不复权日线（不带昨收）；取数窗口向前扩展时多返回一个前一交易日。"""
    rows = []
    if start_date < SUSPEND_DATES[0]:
        rows.append(_dq_row(symbol, "2023-12-29", 14.9))
    return "akshare", rows + [_dq_row(symbol, d, c) for d, c in zip(SUSPEND_DATES, SUSPEND_RAW)]


async def _assert_refetched(db, module, plan, sym):
    result = await module.repair_daily_quotes(db, plan, _raw_fetcher)
    assert result["verified_clean"] == [] and result["unfixed"] == []
    assert [r["symbol"] for r in result["repaired"]] == [sym]
    quotes = _coll(db, "daily_quotes")
    assert (await quotes.find_one({"symbol": sym, "trade_date": "2024-01-02"}))["close"] == 15.0
    resumed = await quotes.find_one({"symbol": sym, "trade_date": "2024-02-05"})
    assert resumed["pre_close"] == 12.16, "15.2 × 1.0 ÷ 1.25"
    val = await module.validate_daily_quotes(db, plan["candidates"])
    assert val["ok"] is True


async def test_suspended_step_without_gap_counts_as_adjusted(real_mongo_db):
    """复牌首日昨收等于停牌前收盘：复权价把停牌期间除权的缺口也抹平了，直接重拉。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609321"
    try:
        await _seed_suspended_step(db, sym, SUSPEND_ADJUSTED, resumed_pre_close=12.2)

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])

        assert [c["symbol"] for c in plan["candidates"]] == [sym]
        assert plan["candidates"][0]["exdiv_without_gap"] == 1
        assert plan["candidates"][0]["unverifiable_steps"] == []
        await _assert_refetched(db, module, plan, sym)
    finally:
        await _cleanup(db, sym)


async def test_suspended_step_consistent_with_factor_is_unadjusted(real_mongo_db):
    """复牌首日昨收 = 停牌前收盘 × 两日因子之比：是不复权数据（上一轮修复留下的形态），
    不再进候选，脚本收敛。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609323"
    try:
        await _seed_suspended_step(db, sym, SUSPEND_RAW, resumed_pre_close=12.16)

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])

        assert plan["candidates"] == []
    finally:
        await _cleanup(db, sym)


async def test_unresolvable_suspended_step_is_verified_against_source(real_mongo_db):
    """复牌首日昨收与停牌前收盘、因子之比都对不上（重组后价格上台阶）：库内无从判断，
    进候选；执行时拿数据源的不复权价比对除权日之前的收盘价，不一致 → 重拉覆盖。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609324"
    try:
        await _seed_suspended_step(db, sym, SUSPEND_ADJUSTED, resumed_pre_close=30.5)

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])
        assert [c["symbol"] for c in plan["candidates"]] == [sym]
        assert plan["candidates"][0]["exdiv_without_gap"] == 0
        assert plan["candidates"][0]["unverifiable_steps"] == [SUSPEND_STEP]

        await _assert_refetched(db, module, plan, sym)
    finally:
        await _cleanup(db, sym)


async def test_unresolvable_suspended_step_matching_source_is_left_alone(real_mongo_db):
    """同样的形态但库内本就是不复权价（与数据源一致）：只核对、不重写，也不算失败。"""
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609322"
    try:
        await _seed_suspended_step(db, sym, SUSPEND_RAW, resumed_pre_close=30.5)
        quotes = _coll(db, "daily_quotes")
        before = await quotes.find({"symbol": sym}).sort("trade_date", 1).to_list(None)

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])
        assert [c["unverifiable_steps"] for c in plan["candidates"]] == [[SUSPEND_STEP]]

        result = await module.repair_daily_quotes(db, plan, _raw_fetcher)

        assert result["repaired"] == [] and result["unfixed"] == []
        assert [v["symbol"] for v in result["verified_clean"]] == [sym]
        assert result["verified_clean"][0]["compared"] == 3
        assert await quotes.find({"symbol": sym}).sort("trade_date", 1).to_list(None) == before, \
            "与数据源一致的行一行不动（昨收仍是数据源给的）"
    finally:
        await _cleanup(db, sym)


async def test_suspended_step_in_share_reform_window_is_verified_against_source(real_mongo_db):
    """000020 的形态：股权分置改革期间停牌，对价到账日（因子 ×1.15）当天没有行情行，
    复牌首日的下一行昨收等于停牌前收盘——复权价与「交易所不除权」的不复权价都是这样。

    库内分不出来，记为无从判断并进候选；执行时与数据源比对，不一致才重拉。
    """
    db = real_mongo_db
    module = _load_repair_module()
    sym = "609325"
    dates = ["2006-08-18", "2006-08-21", "2006-08-22", "2006-12-20", "2006-12-21", "2006-12-22"]
    step = "2006-11-27"
    adjusted, raw = [8.7, 8.7, 8.8, 20.0, 20.1, 20.2], [10.0, 10.0, 10.1, 20.0, 20.1, 20.2]
    try:
        quotes, adj = _coll(db, "daily_quotes"), _coll(db, "adj_factors")
        await _seed_flat_quotes(quotes, sym, dates, adjusted, [99.0, 8.7, 8.7, 8.8, 20.0, 20.1])
        await _seed_factors(adj, sym, [
            ("2006-08-18", 1.0), ("2006-08-22", 1.0), (step, 1.15), ("2006-12-20", 1.15),
        ])

        async def raw_fetcher(symbol, start_date, end_date):
            return "akshare", [_dq_row(symbol, d, c) for d, c in zip(dates, raw)]

        plan = await module.plan_daily_quotes(db, min_rows=3, symbols=[sym])
        assert [c["unverifiable_steps"] for c in plan["candidates"]] == [[step]]
        assert plan["candidates"][0]["exdiv_without_gap"] == 0

        result = await module.repair_daily_quotes(db, plan, raw_fetcher)

        assert [r["symbol"] for r in result["repaired"]] == [sym]
        assert (await quotes.find_one({"symbol": sym, "trade_date": "2006-08-18"}))["close"] == 10.0
    finally:
        await _cleanup(db, sym)
