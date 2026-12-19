"""L0 因子计算引擎 — 读标准集合，批量向量化计算 19 因子并落库 stock_factor_scores。

设计约束（spec §7）：
- 全市场批量向量化（groupby + 滚动窗口），禁止逐股串行读库
- 按实际交易日投影基础资料，排除当时可确认的 ST、尚未上市、缺当日日线或窗口不足 60 日的股票
- 可选域（money_flow 等）当日缺失时对应因子置 NaN，不阻塞
- 交易日窗口取自 daily_quotes 日线，兼容未标周期的旧记录

对外入口：
- compute_factors(market) -> DataFrame   纯读+算（测试/诊断用）
- compute_and_store(market) -> dict      算+落库（调度入口）
"""

import asyncio
import logging
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from app.data.core.as_of import as_of_day, financial_period_day, normalize_day, project_basic_info_for_as_of
from app.data.core.financial_history import financial_history_stages
from app.data.factors.scoring import compute_style_scores, rank_factors_by_industry
from app.data.factors.strategy_config import get_factor_groups, get_style_weights
from app.data.schema.domains.factor_scores import FACTOR_FIELDS, SCORE_FIELDS
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.daily_indicators_repo import DailyIndicatorsRepo
from app.data.storage.mongo.repositories.factor_scores_repo import FactorScoresRepo
from app.models.screening_dsl import is_st_name, resolve_screening_board
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

# 补算完整性阈值：因子行数低于「当日行情行数 × 该比例」视为半截写入，
# 需要重算。引擎剔除 ST 与行情不足 60 日的股票，典型占全市场 <20%，0.8 留出余量
_BACKFILL_COMPLETENESS_RATIO = 0.8
_DAILY_QUOTES = {"period": {"$in": [None, "daily"]}}

# 期初因子点查的并发上限：need 覆盖全市场（~5000 标的）时不打满 Motor
# 连接池（默认 maxPoolSize=100），也避免对库瞬时打出全量 QPS
_PRIOR_QUERY_SEM = asyncio.Semaphore(16)


def _ema(values: np.ndarray, span: int) -> np.ndarray:
    """EMA 递推（口径同 app/utils/indicators）。"""
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(values, dtype=float)
    out[0] = values[0]
    for i in range(1, len(values)):
        out[i] = alpha * values[i] + (1 - alpha) * out[i - 1]
    return out


def _macd_golden_days(close: np.ndarray) -> float:
    """金叉状态天数：dif>dea 时为最近一次死叉以来的天数（正），反之为负。

    窗口内有缺失价（NaN，例如复权因子缺失导致复权价算不出）时返回 NaN：
    EMA 递推会让缺失一路传染到末位，dif / dea 的比较全部为假，不拦的话会
    得到「-窗口长度」这种看似有效的脏值。
    """
    if len(close) < 35:  # EMA26+DEA9 预热不足，不可判
        return np.nan
    if not np.isfinite(close).all():
        return np.nan
    dif = _ema(close, 12) - _ema(close, 26)
    dea = _ema(dif, 9)
    above = dif[-1] > dea[-1]
    days = 0
    for i in range(len(close) - 1, -1, -1):
        if above and dif[i] <= dea[i]:
            break
        if not above and dif[i] >= dea[i]:
            break
        days += 1
    return float(days) if above else -float(days)


def _consecutive_up_days(vol: np.ndarray) -> float:
    """末位起连续放量天数。待比较的成交量缺失时无法判定连续天数。"""
    days = 0
    for i in range(len(vol) - 1, 0, -1):
        if not (np.isfinite(vol[i]) and np.isfinite(vol[i - 1])):
            return np.nan
        if vol[i] > vol[i - 1]:
            days += 1
        else:
            break
    return days


