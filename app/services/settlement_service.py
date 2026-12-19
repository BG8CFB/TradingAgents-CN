# data-access-exempt: 应用层集合（decision_settlements）；行情/日历/基本信息读取经 DataInterface
"""
决策结算记分卡服务：登记 → 定价 → 持有 → 结算 → 聚合。

业务口径（P0）：信号/置信度正源 = structured_summary（无 summarizer 回退 trader decision）；
入场 T+1 开盘、第 horizon_days 个交易日收盘结算、停牌顺延；一字板按板块幅差判 unfillable
（主板 ±10%/ST ±5%、创业板·科创板 ±20%、北交所 ±30%，HK/US 无涨跌停）；
错题由结算规则派生；channel=online 为默认聚合口径（双通道制衡）。详见各方法 docstring。

结算只用已收盘 session 的 bar：市场时区的当日 bar 可能来自盘中同步（手动同步/强刷/
新鲜度巡检补数），一律排除，到期日为当日时顺延到次日结算。
exit_date 兼作 resolution 语义（结果可知日）：后续记忆/回测注入教训时，以
exit_date <= as_of 为防前视门槛。
"""
import logging
import math
import statistics
from bisect import bisect_right
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Literal, Optional, Tuple

from app.core.database import get_mongo_db
from app.core.horizons import horizon_days_of, max_wait_days
from app.data.core.adjusted import read_daily_quotes_adjusted
from app.data.core.index_universe import infer_board, resolve_benchmark
from app.data.core.interface import DataInterface
from app.data.core.market import get_market_timezone
from app.models.settlement import (
    ConfidenceBucketOut,
    ScorecardOut,
    SettlementListOut,
    SettlementOut,
    SignalStatOut,
    HorizonStatOut,
    TrendPointOut,
)
from app.utils.report_scores import is_placeholder_summary
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

DEFAULT_HORIZON_DAYS = 7
_PRICE_EPS = 0.001

_MARKET_MAP = {"A股": "CN", "港股": "HK", "美股": "US", "CN": "CN", "HK": "HK", "US": "US"}
# 以去除首尾空白、转为小写的原文为键。验证队列按相同别名筛选历史方向。
SIGNAL_ALIASES = {
    "buy": "Buy", "买入": "Buy", "看多": "Buy",
    "sell": "Sell", "卖出": "Sell", "看空": "Sell",
    "hold": "Hold", "持有": "Hold", "观望": "Hold", "中性": "Hold",
}
_BOARD_LIMIT_PCT = {"主板": 10.0, "创业板": 20.0, "科创板": 20.0, "北交所": 30.0}
_CALIBRATION_BUCKETS = ("<60", "60-70", "70-80", "80+")
# 推算昨收时向前多读的自然日数：入场日之前最近的一根日线通常就在前几天。
# 按交易日历，相邻两个交易日最长相隔 13 天（2004 年春节；1990 年代到 2002 年
# 有过 17~20 天），15 天覆盖 2003 年以后的全部休市间隔。维护脚本
# scripts/repair_data_consistency.py 的 PRE_CLOSE_LOOKBACK_DAYS 与此同值。
# 长期停牌后复牌的除外——那种情况向前多读也取不到前一根，一字板判定照旧跳过
_PRE_CLOSE_LOOKBACK_DAYS = 15


def normalize_signal(raw: Any) -> Optional[str]:
    """把 summary/trader 的信号归一为 Buy/Sell/Hold；无法识别返回 None。"""
    if not isinstance(raw, str):
        return None
    return SIGNAL_ALIASES.get(raw.strip().lower())


