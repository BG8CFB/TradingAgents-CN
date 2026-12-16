"""存量数据一致性修复工具 — 清理 2026-12 数据一致性修复合入前写入的脏数据。

四类修复（背景与操作手册见 docs/fixes/2026-12-04-external-pr-review/data-repair.md）：
1. adj-factors   stock_adj_factors 中 AKShare 旧行的 adj_factor 列存的是前复权因子，
                 同一行里的 back_adj_factor 才是累计复权因子：先全部就地改正；日线
                 历史足够长、日线区间内落有除权日、或与别的来源混存的标的，再整只
                 换成逐交易日的全量序列（同一标的的行只来自一个来源——各数据源的
                 累计因子算法不同，混在一起接缝处就是假跳空）
2. daily-quotes  被写成前复权价的日线（逐股取数路径旧缺陷）整股重拉不复权价并覆盖；
                 AKShare 日线不带昨收，按「前日 close × 前日因子 ÷ 当日因子」补
                 pre_close（除权除息日精确，实测与交易所昨收误差 < 0.01 元）
3. news          symbol="nan" 改 ""、Date 型 publish_time 按钟面转成北京时间字符串
                 （库里的数值本身就是北京时间，不做时区换算），content_hash 同步
                 重算；与新哈希撞唯一索引的行按重复内容删除
4. factor-scores 库内全部交易日按 as_of 用修复后的因子引擎重算覆盖（行上看不出是
                 哪个引擎算的，所以每次执行都重算；幂等）

安全设计：
- 默认演练：只读统计并打印修复计划，不写库、不取数、不备份；--execute 才执行
- --execute 前先用容器内 mongodump 按受影响集合备份（凭据只在容器环境变量内展开）
- 逐标的失败安全：取数失败或结果异常时不动原有数据，记入未修复清单最后汇总
- 重取的日期范围必须覆盖存量的末日与首日；更早的存量历史（代码变更、吸收合并后
  数据源只从新证券上市日起提供行情）默认同样不动，加 --truncate-uncovered-history
  才删除后再写入
- 每类修完做后置校验并打印，校验不过如实报告
- 重拉经项目回退路由；当前不可用的源（按各源自己的 is_available() 判断，如令牌
  失效的 Tushare）被排到尝试链尾部，正常路径不会为每只股票白撞一次失败调用

用法（宿主机 conda 环境，需 MongoDB 可达）：
    conda activate tradingagents
    python scripts/repair_data_consistency.py                          # 全类别演练
    python scripts/repair_data_consistency.py --only news,factor-scores  # 按类别
    python scripts/repair_data_consistency.py --symbol 000001,300750    # 限定标的
    python scripts/repair_data_consistency.py --execute                # 实际执行（先备份）
"""
import argparse
import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
from bisect import bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 宿主机维护脚本按开发语义运行：否则 .env 的 DEBUG=false 会触发生产环境
# ALLOWED_HOSTS 通配符校验直接拒绝导入（该校验针对 Web 服务，与本修复无关）
os.environ.setdefault("DEBUG", "true")

logger = logging.getLogger(__name__)

# mongodump 所在容器（凭据保存在容器环境变量 MONGO_INITDB_ROOT_USERNAME /
# MONGO_INITDB_ROOT_PASSWORD 中，只在使用处由容器内 shell 展开，不进入日志）
MONGODB_CONTAINER = "tradingagents-dev-mongodb"
BACKUP_TIMEOUT_SECONDS = 3600

CATEGORIES = ("adj-factors", "daily-quotes", "news", "factor-scores")

# 重取行数低于存量的该比例视为取数异常，拒绝写入（保留原数据）
MIN_REFETCH_RATIO = 0.8
# 复权因子「阶跃」的最小相对幅度。更小的变化不当作除权日：3 位小数的累计因子在第 4 位上
# 有 1e-5 量级的舍入抖动（实测 000004 的 4.064 ↔ 4.0639），几分钱的现金分红对应的阶跃也
# 不到 0.5%（实测 0.22%）——这些日子有没有缺口都不能说明日线是不是复权价
MATERIAL_STEP_REL_CHANGE = 0.005
# 股权分置改革期间的对价股份、定向转增：数据源的累计因子在这一天阶跃，交易所却不做除权
# （昨收 = 前一日收盘，涨跌停按前收盘计算；实测 000004 在 2006-08-21 跌停价 3.54 = 3.73 × 0.95）。
# 这段时间里的「无缺口阶跃」不复权数据同样会出现，不作为复权价证据
NO_EX_RIGHT_WINDOW = ("2005-06-06", "2008-12-31")
# 库内收盘价与数据源不复权价逐日比对的口径（除权日停牌、缺口无从比对时用）：在两边都有的
# 日期里均匀抽取 SOURCE_COMPARE_SAMPLE 天；偏差超过 max(SOURCE_PRICE_ABS_TOLERANCE,
# 价格 × SOURCE_PRICE_REL_TOLERANCE) 视为不一致。绝对下限容一分钱的舍入
SOURCE_COMPARE_SAMPLE = 30
SOURCE_PRICE_ABS_TOLERANCE = 0.011
SOURCE_PRICE_REL_TOLERANCE = 0.002
# 停牌中除权：复牌首日昨收与「停牌前收盘 × 两日因子之比」的容差（昨收按分报价）
SUSPENDED_STEP_ABS_TOLERANCE = 0.011
SUSPENDED_STEP_REL_TOLERANCE = 0.01
# 日线重拉的取数窗口向前扩展的自然日数：只为让窗口首行也能算出 pre_close
# （需要前一交易日的收盘价），扩展段不写入。与结算服务推算昨收时的回看天数
# （app/services/settlement_service.py 的 _PRE_CLOSE_LOOKBACK_DAYS）同值：按交易日历，
# 相邻两个交易日最长相隔 13 天（2004 年春节；1990 年代到 2002 年有过 17~20 天），
# 15 天覆盖 2003 年以后的全部休市间隔
PRE_CLOSE_LOOKBACK_DAYS = 15
# AKShare 因子行「稀疏 / 逐交易日」的判定，见 _is_sparse_factor_series：行数不足
# SPARSE_SERIES_MIN_ROWS、或相邻两行相隔不超过 SPARSE_ADJACENT_DAY_GAP 个自然日的占比
# 低于 PER_DAY_ADJACENT_SHARE，视为只落在除权日上的旧行
SPARSE_SERIES_MIN_ROWS = 5
SPARSE_ADJACENT_DAY_GAP = 10
PER_DAY_ADJACENT_SHARE = 0.5

# 取数函数契约：(symbol, start_date, end_date) -> (source, records)
FetchFn = Callable[[str, Optional[str], Optional[str]], Awaitable[Tuple[str, List[dict]]]]
# 因子重算函数契约：as_of 日期 -> 引擎结果 dict（含 status）
ComputeFn = Callable[[str], Awaitable[dict]]


# ============================================================
# 各类别共用的小工具
# ============================================================

def _as_day(value) -> str:
    """日线 / 复权因子的 trade_date 统一成 YYYY-MM-DD 字符串。

    库里正常是字符串；防御性地兼容 datetime 与带时间的字符串，避免拿不同类型
    做区间比较时抛 TypeError。
    """
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    return str(value)[:10]


def _is_material_step(prev_factor: float, cur_factor: float) -> bool:
    """相邻两行累计因子是否构成一次除权日阶跃（见 MATERIAL_STEP_REL_CHANGE）。"""
    return abs(cur_factor / prev_factor - 1.0) >= MATERIAL_STEP_REL_CHANGE


def _in_no_ex_right_window(day: str) -> bool:
    """阶跃日是否落在交易所不做除权的股权分置改革期间（见 NO_EX_RIGHT_WINDOW）。"""
    start, end = NO_EX_RIGHT_WINDOW
    return start <= day <= end


async def _truncate_uncovered_history(coll, symbol: str, new_start: str, category: str) -> dict:
    """按开关删除库内早于新序列首日的行，返回 {"rows", "first", "last"}（无行可删时 rows=0）。

    只用于数据源从新证券上市日起才提供行情的标的（代码变更、吸收合并）：更早的
    存量是旧行情路径写入、已无从重取的前身历史。调用方须先确认新序列覆盖了库内
    末日——末日之后的缺口是上游数据缺失，不是上市边界，不归这里处理。
    """
    bounds = await coll.aggregate([
        {"$match": {"symbol": symbol, "trade_date": {"$lt": new_start}}},
        {"$group": {
            "_id": None, "n": {"$sum": 1},
            "mn": {"$min": "$trade_date"}, "mx": {"$max": "$trade_date"},
        }},
    ]).to_list(length=1)
    if not bounds:
        return {"rows": 0, "first": None, "last": None}
    dropped = await coll.delete_many({"symbol": symbol, "trade_date": {"$lt": new_start}})
    logger.warning(
        "[%s] %s: 按开关删除数据源覆盖不到的早期历史 %d 行（%s ~ %s）",
        category, symbol, dropped.deleted_count,
        _as_day(bounds[0]["mn"]), _as_day(bounds[0]["mx"]),
    )
    return {
        "rows": dropped.deleted_count,
        "first": _as_day(bounds[0]["mn"]), "last": _as_day(bounds[0]["mx"]),
    }