class FactorScoreEngine:
    QUOTE_WINDOW_TRADE_DAYS = 120      # 动量/趋势/量能窗口
    PERCENTILE_WINDOW_TRADE_DAYS = 500 # 估值分位窗口
    FLOW_WINDOW_TRADE_DAYS = 5         # 资金窗口
    MIN_QUOTE_ROWS = 60                # 数据不足剔除线

    async def compute_and_store(self, market: str = "CN",
                                as_of: Optional[str] = None) -> Dict:
        df = await self.compute_factors(market, as_of=as_of)
        if df.empty:
            return {"status": "skipped", "reason": "no_data", "rows": 0}
        trade_date = str(df["trade_date"].iloc[0])
        if as_of and normalize_day(trade_date) != as_of_day(as_of):
            # 该交易日没有行情数据（as_of 不在 daily_quotes 里）→ 不落库，
            # 避免把「上一日的结果」当成 as_of 写进去（曾因此产生错位数据）
            return {"status": "skipped", "reason": "as_of_not_available",
                    "as_of": str(as_of), "got": trade_date}
        records = self._to_records(df, market)
        written = await FactorScoresRepo().upsert_many(records, market=market)
        return {
            "status": "ok",
            "trade_date": trade_date,
            "symbols": int(len(records)),
            "written": int(written),
        }

    async def backfill_missing(self, market: str = "CN", lookback: int = 10,
                               max_dates: int = 5) -> Dict:
        """补算「缺口 / 不完整交易日」的因子分。

        背景：compute_and_store 只算 daily_quotes 的**最新单日**。若某交易日跑批时
        当日行情尚未入库（同步慢/失败），那次会回退算成上一日，且之后每次跑都只算
        「当时最新」→ 该交易日永久缺失。这里按最近 lookback 个交易日对比
        factor_scores 的完整性，把缺的 / 只写了半截的日子补算回来。

        「已补」以完整性为准而非日期存在性：factor 行数低于「当日行情行数 ×
        _BACKFILL_COMPLETENESS_RATIO」即视为不完整（半截写入）。

        Returns:
            {"status": ok/partial/failed, "checked": n, "missing": [...],
             "filled": [...], "failed": [...]}——status 与 failed 供调用方
            （调度）上报：补算异常不应被吞成监控里的成功。
        """
        quotes_coll = get_collection_name("daily_quotes", market)
        dates = await self._recent_trade_dates(market, quotes_coll, lookback)
        if not dates:
            return {"status": "ok", "checked": 0, "missing": [],
                    "filled": [], "failed": []}
        db = get_motor_db()
        fs_coll = db[get_collection_name("factor_scores", market)]
        missing: List[str] = []
        for d in dates:
            f_cnt = await fs_coll.count_documents({"trade_date": d})
            if f_cnt == 0:
                missing.append(d)
                continue
            # 同股同日可能兼有旧记录与显式日线，截面完整性按证券数衡量。
            q_cnt = len(await db[quotes_coll].distinct("symbol", {"trade_date": d, **_DAILY_QUOTES}))
            # 浮点比较（不做 int 截断）：截断会让「差半截」的小样本日漏判
            if q_cnt and f_cnt < q_cnt * _BACKFILL_COMPLETENESS_RATIO:
                missing.append(d)
        filled: List[str] = []
        failed: List[str] = []
        for d in missing[:max_dates]:
            try:
                res = await self.compute_and_store(market, as_of=d)
                if res.get("status") == "ok":
                    filled.append(d)
                else:
                    failed.append(d)
                logger.info("因子分补算 %s: %s", d, res)
            except Exception as e:  # noqa: BLE001 - 单日失败不阻断其余补算
                failed.append(d)
                logger.warning("因子分补算失败 %s: %s", d, e, exc_info=True)
        status = "ok" if not failed else ("partial" if filled else "failed")
        return {"status": status, "checked": len(dates), "missing": missing,
                "filled": filled, "failed": failed}

    # ── 读取 ────────────────────────────────────────────────

    async def _recent_trade_dates(self, market: str, coll_name: str,
                                  n: int, as_of: Optional[str] = None) -> List[str]:
        db = get_motor_db()
        query = _DAILY_QUOTES if coll_name == get_collection_name("daily_quotes", market) else {}
        distinct = await db[coll_name].distinct("trade_date", query)
        dates = sorted([d for d in distinct if d], reverse=True)
        if as_of:
            # 指定「算到哪一天」时，只取不晚于该日的交易日（补算历史缺口用）
            cutoff = as_of_day(as_of)
            dates = [
                d for d in dates
                if (day := normalize_day(d)) is not None and day <= cutoff
            ]
        if dates and coll_name == get_collection_name("daily_indicators", market):
            # 估值窗口先排除标准日历明示休市日，再截取 n 日；
            # 窗口与末值共用同一组日期，避免休市行改变样本权重或成为末日。
            closed = await DailyIndicatorsRepo.known_closed_dates(
                market,
                start=str(dates[-1])[:10],
                end=str(dates[0])[:10],
            )
            if closed:
                dates = [d for d in dates if str(d)[:10] not in closed]
        return dates[:n]

    async def _stream_find(self, market: str, domain: str, query: Dict,
                           projection: Dict,
                           ensure_cols: Optional[List[str]] = None) -> pd.DataFrame:
        """流式拉取为 DataFrame；ensure_cols 中的列不存在时补 NaN。

        真实库可选域（daily_indicators/financial_data 等）文档字段不齐是
        常态——DataFrame 按出现过的键建列，全库缺失的键不会成列，下游
        取列会 KeyError（曾因 dividend_yield 整列缺失崩过批算）。
        """
        db = get_motor_db()
        coll = db[get_collection_name(domain, market)]
        rows: List[Dict] = []
        async for doc in coll.find(query, projection):
            doc.pop("_id", None)
            rows.append(doc)
        df = pd.DataFrame(rows)
        if ensure_cols and not df.empty:
            for c in ensure_cols:
                if c not in df.columns:
                    df[c] = np.nan
        return df

    async def compute_factors(self, market: str = "CN",
                              as_of: Optional[str] = None) -> pd.DataFrame:
        quote_dates = await self._recent_trade_dates(
            market, get_collection_name("daily_quotes", market),
            self.QUOTE_WINDOW_TRADE_DAYS, as_of=as_of)
        if not quote_dates:
            logger.warning("daily_quotes 无数据，因子计算跳过")
            return pd.DataFrame()
        trade_date = quote_dates[0]
        quote_min = quote_dates[-1]

        # 截止日可能落在周末。用实际交易日投影原始文档，避免 pandas 转换时间与缺值后误判。
        collection = get_motor_db()[get_collection_name("basic_info", market)]
        rows = await collection.find({}, {
            "_id": 0, "symbol": 1, "name": 1, "industry": 1, "list_date": 1, "updated_at": 1,
            "market": 1, "board": 1,
        }).to_list(length=None)
        basic = pd.DataFrame.from_records([
            {**row, "board": resolve_screening_board(row, as_of=trade_date) if market == "CN" else None}
            for row in project_basic_info_for_as_of(rows, trade_date)
            if row.get("symbol") and not is_st_name(row.get("name"), symbol=row["symbol"])
        ], columns=["symbol", "name", "industry", "board"])
        if basic.empty:
            return pd.DataFrame()
        # 空白行业不能组成一个有行业分位的虚构组。
        basic["industry"] = basic["industry"].replace(r"^\s*$", np.nan, regex=True)

        # 行情窗口（复权因子 join）；上界收到 trade_date——指定 as_of 补算历史缺口时，
        # 不能把该日之后的行情读进来（动量/趋势/量能都取窗口末值，读到未来行情会算错日）
        quotes = await self._stream_find(market, "daily_quotes", {
            "trade_date": {"$gte": quote_min, "$lte": trade_date},
            **_DAILY_QUOTES,
        }, {"symbol": 1, "trade_date": 1, "period": 1, "close": 1, "volume": 1,
            "amount": 1},
            ensure_cols=["symbol", "trade_date", "period", "close", "volume",
                         "amount"])
        if quotes.empty:
            return pd.DataFrame()
        # 窗口内最近一笔可能早于本次交易日，不能给缺当日日线的标的沿用旧价格打分。
        traded = quotes.loc[quotes["trade_date"] == trade_date, "symbol"]
        eligible = set(basic["symbol"]).intersection(traded)
        # 日线优先于未标周期的旧记录。先按整行去重，避免同日重复计数或拼接两个版本的字段。
        quotes = quotes[quotes["symbol"].isin(eligible)].sort_values(["symbol", "trade_date", "period"])
        if quotes.pop("period").isna().any():
            quotes = quotes.drop_duplicates(["symbol", "trade_date"])
        counts = quotes.groupby("symbol")["trade_date"].transform("count")
        quotes = quotes[counts >= self.MIN_QUOTE_ROWS]
        if quotes.empty:
            return pd.DataFrame()

        adj = await self._stream_find(market, "adj_factors", {
            "trade_date": {"$gte": quote_min, "$lte": trade_date}},
            {"symbol": 1, "trade_date": 1, "adj_factor": 1},
            ensure_cols=["symbol", "trade_date", "adj_factor"])
        if not adj.empty:
            quotes = quotes.merge(adj, on=["symbol", "trade_date"], how="left")
            # 复权因子只在除权除息日变动：缺失日按该标的前一已知值填充。
            # 窗口内整段无因子行的标的（稀疏序列源、同步中断超过窗口）先取
            # 窗口前最近一行因子作期初值写入首行，前向填充自然铺开（as-of：
            # 期初因子持有到窗口内第一个真实因子行）。窗口中段才开始有因子
            # 行的标的前段保持 NaN（groupby.first 跳过 NaN，检测不到「首段
            # 缺失」，不补期初值——动量因子按数据缺失处理）。库里从头到尾
            # 都没有因子行的标的同样保持 NaN（close_adj 及受影响的动量/趋势
            # 因子为 NaN），不得假设 1.0 —— 1.0 与窗口内其他日子差一个
            # 因子量级
            first_na = quotes.groupby("symbol")["adj_factor"].first()
            need = sorted(first_na[first_na.isna()].index.tolist())
            prior = await self._prior_adj_factors(market, need, quote_min)
            quotes = self._apply_prior_adj_factors(quotes, prior)
            quotes["adj_factor"] = quotes.groupby("symbol")["adj_factor"].ffill()
            quotes["close_adj"] = quotes["close"] * quotes["adj_factor"]
        else:
            # 窗口内全市场无因子行（同步中断超过窗口 / 源当日全缺）：窗口前
            # 有因子行的标的同样带期初值；窗口前也没有的维持「该市场无复权
            # 数据按 1 处理」的既有降级（close_adj = close）
            all_symbols = sorted(quotes["symbol"].unique().tolist())
            prior = await self._prior_adj_factors(market, all_symbols, quote_min)
            if prior:
                quotes["adj_factor"] = np.nan
                quotes = self._apply_prior_adj_factors(quotes, prior)
                quotes["adj_factor"] = quotes.groupby("symbol")["adj_factor"].ffill()
                quotes["close_adj"] = quotes["close"] * quotes["adj_factor"].fillna(1.0)
            else:
                quotes["close_adj"] = quotes["close"]

        df = self._compute_momentum_trend_volume(quotes)
        df = df.merge(basic, on="symbol", how="left")
        df = df.set_index("symbol")

        # 估值分位 + 量比 + 股息（可选窗口数据不足时 NaN）
        df = df.join(await self._compute_valuation(market, trade_date))
        # 资金（可选域）
        df = df.join(await self._compute_flow(market, quote_dates, quotes))
        # 质量财务（按公告日 ≤ trade_date 过滤，保证补算历史日的时点正确）
        df = df.join(await self._compute_quality(market, as_of=trade_date))

        # 评分（rank 需 industry 列；join 后 symbol 回列供落库）
        df = rank_factors_by_industry(df, FACTOR_FIELDS)
        df = compute_style_scores(df, get_factor_groups(), get_style_weights())
        df = df.reset_index()
        df["trade_date"] = trade_date
        return df

    # ── 因子计算（向量化） ─────────────────────────────────

    def _compute_momentum_trend_volume(self, q: pd.DataFrame) -> pd.DataFrame:
        """输入为按证券、日期升序的日线。取末行保留当日缺值，避免 groupby.last 回退到往日。"""
        g = q.groupby("symbol", sort=False)
        last = g.tail(1).set_index("symbol")

        def _ret(col: str, k: int) -> pd.Series:
            # k 日收益 = 末值 / k 个交易日前值 - 1（iloc[-(k+1)] 即 T-k 日）
            return (last[col] / g[col].apply(
                lambda s, _k=k: s.iloc[-(_k + 1)] if len(s) >= _k + 1 else np.nan)
                - 1.0) * 100.0

        out = pd.DataFrame(index=last.index)
        out["ret_5d"] = _ret("close_adj", 5)
        out["ret_20d"] = _ret("close_adj", 20)
        out["ret_60d"] = _ret("close_adj", 60)
        # 60 日新高距离（正=低于高点）
        high60 = g["close_adj"].apply(lambda s: s.tail(60).max())
        out["dist_to_60d_high"] = (high60 / last["close_adj"] - 1.0) * 100.0
        # 趋势
        ma20 = g["close_adj"].apply(lambda s: s.tail(20).mean()).where(last["close_adj"].notna())
        ma20_prev5 = g["close_adj"].apply(lambda s: s.tail(25).head(20).mean())
        out["bias_ma20"] = (last["close_adj"] / ma20 - 1.0) * 100.0
        out["ma20_slope"] = (ma20 / ma20_prev5 - 1.0) * 100.0
        out["macd_golden_days"] = pd.Series({
            sym: _macd_golden_days(grp["close_adj"].to_numpy(dtype=float))
            for sym, grp in g
        })
        # 量能：放大倍数用成交量口径——单股内换手率=成交量/流通股本，
        # 股本为常数，二者放大倍数数学等价；turnover_rate 在当前同步
        # 链路缺失（daily_quotes 不落该字段），volume 口径不依赖它
        vol = g["volume"]
        out["turnover_amp"] = last["volume"] / vol.apply(
            lambda s: s.tail(21).head(20).mean())
        out["consecutive_vol_up_days"] = g["volume"].apply(
            lambda s: _consecutive_up_days(s.to_numpy(dtype=float)))
        return out

    async def _prior_adj_factors(self, market: str, symbols: List[str],
                                 quote_min: str) -> Dict[str, float]:
        """取每个标的在行情窗口起点之前最近一行复权因子（期初值）。

        按标的做 ``(symbol, trade_date)`` 索引点查（``find_one`` + 逆序排序
        取最近一行）：任意长的历史缺口都能带到期初值，且扫描量不随历史深度
        放大——聚合写法（``$match trade_date < 窗口起点`` 后 ``$group``）在
        need 覆盖全市场时（新部署 / 因子长缺口）会把每个标的的全部历史因子
        行扫一遍，而 ``backfill_missing`` 每天最多重算 5 次。窗口前也没有
        因子行的标的不出现在返回值里（保持 NaN——数据缺失不能当成 1）。
        """
        if not symbols:
            return {}
        db = get_motor_db()
        coll = db[get_collection_name("adj_factors", market)]

        async def _latest_prior(symbol: str):
            async with _PRIOR_QUERY_SEM:
                doc = await coll.find_one(
                    {"symbol": symbol, "trade_date": {"$lt": quote_min}},
                    {"adj_factor": 1},
                    sort=[("trade_date", -1)],
                )
            if doc and doc.get("adj_factor") is not None:
                return symbol, doc["adj_factor"]
            return None

        pairs = await asyncio.gather(*(_latest_prior(s) for s in symbols))
        prior: Dict[str, float] = {}
        for pair in pairs:
            if pair:
                sym, factor = pair
                prior[sym] = factor
        return prior

    @staticmethod
    def _apply_prior_adj_factors(quotes: pd.DataFrame,
                                 prior: Dict[str, float]) -> pd.DataFrame:
        """把窗口前期初因子写入各标的的窗口首行（纯 pandas，便于单测）。

        只写首行：后续 NaN 由调用方的组内前向填充铺开，窗口内出现第一个
        真实因子行时自然切换为真实值（as-of 语义）。
        """
        if not prior:
            return quotes
        first_rows = quotes.drop_duplicates(subset="symbol", keep="first")
        for idx, row in first_rows.iterrows():
            v = prior.get(row["symbol"])
            if pd.isna(row["adj_factor"]) and v is not None and pd.notna(v):
                quotes.loc[idx, "adj_factor"] = v
        return quotes

    async def _compute_valuation(self, market: str, trade_date: str) -> pd.DataFrame:
        """估值分位 + 股息 + 量比 — 全部取 trade_date 时点的值。

        窗口与末值都以 trade_date 为上界：补算历史日时读到其后的
        daily_indicators，会把「最新一天的估值」写进历史行（前视偏差，
        回测时等于提前知道了未来）。
        """
        dates = await self._recent_trade_dates(
            market, get_collection_name("daily_indicators", market),
            self.PERCENTILE_WINDOW_TRADE_DAYS, as_of=trade_date)
        cols = ["pe_ttm_percentile", "pb_percentile", "dividend_yield", "volume_ratio"]
        if not dates or dates[0] != trade_date:
            return pd.DataFrame(columns=cols)
        ind = await self._stream_find(market, "daily_indicators", {
            "trade_date": {"$in": dates}},
            {"symbol": 1, "trade_date": 1, "pe_ttm": 1, "pb": 1,
             "dividend_yield": 1, "volume_ratio": 1},
            ensure_cols=["symbol", "trade_date", "pe_ttm", "pb",
                         "dividend_yield", "volume_ratio"])
        if ind.empty:
            return pd.DataFrame(columns=cols)
        # 只有截面有指标的股票才计算分位，历史窗口不能替代当日观测。
        current = ind.loc[ind["trade_date"] == trade_date, "symbol"]
        ind = ind[ind["symbol"].isin(current)]
        if ind.empty:
            return pd.DataFrame(columns=cols)
        g = ind.sort_values(["symbol", "trade_date"]).groupby("symbol", sort=False)

        def _pct_rank(series: pd.Series) -> float:
            """窗口末值在窗口内的分位（0-100，值越小分位越低）。"""
            cur = series.iloc[-1]
            valid = series.dropna()
            if pd.isna(cur) or valid.empty:
                return np.nan
            return float((valid <= cur).sum() / len(valid) * 100.0)

        out = pd.DataFrame(index=g.size().index)
        out["pe_ttm_percentile"] = g["pe_ttm"].apply(_pct_rank)
        out["pb_percentile"] = g["pb"].apply(_pct_rank)
        last = g.tail(1).set_index("symbol")
        out["dividend_yield"] = last["dividend_yield"]
        out["volume_ratio"] = last["volume_ratio"]
        return out

    async def _compute_flow(self, market: str, quote_dates: List[str], quotes: pd.DataFrame) -> pd.DataFrame:
        recent = quote_dates[: self.FLOW_WINDOW_TRADE_DAYS]
        mf = await self._stream_find(market, "money_flow", {
            "trade_date": {"$in": recent}},
            {"symbol": 1, "trade_date": 1, "main_net_inflow": 1},
            ensure_cols=["symbol", "trade_date", "main_net_inflow"])
        if mf.empty:
            return pd.DataFrame(columns=["main_inflow_5d", "main_inflow_5d_pct"])
        # 资金、成交额都必须覆盖同一组交易日。缺一日时不把四天总和标成五日。
        days = self.FLOW_WINDOW_TRADE_DAYS
        amt = quotes.loc[quotes["trade_date"].isin(recent)].groupby("symbol")["amount"].sum(min_count=days)
        mf = mf.drop_duplicates(["symbol", "trade_date"], keep=False)
        inflow = mf.groupby("symbol")["main_net_inflow"].sum(min_count=days)
        return pd.DataFrame({
            "main_inflow_5d": inflow,
            "main_inflow_5d_pct": inflow / amt.where(amt > 0) * 100.0,
        })

    async def _compute_quality(self, market: str,
                               as_of: Optional[str] = None) -> pd.DataFrame:
        """质量财务因子 — 每 symbol 取「截至 as_of 已公告且报告期不晚于 as_of」的最新一期。

        时点正确性：上界为 as_of 归一化日期（未指定时取实际计算日）。公告日与
        报告期都须可解析且不晚于上界；缺失/空/非法/晚公告/未来报告期均排除，
        不得把缺失公告日视为已可见。最新期与上年同期比较只使用合格行。
        """
        columns = ["roe", "gross_margin", "net_profit_yoy", "debt_ratio"]
        cutoff = as_of_day(as_of) if as_of else now_tz().strftime("%Y-%m-%d")
        coll = get_motor_db()[get_collection_name("financial_data", market)]
        projection = {
            "symbol": 1, "report_period": 1, "statement_type": 1,
            "announce_date": 1, "updated_at": 1, "net_profit": 1,
            "roe": 1, "gross_margin": 1, "debt_ratio": 1,
        }
        pipeline = [{"$project": projection}, *financial_history_stages(cutoff)]
        # 与历史读取、筛选共用每股每期的第一条记录。只保留每股一个结果和
        # 当前待匹配的同比基数，避免为全部历史报告构建 DataFrame。
        rows = []
        current_symbol = None
        previous_period = None
        current_profit = None
        async for doc in coll.aggregate(pipeline, allowDiskUse=True):
            symbol = doc.get("symbol")
            if not symbol or (symbol == current_symbol and not previous_period):
                continue
            period = financial_period_day(doc["report_period"])
            if not period:
                continue
            if symbol != current_symbol:
                current_symbol = symbol
                previous_period = f"{int(period[:4]) - 1:04d}{period[4:]}"
                current_profit = doc.get("net_profit")
                rows.append({
                    "symbol": symbol,
                    "roe": doc.get("roe"),
                    "gross_margin": doc.get("gross_margin"),
                    "debt_ratio": doc.get("debt_ratio"),
                    "net_profit_yoy": np.nan,
                })
            elif period <= previous_period:
                base_profit = doc.get("net_profit")
                if period == previous_period and all(
                    isinstance(v, (int, float)) and v > 0
                    for v in (current_profit, base_profit)
                ):
                    rows[-1]["net_profit_yoy"] = (current_profit / base_profit - 1.0) * 100.0
                # 无论首选基数行是否缺值，都不能改用同报告期的其他报表。
                previous_period = None
        if not rows:
            return pd.DataFrame(columns=columns)
        return pd.DataFrame(rows).set_index("symbol")

    # ── 落库记录 ────────────────────────────────────────────

    def _to_records(self, df: pd.DataFrame, market: str) -> List[Dict]:
        now = now_tz().isoformat()
        keep = ["symbol", "trade_date", "name", "industry", "board"] + FACTOR_FIELDS + SCORE_FIELDS
        recs = []
        for row in df[keep].to_dict("records"):
            # 仓储按主键 $set，缺值必须显式覆盖，否则同日重算会残留上次的行业或分数。
            rec = {k: (None if pd.isna(v) else
                       (v.item() if isinstance(v, np.generic) else v))
                   for k, v in row.items()}
            rec["market"] = market
            rec["data_source"] = "computed"
            rec["updated_at"] = now
            recs.append(rec)
        return recs
