"""统一读取层 — 从 MongoDB 读标准数据 + 新鲜度判定 + 异步刷新通知。"""

import logging
import math
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.data.core.as_of import (
    as_of_day,
    as_of_epoch,
    as_of_timestamp,
    is_record_visible,
    mongo_as_of_filter,
    normalize_as_of,
    normalize_day,
    normalize_timestamp,
    timestamp_to_epoch,
)
from app.data.core.financial_history import financial_history_stages
from app.data.core.index_universe import index_quote_window
from app.data.core.market import is_market_sync_enabled
from app.data.schema.base.enums import FreshnessState

logger = logging.getLogger(__name__)


def _financial_in_range(doc: Dict, start_date: Optional[str], end_date: Optional[str]) -> bool:
    """financial_data 的 report_period 区间过滤（start/end 已归一为 YYYY-MM-DD 或 None）。"""
    rp_raw = doc.get("report_period")
    if rp_raw in (None, ""):
        return True  # 无报告期的记录不因缺字段被过滤
    rp = normalize_day(rp_raw) or str(rp_raw)
    if start_date and rp < start_date:
        return False
    if end_date and rp > end_date:
        return False
    return True


def _news_as_of_query(
    as_of: str, start_date: Optional[str] = None, end_ts: Optional[str] = None,
) -> Dict:
    """news 的 as_of 查询条件：publish_time <= 截止时刻，兼容 publish_ts（epoch 秒）。

    end_ts 缺省取 as_of 时刻上限；start_date 给定时同时约束两个时间字段下界。
    """
    cutoff_ts = end_ts or as_of_timestamp(as_of)
    cutoff_epoch = as_of_epoch(as_of)
    end_epoch = timestamp_to_epoch(cutoff_ts)
    if end_epoch is not None and cutoff_ts != as_of_timestamp(as_of):
        cutoff_epoch = end_epoch
    pub_cond: Dict[str, Any] = {
        "$exists": True,
        "$nin": [None, ""],
        "$lte": cutoff_ts,
    }
    pts_cond: Dict[str, Any] = {}
    if cutoff_epoch is not None:
        pts_cond["$lte"] = cutoff_epoch
    if start_date:
        start_raw = str(start_date)
        start_ts = normalize_timestamp(start_date) or start_raw
        pub_cond["$gte"] = start_ts
        start_epoch = timestamp_to_epoch(start_ts)
        if start_epoch is not None:
            pts_cond["$gte"] = start_epoch
    return {
        "$or": [
            {"publish_time": pub_cond},
            {"publish_time": {"$exists": False}, "publish_ts": pts_cond},
        ]
    }