# ============================================================
# 类别 1：adj-factors（AKShare 旧行的前复权基准改正 + 同一标的单一来源）
# ============================================================

async def plan_adj_factors(
    db,
    symbols: Optional[List[str]] = None,
    refetch_hint: Optional[List[str]] = None,
    quote_windows: Optional[Dict[str, Tuple[str, str]]] = None,
) -> dict:
    """扫描 stock_adj_factors，给每个带 AKShare 旧行的标的定处理方式。

    AKShare 旧行的形态（开发库 66,549 行实测完全一致）：``adj_factor`` 列存的是
    前复权因子（用错了列，基准随取数日漂移），同一行里的 ``back_adj_factor``
    才是累计复权因子，且与现行代码取的新浪累计因子数值一致（同一口径）。

    处理方式（先对全部 AKShare 旧行做 ①，再按需做 ② 或 ③）：
    ① 就地改正：能换算的行 ``adj_factor := back_adj_factor``，不联网、不丢行
    ② 整只换成逐交易日的全量序列：日线历史足够长（refetch_hint）、或日线区间内
       落有除权日的稀疏旧行标的（quote_windows 内有该标的的因子行），经回退路由重拉。
       就地改正后留下的是除权日上的稀疏行，因子引擎靠「窗口前最近一行前向填充」
       能用，但逐交易日一行才是这个域的约定
    ③ 混存标的（同时有别的来源的行）同样整只换成全量序列：各数据源的累计因子
       算法不同（同一只股票同一天，Tushare 与东方财富 / 新浪相差约一成，比值还随
       历史变化），同一标的的行必须只来自一个来源；换不成时删掉 AKShare 行、保留
       原来源
    换算不了的 AKShare 行（没有合法的 back_adj_factor）作废。
    混存标的的保留源存在非法因子（null / 非正数）→ 拒绝动手。

    quote_windows: {symbol: (首个日线日, 最后一个日线日)}，由 plan_daily_quotes 给出。
    """
    from app.data.storage.mongo.collections import get_collection_name

    hint = set(refetch_hint or [])
    windows = quote_windows or {}
    coll = db[get_collection_name("adj_factors", "CN")]
    scope = {"symbol": {"$in": symbols}} if symbols else {}

    ak_by_symbol: Dict[str, dict] = {}
    async for doc in coll.aggregate([
        {"$match": {**scope, "data_source": "akshare"}},
        {"$group": {
            "_id": "$symbol",
            "n": {"$sum": 1},
            "convertible": {"$sum": {"$cond": [{"$and": [
                {"$ne": ["$back_adj_factor", None]},
                {"$gt": ["$back_adj_factor", 0]},
                {"$ne": ["$adj_factor", "$back_adj_factor"]},
            ]}, 1, 0]}},
            "unconvertible": {"$sum": {"$cond": [{"$or": [
                {"$eq": ["$back_adj_factor", None]},
                {"$lte": ["$back_adj_factor", 0]},
            ]}, 1, 0]}},
            "dates": {"$push": "$trade_date"},
        }},
    ]):
        ak_by_symbol[doc["_id"]] = doc

    sources_by_symbol: Dict[str, Dict[str, dict]] = {}
    async for doc in coll.aggregate([
        {"$match": scope},
        {"$group": {
            "_id": {"symbol": "$symbol", "source": "$data_source"},
            "n": {"$sum": 1},
            "invalid": {"$sum": {"$cond": [{"$or": [
                {"$eq": ["$adj_factor", None]},
                {"$lte": ["$adj_factor", 0]},
            ]}, 1, 0]}},
        }},
    ]):
        sym = doc["_id"]["symbol"]
        sources_by_symbol.setdefault(sym, {})[doc["_id"]["source"]] = {
            "n": doc["n"], "invalid": doc["invalid"],
        }

    replace_symbols: List[str] = []
    in_window_symbols: List[str] = []
    mixed_symbols: List[str] = []
    mixed_akshare_rows = 0
    purge_symbols: List[str] = []
    refused: List[dict] = []
    for sym, sources in sorted(sources_by_symbol.items()):
        ak = sources.get("akshare")
        if not ak:
            continue
        ak_info = ak_by_symbol.get(sym, {})
        others = {s: g for s, g in sources.items() if s != "akshare"}
        if others:
            bad_kept = [
                f"{s}(非法因子 {g['invalid']} 行)" for s, g in others.items() if g["invalid"]
            ]
            if bad_kept:
                refused.append({
                    "symbol": sym,
                    "reason": "保留源存在非法因子: " + "; ".join(bad_kept),
                })
                continue
            mixed_symbols.append(sym)
            mixed_akshare_rows += ak["n"]
            replace_symbols.append(sym)
            continue
        in_quote_window = sym in windows and any(
            windows[sym][0] <= _as_day(d) <= windows[sym][1] for d in ak_info.get("dates", [])
        )
        # 只重拉稀疏旧行：已经换成逐交易日全量序列的标的行数稠密，不再进清单，脚本可以重复执行
        if _is_sparse_factor_series(ak_info) and (sym in hint or in_quote_window):
            replace_symbols.append(sym)
            if sym not in hint:
                in_window_symbols.append(sym)
        elif ak_info.get("unconvertible"):
            # 换算不了的行作废；没有日线、或日线区间内没有除权日，不需要重拉
            purge_symbols.append(sym)

    source_ranges: Dict[str, dict] = {}
    async for doc in coll.aggregate([
        {"$match": scope},
        {"$group": {
            "_id": "$data_source",
            "symbols": {"$addToSet": "$symbol"},
            "rows": {"$sum": 1},
            "mn": {"$min": "$adj_factor"},
            "mx": {"$max": "$adj_factor"},
        }},
    ]):
        source_ranges[doc["_id"]] = {
            "symbols": len(doc["symbols"]), "rows": doc["rows"],
            "min": doc["mn"], "max": doc["mx"],
        }

    return {
        "replace_symbols": replace_symbols,
        "in_window_symbols": in_window_symbols,
        "mixed_symbols": mixed_symbols,
        "mixed_akshare_rows": mixed_akshare_rows,
        "in_place_rows": sum(a["convertible"] for a in ak_by_symbol.values()),
        "purge_symbols": purge_symbols,
        "purge_rows": sum(ak_by_symbol[s]["unconvertible"] for s in purge_symbols),
        "refused": refused,
        "source_ranges": source_ranges,
    }


def _is_sparse_factor_series(ak_info: dict) -> bool:
    """一个标的的 AKShare 因子行是不是只落在除权日上的稀疏序列（而非逐交易日一行）。

    逐交易日一行时，相邻两行相隔不超过 SPARSE_ADJACENT_DAY_GAP 个自然日（周末、长假；
    长期停牌的标的这个占比会低一些，但仍在半数以上），行数也远多于
    SPARSE_SERIES_MIN_ROWS；稀疏旧行只有除权日，相邻两行通常相隔数月数年。
    """
    days = sorted(_as_day(d) for d in ak_info.get("dates", []))
    if len(days) < SPARSE_SERIES_MIN_ROWS:
        return True
    adjacent = sum(
        1 for a, b in zip(days, days[1:])
        if (date.fromisoformat(b) - date.fromisoformat(a)).days <= SPARSE_ADJACENT_DAY_GAP
    )
    return adjacent < (len(days) - 1) * PER_DAY_ADJACENT_SHARE


def _log_plan_adj_factors(plan: dict) -> None:
    logger.info(
        "[adj-factors] 判定：data_source=akshare 的旧行 adj_factor 列存的是前复权因子"
        "（基准随取数日漂移），同一行里的 back_adj_factor 才是累计复权因子"
    )
    logger.info(
        "[adj-factors] (1) 就地改正 %d 行：adj_factor 换成 back_adj_factor（不联网、不丢行）",
        plan["in_place_rows"],
    )
    long_history = [s for s in plan["replace_symbols"]
                    if s not in plan["in_window_symbols"] and s not in plan["mixed_symbols"]]
    logger.info(
        "[adj-factors] (2) 整只换成逐交易日的全量序列：日线历史足够长的 %d 只、"
        "日线区间内落有除权日的 %d 只%s",
        len(long_history), len(plan["in_window_symbols"]),
        f"（{', '.join(plan['in_window_symbols'][:20])}）" if plan["in_window_symbols"] else "",
    )
    logger.info(
        "[adj-factors] (3) 混存标的 %d 只 / %d 行 AKShare 行：同样整只换成全量序列"
        "（各数据源的累计因子算法不同，同一标的的行必须只来自一个来源；换不成时"
        "删掉 AKShare 行、保留原来源）",
        len(plan["mixed_symbols"]), plan["mixed_akshare_rows"],
    )
    logger.info(
        "[adj-factors] 换算不了（没有合法的累计因子）、直接作废：%d 只 / %d 行",
        len(plan["purge_symbols"]), plan["purge_rows"],
    )
    for src, r in plan["source_ranges"].items():
        logger.info(
            "[adj-factors] 源分布 %s: %d 标的 / %d 行，因子值域 [%s, %s]",
            src, r["symbols"], r["rows"], r["min"], r["max"],
        )
    for r in plan["refused"][:20]:
        logger.warning("[adj-factors] 拒绝动手: %s（%s）", r["symbol"], r["reason"])