def to_confidence(raw: Any, *, unit: Optional[Literal["ratio", "percent"]] = None) -> Optional[float]:
    """归一为百分制，缺失、布尔或非有限值返回 None。

    摘要及已落库分数用 percent，交易员用 ratio。旧交易员也可能直接给出大于 1
    的百分值，保留原值。省略单位仅兼容旧单参数调用，仍按交易员口径处理。
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(v):
        return None
    if unit != "percent" and 0 < v <= 1:
        v *= 100
    return max(0.0, min(100.0, v))


def select_signal_confidence(
    summary: Dict[str, Any], decision: Dict[str, Any]
) -> Tuple[Optional[str], Optional[float], Optional[str], bool]:
    """从原始摘要和交易员决策选定信号，返回方向、同源百分制分数、来源及摘要占位标记。

    缺分和零分都不影响方向优先级。旧摘要可能只留下失败文案，明确占位时
    仍可采用交易员独立提交的方向。没有有效信号时，孤立分数不参与评分。
    """
    fallback = is_placeholder_summary(summary)
    if not fallback:
        signal = normalize_signal(summary.get("final_signal"))
        if signal is not None:
            return signal, to_confidence(summary.get("model_confidence"), unit="percent"), "summary", False
    if decision.get("decision_fallback") is not True:
        signal = normalize_signal(decision.get("action") or decision.get("signal"))
        if signal is not None:
            return signal, to_confidence(decision.get("confidence"), unit="ratio"), "decision", fallback
    return None, None, None, fallback


def board_limit_pct(board: Optional[str], is_st: bool) -> Optional[float]:
    """板块涨跌停幅度（%）。主板 ST 缩至 5%；未知板块/市场返回 None（无涨跌停）。"""
    pct = _BOARD_LIMIT_PCT.get(board or "")
    if pct is None:
        return None
    if is_st and board == "主板":
        return 5.0
    return pct


def is_limit_unfillable(
    open_: Optional[float],
    high: Optional[float],
    low: Optional[float],
    pre_close: Optional[float],
    signal: str,
    limit_pct: float,
) -> bool:
    """一字板判定：全天无波动（high == low）且开盘即处于封板价。"""
    if open_ is None or high is None or low is None or pre_close is None:
        return False
    if abs(high - low) > _PRICE_EPS:
        return False
    if signal == "Buy":
        limit_up = round(pre_close * (1 + limit_pct / 100), 2)
        return open_ >= limit_up - _PRICE_EPS
    if signal == "Sell":
        limit_down = round(pre_close * (1 - limit_pct / 100), 2)
        return open_ <= limit_down + _PRICE_EPS
    return False


def fill_missing_pre_close(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """给缺 ``pre_close`` 的日线行推算昨收，返回新列表（不改入参）。

    推算式：前一根日线 ``close × 前日 adj_factor ÷ 当日 adj_factor``。除权除息日同样
    成立——后复权价两日连续，比值就是除权参考价系数；实测与交易所公布值四舍五入到
    分后一致（300750 在 2026-04-22：推算 440.6935，公布 440.69），结果保留两位小数。
    入参须按 ``trade_date`` 升序且每行带 ``adj_factor``（``read_daily_quotes_adjusted``
    的返回值即满足）。序列首行没有前一根、或前一根缺收盘价时保持 None。
    """
    out: List[Dict[str, Any]] = []
    prev: Optional[Dict[str, Any]] = None
    for row in rows:
        if row.get("pre_close") is None and prev is not None and prev.get("close") is not None:
            prev_factor = prev.get("adj_factor") or 1.0
            cur_factor = row.get("adj_factor") or 1.0
            row = {**row, "pre_close": round(float(prev["close"]) * prev_factor / cur_factor, 2)}
        out.append(row)
        prev = row
    return out


def wilson_ci(k: int, n: int, z: float = 1.96) -> Optional[Dict[str, float]]:
    """命中率的 Wilson 置信区间（0-1）。"""
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"low": max(0.0, centre - half), "high": min(1.0, centre + half)}


class SettlementService:
    """决策结算记分卡服务（应用层集合 decision_settlements）。"""

    def __init__(self):
        self.collection = "decision_settlements"

    async def _ensure_indexes(self):
        try:
            db = get_mongo_db()
            coll = db[self.collection]
            await coll.create_index([("task_id", 1), ("channel", 1)], unique=True, name="idx_task_channel")
            await coll.create_index([("status", 1), ("decision_date", 1)], name="idx_status_date")
            await coll.create_index([("channel", 1), ("status", 1), ("signal", 1)], name="idx_channel_status_signal")
            await coll.create_index([("symbol", 1), ("decision_date", -1)], name="idx_symbol_date")
        except Exception as e:
            logger.warning(f"decision_settlements 索引创建失败(忽略): {e}")

    # ── 登记 ──

    async def register_from_result(self, task_id: str, user_id: Any, result: Dict[str, Any]) -> Optional[str]:
        """分析完成后登记结算记录；不合格决策（兜底包/无信号/无标的）静默跳过。

        幂等：同 task_id + channel 只登记一次（$setOnInsert）。
        """
        try:
            summary = result.get("structured_summary")
            if not isinstance(summary, dict):
                summary = {}
            decision = result.get("decision")
            if not isinstance(decision, dict):
                decision = {}
            signal, confidence, signal_source, _ = select_signal_confidence(summary, decision)
            if signal is None:
                logger.debug(f"结算登记跳过：无有效信号 task={task_id}")
                return None

            symbol = str(result.get("stock_symbol") or result.get("stock_code") or "").strip()
            if not symbol:
                logger.debug(f"结算登记跳过：无标的 task={task_id}")
                return None

            market = _MARKET_MAP.get(str(result.get("market_type") or "A股").strip())
            if market is None:
                logger.debug(f"结算登记跳过：未知市场 task={task_id}")
                return None

            analysis_date = result.get("analysis_date")
            if not isinstance(analysis_date, str) or len(analysis_date) < 10:
                analysis_date = now_tz().strftime("%Y-%m-%d")

            source_data = summary if signal_source == "summary" else decision
            reasoning = (
                summary.get("analysis_summary") if signal_source == "summary"
                else source_data.get("summary") or source_data.get("reasoning")
            )
            doc = {
                "task_id": task_id,
                "user_id": str(user_id),
                "symbol": symbol,
                "stock_name": result.get("stock_name"),
                "market": market,
                "decision_date": analysis_date[:10],
                "signal": signal,
                "stated_confidence": confidence,
                "key_prices": source_data.get("key_indicators") or {},
                # 期限贯通：result 内存值（None=旧任务/未指定 → 默认 7 交易日）
                "horizon_days": horizon_days_of(result.get("horizon")) or DEFAULT_HORIZON_DAYS,
                "channel": "online",
                "status": "pending",
                "board": infer_board(symbol),
                "signal_source": signal_source,
                # 理由与价格锚点必须来自同一个有效决策，避免把占位摘要带入复盘。
                "decision_summary": str(reasoning or "")[:600],
                "reflection_status": None,
                "reflected_at": None,
                "reflection_retry_count": 0,
                "entry_date": None,
                "entry_price": None,
                "exit_date": None,
                "exit_price": None,
                "return_pct": None,
                "actual_direction": None,
                "direction_hit": None,
                "benchmark_symbol": None,
                "bench_entry": None,
                "bench_exit": None,
                "benchmark_return_pct": None,
                "alpha_pct": None,
                "direction_hit_vs_benchmark": None,
                "error_type": None,
                "failure_reason": None,
                "created_at": now_tz(),
                "settled_at": None,
            }
            await self._ensure_indexes()
            db = get_mongo_db()
            await db[self.collection].update_one(
                {"task_id": task_id, "channel": "online"},
                {"$setOnInsert": doc},
                upsert=True,
            )
            return task_id
        except Exception:
            logger.warning(f"结算登记失败(忽略) task={task_id}", exc_info=True)
            return None

    # ── 结算 ──

    async def settle_due(self, batch_size: int = 500) -> Dict[str, int]:
        """结算所有到期 pending 记录（每日 job 与回填共用）。"""
        await self._ensure_indexes()
        db = get_mongo_db()
        stats = {"settled": 0, "unfillable": 0, "pending": 0}
        flags_cache: Dict[Tuple[str, str], Tuple[bool, str]] = {}
        bench_cache: Dict[Tuple[str, str, str, str], Dict[str, Dict]] = {}
        cursor = (
            db[self.collection]
            .find({"status": "pending"})
            .sort("decision_date", 1)
            .limit(batch_size)
        )
        async for rec in cursor:
            try:
                outcome = await self._settle_record(rec, flags_cache, bench_cache)
                stats[outcome] = stats.get(outcome, 0) + 1
            except Exception:
                logger.warning(f"结算单条失败(保留 pending) task={rec.get('task_id')}", exc_info=True)
                stats["pending"] += 1
        logger.info(f"决策结算批次完成: {stats}")
        return stats

    async def _trading_days(self, market: str, start: str, end: str) -> List[str]:
        resp = await DataInterface.get_instance().read(
            market, "trade_calendar", None, start_date=start, end_date=end
        )
        rows = (resp or {}).get("data") or []
        return sorted({r["cal_date"] for r in rows if r.get("is_open") and r.get("cal_date")})

    async def _quotes(self, market: str, symbol: str, start: str, end: str) -> Dict[str, Dict]:
        """日线序列 {trade_date: bar}，行内同时含不复权原值与复权值。

        不复权 open/high/low/pre_close 供一字板判定（涨跌停价按交易所公布的
        不复权价算）；open_adj/close_adj 供跨除权日的收益计算。无因子行的
        股票复权值等于原值（降级见 app.data.core.adjusted）。

        AKShare 日线（东财 / 新浪）不返回昨收，逐股路径写入的行 ``pre_close`` 为空，
        一字板判定会被跳过。读取窗口向前多取 ``_PRE_CLOSE_LOOKBACK_DAYS`` 天，只用来
        给窗口首行（入场日）推算昨收（见 ``fill_missing_pre_close``）；返回值仍只含
        [start, end] 的行。
        """
        lookback = (date.fromisoformat(start) - timedelta(days=_PRE_CLOSE_LOOKBACK_DAYS)).isoformat()
        rows = fill_missing_pre_close(
            await read_daily_quotes_adjusted(market, symbol, start_date=lookback, end_date=end)
        )
        return {
            r["trade_date"]: r for r in rows if r.get("trade_date") and start <= r["trade_date"] <= end
        }

    async def _symbol_flags(
        self, market: str, symbol: str, board_hint: Optional[str], cache: Dict
    ) -> Tuple[bool, str]:
        """(is_st, board)：ST 与板块以结算时 basic_info 为准（名称含 ST；market_board 优先）。"""
        key = (market, symbol)
        if key in cache:
            return cache[key]
        is_st, board = False, board_hint or infer_board(symbol)
        try:
            resp = await DataInterface.get_instance().read(market, "basic_info", symbol)
            info = (resp or {}).get("data") or None
            if isinstance(info, dict):
                name = str(info.get("name") or "")
                is_st = "ST" in name.upper()
                board = info.get("market_board") or board
        except Exception as e:
            logger.debug(f"basic_info 读取失败(用前缀推断) {symbol}: {e}")
        cache[key] = (is_st, board)
        return is_st, board

    async def _benchmark_series(
        self, market: str, bench_symbol: str, start: str, end: str, cache: Dict
    ) -> Dict[str, Dict]:
        """指数日线序列 {trade_date: bar}，跨记录缓存（同窗口只读一次）。"""
        key = (market, bench_symbol, start, end)
        if key in cache:
            return cache[key]
        resp = await DataInterface.get_instance().read(
            market, "index_quotes", bench_symbol, start_date=start, end_date=end, as_of=end
        )
        rows = (resp or {}).get("data") or []
        series = {r["trade_date"]: r for r in rows if r.get("trade_date")}
        cache[key] = series
        return series

    def _asof_bar(self, series: Dict[str, Dict], on_date: str) -> Optional[Dict]:
        """>= 系列中 <= on_date 的最近一个 bar（基准 asof 定价）。"""
        days = sorted(series.keys())
        idx = bisect_right(days, on_date)
        if idx == 0:
            return None
        return series[days[idx - 1]]

    async def _compute_benchmark(
        self,
        market: str,
        board: Optional[str],
        signal: str,
        entry_day: str,
        exit_day: str,
        return_pct: float,
        bench_cache: Dict,
    ) -> Dict[str, Any]:
        """基准对比六字段。基准不可得时六字段全 None（benchmark_symbol 也不写，
        保持「null=未算出基准」语义；backfill_benchmarks 以 benchmark_symbol
        缺失为线索补算，算不出时落 symbol 标记已尝试，防重复匹配）——
        主结果（return_pct/settled）不受基准缺失影响。"""
        fields: Dict[str, Any] = {
            "benchmark_symbol": None,
            "bench_entry": None,
            "bench_exit": None,
            "benchmark_return_pct": None,
            "alpha_pct": None,
            "direction_hit_vs_benchmark": None,
        }
        bench_symbol = resolve_benchmark(market, board if market == "CN" else None, entry_day=entry_day)
        if not bench_symbol:
            return fields
        # 入场端留 30 天余量：入场日指数缺 bar 时回退前收
        start = (date.fromisoformat(entry_day) - timedelta(days=30)).isoformat()
        try:
            series = await self._benchmark_series(market, bench_symbol, start, exit_day, bench_cache)
            entry_bar = self._asof_bar(series, entry_day)
            exit_bar = self._asof_bar(series, exit_day)
            if entry_bar is None or exit_bar is None:
                return fields
            bench_entry = entry_bar.get("open")
            if bench_entry is None:
                bench_entry = entry_bar.get("close")
            bench_exit = exit_bar.get("close")
            if bench_exit is None:
                bench_exit = exit_bar.get("pre_close")
            if bench_entry is None or bench_exit is None or float(bench_entry) == 0:
                return fields
            bench_entry, bench_exit = float(bench_entry), float(bench_exit)
            fields["benchmark_symbol"] = bench_symbol
            fields["bench_entry"] = bench_entry
            fields["bench_exit"] = bench_exit
            bench_ret = round((bench_exit - bench_entry) / bench_entry * 100, 2)
            fields["benchmark_return_pct"] = bench_ret
            alpha = round(return_pct - bench_ret, 2)
            fields["alpha_pct"] = alpha
            if signal == "Buy":
                fields["direction_hit_vs_benchmark"] = alpha > 0
            elif signal == "Sell":
                fields["direction_hit_vs_benchmark"] = alpha < 0
        except Exception as e:
            logger.debug(f"基准计算失败(降级 null) {bench_symbol}: {e}")
        return fields

    async def _compute_settlement(self, rec: Dict, flags_cache: Dict, bench_cache: Dict) -> Dict[str, Any]:
        """按结算规则计算一条决策的结果（不落库）。

        返回 {"status": "pending"} / {"status": "unfillable", ...} /
        {"status": "settled", ...}；结算任务的落库与验证/回测对照共用同一份计算。
        """
        market, symbol = rec["market"], rec["symbol"]
        decision_date = rec["decision_date"]
        horizon = rec.get("horizon_days") or DEFAULT_HORIZON_DAYS
        today = now_tz().strftime("%Y-%m-%d")
        cap_date = (
            date.fromisoformat(decision_date) + timedelta(days=max_wait_days(horizon))
        ).isoformat()
        # 当日（市场时区）bar 可能是盘中同步的半日行情，只读已收盘 session
        market_today = datetime.now(get_market_timezone(market)).strftime("%Y-%m-%d")
        bar_end = (date.fromisoformat(market_today) - timedelta(days=1)).isoformat()
        window_end = min(today, cap_date, bar_end)

        tdays = await self._trading_days(market, decision_date, window_end)
        after = [d for d in tdays if d > decision_date]
        if not after:
            if today >= cap_date:
                return self._unfillable("长期停牌或交易日历缺失")
            return {"status": "pending"}

        quotes = await self._quotes(market, symbol, after[0], window_end)
        if not quotes:
            if today >= cap_date:
                return self._unfillable("长期停牌或行情数据缺失")
            return {"status": "pending"}

        # 板块上移到入场判定前：一字板与基准映射都需要（flags_cache 去重 IO）
        is_st, board = False, rec.get("board")
        if market == "CN":
            is_st, board = await self._symbol_flags(market, symbol, rec.get("board"), flags_cache)

        # 入场：决策日后第 1 个交易日，停牌顺延到下一个有行情的交易日
        entry_idx = next((i for i, d in enumerate(after) if d in quotes), None)
        if entry_idx is None:
            if today >= cap_date:
                return self._unfillable("长期停牌")
            return {"status": "pending"}
        entry_day = after[entry_idx]
        entry_quote = quotes[entry_day]

        # 一字板判定（仅 CN 且非 Hold；HK/US 无涨跌停）
        if market == "CN" and rec["signal"] != "Hold":
            limit_pct = board_limit_pct(board, is_st)
            if limit_pct is not None and is_limit_unfillable(
                entry_quote.get("open"),
                entry_quote.get("high"),
                entry_quote.get("low"),
                entry_quote.get("pre_close"),
                rec["signal"],
                limit_pct,
            ):
                reason = "一字涨停无法买入" if rec["signal"] == "Buy" else "一字跌停无法卖出"
                out = self._unfillable(reason)
                out["entry_date"] = entry_day
                out["entry_price"] = entry_quote.get("open")
                return out

        # 出场：自决策日起第 horizon 个交易日（含入场日），停牌顺延
        exit_idx = entry_idx + horizon - 1
        if exit_idx >= len(after):
            if today >= cap_date:
                return self._unfillable("持有期内长期停牌")
            return {"status": "pending"}
        exit_day = next((d for d in after[exit_idx:] if d in quotes), None)
        if exit_day is None:
            if today >= cap_date:
                return self._unfillable("持有期内长期停牌")
            return {"status": "pending"}

        entry_price = float(entry_quote["open"])
        exit_price = float(quotes[exit_day]["close"])
        # 收益率用复权价：除权日不复权价真实跳水（分红/送股），直接相除会把
        # 权益变化误记为亏损。entry_price/exit_price 落库仍存不复权原值（展示口径）
        entry_adj = float(entry_quote["open_adj"])
        exit_adj = float(quotes[exit_day]["close_adj"])
        return_pct = round((exit_adj - entry_adj) / entry_adj * 100, 2)
        if return_pct > 0:
            direction = "up"
        elif return_pct < 0:
            direction = "down"
        else:
            direction = "flat"

        signal = rec["signal"]
        direction_hit = None
        if signal == "Buy":
            direction_hit = direction == "up"
        elif signal == "Sell":
            direction_hit = direction == "down"

        bench_fields = await self._compute_benchmark(
            market, board, signal, entry_day, exit_day, return_pct, bench_cache
        )

        return {
            "status": "settled",
            "entry_date": entry_day,
            "entry_price": entry_price,
            "exit_date": exit_day,
            "exit_price": exit_price,
            "return_pct": return_pct,
            "actual_direction": direction,
            "direction_hit": direction_hit,
            **bench_fields,
            "error_type": "direction_wrong" if direction_hit is False else None,
            "settled_at": now_tz(),
        }

    @staticmethod
    def _unfillable(reason: str) -> Dict[str, Any]:
        return {
            "status": "unfillable",
            "error_type": "unfillable",
            "failure_reason": reason,
            "settled_at": now_tz(),
        }

    async def _settle_record(self, rec: Dict, flags_cache: Dict, bench_cache: Dict) -> str:
        result = await self._compute_settlement(rec, flags_cache, bench_cache)
        status = result.get("status") or "pending"
        if status == "pending":
            return "pending"
        fields = {k: v for k, v in result.items() if k != "status"}
        db = get_mongo_db()
        await db[self.collection].update_one(
            {"_id": rec["_id"]},
            {"$set": {"status": status, **fields}},
        )
        return status

    async def evaluate_outcome(
        self,
        *,
        market: str,
        symbol: str,
        decision_date: str,
        signal: str,
        horizon_days: Optional[int] = None,
        board: Optional[str] = None,
    ) -> Dict[str, Any]:
        """计算单条决策的结算结果而不落库（验证任务对照/回测复用结算规则）。

        返回与 ``_compute_settlement`` 同形：{"status": "pending"} /
        {"status": "unfillable", "error_type", "failure_reason", ...} /
        {"status": "settled", entry/exit/收益/方向/基准/alpha...}
        """
        rec = {
            "market": market,
            "symbol": symbol,
            "decision_date": decision_date,
            "signal": signal,
            "horizon_days": horizon_days or DEFAULT_HORIZON_DAYS,
            "board": board if board is not None else (infer_board(symbol) if market == "CN" else None),
        }
        return await self._compute_settlement(rec, {}, {})

    async def register_backtest(
        self,
        *,
        task_id: str,
        user_id: Any,
        symbol: str,
        stock_name: Optional[str],
        market: str,
        decision_date: str,
        signal: str,
        stated_confidence: Optional[float],
        key_prices: Optional[Dict[str, Any]],
        horizon_days: int,
        board: Optional[str] = None,
        decision_summary: str = "",
        signal_source: Optional[str] = None,
        outcome: Optional[Dict[str, Any]] = None,
    ) -> None:
        """写入/更新 channel=backtest 的结算记录（验证任务同步给记分卡复用）。

        outcome 为 ``evaluate_outcome`` 的返回值；None 表示仅登记待结算。
        幂等：按 (task_id, channel=backtest) upsert。
        """
        await self._ensure_indexes()
        doc: Dict[str, Any] = {
            "task_id": task_id,
            "user_id": str(user_id),
            "symbol": symbol,
            "stock_name": stock_name,
            "market": market,
            "decision_date": decision_date[:10],
            "signal": signal,
            "stated_confidence": to_confidence(stated_confidence, unit="percent"),
            "key_prices": key_prices or {},
            "horizon_days": horizon_days or DEFAULT_HORIZON_DAYS,
            "channel": "backtest",
            "status": "pending",
            "board": board,
            "signal_source": signal_source or "verification",
            "decision_summary": (decision_summary or "")[:600],
            "entry_date": None,
            "entry_price": None,
            "exit_date": None,
            "exit_price": None,
            "return_pct": None,
            "actual_direction": None,
            "direction_hit": None,
            "benchmark_symbol": None,
            "bench_entry": None,
            "bench_exit": None,
            "benchmark_return_pct": None,
            "alpha_pct": None,
            "direction_hit_vs_benchmark": None,
            "error_type": None,
            "failure_reason": None,
            "settled_at": None,
        }
        if outcome:
            doc["status"] = outcome.get("status") or "pending"
            for field in (
                "entry_date",
                "entry_price",
                "exit_date",
                "exit_price",
                "return_pct",
                "actual_direction",
                "direction_hit",
                "benchmark_symbol",
                "bench_entry",
                "bench_exit",
                "benchmark_return_pct",
                "alpha_pct",
                "direction_hit_vs_benchmark",
                "error_type",
                "failure_reason",
                "settled_at",
            ):
                if field in outcome:
                    doc[field] = outcome[field]
        db = get_mongo_db()
        await db[self.collection].update_one(
            {"task_id": task_id, "channel": "backtest"},
            {
                "$set": doc,
                "$setOnInsert": {
                    "created_at": now_tz(),
                    "reflection_status": None,
                    "reflected_at": None,
                    "reflection_retry_count": 0,
                },
            },
            upsert=True,
        )

    async def backfill_benchmarks(self, batch_size: int = 2000) -> int:
        """存量 settled 记录补基准字段（幂等，不重定价股票腿）。

        匹配 benchmark_symbol 缺失/为 null 且已有入场出场日期的记录；
        基准数据不可得时仍写入 benchmark_symbol（防止每轮重复匹配）。
        """
        await self._ensure_indexes()
        db = get_mongo_db()
        bench_cache: Dict = {}
        updated = 0
        cursor = (
            db[self.collection]
            .find(
                {
                    "status": "settled",
                    "benchmark_symbol": None,
                    "entry_date": {"$ne": None},
                    "exit_date": {"$ne": None},
                }
            )
            .sort("settled_at", 1)
            .limit(batch_size)
        )
        async for rec in cursor:
            try:
                bench_fields = await self._compute_benchmark(
                    rec["market"],
                    rec.get("board"),
                    rec.get("signal") or "Hold",
                    rec["entry_date"],
                    rec["exit_date"],
                    rec.get("return_pct") or 0.0,
                    bench_cache,
                )
                if bench_fields.get("alpha_pct") is None:
                    # 算不出基准价：只落 symbol 标记已尝试（价格字段保持 null），
                    # 防止下轮回填重复匹配同一批记录
                    attempted = resolve_benchmark(
                        rec["market"], rec.get("board") if rec["market"] == "CN" else None
                    )
                    bench_fields = {"benchmark_symbol": attempted} if attempted else {}
                if bench_fields:
                    await db[self.collection].update_one({"_id": rec["_id"]}, {"$set": bench_fields})
                updated += 1
            except Exception:
                logger.warning(f"基准回填单条失败(跳过) task={rec.get('task_id')}", exc_info=True)
        logger.info(f"基准回填完成: {updated} 条")
        return updated

    # ── 结算反思（记忆闭环写路径）──

    async def _create_reflection_knowledge_draft(
        self, rec: Dict[str, Any], lesson: str
    ) -> Optional[str]:
        """把结算反思生成 knowledge_entries 草稿（pending_review / auto_draft）。

        幂等：同一结算记录（source.task_id 精确匹配 + settlement-reflection 标签）已有
        auto_draft 条目时复用其 entry_id，不重复创建。草稿状态不进入检索注入，
        须经人工审核通过（approved）后才生效。失败向上抛出，由调用方降级处理。
        """
        from app.core.horizons import HORIZON_DAYS
        from app.services.knowledge_entry_service import KnowledgeEntryService

        source_task_id = str(rec.get("task_id") or rec.get("_id"))
        symbol = rec.get("symbol")
        market = str(rec.get("market") or "").strip().upper() or None
        horizon_days = int(rec.get("horizon_days") or DEFAULT_HORIZON_DAYS)
        days_to_horizon = {v: k for k, v in HORIZON_DAYS.items()}
        horizon = days_to_horizon.get(horizon_days, f"{horizon_days}d")

        svc = KnowledgeEntryService()
        existing = await svc.list_entries(
            task_id=source_task_id,
            symbol=str(symbol) if symbol else None,
            tag="settlement-reflection",
            page_size=50,
        )
        for item in existing.get("items") or []:
            src = item.get("source") or {}
            if (
                item.get("origin") == "auto_draft"
                and src.get("type") == "analysis"
                and str(src.get("task_id") or "") == source_task_id
            ):
                return item.get("entry_id")

        parts = [f"{rec.get('signal')} 预测结算"]
        if rec.get("stated_confidence") is not None:
            parts.append(f"置信度 {rec.get('stated_confidence')}")
        if rec.get("return_pct") is not None:
            parts.append(f"收益 {rec.get('return_pct')}%")
        if rec.get("alpha_pct") is not None:
            parts.append(f"超额 {rec.get('alpha_pct')}%")
        if rec.get("direction_hit") is not None:
            parts.append(f"方向命中={rec.get('direction_hit')}")
        detail = "；".join(parts)[:4000]

        payload = {
            "source": {
                "type": "analysis",
                "task_id": source_task_id,
                "symbol": symbol,
                "market": market,
                "as_of_date": rec.get("decision_date"),
            },
            "scene": {
                "horizon": horizon,
                "tags": ["settlement-reflection"],
            },
            "attribution": {
                "category": "other",
                "sub_category": "settlement_reflection",
                "detail": detail,
            },
            "lesson": lesson,
            "applicability": {
                "markets": [market] if market else [],
                "horizons": [horizon] if horizon else [],
                "industries": [],
                "strategies": [],
            },
            "confidence": 0.5,
            "tags": ["settlement-reflection"],
            "origin": "auto_draft",
            "review_status": "pending_review",
        }
        entry = await svc.create_entry(
            payload,
            actor="settlement_reflector",
            review_status="pending_review",
            origin="auto_draft",
        )
        return entry.get("entry_id")

    async def reflect_on_settlements(
        self, limit: int = 100, reflector_factory=None
    ) -> Dict[str, int]:
        """对已结算未反思的记录批量生成教训并写入 trader_memory。

        settle_due 之后的独立 pass（不内联进 _settle_record：结算保持纯数据
        路径可测，反思的 LLM 时延与失败不污染结算统计）。

        - 只反思 Buy/Sell（Hold 无对错可总结）
        - reflection_status: None/failed → 待处理（$ne "done" 兼容存量记录），
          done → 跳过；retry_count >= 3 不再重试（防 failed 死循环刷 LLM 调用）
        - 教训写入带 metadata（decision_date / resolution_date=exit_date / symbol /
          signal / user_id），读侧 fetch_memory_brief(as_of) 按 resolution_date
          防前视（历史日期分析看不到当时未揭晓的教训）
        - 同步生成 knowledge_entries 草稿（origin=auto_draft，review_status=pending_review，
          待人工审核后才可被检索注入）；同一结算记录幂等复用，草稿创建失败只记日志
        - 反思失败不回滚结算，只置 failed

        Args:
            limit: 单批上限（每条一次廉价 LLM 调用，夜间 job 分钟级）
            reflector_factory: 返回 Reflector 的零参工厂（测试注入用；
                默认 debate 档客户端）
        """
        from app.engine.agents.utils.memory import FinancialSituationMemory
        from app.engine.default_config import DEFAULT_CONFIG

        db = get_mongo_db()
        stats = {"reflected": 0, "failed": 0}
        query = {
            "status": "settled",
            "signal": {"$in": ["Buy", "Sell"]},
            "reflection_status": {"$ne": "done"},
            "$or": [
                {"reflection_retry_count": {"$lt": 3}},
                {"reflection_retry_count": {"$exists": False}},
            ],
        }
        cursor = (
            db[self.collection]
            .find(query)
            .sort("settled_at", 1)
            .limit(limit)
        )
        docs = await cursor.to_list(length=limit)
        if not docs:
            return stats

        factory = reflector_factory or _default_reflector_factory()
        reflector = factory()
        # trader_memory 槽与运行时注入点对称（stage_2/trader.py 等六处检索消费）；
        # ChromaDBManager 单例防并发冲突，构造廉价
        memory = FinancialSituationMemory("trader_memory", dict(DEFAULT_CONFIG))

        for rec in docs:
            # situation 文本含自然语域摘要：纯数字模板在 embedding 空间检索失灵
            brief = (
                f"[{rec.get('decision_date')}] {rec.get('stock_name') or ''}({rec.get('symbol')})"
                f"【{rec.get('signal')}·置信度{rec.get('stated_confidence')}】 "
                f"{(rec.get('decision_summary') or '')[:400]}"
            )
            outcome = {
                "return_pct": rec.get("return_pct"),
                "benchmark_symbol": rec.get("benchmark_symbol"),
                "benchmark_return_pct": rec.get("benchmark_return_pct"),
                "alpha_pct": rec.get("alpha_pct"),
                "horizon_days": rec.get("horizon_days") or DEFAULT_HORIZON_DAYS,
            }
            try:
                lesson = await reflector.reflect_on_outcome(brief, outcome)
            except Exception:
                logger.warning(f"结果反思异常 task={rec.get('task_id')}", exc_info=True)
                lesson = None

            if not lesson:
                await db[self.collection].update_one(
                    {"_id": rec["_id"]},
                    {"$set": {"reflection_status": "failed"}, "$inc": {"reflection_retry_count": 1}},
                )
                stats["failed"] += 1
                continue

            try:
                memory.add_situations(
                    [(brief, lesson)],
                    metadata_list=[
                        {
                            "decision_date": rec.get("decision_date"),
                            "resolution_date": rec.get("exit_date"),
                            "symbol": rec.get("symbol"),
                            "signal": rec.get("signal"),
                            "user_id": rec.get("user_id"),
                        }
                    ],
                )
            except Exception:
                logger.warning(f"教训写入记忆失败 task={rec.get('task_id')}", exc_info=True)
                await db[self.collection].update_one(
                    {"_id": rec["_id"]},
                    {"$set": {"reflection_status": "failed"}, "$inc": {"reflection_retry_count": 1}},
                )
                stats["failed"] += 1
                continue

            # 同步生成知识草稿（avoid 双轨割裂）：草稿失败不影响记忆写入与反思状态
            try:
                draft_id = await self._create_reflection_knowledge_draft(rec, lesson)
                if draft_id:
                    stats["knowledge_drafts"] = stats.get("knowledge_drafts", 0) + 1
            except Exception:
                logger.warning(
                    f"反思知识草稿创建失败(忽略) task={rec.get('task_id')}", exc_info=True
                )

            await db[self.collection].update_one(
                {"_id": rec["_id"]},
                {"$set": {"reflection_status": "done", "reflected_at": now_tz()}},
            )
            stats["reflected"] += 1

        logger.info(f"结算反思批次完成: {stats}")
        return stats

    # ── 聚合与查询 ──

    async def get_scorecard(
        self,
        channel: str = "online",
        symbol: Optional[str] = None,
        months: int = 12,
        horizon: Optional[str] = None,
    ) -> ScorecardOut:
        await self._ensure_indexes()
        db = get_mongo_db()
        base: Dict[str, Any] = {}
        if channel != "all":
            base["channel"] = channel
        if symbol:
            base["symbol"] = symbol.strip()
        if horizon:
            # 按档过滤（short/mid/long → 7/20/60；非法档忽略走全量）
            hd = horizon_days_of(horizon)
            if hd:
                base["horizon_days"] = hd
        window_start = (now_tz().date() - timedelta(days=30 * months)).isoformat()
        scoped = {**base, "decision_date": {"$gte": window_start}}

        # 按信号和期限的总数保留 Hold；所有命中率只以已结算且可判方向的记录为分母。
        directional = {
            "$and": [
                {"$eq": ["$status", "settled"]},
                {"$in": ["$signal", ["Buy", "Sell"]]},
                {"$eq": [{"$type": "$direction_hit"}, "bool"]},
            ]
        }
        direction_counts = {
            "hit_n": {"$sum": {"$cond": [directional, 1, 0]}},
            "hits": {"$sum": {"$cond": [{"$and": [directional, "$direction_hit"]}, 1, 0]}},
        }
        facet = {
            "counts": [
                {"$group": {"_id": {"status": "$status", "signal": "$signal"}, "n": {"$sum": 1}}}
            ],
            "hit": [
                {"$match": {"$expr": directional}},
                {
                    "$group": {
                        "_id": None,
                        "n": {"$sum": 1},
                        "hits": {"$sum": {"$cond": ["$direction_hit", 1, 0]}},
                        "rets": {"$push": "$return_pct"},
                        "alphas": {"$push": "$alpha_pct"},
                        "bench_hits": {"$sum": {"$cond": ["$direction_hit_vs_benchmark", 1, 0]}},
                        "alpha_n": {"$sum": {"$cond": [{"$ne": ["$alpha_pct", None]}, 1, 0]}},
                    }
                },
            ],
            "calibration": [
                {
                    "$match": {
                        "$expr": directional,
                        "stated_confidence": {"$type": "number", "$gte": 0, "$lte": 100},
                    }
                },
                {
                    "$addFields": {
                        "bucket": {
                            "$switch": {
                                "branches": [
                                    {"case": {"$lt": ["$stated_confidence", 60]}, "then": "<60"},
                                    {"case": {"$lt": ["$stated_confidence", 70]}, "then": "60-70"},
                                    {"case": {"$lt": ["$stated_confidence", 80]}, "then": "70-80"},
                                ],
                                "default": "80+",
                            }
                        }
                    }
                },
                {
                    "$group": {
                        "_id": "$bucket",
                        "n": {"$sum": 1},
                        "hits": {"$sum": {"$cond": ["$direction_hit", 1, 0]}},
                        "avg_conf": {"$avg": "$stated_confidence"},
                    }
                },
            ],
            "trend": [
                {"$match": {"$expr": directional}},
                {
                    "$group": {
                        "_id": {"$substrCP": ["$decision_date", 0, 7]},
                        "n": {"$sum": 1},
                        "hits": {"$sum": {"$cond": ["$direction_hit", 1, 0]}},
                        "avg_ret": {"$avg": "$return_pct"},
                        "avg_alpha": {"$avg": "$alpha_pct"},
                    }
                },
                {"$sort": {"_id": 1}},
            ],
            "by_signal": [
                {"$match": {"status": "settled"}},
                {
                    "$group": {
                        "_id": "$signal",
                        "n": {"$sum": 1},
                        **direction_counts,
                        "avg_ret": {"$avg": "$return_pct"},
                        "avg_alpha": {"$avg": "$alpha_pct"},
                    }
                },
            ],
            # 分期限统计：全状态分组（pending 只计数不阅卷——长线决策大量时间
            # 处于 pending，与已结算命中率分开呈现；对齐 ai-hedge-fund 记分卡口径）
            "by_horizon": [
                {
                    "$group": {
                        "_id": "$horizon_days",
                        "n": {"$sum": 1},
                        "pending": {"$sum": {"$cond": [{"$eq": ["$status", "pending"]}, 1, 0]}},
                        **direction_counts,
                        "avg_ret": {"$avg": "$return_pct"},
                    }
                },
                {"$sort": {"_id": 1}},
            ],
        }
        rows = await db[self.collection].aggregate([{"$match": scoped}, {"$facet": facet}]).to_list(1)
        row = rows[0] if rows else {}

        total_registered = settled_non_hold = pending = unfillable = hold = 0
        for c in row.get("counts") or []:
            key, n = c["_id"], c["n"]
            total_registered += n
            # Hold 口径：全部状态的 Hold 决策（登记但不计命中率），不止已结算
            if key.get("signal") == "Hold":
                hold += n
            if key.get("status") == "pending":
                pending += n
            elif key.get("status") == "unfillable":
                unfillable += n
            elif key.get("status") == "settled" and key.get("signal") != "Hold":
                settled_non_hold += n

        out = ScorecardOut(channel=channel)
        out.total_registered = total_registered
        out.settled_count = settled_non_hold
        out.pending_count = pending
        out.unfillable_count = unfillable
        out.hold_count = hold

        hit_rows = row.get("hit") or []
        if hit_rows:
            h = hit_rows[0]
            n = h["n"]
            out.hit_rate = round(h["hits"] / n, 4) if n else None
            out.hit_ci = wilson_ci(h["hits"], n)
            rets = [r for r in (h.get("rets") or []) if isinstance(r, (int, float))]
            if rets:
                out.avg_return_pct = round(sum(rets) / len(rets), 2)
                out.median_return_pct = round(statistics.median(rets), 2)
            # alpha 统计：仅基准可得样本（与命中率分母不同，样本数单独透出）
            alphas = [a for a in (h.get("alphas") or []) if isinstance(a, (int, float))]
            alpha_n = h.get("alpha_n") or len(alphas)
            if alphas:
                out.avg_alpha_pct = round(sum(alphas) / len(alphas), 2)
                out.median_alpha_pct = round(statistics.median(alphas), 2)
            out.alpha_count = alpha_n
            if alpha_n:
                out.benchmark_hit_rate = round((h.get("bench_hits") or 0) / alpha_n, 4)

        calib_map = {c["_id"]: c for c in row.get("calibration") or []}
        out.calibration = [
            ConfidenceBucketOut(
                bucket=b,
                count=calib_map[b]["n"] if b in calib_map else 0,
                avg_confidence=round(calib_map[b]["avg_conf"], 1) if b in calib_map else None,
                hit_rate=round(calib_map[b]["hits"] / calib_map[b]["n"], 4)
                if b in calib_map and calib_map[b]["n"]
                else None,
            )
            for b in _CALIBRATION_BUCKETS
        ]

        out.trend = [
            TrendPointOut(
                month=t["_id"],
                count=t["n"],
                hit_rate=round(t["hits"] / t["n"], 4) if t["n"] else None,
                ci_low=(wilson_ci(t["hits"], t["n"]) or {}).get("low"),
                ci_high=(wilson_ci(t["hits"], t["n"]) or {}).get("high"),
                avg_return_pct=round(t["avg_ret"], 2) if t.get("avg_ret") is not None else None,
                avg_alpha_pct=round(t["avg_alpha"], 2) if t.get("avg_alpha") is not None else None,
            )
            for t in row.get("trend") or []
        ]

        out.by_signal = [
            SignalStatOut(
                signal=s["_id"],
                count=s["n"],
                hit_rate=round(s["hits"] / s["hit_n"], 4) if s["hit_n"] else None,
                avg_return_pct=round(s["avg_ret"], 2) if s.get("avg_ret") is not None else None,
                avg_alpha_pct=round(s["avg_alpha"], 2) if s.get("avg_alpha") is not None else None,
            )
            for s in row.get("by_signal") or []
        ]

        out.by_horizon = [
            HorizonStatOut(
                horizon_days=h["_id"] or DEFAULT_HORIZON_DAYS,
                count=h["n"],
                pending=h["pending"],
                hit_rate=round(h["hits"] / h["hit_n"], 4) if h["hit_n"] else None,
                avg_return_pct=round(h["avg_ret"], 2) if h.get("avg_ret") is not None else None,
            )
            for h in row.get("by_horizon") or []
        ]

        out.unfillable_ratio = round(unfillable / total_registered, 4) if total_registered else None
        return out

    async def list_records(
        self,
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        signal: Optional[str] = None,
        error_type: Optional[str] = None,
        channel: Optional[str] = None,
        horizon_days: Optional[int] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> SettlementListOut:
        db = get_mongo_db()
        q: Dict[str, Any] = {}
        if symbol:
            q["symbol"] = symbol.strip()
        if status:
            q["status"] = status
        if signal:
            q["signal"] = signal
        if error_type:
            q["error_type"] = error_type
        if channel:
            q["channel"] = channel
        if horizon_days:
            q["horizon_days"] = horizon_days
        date_range: Dict[str, str] = {}
        if start_date:
            date_range["$gte"] = start_date
        if end_date:
            date_range["$lte"] = end_date
        if date_range:
            q["decision_date"] = date_range

        total = await db[self.collection].count_documents(q)
        cursor = (
            db[self.collection]
            .find(q)
            .sort("decision_date", -1)
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)
        items = [SettlementOut.model_validate(d).model_dump() for d in docs]
        return SettlementListOut(items=items, total=total, page=page, page_size=page_size)

    async def get_by_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        db = get_mongo_db()
        doc = await db[self.collection].find_one(
            {"task_id": task_id}, sort=[("created_at", -1)]
        )
        if not doc:
            return None
        out = SettlementOut.model_validate(doc).model_dump()
        if out.get("status") == "pending":
            out["days_remaining"] = await self._days_remaining(out)
        return out

    async def days_remaining(
        self, market: str, decision_date: str, horizon_days: Optional[int] = None
    ) -> Optional[int]:
        """待结算剩余交易日（按计划出场日计，含停牌顺延前的原计划）。"""
        try:
            horizon = horizon_days or DEFAULT_HORIZON_DAYS
            # 与 _compute_settlement 的 unfillable cap 同源（max_wait_days），防判定错位
            end = (
                date.fromisoformat(decision_date) + timedelta(days=max_wait_days(horizon))
            ).isoformat()
            tdays = await self._trading_days(market, decision_date, end)
            after = [d for d in tdays if d > decision_date]
            if len(after) < horizon:
                return None
            planned = after[horizon - 1]
            today = now_tz().strftime("%Y-%m-%d")
            if planned <= today:
                return 0
            return sum(1 for d in after if today < d <= planned)
        except Exception as e:
            # 静默返回 None 会让该决策的剩余天数不可知、可能永不结算且无从排查
            logger.warning(f"计算剩余交易日失败（市场 {market}，决策 {decision_date}）: {e}", exc_info=True)
            return None

    async def _days_remaining(self, doc: Dict[str, Any]) -> Optional[int]:
        return await self.days_remaining(
            doc["market"], doc["decision_date"], doc.get("horizon_days") or DEFAULT_HORIZON_DAYS
        )


_settlement_service: Optional[SettlementService] = None


def get_settlement_service() -> SettlementService:
    global _settlement_service
    if _settlement_service is None:
        _settlement_service = SettlementService()
    return _settlement_service


def _default_reflector_factory():
    """默认反思器：debate 档客户端（后处理惯例，与 Summarizer/SignalProcessor 同档）。"""

    def _build():
        from app.engine.agents.postprocess.reflector import Reflector
        from app.llm.providers import get_engine_clients

        clients = get_engine_clients()
        client = clients.get("debate")
        if client is None:
            raise RuntimeError("无可用 debate 档 LLM 客户端，跳过结算反思")
        return Reflector(client)

    return _build


async def run_settlement_job() -> None:
    """每日结算 job 体（APScheduler 调度，收盘数据入库后执行）。"""
    try:
        stats = await get_settlement_service().settle_due()
        if any(stats.values()):
            logger.info(f"每日决策结算完成: {stats}")
    except Exception:
        logger.error("每日决策结算 job 失败", exc_info=True)
    # 结算后反思 pass（独立开关；失败只 WARNING，不影响结算结果）
    from app.core.config import settings

    if getattr(settings, "SETTLEMENT_REFLECTION_ENABLED", True):
        try:
            rstats = await get_settlement_service().reflect_on_settlements()
            if any(rstats.values()):
                logger.info(f"结算反思 pass 完成: {rstats}")
        except Exception:
            logger.warning("结算反思 pass 失败(忽略)", exc_info=True)