def _strip_nan(value: Any) -> Any:
    """递归剔除 NaN/Inf，替换为 None，确保返回值可被 JSON 序列化。

    历史脏数据（如 basic_info.industry 为 NaN）会在 BSON→Python 反序列化后
    变成 float('nan')，FastAPI 默认 JSON 编码器会抛出
    "Out of range float values are not JSON compliant"。这里作为读取层的
    最后防线，统一兜底。
    """
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, dict):
        return {k: _strip_nan(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nan(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_strip_nan(v) for v in value)
    return value


def _as_utc_datetime(value: Any) -> Optional[datetime]:
    """把文档里的 ``updated_at`` 归一成带时区的 datetime；无法解析返回 None。

    库里两种形态并存：schema 约定的 ISO 8601 字符串（``CommonFields.to_db_doc``）
    和早期写入路径留下的 datetime 对象，同一只股票的历史行里两种都有。
    新鲜度要跨行比较时间，比较之前必须先归一成同一类型。不带时区的值按 UTC 理解。
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        # Python 3.10 及更早版本的 fromisoformat 不支持 "Z" 后缀，先归一化
        # （3.11+ 原生支持，这里统一兼容两种形式）
        iso_str = value.replace("Z", "+00:00") if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(iso_str)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _apply_projection(domain: str, data: Any) -> None:
    """读取出口的字段方言投影（就地修改）——消费方不再做双字段兼容。

    - news：保证 content 非空（缺失时回填 summary）
    - basic_info：保证 name 键存在（name → name_zh → name_en 兜底链）
    """
    if domain == "news" and isinstance(data, list):
        for doc in data:
            if isinstance(doc, dict) and not doc.get("content"):
                summary = doc.get("summary")
                if summary:
                    doc["content"] = summary
    elif domain == "basic_info":
        docs = data if isinstance(data, list) else [data]
        for doc in docs:
            if isinstance(doc, dict) and not doc.get("name"):
                fallback = doc.get("name_zh") or doc.get("name_en")
                if fallback:
                    doc["name"] = fallback


class Reader:
    """统一读取层。消费方通过 Reader 获取标准数据，不直接访问 MongoDB。"""

    def __init__(self):
        self._repo_cache: Dict[str, Any] = {}
        self._refresh_queue = None
        self._repo_lock = threading.Lock()
        # M8 修复：缓存 freshness_rules.yaml，避免每次 check_freshness 都同步加载。
        self._freshness_rules_cache: Optional[Dict] = None
        self._freshness_rules_mtime: float = 0.0
        self._freshness_rules_lock = threading.Lock()

    def _get_repo(self, domain: str):
        """按域获取对应仓储。"""
        if domain in self._repo_cache:
            return self._repo_cache[domain]

        with self._repo_lock:
            # 双重检查
            if domain in self._repo_cache:
                return self._repo_cache[domain]

            from app.data.storage.mongo.repositories import (
                BasicInfoRepo, DailyQuotesRepo, DailyIndicatorsRepo,
                AdjFactorsRepo, CorporateActionsRepo, FinancialDataRepo,
                MarketQuotesRepo, NewsRepo, TradeCalendarRepo,
                IntradayQuotesRepo, MoneyFlowRepo, MarginTradingRepo,
                DragonTigerRepo, BlockTradeRepo,
                ConnectStatusRepo, SouthboundHoldingRepo, PrePostMarketRepo,
                FactorScoresRepo, ScreeningRecommendationsRepo,
                ScreeningInsightsRepo, IndexQuotesRepo, SectorQuotesRepo,
                DividendRepo, ShareholderRepo, ResearchReportsRepo, AnnouncementsRepo,
                MacroRepo, ConceptsRepo, TradingSuspensionsRepo, EarningsForecastRepo,
            )

            repo_map = {
                "basic_info": BasicInfoRepo,
                "trade_calendar": TradeCalendarRepo,
                "daily_quotes": DailyQuotesRepo,
                "index_quotes": IndexQuotesRepo,
                "daily_indicators": DailyIndicatorsRepo,
                "adj_factors": AdjFactorsRepo,
                "corporate_actions": CorporateActionsRepo,
                "financial_data": FinancialDataRepo,
                "market_quotes": MarketQuotesRepo,
                "news": NewsRepo,
                "intraday_quotes": IntradayQuotesRepo,
                "money_flow": MoneyFlowRepo,
                "margin_trading": MarginTradingRepo,
                "dragon_tiger": DragonTigerRepo,
                "block_trade": BlockTradeRepo,
                "connect_status": ConnectStatusRepo,
                "southbound_holding": SouthboundHoldingRepo,
                "pre_post_market": PrePostMarketRepo,
                "factor_scores": FactorScoresRepo,
                "screening_recommendations": ScreeningRecommendationsRepo,
                "screening_insights": ScreeningInsightsRepo,
                "sector_quotes": SectorQuotesRepo,
                "dividend": DividendRepo,
                "shareholder": ShareholderRepo,
                "research_reports": ResearchReportsRepo,
                "announcements": AnnouncementsRepo,
                "macro": MacroRepo,
                "concepts": ConceptsRepo,
                "trading_suspensions": TradingSuspensionsRepo,
                "earnings_forecast": EarningsForecastRepo,
            }

            repo_cls = repo_map.get(domain)
            if repo_cls:
                repo = repo_cls()
                self._repo_cache[domain] = repo
                return repo
            return None

    def supports_domain(self, domain: str) -> bool:
        """domain 是否有对应仓储（DataInterface 读取域校验用）。"""
        return self._get_repo(domain) is not None

    async def get_data(
        self, market: str, domain: str, symbol: Optional[str] = None,
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        filters: Optional[Dict] = None,
        as_of: Optional[str] = None,
        *,
        notify_stale: bool = True,
    ) -> Tuple[Optional[Any], str]:
        """读取数据并返回 (data, freshness_state)。

        Args:
            market: 市场
            domain: 数据域
            symbol: 股票代码（可选）
            start_date: 起始日期
            end_date: 结束日期
            filters: 额外过滤条件
            notify_stale: 只读诊断传 False，禁止发送后台刷新通知。
            as_of: 历史时点（YYYY-MM-DD 或 ISO 时间）。给定时只返回该时点
                已公开/已产生的数据：业务日期字段 <= as_of 日期（end_date
                超过 as_of 时被截断）；financial_data 按 announce_date 过滤
                且缺失公告日的记录不得返回；news 按 publish_time 过滤。
        """
        repo = self._get_repo(domain)
        if not repo:
            return None, FreshnessState.UNKNOWN

        as_of_norm = normalize_as_of(as_of)
        cutoff_day = as_of_day(as_of_norm)
        cutoff_ts = as_of_timestamp(as_of_norm)

        filters = filters or {}
        data = None

        def _capped_day(value: Optional[str], default: str) -> str:
            """日期上界：end_date（归一为 YYYY-MM-DD）不超过 as_of 日期。"""
            day = normalize_day(value) or default
            if cutoff_day and day > cutoff_day:
                day = cutoff_day
            return day

        def _empty_range(start: str, end: str) -> bool:
            return bool(start and end and start > end)

        if domain == "basic_info":
            if symbol:
                data = await repo.get_by_symbol(symbol, market)
            else:
                limit = filters.get("limit", 0)
                data = await repo.get_all(market, limit=limit)
            if as_of_norm and data:
                from app.data.core.as_of import project_basic_info_for_as_of

                data = project_basic_info_for_as_of(data, as_of_norm)

        elif domain == "trade_calendar":
            exchange = filters.get("exchange",
                                   "SSE" if market == "CN" else "HKEX" if market == "HK" else "NYSE")
            start = normalize_day(start_date) or "1970-01-01"
            end = _capped_day(end_date, "2099-12-31")
            if not _empty_range(start, end):
                data = await repo.get_range(exchange, market, start, end)

        elif domain in ("daily_quotes", "index_quotes", "daily_indicators", "adj_factors",
                        "corporate_actions", "factor_scores"):
            if symbol:
                extra_kwargs = {}
                if domain == "daily_quotes":
                    extra_kwargs["period"] = filters.get("period") or "daily"
                start = normalize_day(start_date) or "1970-01-01"
                end = _capped_day(end_date, "2099-12-31")
                if not _empty_range(start, end):
                    if domain == "corporate_actions":
                        # 仓储在分页前按除权日和公告日共同约束可见记录。
                        extra_kwargs["as_of"] = as_of_norm
                    data = await repo.get_by_symbol_and_range(
                        symbol, market, start, end, **extra_kwargs,
                    )

        elif domain == "financial_data":
            if symbol:
                statement_type = filters.get("statement_type")
                limit = filters.get("limit", 20)
                if as_of_norm:
                    match: Dict[str, Any] = {"symbol": symbol}
                    if statement_type:
                        match["statement_type"] = statement_type
                    pipeline = [
                        {"$match": match},
                        *financial_history_stages(
                            cutoff_day,
                            start=as_of_day(start_date),
                            end=as_of_day(end_date),
                        ),
                        {"$project": {"_id": 0}},
                    ]
                    if limit:
                        pipeline.append({"$limit": limit})
                    coll = self._get_coll(market, domain)
                    data = await coll.aggregate(pipeline).to_list(length=limit or None)
                else:
                    data = await repo.get_by_symbol(
                        symbol, market, statement_type=statement_type, limit=limit
                    )
                    if data and (start_date or end_date):
                        sd = normalize_day(start_date) if start_date else None
                        ed = normalize_day(end_date) if end_date else None
                        data = [d for d in data if _financial_in_range(d, sd, ed)]

        elif domain == "market_quotes":
            if symbol:
                data = await repo.get_by_symbol(symbol, market)
            else:
                limit = filters.get("limit", 100)
                data = await repo.get_all(market, limit=limit)
            if as_of_norm and data:
                if isinstance(data, list):
                    data = [
                        d for d in data
                        if isinstance(d, dict) and is_record_visible(domain, d, as_of_norm)
                    ]
                elif not is_record_visible(domain, data, as_of_norm):
                    data = None

        elif domain == "news":
            if as_of_norm:
                coll = self._get_coll(market, domain)
                end_bound = cutoff_ts
                if end_date:
                    end_day = normalize_day(end_date)
                    if end_day and cutoff_day and end_day < cutoff_day:
                        if len(str(end_date).strip()) > 10:
                            end_bound = normalize_timestamp(end_date) or cutoff_ts
                        else:
                            end_bound = f"{end_day} 23:59:59"
                    elif len(str(end_date).strip()) > 10 and end_day == cutoff_day:
                        end_norm = normalize_timestamp(end_date)
                        if end_norm:
                            end_bound = min(end_norm, cutoff_ts)
                conds: List[Dict] = [
                    _news_as_of_query(as_of_norm, start_date=start_date, end_ts=end_bound)
                ]
                if symbol:
                    conds.append({"symbol": symbol})
                query = conds[0] if len(conds) == 1 else {"$and": conds}
                if symbol and (start_date or end_date):
                    limit = filters.get("limit", 100)
                elif symbol:
                    limit = filters.get("limit", 20)
                else:
                    limit = filters.get("limit", 100)
                cursor = coll.find(query, {"_id": 0}).sort("publish_time", -1).limit(limit)
                data = await cursor.to_list(length=limit)
                data = [
                    d for d in (data or [])
                    if isinstance(d, dict) and is_record_visible("news", d, as_of_norm)
                ]
            else:
                if symbol and (start_date or end_date):
                    limit = filters.get("limit", 100)
                    data = await repo.get_by_symbol_and_range(
                        symbol, market,
                        start_date or "1970-01-01", end_date or "9999-12-31",
                        limit=limit,
                    )
                elif symbol:
                    limit = filters.get("limit", 20)
                    data = await repo.get_by_symbol(symbol, market, limit=limit)
                else:
                    limit = filters.get("limit", 100)
                    data = await repo.get_all(market, limit=limit)

        elif domain == "intraday_quotes":
            if symbol:
                freq = filters.get("freq")
                start = start_date or "1970-01-01 00:00:00"
                end = end_date or "2099-12-31 23:59:59"
                if as_of_norm:
                    start_norm = normalize_timestamp(start_date) if start_date else "1970-01-01 00:00:00"
                    end_norm = normalize_timestamp(end_date) if end_date else "2099-12-31 23:59:59"
                    start_keys = [start_norm or str(start), str(start)]
                    end_keys = [end_norm or str(end), str(end)]
                    # 日期截断：取 as_of 时刻作为上界（纯日期为当日 23:59:59）
                    start_cmp = min(start_keys)
                    end_cmp = min(end_keys)
                    if cutoff_ts and end_cmp > cutoff_ts:
                        end_cmp = cutoff_ts
                    start = start_keys[1]
                    end = end_cmp
                    if start_cmp > end_cmp:
                        data = []
                    else:
                        data = await repo.get_by_symbol_and_range(
                            symbol, market, start, end, freq=freq,
                        )
                else:
                    data = await repo.get_by_symbol_and_range(
                        symbol, market, start, end, freq=freq,
                    )

        elif domain in ("money_flow", "margin_trading", "southbound_holding"):
            if symbol:
                start = normalize_day(start_date) or "1970-01-01"
                end = _capped_day(end_date, "2099-12-31")
                if not _empty_range(start, end):
                    data = await repo.get_by_symbol_and_range(symbol, market, start, end)

        elif domain in ("dragon_tiger", "block_trade"):
            if symbol:
                limit = filters.get("limit", 50)
                start = normalize_day(start_date) if start_date else None
                end = normalize_day(end_date) if end_date else None
                if cutoff_day and (end is None or end > cutoff_day):
                    end = cutoff_day
                if _empty_range(start, end):
                    data = None
                elif domain == "block_trade" and market == "CN":
                    # CN 大宗按笔展开并在仓储内完成排序与限量
                    data = await repo.get_by_symbol(
                        symbol, market, limit=limit,
                        start_date=start, end_date=end,
                    )
                elif start or end:
                    date_cond: Dict[str, Any] = {}
                    if start:
                        date_cond["$gte"] = start
                    if end:
                        date_cond["$lte"] = end
                    coll = self._get_coll(market, domain)
                    cursor = coll.find(
                        {"symbol": symbol, "trade_date": date_cond}, {"_id": 0},
                    ).sort("trade_date", -1).limit(limit)
                    data = await cursor.to_list(length=limit)
                else:
                    data = await repo.get_by_symbol(symbol, market, limit=limit)
            elif domain == "dragon_tiger" and start_date:
                limit = filters.get("limit", 100)
                sd = normalize_day(start_date) or str(start_date)
                if cutoff_day and sd > cutoff_day:
                    data = None
                else:
                    data = await repo.get_by_date(sd, market, limit=limit)
            elif domain == "block_trade":
                limit = filters.get("limit", 100)
                start = normalize_day(start_date) or "1970-01-01"
                end = _capped_day(end_date, "2099-12-31")
                if not _empty_range(start, end):
                    data = await repo.get_by_date_range(
                        market, start, end, limit=limit,
                    )

        elif domain == "sector_quotes":
            sector_type = filters.get("sector_type")
            start = normalize_day(start_date) if start_date else None
            end = normalize_day(end_date) if end_date else None
            if cutoff_day and (end is None or end > cutoff_day):
                end = cutoff_day
            if start and end and start > end:
                data = []
            elif start or end:
                limit = filters.get("limit", 0)
                data = await repo.get_by_date_range(
                    market, start, end, sector_type=sector_type, limit=limit,
                )
            else:
                # 无日期区间：取最近一个交易日的完整快照（as_of 时 <= cutoff_day）
                data = await repo.get_latest_snapshot(
                    market, on_or_before=end, sector_type=sector_type,
                )

        elif domain in ("dividend", "shareholder", "research_reports", "announcements"):
            start = normalize_day(start_date) if start_date else None
            end = normalize_day(end_date) if end_date else None
            if start and end and start > end:
                data = []
            elif domain == "dividend":
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )
            elif domain == "shareholder":
                holder_type = filters.get("holder_type")
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end, holder_type=holder_type,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end, holder_type=holder_type,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )
            elif domain == "research_reports":
                institution = filters.get("institution")
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end, institution=institution,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )
            else:  # announcements
                announce_type = filters.get("announce_type")
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end,
                        announce_type=announce_type,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end, announce_type=announce_type,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )

        elif domain == "macro":
            indicator_code = symbol or filters.get("indicator_code")
            limit = filters.get("limit", 0 if indicator_code else 100)
            period = filters.get("period")
            start_period = filters.get("period_start", period)
            end_period = filters.get("period_end", period)
            if indicator_code:
                data = await repo.get_by_indicator(
                    indicator_code, market, start_period, end_period,
                    limit=limit, as_of=as_of_norm,
                )
            else:
                data = await repo.get_all(
                    market,
                    indicator_code=filters.get("indicator_code"),
                    start_period=start_period,
                    end_period=end_period,
                    limit=limit,
                    as_of=as_of_norm,
                )

        elif domain == "concepts":
            raw_start = normalize_day(start_date) if start_date else None
            raw_end = normalize_day(end_date) if end_date else None
            start = raw_start
            end = raw_end
            if cutoff_day and (end is None or end > cutoff_day):
                end = cutoff_day
            concept_code = filters.get("concept_code")
            if start and end and start > end:
                data = []
            elif symbol:
                data = await repo.get_by_symbol(
                    symbol, market, start, end, concept_code=concept_code,
                    limit=filters.get("limit", 0), as_of=as_of_norm,
                )
            elif raw_start or raw_end:
                data = await repo.get_all(
                    market, start, end, concept_code=concept_code,
                    limit=filters.get("limit", 0), as_of=as_of_norm,
                )
            else:
                data = await repo.get_latest_snapshot(
                    market, on_or_before=cutoff_day,
                    concept_code=concept_code, as_of=as_of_norm,
                )

        elif domain == "trading_suspensions":
            start = normalize_day(start_date) if start_date else None
            end = normalize_day(end_date) if end_date else None
            if start and end and start > end:
                data = []
            else:
                suspend_type = filters.get("suspend_type")
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end, suspend_type=suspend_type,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end, suspend_type=suspend_type,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )

        elif domain == "earnings_forecast":
            start = normalize_day(start_date) if start_date else None
            end = normalize_day(end_date) if end_date else None
            if start and end and start > end:
                data = []
            else:
                forecast_type = filters.get("forecast_type")
                if symbol:
                    data = await repo.get_by_symbol(
                        symbol, market, start, end, forecast_type=forecast_type,
                        limit=filters.get("limit", 0), as_of=as_of_norm,
                    )
                else:
                    data = await repo.get_all(
                        market, start, end, forecast_type=forecast_type,
                        limit=filters.get("limit", 100), as_of=as_of_norm,
                    )

        elif domain == "connect_status":
            limit = filters.get("limit", 100)
            start = normalize_day(start_date) or "1970-01-01"
            end = _capped_day(end_date, "2099-12-31")
            if not _empty_range(start, end):
                data = await repo.get_by_date_range(market, start, end, limit=limit)

        elif domain == "pre_post_market":
            if symbol:
                session_type = filters.get("session_type")
                start = normalize_day(start_date) or "1970-01-01"
                end = _capped_day(end_date, "2099-12-31")
                if not _empty_range(start, end):
                    data = await repo.get_by_symbol_and_range(
                        symbol, market, start, end, session_type=session_type,
                    )
            else:
                limit = filters.get("limit", 100)
                if as_of_norm:
                    coll = self._get_coll(market, domain)
                    cursor = coll.find(
                        {"trade_date": {"$lte": cutoff_day}}, {"_id": 0}
                    ).sort("trade_date", -1).limit(limit)
                    data = await cursor.to_list(length=limit)
                else:
                    data = await repo.get_by_symbol("", market, limit=limit)

        if not data:
            return None, FreshnessState.UNKNOWN

        # 出口投影：消除数据源字段方言（消费方不再做字段兼容）
        _apply_projection(domain, data)

        # 新鲜度判定
        freshness = await self.check_freshness(market, symbol or "", domain, data)

        # 异步通知刷新（stale 时且有 symbol）；as_of 历史读取不触发实时刷新通知
        if notify_stale and freshness == FreshnessState.STALE and symbol and not as_of_norm:
            await self.notify_refresh_async(market, symbol, domain)

        return _strip_nan(data), freshness

    # ── Phase 4 新读接口：最新一条 / 批量 / 搜索 ──

    # 各域"最新记录"排序键（与 key_spec 唯一键语义对应：键不含 data_source，
    # 排序也不感知数据源；未列出的域默认按 updated_at 降序兜底）。
    _LATEST_SORT_FIELDS: Dict[str, str] = {
        "trade_calendar": "cal_date",
        "daily_quotes": "trade_date",
        "index_quotes": "trade_date",
        "daily_indicators": "trade_date",
        "adj_factors": "trade_date",
        "corporate_actions": "ex_date",
        "intraday_quotes": "trade_date",
        "money_flow": "trade_date",
        "margin_trading": "trade_date",
        "dragon_tiger": "trade_date",
        "block_trade": "trade_date",
        "southbound_holding": "trade_date",
        "pre_post_market": "trade_date",
        "factor_scores": "trade_date",
        "screening_recommendations": "trade_date",
        "financial_data": "report_period",
        "news": "updated_at",
        "basic_info": "updated_at",
        "market_quotes": "updated_at",
        "connect_status": "updated_at",
        "sector_quotes": "trade_date",
        "dividend": "announce_date",
        "shareholder": "report_period",
        "research_reports": "publish_date",
        "announcements": "announce_date",
        "macro": "period",
        "concepts": "trade_date",
        "trading_suspensions": "suspend_date",
        "earnings_forecast": "announce_date",
    }

    # read_latest_batch 单次 symbols 上限（防止超大 $in 拖垮查询计划）
    MAX_BATCH_SYMBOLS = 500

    @classmethod
    def _latest_sort_field(cls, domain: str) -> str:
        """按域推导"最新一条"的排序键，未知名默认 updated_at。"""
        return cls._LATEST_SORT_FIELDS.get(domain, "updated_at")

    @staticmethod
    def _normalize_projection(projection: Optional[Dict]) -> Dict:
        """投影归一化：默认排除 _id（与既有消费方行为一致）。"""
        if projection is None:
            return {"_id": 0}
        proj = dict(projection)
        if "_id" not in proj:
            proj["_id"] = 0
        return proj

    async def _apply_trading_query(
        self, market: str, domain: str, query: Dict,
        start: Optional[str] = None, end: Optional[str] = None,
    ) -> Dict:
        """daily_indicators 的查询前叠加休市日排除，其余域原样返回。"""
        # 过滤在查询层完成，保证先于排序、限量、投影与分组生效。
        if domain != "daily_indicators":
            return query
        repo = self._get_repo(domain)
        if repo is None:
            return query
        return await repo.trading_query(market, query, start=start, end=end)

    def _get_coll(self, market: str, domain: str):
        """获取指定域集合（数据层内部直连，消费方不得绕过 Reader 使用）。"""
        from app.data.storage.mongo.client import get_motor_db
        from app.data.storage.mongo.collections import get_collection_name

        db = get_motor_db()
        return db[get_collection_name(domain, market)]

    async def read_latest(
        self, market: str, domain: str, symbol: str,
        projection: Optional[Dict] = None,
        as_of_date: Optional[str] = None,
    ) -> Optional[Dict]:
        """读取指定股票在某域的最新一条记录。

        排序键按域推导（trade_date/report_period/updated_at 等），
        追加 updated_at 作为次级排序键以稳定同键记录的顺序。
        as_of_date 给定时只在排序键不晚于它的记录里取最新一条（as-of 读取）：
        常规域走 (symbol, 排序键) 索引。财报与股东数据须校验当时已披露，再做排序和投影。
        """
        sort_field = self._latest_sort_field(domain)
        query: Dict[str, Any] = {"symbol": symbol}
        if domain == "financial_data" and as_of_date is not None:
            pipeline = [
                {"$match": query},
                *financial_history_stages(as_of_day(as_of_date)),
                {"$limit": 1},
                {"$project": self._normalize_projection(projection)},
            ]
            docs = await self._get_coll(market, domain).aggregate(pipeline).to_list(length=1)
            return _strip_nan(docs[0]) if docs else None
        if domain == "corporate_actions":
            # 先选当时已知版本，再按该版公告日过滤。排序与投影同次执行，
            # 避免二次查询取到校验之后发布的更正。
            pipeline = [
                *self._get_repo(domain).visibility_pipeline(market, query, as_of_date),
                {"$sort": {sort_field: -1, "updated_at": -1}},
                {"$limit": 1},
                {"$project": self._normalize_projection(projection)},
            ]
            docs = await self._get_coll(market, domain).aggregate(
                pipeline
            ).to_list(length=1)
            return _strip_nan(docs[0]) if docs else None
        if as_of_date is not None:
            if domain == "shareholder":
                # 排序键是报告期。公告日校验须先于 find_one 及可能省略公告日的投影。
                query.update(mongo_as_of_filter(domain, as_of_date) or {})
            window = index_quote_window(market, symbol, as_of_date) if domain == "index_quotes" else None
            if window:
                start, end = window
                if start > end:
                    return None
                query[sort_field] = {"$gte": start, "$lte": end}
            else:
                query[sort_field] = {"$lte": as_of_date}
        sort_spec = [(sort_field, -1), ("updated_at", -1)]
        end_day = normalize_day(as_of_date) if as_of_date else None
        query = await self._apply_trading_query(market, domain, query, end=end_day)
        if domain == "block_trade" and market == "CN":
            docs = await self._get_repo(domain).read_details(query, projection=projection, limit=1)
            return _strip_nan(docs[0]) if docs else None
        coll = self._get_coll(market, domain)
        doc = await coll.find_one(
            query,
            self._normalize_projection(projection),
            sort=sort_spec,
        )
        return _strip_nan(doc) if doc else None

    async def read_latest_batch(
        self, market: str, domain: str, symbols: List[str],
        projection: Optional[Dict] = None,
    ) -> Dict[str, Dict]:
        """批量读取多只股票各自的最新一条记录，返回 {symbol: doc}。

        aggregate: $match $in → $sort 排序键 desc → $group symbol 取 $first。
        symbols 超过 MAX_BATCH_SYMBOLS(500) 时抛 ValueError（调用方应分批）。
        """
        symbols = list(symbols or [])
        if len(symbols) > self.MAX_BATCH_SYMBOLS:
            raise ValueError(
                f"symbols 数量 {len(symbols)} 超过上限 {self.MAX_BATCH_SYMBOLS}，请分批调用"
            )
        if not symbols:
            return {}

        sort_field = self._latest_sort_field(domain)
        match_query = await self._apply_trading_query(
            market, domain, {"symbol": {"$in": symbols}},
        )
        proj = self._normalize_projection(projection)
        if proj != {"_id": 0}:
            # `symbol` 是下方组装返回值用的字典键（doc.get("symbol")）。投影若把它
            # 裁掉，该键恒为 None，所有文档会被静默丢弃 → 函数恒返回 {}。
            # 按投影形态分别处理：包含式直接补 symbol:1；排除式默认保留全部
            # 字段（symbol 自然在内），若被显式排除则移除该排除——包含式与
            # 排除式混投会被 MongoDB 拒绝，不能对排除式投影直接加 "symbol": 1。
            fields = {k: v for k, v in proj.items() if k != "_id"}
            if any(fields.values()):
                proj = {**proj, "symbol": 1}
            elif "symbol" in fields:
                proj = {k: v for k, v in proj.items() if k != "symbol"}

        if domain == "block_trade" and market == "CN":
            docs = await self._get_repo(domain).read_details(
                match_query, projection=proj, latest_per_symbol=True,
            )
            return {doc["symbol"]: _strip_nan(doc) for doc in docs if doc.get("symbol")}

        stages = (
            self._get_repo(domain).visibility_pipeline(market, match_query)
            if domain == "corporate_actions" else [{"$match": match_query}]
        )
        pipeline = [
            *stages,
            {"$sort": {sort_field: -1, "updated_at": -1}},
            {"$group": {"_id": "$symbol", "doc": {"$first": "$$ROOT"}}},
            {"$replaceRoot": {"newRoot": "$doc"}},
        ]
        if proj != {"_id": 0} or domain == "corporate_actions":
            pipeline.append({"$project": proj})
        coll = self._get_coll(market, domain)
        result: Dict[str, Dict] = {}
        async for doc in coll.aggregate(pipeline):
            s = doc.get("symbol")
            if s:
                result[s] = _strip_nan(doc)
        return result

    async def read_batch(
        self, market: str, domain: str, symbols: List[str],
        projection: Optional[Dict] = None,
        sort: Optional[List[Tuple[str, int]]] = None,
        limit: int = 0,
    ) -> List[Dict]:
        """批量读取多只股票的记录（不折叠为每股一条）。"""
        symbols = list(symbols or [])
        if not symbols:
            return []

        coll = self._get_coll(market, domain)
        query = await self._apply_trading_query(
            market, domain, {"symbol": {"$in": symbols}},
        )
        if domain == "block_trade" and market == "CN":
            return _strip_nan(await self._get_repo(domain).read_details(
                query, projection=projection, sort=sort, limit=limit,
            ))
        if domain == "corporate_actions":
            pipeline = self._get_repo(domain).visibility_pipeline(market, query)
            if sort:
                pipeline.append({"$sort": dict(sort)})
            if limit and limit > 0:
                pipeline.append({"$limit": limit})
            pipeline.append({"$project": self._normalize_projection(projection)})
            return _strip_nan(await coll.aggregate(pipeline).to_list(length=None))
        cursor = coll.find(
            query,
            self._normalize_projection(projection),
        )
        if sort:
            cursor = cursor.sort(sort)
        if limit and limit > 0:
            cursor = cursor.limit(limit)
        docs = await cursor.to_list(length=None)
        return _strip_nan(docs)

    async def search_basic_info(
        self, market: str, query: str,
        fields: Optional[List[str]] = None,
        limit: int = 20,
    ) -> List[Dict]:
        """在 basic_info 中模糊搜索股票。

        symbol 字段按前缀匹配（^query），其余字段（name/name_en 等）按包含匹配；
        query 经 re.escape 转义，避免正则注入。
        """
        fields = fields or ["symbol", "name"]
        safe = re.escape(query)
        conditions = []
        for f in fields:
            pattern = f"^{safe}" if f == "symbol" else f".*{safe}.*"
            conditions.append({f: {"$regex": pattern, "$options": "i"}})

        coll = self._get_coll(market, "basic_info")
        cursor = coll.find({"$or": conditions}, {"_id": 0}).limit(limit)
        docs = await cursor.to_list(length=limit)
        return _strip_nan(docs)

    def _load_freshness_rules(self) -> Dict:
        """加载 freshness_rules.yaml，带 mtime 缓存。

        M8 修复：此前每次 check_freshness 都同步加载磁盘文件，在事件循环中
        产生阻塞。改为首次加载后缓存，通过 mtime 检查自动失效。
        """
        from app.data.config import load_yaml

        yaml_path = os.path.join(
            os.path.dirname(__file__), "..", "config", "freshness_rules.yaml"
        )
        try:
            mtime = os.path.getmtime(yaml_path)
        except OSError:
            mtime = 0

        with self._freshness_rules_lock:
            if (
                self._freshness_rules_cache is not None
                and mtime == self._freshness_rules_mtime
            ):
                return self._freshness_rules_cache
            rules = load_yaml("freshness_rules.yaml")
            self._freshness_rules_cache = rules
            self._freshness_rules_mtime = mtime
            return rules

    async def check_freshness(
        self, market: str, symbol: str, domain: str, data: Any = None
    ) -> str:
        """检查数据新鲜度。"""
        rules = self._load_freshness_rules()
        market_rules = rules.get(market, {})
        domain_rule = market_rules.get(domain)

        if not domain_rule:
            return FreshnessState.UNKNOWN

        # 取全量记录里 updated_at 的最大值：仓储可能按 trade_date 升序返回，
        # data[0] 是最早记录而非最新记录。
        if isinstance(data, dict):
            updated = _as_utc_datetime(data.get("updated_at"))
        elif isinstance(data, list):
            updated = max(
                (
                    ts
                    for d in data
                    if isinstance(d, dict)
                    for ts in (_as_utc_datetime(d.get("updated_at")),)
                    if ts is not None
                ),
                default=None,
            )
        else:
            updated = None

        if updated is None:
            return FreshnessState.UNKNOWN

        try:
            now = datetime.now(timezone.utc)

            rule_type = domain_rule.get("rule_type", "time_window")

            if rule_type == "time_window":
                threshold_hours = domain_rule.get("threshold_hours")
                threshold_minutes = domain_rule.get("threshold_minutes")
                if threshold_hours:
                    threshold_sec = threshold_hours * 3600
                elif threshold_minutes:
                    threshold_sec = threshold_minutes * 60
                else:
                    return FreshnessState.UNKNOWN

                age_seconds = (now - updated).total_seconds()
                return FreshnessState.FRESH if age_seconds < threshold_sec else FreshnessState.STALE

            elif rule_type == "trading_day_after_close":
                # 交易日语义判定：数据只要「覆盖到最近一个已收盘交易日」即 fresh。
                # 旧实现用 age < threshold_minutes 判定——周五收盘的数据周一必判
                # stale（跨周末 age 远超 30 分钟），语义错误。
                # 新实现：以记录的业务日期（trade_date 等）对照最近交易日；
                # 无业务日期字段时回退到「收盘后阈值 + 自然日预算」宽松判定，
                # 避免周末/节假日误报 stale。
                threshold_minutes = domain_rule.get("threshold_minutes", 60)
                record_date = None
                if isinstance(data, dict):
                    record_date = data.get("trade_date") or data.get("cal_date")
                elif isinstance(data, list) and data:
                    for d in reversed(data):
                        if isinstance(d, dict) and d.get("trade_date"):
                            record_date = d.get("trade_date")
                            break
                if record_date:
                    try:
                        from app.data.core.market import get_latest_trade_day

                        latest_td = await get_latest_trade_day(market)
                        if latest_td is not None:
                            # 记录业务日期 >= 最近交易日 → fresh（含今天已入库）
                            rec_d = str(record_date)[:10].replace("/", "-")
                            return (
                                FreshnessState.FRESH
                                if rec_d >= latest_td.isoformat()
                                else FreshnessState.STALE
                            )
                    except Exception:
                        pass  # 日历不可用时走下方时间兜底
                # 时间兜底：age 在阈值内 → fresh；超过阈值但未跨自然日预算
                # （收盘后数据跨周末属正常；预算取 data_health.yaml 单一真相源
                #   ——HK/US 96h/默认 72h，此前硬编码 72 与域健康判定口径相左）
                age_minutes = (now - updated).total_seconds() / 60
                if age_minutes < threshold_minutes:
                    return FreshnessState.FRESH
                from app.data.config import load_yaml
                from app.data.core.health import trading_day_budget_hours

                max_hours = trading_day_budget_hours(
                    load_yaml("data_health.yaml"), market
                )
                return (
                    FreshnessState.FRESH
                    if age_minutes < max_hours * 60
                    else FreshnessState.STALE
                )

        except (ValueError, TypeError, AttributeError):
            return FreshnessState.UNKNOWN

        return FreshnessState.UNKNOWN

    async def notify_refresh_async(self, market: str, symbol: str, domain: str) -> None:
        """仅为已启用采集的市场发送异步刷新通知。"""
        if not is_market_sync_enabled(market):
            return
        try:
            if self._refresh_queue is None:
                from app.data.storage.redis.pubsub import RefreshQueue
                self._refresh_queue = RefreshQueue()
            await self._refresh_queue.publish_refresh(market, symbol, domain)
        except Exception as e:
            logger.debug(f"异步刷新通知失败: {e}")