def _valid_hfq_record(rec: dict) -> bool:
    """重拉结果的单行合法性：累计复权因子非空且为正数。

    首个除权事件之前为 1，常规送转只增；破产重整、缩股时数据源会把整段因子按比例
    下移（实测 600381：东方财富降到 1.0175，BaoStock 降到 0.893），所以不拿 1 当下界。
    """
    v = rec.get("adj_factor")
    if v is None:
        return False
    try:
        return float(v) > 0
    except (TypeError, ValueError):
        return False


async def _truncate_factor_history(coll, symbol: str, records: List[dict]) -> dict:
    """整只替换前的截断：新序列首日晚于库内首日、且仍覆盖库内末日时，删掉库内更早的因子行。

    末日没覆盖时不截断，交给 replace_symbol 的覆盖校验去拒绝。返回值同
    _truncate_uncovered_history；不需要截断时返回空字典。
    """
    new_dates = sorted(_as_day(r["trade_date"]) for r in records)
    bounds = await coll.aggregate([
        {"$match": {"symbol": symbol}},
        {"$group": {"_id": None, "mn": {"$min": "$trade_date"}, "mx": {"$max": "$trade_date"}}},
    ]).to_list(length=1)
    if not bounds:
        return {}
    stored_first, stored_last = _as_day(bounds[0]["mn"]), _as_day(bounds[0]["mx"])
    if new_dates[0] <= stored_first or new_dates[-1] < stored_last:
        return {}
    return await _truncate_uncovered_history(coll, symbol, new_dates[0], "adj-factors")


async def repair_adj_factors(
    db, plan: dict, fetch_fn: FetchFn, symbols: Optional[List[str]] = None,
    allow_truncation: bool = False,
) -> dict:
    """执行 adj-factors 修复：就地改正 → 作废换算不了的行 → 按计划整只替换。

    失败安全：整只替换的标的取数失败或结果异常时不替换——纯 AKShare 标的保留
    就地改正后的行；混存标的退而删掉 AKShare 行、保留原来源（仍是单一来源）。
    单机版 MongoDB 没有事务：整只替换先写新来源的行、再删别的来源的旧行，中断时
    最坏留下「两个来源并存」的旧行，重跑本类别即收敛。

    allow_truncation：新序列首日晚于库内首日（数据源只从新证券上市日起提供）时，
    先删掉库内更早的行再整只替换；新序列连库内末日都没覆盖时照常拒绝。
    """
    from app.data.storage.mongo.collections import get_collection_name
    from app.data.storage.mongo.repositories.adj_factors_repo import AdjFactorsRepo

    coll = db[get_collection_name("adj_factors", "CN")]
    repo = AdjFactorsRepo()
    scope = {"symbol": {"$in": symbols}} if symbols else {}
    purge_filter = {
        **scope, "data_source": "akshare",
        "$or": [{"back_adj_factor": None}, {"back_adj_factor": {"$lte": 0}}],
    }

    in_place = await coll.update_many(
        {
            **scope, "data_source": "akshare",
            "back_adj_factor": {"$ne": None, "$gt": 0},
            "$expr": {"$ne": ["$adj_factor", "$back_adj_factor"]},
        },
        [{"$set": {"adj_factor": "$back_adj_factor", "updated_at": "$$NOW"}}],
    )
    in_place_rows = in_place.modified_count
    logger.info("[adj-factors] 就地改正 %d 行", in_place_rows)

    purged_rows = 0
    if plan["purge_symbols"]:
        purged = await coll.delete_many(
            {**purge_filter, "symbol": {"$in": plan["purge_symbols"]}}
        )
        purged_rows = purged.deleted_count
        logger.info("[adj-factors] 作废换算不了的 AKShare 行 %d 行", purged_rows)

    replaced: List[dict] = []
    kept_source: List[dict] = []
    unfixed: List[dict] = []
    for sym in plan["replace_symbols"]:
        reason = ""
        records: List[dict] = []
        source = None
        try:
            source, records = await fetch_fn(sym, None, None)
        except Exception as exc:
            reason = f"取数失败: {exc}"
        if not reason and not records:
            reason = "取数返回空"
        if not reason:
            bad = [
                r for r in records
                if not _valid_hfq_record(r)
                or r.get("symbol") != sym
                or not r.get("trade_date")
            ]
            if bad:
                reason = f"取数结果含非法行 {len(bad)}/{len(records)}（因子缺失 / 非正数 / 标的不符）"
        truncated: dict = {}
        if not reason and allow_truncation:
            truncated = await _truncate_factor_history(coll, sym, records)
        written = 0
        if not reason:
            try:
                written = await repo.replace_symbol(sym, records, market="CN")
            except ValueError as exc:
                # 仓储的覆盖校验：新序列没有覆盖库内首末日（截断或比库里的旧）
                reason = f"整只替换被拒: {exc}"
        if reason:
            if sym in plan["mixed_symbols"]:
                dropped = await coll.delete_many({"symbol": sym, "data_source": "akshare"})
                kept_source.append({
                    "symbol": sym, "deleted_akshare_rows": dropped.deleted_count, "reason": reason,
                })
                logger.warning(
                    "[adj-factors] %s 换不成单一来源的全量序列（%s），已删 AKShare 行 %d、保留原来源",
                    sym, reason, dropped.deleted_count,
                )
                continue
            stale = await coll.delete_many({**purge_filter, "symbol": sym})
            unfixed.append({
                "symbol": sym,
                "reason": f"{reason}（保留就地改正后的行，作废换算不了的 {stale.deleted_count} 行）",
            })
            continue
        if written <= 0:
            unfixed.append({"symbol": sym, "reason": "写入 0 行，请重跑本类别"})
            continue
        replaced.append({
            "symbol": sym, "rows": len(records), "written": written, "source": source,
            "history_truncated": truncated.get("rows", 0),
        })
        logger.info("[adj-factors] %s: 整只换成 %s 的全量序列 %d 行", sym, source, len(records))

    return {
        "in_place_rows": in_place_rows,
        "purged_rows": purged_rows,
        "replaced": replaced,
        "kept_source": kept_source,
        "unfixed": unfixed,
    }


async def validate_adj_factors(db, symbols: Optional[List[str]] = None) -> dict:
    """后置校验：同一标的不混源；AKShare 行的 adj_factor 与 back_adj_factor 一致；
    没有非法因子（空或非正数）。

    不按因子曲线的形状判断：数据源的累计因子在破产重整、缩股时会整体下移
    （实测 600381 在 2014 年 ×0.124，东方财富与 BaoStock 一致），「升上去又回到
    起点附近」是真实数据。两种基准混存由来源和口径两项精确判定，覆盖了全部已知形态。
    """
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("adj_factors", "CN")]
    scope = {"symbol": {"$in": symbols}} if symbols else {}

    multi_source: List[str] = []
    src_pipeline: List[dict] = [{"$match": scope}] if scope else []
    src_pipeline.append({"$group": {
        "_id": "$symbol",
        "sources": {"$addToSet": "$data_source"},
    }})
    async for doc in coll.aggregate(src_pipeline):
        if len(doc["sources"]) > 1:
            multi_source.append(doc["_id"])

    inconsistent = await coll.count_documents({
        **scope, "data_source": "akshare",
        "back_adj_factor": {"$ne": None, "$gt": 0},
        "$expr": {"$ne": ["$adj_factor", "$back_adj_factor"]},
    })
    invalid = await coll.count_documents({
        **scope, "$or": [{"adj_factor": None}, {"adj_factor": {"$lte": 0}}],
    })

    ok = not multi_source and inconsistent == 0 and invalid == 0
    return {
        "ok": ok,
        "multi_source_symbols": multi_source,
        "inconsistent_akshare_rows": inconsistent,
        "invalid_rows": invalid,
    }


# ============================================================
# 类别 2：daily-quotes（长历史前复权价重拉）
# ============================================================

async def _step_gap_findings(db, symbol: str) -> dict:
    """逐个除权日核对日线昨收有没有缺口。

    除权日 = 复权因子阶跃幅度达到 MATERIAL_STEP_REL_CHANGE 的日期。不复权价在除权日的
    昨收是除权参考价，与前一日收盘之间有缺口；复权价把缺口抹平了。返回
    {"events": 可判定的除权日数, "no_gap_dates": 其中没有缺口的日期,
    "no_pre_close": 昨收或前收缺失、无法核对的除权日数,
    "unverifiable_steps": 落在首末行情日之间、库内无从判断的除权日,
    "comparable": 可比对的相邻日对数, "gaps": 其中有缺口的日对数}。

    除权日当天没有行情行（停牌中除权）时改看停牌前后第一个交易日：复牌首日昨收等于
    停牌前收盘 → 复权价；等于「停牌前收盘 × 两日因子之比」→ 不复权价；两者都不是
    （重组后复牌等）→ 库内无从判断，记入 unverifiable_steps。

    股权分置改革期间（NO_EX_RIGHT_WINDOW）交易所不做除权，当天的行情行两种口径都是
    「无缺口」，不作为证据；但停牌中的除权仍按上面的办法判断，只是「昨收等于停牌前
    收盘」时同样只能记为无从判断。

    只看「有没有缺口」不够：开发库里多数标的是「早期前复权历史 + 近期批量同步写入的
    不复权行」的混合序列，近期有缺口、早期没有。所以证据要看除权日——只要有一个
    除权日没有缺口，序列里就含复权价。
    """
    from app.data.storage.mongo.collections import get_collection_name

    step_days: Dict[str, bool] = {}  # 阶跃日 -> 是否落在交易所不做除权的期间
    factor_rows: List[Tuple[str, float]] = []
    async for a in db[get_collection_name("adj_factors", "CN")].find(
        {"symbol": symbol}, {"trade_date": 1, "adj_factor": 1}
    ).sort("trade_date", 1):
        factor = a.get("adj_factor")
        if factor is None:
            continue
        day = _as_day(a["trade_date"])
        if factor_rows and _is_material_step(factor_rows[-1][1], float(factor)):
            step_days[day] = _in_no_ex_right_window(day)
        factor_rows.append((day, float(factor)))
    factor_days = [d for d, _ in factor_rows]

    def _factor_as_of(day: str) -> float:
        """≤ day 的最近一行因子（阶跃语义）；首个因子行之前按基准 1.0。"""
        i = bisect_right(factor_days, day)
        return factor_rows[i - 1][1] if i else 1.0

    quotes = [
        (_as_day(q["trade_date"]), q.get("close"), q.get("pre_close"))
        async for q in db[get_collection_name("daily_quotes", "CN")].find(
            {"symbol": symbol}, {"trade_date": 1, "close": 1, "pre_close": 1}
        ).sort("trade_date", 1)
    ]
    findings = {
        "events": 0, "no_gap_dates": [], "no_pre_close": 0, "comparable": 0, "gaps": 0,
        "unverifiable_steps": [],
    }
    quote_days = {q[0] for q in quotes}
    for d, no_ex_right in sorted(step_days.items()):
        if not quotes or not quotes[0][0] < d < quotes[-1][0] or d in quote_days:
            continue
        # 停牌中除权：除权日当天没有行情行，改看停牌前后第一个交易日（昨收 / 前收）
        before = max((q for q in quotes if q[0] < d), key=lambda q: q[0])
        after = min((q for q in quotes if q[0] > d), key=lambda q: q[0])
        close_before, pre_after = before[1], after[2]
        if close_before is None or pre_after is None:
            findings["unverifiable_steps"].append(d)
        elif abs(float(pre_after) - float(close_before)) <= 1e-9:
            if no_ex_right:
                findings["unverifiable_steps"].append(d)
            else:
                findings["no_gap_dates"].append(d)
        else:
            # 不复权价：停牌期间除权，复牌首日的昨收 = 停牌前收盘 × 两日因子之比
            expected = float(close_before) * _factor_as_of(before[0]) / _factor_as_of(after[0])
            if abs(float(pre_after) - expected) > max(SUSPENDED_STEP_ABS_TOLERANCE,
                                                      SUSPENDED_STEP_REL_TOLERANCE * expected):
                findings["unverifiable_steps"].append(d)
    for prev, cur in zip(quotes, quotes[1:]):
        if cur[0] not in step_days or step_days[cur[0]]:
            continue
        prev_close, pre_close = prev[1], cur[2]
        if prev_close is None or pre_close is None:
            findings["no_pre_close"] += 1
            continue
        has_gap = abs(float(pre_close) - float(prev_close)) > 1e-6 * max(1.0, abs(float(prev_close)))
        findings["events"] += 1
        if not has_gap:
            findings["no_gap_dates"].append(cur[0])
    for prev, cur in zip(quotes, quotes[1:]):
        prev_close, pre_close = prev[1], cur[2]
        if prev_close is None or pre_close is None:
            continue
        findings["comparable"] += 1
        findings["gaps"] += 1 if abs(float(pre_close) - float(prev_close)) > 1e-6 * max(
            1.0, abs(float(prev_close))) else 0
    return findings


def _contains_adjusted_prices(findings: dict) -> bool:
    """按 _step_gap_findings 的结果判断序列是否进候选。

    有无缺口的除权日 → 含复权价。库内无从判断的停牌除权日同样进候选，由
    repair_daily_quotes 在执行时拿数据源的不复权价比对后再决定。
    两者都没有时不判为候选：「长历史里一个缺口都没有」并不说明是复权价
    （实测 000004 二十五年的不复权数据里，阶跃只有几分钱的现金分红和股权分置改革
    期间的对价），这类标的无从判断，不重拉。
    """
    return bool(findings["no_gap_dates"] or findings["unverifiable_steps"])


async def plan_daily_quotes(
    db, min_rows: int = 150, symbols: Optional[List[str]] = None
) -> dict:
    """扫描 stock_daily_quotes，找出被写成前复权价的标的。

    判定 = 行数 > min_rows（逐股取数路径写入的才有长历史，批量调度路径只有零星行；
    阈值可用 --min-rows 调整）**且**序列里含复权价（见 _step_gap_findings）。两个条件
    缺一不可：只看行数的话，批量同步累积超过 min_rows 个交易日之后，全市场都会被
    当成候选——那是不复权的正确数据，重拉只会把交易所公布的昨收换成公式值。
    除权日当天没有行情行的标的也进候选（见 _contains_adjusted_prices），执行时与数据源
    比对后才决定是否重拉。修复过的标的在每个除权日都有了缺口，所以本脚本可以重复执行。

    同时返回全市场每只股票的日线区间 quote_windows（复权因子分类要用）。
    """
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("daily_quotes", "CN")]
    pipeline: List[dict] = []
    if symbols:
        pipeline.append({"$match": {"symbol": {"$in": symbols}}})
    pipeline.append({"$group": {
        "_id": "$symbol",
        "n": {"$sum": 1},
        "first": {"$min": "$trade_date"},
        "last": {"$max": "$trade_date"},
        "sources": {"$addToSet": "$data_source"},
        "pre_close_present": {"$sum": {"$cond": [{"$gt": ["$pre_close", None]}, 1, 0]}},
    }})
    quote_windows: Dict[str, Tuple[str, str]] = {}
    candidates: List[dict] = []
    skipped: Dict[str, str] = {}
    scanned = 0
    async for doc in coll.aggregate(pipeline):
        scanned += 1
        first, last = _as_day(doc["first"]), _as_day(doc["last"])
        quote_windows[doc["_id"]] = (first, last)
        if doc["n"] <= min_rows:
            continue
        findings = await _step_gap_findings(db, doc["_id"])
        if not _contains_adjusted_prices(findings):
            skipped[doc["_id"]] = "unadjusted" if findings["gaps"] else "undetermined"
            continue
        candidates.append({
            "symbol": doc["_id"], "rows": doc["n"],
            "first": first, "last": last,
            "sources": sorted(s for s in doc["sources"] if s),
            "pre_close_present": doc["pre_close_present"],
            "exdiv_events": findings["events"],
            "exdiv_without_gap": len(findings["no_gap_dates"]),
            "unverifiable_steps": findings["unverifiable_steps"],
        })
    candidates.sort(key=lambda c: c["symbol"])
    return {
        "candidates": candidates,
        "skipped": dict(sorted(skipped.items())),
        "scanned_symbols": scanned,
        "min_rows": min_rows,
        "quote_windows": quote_windows,
    }


def _log_plan_daily_quotes(plan: dict) -> None:
    logger.info(
        "[daily-quotes] 判定：行数 > %d，且除权日（复权因子阶跃幅度 ≥ %.1f%% 的日子）里"
        "至少有一天「昨收 == 前一日收盘」没有缺口的标的，序列里含逐股取数路径写入的前复权价"
        "（股权分置改革期间 %s ~ %s 交易所不做除权，当天的无缺口不算；停牌中的除权库内"
        "判断不了的，执行时与数据源的不复权价比对后再定）",
        plan["min_rows"], MATERIAL_STEP_REL_CHANGE * 100, *NO_EX_RIGHT_WINDOW,
    )
    logger.info(
        "[daily-quotes] 命中 %d 只 / 合计 %d 行：整股经回退路由重拉不复权价后覆盖；"
        "AKShare 日线不带昨收，按「前日 close × 前日因子 ÷ 当日因子」补 pre_close",
        len(plan["candidates"]), sum(c["rows"] for c in plan["candidates"]),
    )
    by_reason: Dict[str, int] = {}
    for reason in plan["skipped"].values():
        by_reason[reason] = by_reason.get(reason, 0) + 1
    logger.info(
        "[daily-quotes] 行数够但不含复权价、跳过 %d 只（其中除权日都有缺口的不复权数据 %d 只，"
        "无从判断 %d 只）",
        len(plan["skipped"]),
        by_reason.get("unadjusted", 0), by_reason.get("undetermined", 0),
    )
    for c in plan["candidates"][:20]:
        logger.info(
            "[daily-quotes]   %s: %d 行（%s ~ %s，源 %s，pre_close 非空 %d，"
            "无缺口的除权日 %d/%d，停牌无从比对的除权日 %d）",
            c["symbol"], c["rows"], c["first"], c["last"], ",".join(c["sources"]),
            c["pre_close_present"], c["exdiv_without_gap"], c["exdiv_events"],
            len(c["unverifiable_steps"]),
        )


def _shift_date(day: str, days: int) -> str:
    """YYYY-MM-DD 字符串平移 days 天（用于取数窗口向前扩展）。"""
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


async def _fill_pre_close(adj_coll, sym: str, records: List[dict]) -> int:
    """为缺 pre_close 的日线行按「前日 close × 前日因子 ÷ 当日因子」补昨收。

    AKShare 日线（东财 / 新浪）不返回昨收列，而结算等功能依赖该字段。公式在
    除权除息日也精确：后复权 close × 因子两日相等，比值即除权参考价系数
    （2026-12-04 实测 300750 除权日：计算 440.6935 vs 交易所昨收 440.69）。
    因子取 ≤ 当日的最近一行（阶跃语义，与因子引擎一致）；首个因子行之前没有除权
    事件，因子按基准 1.0 处理。records 需已按 trade_date 升序。返回补充的行数。
    """
    factors: Dict[str, float] = {}
    async for a in adj_coll.find(
        {"symbol": sym}, {"trade_date": 1, "adj_factor": 1}
    ).sort("trade_date", 1):
        if a.get("adj_factor") is not None:
            factors[a["trade_date"]] = float(a["adj_factor"])
    factor_dates = sorted(factors)

    filled = 0
    prev_close: Optional[float] = None
    prev_factor: Optional[float] = None
    cur_factor: Optional[float] = None
    fi = 0
    for rec in records:
        d = rec["trade_date"]
        while fi < len(factor_dates) and factor_dates[fi] <= d:
            cur_factor = factors[factor_dates[fi]]
            fi += 1
        if rec.get("pre_close") is None and prev_close is not None:
            # 首个因子行之前按基准 1.0：首个除权日的昨收才会带上缺口
            # （缺因子时退化成前日收盘，会把缺口抹平）
            prev_f = prev_factor if prev_factor else 1.0
            cur_f = cur_factor if cur_factor else 1.0
            rec["pre_close"] = round(prev_close * prev_f / cur_f, 2)
            filled += 1
        close = rec.get("close")
        prev_close = float(close) if close is not None else None
        prev_factor = cur_factor
    return filled


def _compare_closes(stored_closes: Dict[str, float], records: List[dict]) -> dict:
    """库内收盘价与数据源的不复权收盘价逐日比对，判断库内存量是不是复权价。

    stored_closes: {日期: 库内收盘价}，只放除权日之前的日期——复权价把此前整段历史按
    最新因子缩放过，不复权价则与数据源一致。records: 数据源返回的行。在两边都有的
    日期里均匀抽取至多 SOURCE_COMPARE_SAMPLE 天，返回
    {"compared", "mismatched", "max_rel_diff", "samples": 前 3 个不一致的 (日期, 库内, 数据源)}。
    """
    refetch = {_as_day(r["trade_date"]): r.get("close") for r in records}
    common = sorted(d for d in stored_closes if refetch.get(d) is not None)
    if len(common) > SOURCE_COMPARE_SAMPLE:
        stride = len(common) / SOURCE_COMPARE_SAMPLE
        common = [common[int(i * stride)] for i in range(SOURCE_COMPARE_SAMPLE)]
    result = {"compared": len(common), "mismatched": 0, "max_rel_diff": 0.0, "samples": []}
    for d in common:
        stored, fresh = float(stored_closes[d]), float(refetch[d])
        diff = abs(stored - fresh)
        result["max_rel_diff"] = max(result["max_rel_diff"], diff / fresh if fresh else 0.0)
        if diff > max(SOURCE_PRICE_ABS_TOLERANCE, abs(fresh) * SOURCE_PRICE_REL_TOLERANCE):
            result["mismatched"] += 1
            if len(result["samples"]) < 3:
                result["samples"].append((d, stored, fresh))
    return result


async def repair_daily_quotes(
    db, plan: dict, fetch_fn: FetchFn, allow_truncation: bool = False,
) -> dict:
    """执行 daily-quotes 修复。失败安全：行数不足 80% 或取数失败的标的不动原数据。

    取数窗口比库内现存范围向前多拉 PRE_CLOSE_LOOKBACK_DAYS 个自然日，只为让
    窗口首行也能算出 pre_close（需要前一交易日收盘）；扩展段不写入。
    写入前先校验：重取行数不低于存量的 80%，日期范围覆盖存量的末日与（默认）首日——
    覆盖不全就不动原数据（留下的旧值会和新值在同一标的内混存两种口径）。末日没覆盖
    时无论如何都拒绝：那是上游数据缺失，不是上市边界。
    allow_truncation：新序列首日晚于存量首日、但覆盖了存量末日时（数据源只从新证券
    上市日起提供行情的标的），先删掉存量里更早的行再写入；行数基线只算覆盖到的部分。
    原子性说明：先校验再写入；先 upsert 覆盖（绝大多数行同键重写），再删除
    取数区间内未被覆盖的旧行（停牌日等残留的前复权值）。中断时最坏留下
    「少量旧值残留」，重跑本类别即收敛。
    """
    from app.data.storage.mongo.collections import get_collection_name
    from app.data.storage.mongo.repositories.daily_quotes_repo import DailyQuotesRepo

    coll = db[get_collection_name("daily_quotes", "CN")]
    adj_coll = db[get_collection_name("adj_factors", "CN")]
    repo = DailyQuotesRepo()
    repaired: List[dict] = []
    unfixed: List[dict] = []
    verified_clean: List[dict] = []

    for c in plan["candidates"]:
        sym, old_n = c["symbol"], c["rows"]
        fetch_start = _shift_date(c["first"], -PRE_CLOSE_LOOKBACK_DAYS)
        try:
            source, records = await fetch_fn(sym, fetch_start, c["last"])
        except Exception as exc:
            unfixed.append({"symbol": sym, "reason": f"取数失败: {exc}"})
            continue
        bad = [r for r in records if r.get("symbol") != sym or not r.get("trade_date")]
        if bad:
            unfixed.append({
                "symbol": sym,
                "reason": f"取数结果含非法行 {len(bad)}/{len(records)}（标的不符 / 缺日期）",
            })
            continue
        records.sort(key=lambda r: _as_day(r["trade_date"]))
        in_window = [
            r for r in records if c["first"] <= _as_day(r["trade_date"]) <= c["last"]
        ]
        if not c["exdiv_without_gap"] and c["unverifiable_steps"]:
            # 库内没有可比对缺口的除权日：拿数据源的不复权价比对除权日之前的收盘价
            before = c["unverifiable_steps"][0]
            stored_closes = {
                _as_day(q["trade_date"]): q["close"]
                async for q in coll.find(
                    {"symbol": sym, "trade_date": {"$lt": before}, "close": {"$ne": None}},
                    {"trade_date": 1, "close": 1},
                )
            }
            comparison = _compare_closes(stored_closes, in_window)
            if comparison["compared"] and not comparison["mismatched"]:
                verified_clean.append({"symbol": sym, "source": source, **comparison})
                logger.info(
                    "[daily-quotes] %s: 除权日停牌、缺口无从比对；除权日之前的收盘价与数据源"
                    "不复权价一致（比对 %d 天），无需重拉（源 %s）",
                    sym, comparison["compared"], source,
                )
                continue
            logger.info(
                "[daily-quotes] %s: 除权日停牌、缺口无从比对；除权日之前的收盘价与数据源不复权价"
                "不一致（比对 %d 天，其中 %d 天不同，最大偏差 %.2f%%: %s），按复权价重拉",
                sym, comparison["compared"], comparison["mismatched"],
                comparison["max_rel_diff"] * 100, comparison["samples"],
            )
        new_dates = sorted({_as_day(r["trade_date"]) for r in in_window})
        uncovered = (
            f"重取的日期范围没有覆盖存量: 新 {new_dates[0]}~{new_dates[-1]}"
            f" vs 存量 {c['first']}~{c['last']}" if new_dates else
            f"重取结果在存量区间 {c['first']}~{c['last']} 内没有行"
        )
        if not new_dates or new_dates[-1] < c["last"]:
            unfixed.append({"symbol": sym, "reason": uncovered})
            continue
        # 新数据默认还要覆盖存量的首日：只覆盖后一段的话，前面留下的旧行（前复权价）
        # 会和写进去的不复权价在同一标的内混存两种口径
        starts_later = new_dates[0] > c["first"]
        if starts_later and not allow_truncation:
            unfixed.append({"symbol": sym, "reason": uncovered})
            continue
        early_filter = {"symbol": sym, "trade_date": {"$lt": new_dates[0]}}
        base_n = old_n
        if starts_later:
            base_n = old_n - await coll.count_documents(early_filter)
        if len(in_window) < int(base_n * MIN_REFETCH_RATIO):
            unfixed.append({
                "symbol": sym,
                "reason": f"重取行数异常: 窗口内 {len(in_window)} < 存量 {base_n} × {MIN_REFETCH_RATIO}",
            })
            continue
        filled = await _fill_pre_close(adj_coll, sym, records)
        truncated: dict = {}
        if starts_later:
            early_present = await coll.count_documents({**early_filter, "pre_close": {"$ne": None}})
            truncated = await _truncate_uncovered_history(coll, sym, new_dates[0], "daily-quotes")
            truncated["pre_close_present"] = early_present
        written = await repo.upsert_many(in_window, market="CN")
        stale = await coll.delete_many({
            "symbol": sym,
            "trade_date": {"$gte": new_dates[0], "$lte": new_dates[-1], "$nin": new_dates},
        })
        repaired.append({
            "symbol": sym, "fetched": len(records), "written": written,
            "stale_deleted": stale.deleted_count, "pre_close_filled": filled,
            "source": source,
            "history_truncated": truncated.get("rows", 0),
            "truncated_pre_close_present": truncated.get("pre_close_present", 0),
        })
        logger.info(
            "[daily-quotes] %s: 重拉 %d 行 / 覆盖 %d / 补昨收 %d / 清理残留 %d / 删除早期历史 %d（源 %s）",
            sym, len(records), written, filled, stale.deleted_count,
            truncated.get("rows", 0), source,
        )

    return {"repaired": repaired, "unfixed": unfixed, "verified_clean": verified_clean}


async def validate_daily_quotes(
    db, candidates: List[dict], truncated: Optional[Dict[str, dict]] = None,
) -> dict:
    """后置校验：行数不明显减少；pre_close 非空率不低于重拉前；除权除息日的昨收与
    前收之间有缺口（除权日的口径同 _step_gap_findings）。

    缺口口径：不复权数据在除权日的 pre_close 是交易所除权参考价，应不同于
    前一日 close（前复权数据则连续无缺口）。pre_close 缺失的行无法核验缺口，
    单独列出不算失败（非空率下降才算失败）。

    truncated: {symbol: {"rows", "pre_close_present"}}，本轮按开关删掉早期历史的标的。
    它们的行数与非空率基线扣掉被删的行和新的首日（上市首日没有前一交易日，昨收
    无从补）；旧数据在首日那一行按「带昨收」计，最多多容忍一行缺失。
    """
    from app.data.storage.mongo.collections import get_collection_name

    quote_coll = db[get_collection_name("daily_quotes", "CN")]
    truncated = truncated or {}

    row_shrink: List[dict] = []
    pre_close_drop: List[dict] = []
    missing_gap: Dict[str, List[str]] = {}
    no_pre_close: Dict[str, int] = {}
    checked_gaps = 0

    for c in candidates:
        sym = c["symbol"]
        base_rows, base_present = c["rows"], c["pre_close_present"]
        after_filter = {"symbol": sym}
        if sym in truncated:
            first = await quote_coll.find_one(after_filter, {"trade_date": 1}, sort=[("trade_date", 1)])
            if first:
                after_filter["trade_date"] = {"$ne": first["trade_date"]}
                base_rows -= truncated[sym]["rows"] + 1
                base_present = max(0, base_present - truncated[sym]["pre_close_present"] - 1)
        # 注意：查询层的 {$gt: null} 因类型分桶不匹配数值，非空计数用 $ne: None
        cur_n = await quote_coll.count_documents(after_filter)
        if cur_n < int(base_rows * MIN_REFETCH_RATIO):
            row_shrink.append({
                "symbol": sym, "before": base_rows, "after": cur_n,
            })
        cur_present = await quote_coll.count_documents(
            {**after_filter, "pre_close": {"$ne": None}}
        )
        before_rate = base_present / base_rows if base_rows else 0.0
        after_rate = cur_present / cur_n if cur_n else 0.0
        if after_rate < before_rate - 1e-9:
            pre_close_drop.append({
                "symbol": sym,
                "before": f"{base_present}/{base_rows}",
                "after": f"{cur_present}/{cur_n}",
            })

        findings = await _step_gap_findings(db, sym)
        checked_gaps += findings["events"]
        if findings["no_gap_dates"]:
            missing_gap[sym] = findings["no_gap_dates"]
        if findings["no_pre_close"]:
            no_pre_close[sym] = findings["no_pre_close"]

    ok = not row_shrink and not pre_close_drop and not missing_gap
    return {
        "ok": ok,
        "checked_gaps": checked_gaps,
        "row_shrink": row_shrink,
        "pre_close_drop": pre_close_drop,
        "missing_gap": missing_gap,
        "no_pre_close_counts": no_pre_close,
    }


# ============================================================
# 类别 3：news（symbol="nan" 与 Date 型 publish_time）
# ============================================================

_NEWS_NAN_QUERY = {"symbol": "nan"}
_NEWS_DATE_QUERY = {"publish_time": {"$type": "date"}}


async def plan_news(db) -> dict:
    """统计 stock_news 两类脏数据及重叠（大量行同时命中两类，需合并一次修复）。"""
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("news", "CN")]
    nan_n = await coll.count_documents(_NEWS_NAN_QUERY)
    date_n = await coll.count_documents(_NEWS_DATE_QUERY)
    both_n = await coll.count_documents({"$and": [_NEWS_NAN_QUERY, _NEWS_DATE_QUERY]})
    total_n = await coll.count_documents({})
    samples = await coll.find(
        {"$or": [_NEWS_NAN_QUERY, _NEWS_DATE_QUERY]},
        {"title": 1, "symbol": 1, "publish_time": 1, "data_source": 1},
    ).to_list(5)
    return {
        "nan_symbol_rows": nan_n,
        "date_type_rows": date_n,
        "overlap_rows": both_n,
        "total_rows": total_n,
        "samples": samples,
    }


def _log_plan_news(plan: dict) -> None:
    logger.info(
        "[news] 判定：symbol='nan'（缺失值被写成字符串）或 publish_time 为 Date 类型"
        "（北京时间的 naive datetime 被当 UTC 存入）"
    )
    logger.info(
        "[news] symbol='nan' %d 行；Date 型 publish_time %d 行；两类重叠 %d 行（合计约 %d 行待修）",
        plan["nan_symbol_rows"], plan["date_type_rows"], plan["overlap_rows"],
        plan["nan_symbol_rows"] + plan["date_type_rows"] - plan["overlap_rows"],
    )
    for s in plan["samples"]:
        logger.info(
            "[news]   样本: symbol=%r publish_time=%r title=%.40s",
            s.get("symbol"), s.get("publish_time"), s.get("title") or "",
        )


async def repair_news(db) -> dict:
    """执行 news 修复：逐行改正 symbol / publish_time 并重算 content_hash。

    content_hash 是 stock_news 的唯一键（sha256(f"{symbol}|{title}|{publish_time}")），
    修改参与哈希的字段后必须同步重算；新哈希与既有行撞唯一索引时，说明同内容
    已有干净行，本行按重复删除（内容不丢）。

    说明：这是对存量行的就地字段变换，项目仓储没有等价的字段级更新入口，
    故直接走 pymongo 更新（与清理类动作同一口径）。
    """
    from pymongo.errors import DuplicateKeyError

    from app.data.schema.domains.stock_news import StockNewsSchema
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("news", "CN")]
    updated = 0
    dedup_deleted = 0
    errors: List[str] = []

    async for doc in coll.find({"$or": [_NEWS_NAN_QUERY, _NEWS_DATE_QUERY]}):
        pt = doc.get("publish_time")
        if isinstance(pt, datetime):
            # 库里的 Date 型值是旧路径把 naive 的北京时间原样写入的：数值本身就是
            # 北京时间，按钟面格式化即可，不做时区换算（加 8 小时会整体改晚）
            new_pt = pt.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        else:
            new_pt = pt if pt is not None else ""
        sym = doc.get("symbol")
        new_sym = "" if sym in (None, "nan") else str(sym)

        # symbol / publish_time 参与哈希，改了字段哈希就必须跟着重算——空标题也一样，
        # 否则日后同步写入同一条新闻时对不上哈希，会再插一行而不是去重
        new_hash = StockNewsSchema.compute_hash(doc.get("title") or "", str(new_pt), new_sym)
        try:
            await coll.update_one(
                {"_id": doc["_id"]},
                {"$set": {
                    "symbol": new_sym,
                    "publish_time": new_pt,
                    "content_hash": new_hash,
                }},
            )
            updated += 1
        except DuplicateKeyError:
            await coll.delete_one({"_id": doc["_id"]})
            dedup_deleted += 1
        except Exception as exc:
            errors.append(f"{doc['_id']}: {exc}")

    logger.info(
        "[news] 修复 %d 行，重复内容删除 %d 行，失败 %d 行",
        updated, dedup_deleted, len(errors),
    )
    return {"updated": updated, "dedup_deleted": dedup_deleted, "errors": errors}


async def validate_news(db) -> dict:
    """后置校验：不再有 symbol='nan'；publish_time 不再有 Date 类型。"""
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("news", "CN")]
    nan_n = await coll.count_documents(_NEWS_NAN_QUERY)
    date_n = await coll.count_documents(_NEWS_DATE_QUERY)
    if nan_n or date_n:
        logger.warning("[news] 校验未通过：symbol='nan' 剩 %d 行，Date 型剩 %d 行", nan_n, date_n)
    return {"ok": nan_n == 0 and date_n == 0,
            "nan_symbol_rows": nan_n, "date_type_rows": date_n}


# ============================================================
# 类别 4：factor-scores（历史行按 as_of 重算）
# ============================================================

async def plan_factor_scores(db) -> dict:
    """列出 factor_scores 的全部交易日及行数（历史行按旧逻辑补算，全部重算覆盖）。"""
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("factor_scores", "CN")]
    dates: List[dict] = []
    async for doc in coll.aggregate([{"$group": {
        "_id": "$trade_date",
        "rows": {"$sum": 1},
    }}]):
        dates.append({"date": doc["_id"], "rows": doc["rows"]})
    dates.sort(key=lambda d: d["date"])
    return {
        "dates": dates,
        "latest": dates[-1]["date"] if dates else None,
    }


def _log_plan_factor_scores(plan: dict) -> None:
    logger.info(
        "[factor-scores] 判定：历史行（非最新一日）由旧逻辑补算，估值列带未来数据；"
        "行上看不出是哪个引擎算的，所以每次执行都把库内全部交易日按修复后引擎以 as_of "
        "重算覆盖（幂等）"
    )
    logger.info(
        "[factor-scores] 库内 %d 个交易日: %s",
        len(plan["dates"]),
        ", ".join(d["date"] for d in plan["dates"][:20]),
    )


async def _default_factor_compute(as_of: str) -> dict:
    from app.data.factors.engine import FactorScoreEngine

    return await FactorScoreEngine().compute_and_store("CN", as_of=as_of)


async def repair_factor_scores(
    db, plan: dict, compute_fn: Optional[ComputeFn] = None
) -> dict:
    """执行 factor-scores 修复：对每个交易日调用 compute_and_store(as_of=日期)。

    引擎按主键 (symbol, trade_date) 幂等覆盖，单日失败不影响其它日期；
    as_of 日在 daily_quotes 无行情时引擎返回 skipped（孤儿因子行无法重算，
    保留原样并报告，不视为失败）。
    """
    compute = compute_fn or _default_factor_compute
    done: List[dict] = []
    skipped: List[dict] = []
    failed: List[dict] = []
    for item in plan["dates"]:
        d = item["date"]
        try:
            res = await compute(d)
        except Exception as exc:
            failed.append({"date": d, "reason": f"引擎异常: {exc}"})
            continue
        status = res.get("status")
        if status == "ok":
            done.append({"date": d, "written": res.get("written", 0)})
        elif status == "skipped":
            skipped.append({"date": d, "reason": res.get("reason", "")})
        else:
            failed.append({"date": d, "reason": f"{status}: {res.get('reason', '')}"})
    return {"done": done, "skipped": skipped, "failed": failed}


async def validate_factor_scores(db, plan: dict) -> dict:
    """后置校验：每个重算日期在库内仍有行（引擎已按 as_of 截断覆盖）。"""
    from app.data.storage.mongo.collections import get_collection_name

    coll = db[get_collection_name("factor_scores", "CN")]
    empty: List[str] = []
    for item in plan["dates"]:
        n = await coll.count_documents({"trade_date": item["date"]})
        if n == 0:
            empty.append(item["date"])
    return {"ok": not empty, "empty_dates": empty}


# ============================================================
# 备份（mongodump via docker exec）
# ============================================================

def _category_collections(categories: List[str]) -> List[str]:
    from app.data.storage.mongo.collections import get_collection_name

    domain_map = {
        "adj-factors": "adj_factors",
        "daily-quotes": "daily_quotes",
        "news": "news",
        "factor-scores": "factor_scores",
    }
    return [get_collection_name(domain_map[c], "CN") for c in categories]


def check_mongodump_available(container: str = MONGODB_CONTAINER) -> Tuple[bool, str]:
    """检查容器内 mongodump 可执行文件是否存在（只做存在性检查，不触碰凭据）。"""
    if shutil.which("docker") is None:
        return False, "本机未安装 docker CLI，无法执行容器内 mongodump"
    try:
        proc = subprocess.run(
            ["docker", "exec", container, "sh", "-c", "command -v mongodump"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker exec 失败: {exc}"
    if proc.returncode != 0:
        return False, f"容器 {container} 不可达或其内无 mongodump"
    return True, proc.stdout.strip() or "mongodump"


def run_backup(
    categories: List[str],
    db_name: str,
    backup_root: str = "runtime/backups",
    container: str = MONGODB_CONTAINER,
) -> Path:
    """--execute 前置备份：对受影响集合逐个 mongodump 到时间戳目录。

    认证信息只在容器内由环境变量展开（$MONGO_INITDB_ROOT_USERNAME /
    $MONGO_INITDB_ROOT_PASSWORD），不进入命令行参数、宿主机进程环境或日志。
    任一集合备份失败立即抛错终止，不进入修复流程。
    """
    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        raise ValueError(f"数据库名含意外字符，拒绝拼入 shell 命令: {db_name!r}")
    ok, reason = check_mongodump_available(container)
    if not ok:
        raise RuntimeError(f"备份前置检查失败: {reason}")

    out_dir = Path(backup_root) / f"data-repair-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    for coll in _category_collections(categories):
        inner = (
            'mongodump --username "$MONGO_INITDB_ROOT_USERNAME" '
            '--password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin '
            f'--db {db_name} --collection {coll} --archive'
        )
        dest = out_dir / f"{coll}.archive"
        with open(dest, "wb") as fh:
            proc = subprocess.run(
                ["docker", "exec", container, "sh", "-c", inner],
                stdout=fh, stderr=subprocess.PIPE, timeout=BACKUP_TIMEOUT_SECONDS,
            )
        if proc.returncode != 0:
            raise RuntimeError(
                f"mongodump 备份 {coll} 失败: "
                f"{proc.stderr.decode(errors='replace')[:300]}"
            )
        logger.info("备份完成: %s", dest)
    return out_dir


# ============================================================
# 编排
# ============================================================

async def _available_sources(market: str, domain: str) -> List[str]:
    """按各数据源自己的 is_available() 判断过滤当前可用源（不硬编码源名）。

    各源的自判口径：tushare 是连接对象检查（令牌无效 / 未配置返回 False），
    akshare / baostock 是客户端包可导入性。本机实测（2026-12-04）：
    tushare=False（令牌失效）、akshare=True、baostock=True。
    """
    from app.data.core.registry.capability import CapabilityRegistry
    from app.data.sources.cn import get_cn_provider

    available: List[str] = []
    for name in CapabilityRegistry().get_ordered_sources(market, domain):
        try:
            if get_cn_provider(name).is_available():
                available.append(name)
        except Exception as exc:
            logger.debug("源 %s 可用性检查失败，按不可用处理: %s", name, exc)
    return available


def _default_fetcher(domain: str) -> FetchFn:
    """默认取数函数：走项目回退路由（含多源降级 / 熔断 / 限流 / 标准化 / 校验）。

    当前不可用的源（is_available()=False，如令牌失效的 tushare）不进首选清单，
    经 preferred_sources 排到尝试链尾部——正常路径每只股票不再先白撞一次
    必败调用；仅当全部可用源都失败时才会轮到它们。可用性每个进程只判一次。
    """
    preferred_holder: Dict[str, List[str]] = {}

    async def _fetch(symbol: str, start_date: Optional[str], end_date: Optional[str]):
        from app.data.processor.fallback_router import FallbackRouter

        if "sources" not in preferred_holder:
            preferred_holder["sources"] = await _available_sources("CN", domain)
            logger.info(
                "[%s] 重拉首选源（按各源 is_available 过滤）: %s",
                domain, preferred_holder["sources"] or "（无，按原优先级）",
            )
        result = await FallbackRouter.get_instance().fetch(
            "CN", domain, symbol,
            start_date or "1970-01-01", end_date or "2099-12-31",
            preferred_sources=preferred_holder["sources"] or None,
        )
        if not result.success or not result.records:
            raise RuntimeError(result.error or "取数返回空")
        return result.source, result.records
    return _fetch


async def run_repair(
    db,
    execute: bool = False,
    only: Optional[List[str]] = None,
    symbols: Optional[List[str]] = None,
    min_rows: int = 150,
    fetch_adj: Optional[FetchFn] = None,
    fetch_quotes: Optional[FetchFn] = None,
    compute_fn: Optional[ComputeFn] = None,
    allow_truncation: bool = False,
) -> dict:
    """修复编排：逐类「计划 →（执行时）修复 → 校验」。返回汇总报告。

    演练模式（execute=False）只读统计，不调用任何取数函数、不写库。
    执行顺序固定 adj-factors → daily-quotes：除权日缺口校验依赖修复后的复权因子。
    allow_truncation 见 repair_daily_quotes / repair_adj_factors（对应命令行开关
    --truncate-uncovered-history）。
    """
    categories = list(only) if only else list(CATEGORIES)
    report: dict = {"execute": execute, "categories": categories}

    # daily-quotes 计划先算（只读）：adj-factors 的重拉范围以「日线历史足够长，或
    # 日线区间内落有除权日」的标的为准（前者与 --min-rows 同一判定），避免对没有
    # 日线的标的全量重拉
    dq_plan = None
    if "adj-factors" in categories or "daily-quotes" in categories:
        dq_plan = await plan_daily_quotes(db, min_rows=min_rows, symbols=symbols)

    if "adj-factors" in categories:
        hint = [c["symbol"] for c in dq_plan["candidates"]] if dq_plan else []
        plan = await plan_adj_factors(
            db, symbols,
            refetch_hint=hint,
            quote_windows=dq_plan["quote_windows"] if dq_plan else None,
        )
        _log_plan_adj_factors(plan)
        entry = {"plan": plan}
        if execute:
            entry["repair"] = await repair_adj_factors(
                db, plan, fetch_adj or _default_fetcher("adj_factors"), symbols=symbols,
                allow_truncation=allow_truncation,
            )
            entry["validation"] = await validate_adj_factors(db, symbols)
            logger.info("[adj-factors] 后置校验: %s", entry["validation"])
        report["adj-factors"] = entry

    if "daily-quotes" in categories:
        plan = dq_plan
        _log_plan_daily_quotes(plan)
        entry = {"plan": plan}
        if execute:
            entry["repair"] = await repair_daily_quotes(
                db, plan, fetch_quotes or _default_fetcher("daily_quotes"),
                allow_truncation=allow_truncation,
            )
            truncated = {
                r["symbol"]: {"rows": r["history_truncated"],
                              "pre_close_present": r["truncated_pre_close_present"]}
                for r in entry["repair"]["repaired"] if r["history_truncated"]
            }
            entry["validation"] = await validate_daily_quotes(
                db, plan["candidates"], truncated=truncated,
            )
            logger.info("[daily-quotes] 后置校验: %s", entry["validation"])
        report["daily-quotes"] = entry

    if "news" in categories:
        plan = await plan_news(db)
        _log_plan_news(plan)
        entry = {"plan": plan}
        if execute:
            entry["repair"] = await repair_news(db)
            entry["validation"] = await validate_news(db)
            logger.info("[news] 后置校验: %s", entry["validation"])
        report["news"] = entry

    if "factor-scores" in categories:
        plan = await plan_factor_scores(db)
        _log_plan_factor_scores(plan)
        entry = {"plan": plan}
        if execute:
            entry["repair"] = await repair_factor_scores(db, plan, compute_fn=compute_fn)
            entry["validation"] = await validate_factor_scores(db, plan)
            logger.info("[factor-scores] 后置校验: %s", entry["validation"])
        report["factor-scores"] = entry

    if not execute:
        logger.info("演练模式：未写库、未取数。确认无误后加 --execute 执行（会先备份）。")
    return report


def _summarize(report: dict) -> int:
    """打印执行汇总并返回退出码：任何未修复项或校验失败返回 1。"""
    if not report["execute"]:
        return 0
    has_failure = False
    unfixed_total = 0
    truncated_total: Dict[str, int] = {}
    for cat, entry in report.items():
        if not isinstance(entry, dict) or "repair" not in entry:
            continue
        repair = entry["repair"]
        unfixed = repair.get("unfixed") or []
        failed = repair.get("failed") or []
        unfixed_total += len(unfixed) + len(failed)
        truncated_total[cat] = sum(
            r.get("history_truncated", 0)
            for key in ("replaced", "repaired") for r in repair.get(key, [])
        )
        if unfixed:
            has_failure = True
            for u in unfixed:
                target = u.get("symbol") or u.get("date")
                logger.warning("未修复: %s %s（%s）", cat, target, u["reason"])
        if failed:
            has_failure = True
            for f in failed:
                logger.warning("未修复: %s %s（%s）", cat, f["date"], f["reason"])
        validation = entry.get("validation") or {}
        if not validation.get("ok", True):
            has_failure = True
            logger.warning("校验未通过: %s %s", cat, validation)
    if any(truncated_total.values()):
        logger.warning(
            "按开关删除了数据源覆盖不到的早期历史（回滚用执行前的备份）: %s",
            ", ".join(f"{cat} {n} 行" for cat, n in truncated_total.items() if n),
        )
    logger.info(
        "执行完成：未修复项 %d%s", unfixed_total,
        "（全部通过）" if not has_failure else "（存在失败，见上）",
    )
    return 1 if has_failure else 0


def _parse_categories(raw: str) -> List[str]:
    cats = [c.strip() for c in raw.split(",") if c.strip()]
    unknown = [c for c in cats if c not in CATEGORIES]
    if unknown:
        raise SystemExit(f"未知类别: {unknown}（可选: {', '.join(CATEGORIES)}）")
    if not cats:
        raise SystemExit("未选择任何类别")
    return cats


async def main(argv=None) -> int:
    from app.core.logging_config import setup_logging

    setup_logging("INFO")

    parser = argparse.ArgumentParser(
        description="存量数据一致性修复（默认演练，--execute 才写库）",
    )
    parser.add_argument("--execute", action="store_true",
                        help="实际写库（默认演练：只统计并打印修复计划）")
    parser.add_argument("--only", default=",".join(CATEGORIES),
                        help="逗号分隔类别子集: adj-factors,daily-quotes,news,factor-scores")
    parser.add_argument("--symbol", default=None,
                        help="逗号分隔标的代码，限定 adj-factors / daily-quotes 范围")
    parser.add_argument("--min-rows", type=int, default=150,
                        help="daily-quotes 候选判定的每标的行数阈值（默认 150）")
    parser.add_argument("--truncate-uncovered-history", action="store_true",
                        help="存量历史早于数据源起点时（代码变更、吸收合并后数据源只从新证券"
                             "上市日起提供行情），删除数据源覆盖不到的早期行再写入；默认关闭，"
                             "这类标的不动。只对覆盖了存量末日的重取结果生效")
    parser.add_argument("--skip-backup", action="store_true",
                        help="跳过 --execute 前的 mongodump 备份（危险，仅调试用）")
    parser.add_argument("--backup-dir", default="runtime/backups",
                        help="备份输出根目录（默认 runtime/backups）")
    args = parser.parse_args(argv)

    only = _parse_categories(args.only)
    symbols = (
        [s.strip() for s in args.symbol.split(",") if s.strip()]
        if args.symbol else None
    )

    from app.core.config import settings
    from app.core.database import close_database, get_mongo_db, init_database

    await init_database()
    try:
        if args.execute and not args.skip_backup:
            try:
                backup_dir = run_backup(only, settings.MONGODB_DATABASE,
                                        backup_root=args.backup_dir)
                logger.info("备份目录: %s（回滚用 mongorestore 命令见文档）", backup_dir)
            except Exception:
                logger.exception("备份失败，中止（未做任何修复）")
                return 2
        report = await run_repair(
            get_mongo_db(), execute=args.execute, only=only,
            symbols=symbols, min_rows=args.min_rows,
            allow_truncation=args.truncate_uncovered_history,
        )
        return _summarize(report)
    finally:
        await close_database()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
