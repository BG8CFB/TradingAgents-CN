#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一股票数据服务 — 通过 DataInterface 访问，供路由层调用。"""

import logging
import math
from datetime import datetime
from typing import Dict, List, Optional

from app.data.core.as_of import normalize_day
from app.data.core.interface import DataInterface
from app.data.core.market import get_market_timezone

logger = logging.getLogger(__name__)


def _number(*values) -> int | float | None:
    """兼容历史数字字符串，保留真实零值，跳过占位符和非有限值。"""
    for value in values:
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return value
    return None


async def _latest_indicators(di: DataInterface, symbol: str, cutoff: str) -> dict:
    """取不晚于指定交易日的一条完整日指标，已知休市日由数据层排除。"""
    try:
        values = await di.read_latest("CN", "daily_indicators", symbol, as_of_date=cutoff)
        day = normalize_day((values or {}).get("trade_date"))
        if day and day <= cutoff:
            return {**values, "trade_date": day}
    except Exception as exc:
        logger.warning("读取日指标失败 %s (%s)", symbol, type(exc).__name__)
    return {}


class UnifiedStockService:
    """统一股票数据服务（跨市场，通过 DataInterface 访问）。"""

    def _di(self) -> DataInterface:
        return DataInterface.get_instance()

    async def get_stock_info(
        self, market: str, code: str, source: Optional[str] = None
    ) -> Optional[Dict]:
        result = await self._di().read(market, "basic_info", symbol=code)
        return result.get("data")

    async def get_stock_quote(self, market: str, code: str) -> Optional[Dict]:
        result = await self._di().read(market, "market_quotes", symbol=code)
        return result.get("data")

    async def search_stocks(self, market: str, query: str, limit: int = 20) -> List[Dict]:
        """搜索股票 — 通过 DataInterface.search_basic_info 实现 regex 搜索。"""
        return await self._di().search_basic_info(
            market, query,
            fields=["symbol", "name", "name_en", "full_symbol"],
            limit=limit,
        )

    async def get_daily_quotes(
        self, market: str, code: str,
        start_date: Optional[str] = None, end_date: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict]:
        result = await self._di().read(market, "daily_quotes", symbol=code,
                                       start_date=start_date, end_date=end_date)
        data = result.get("data")
        if not data:
            return []
        if isinstance(data, list):
            return data[-limit:]
        return [data]

    async def get_cn_quote_with_basic_info(self, code6: str) -> Optional[Dict]:
        """合并同交易日价格与成交指标，缺少日期的快照不借用其他日期的换手率。"""
        di = self._di()
        today = datetime.now(get_market_timezone("CN")).date().isoformat()
        snapshot = (await di.read("CN", "market_quotes", symbol=code6)).get("data") or {}
        snapshot_day = normalize_day(snapshot.get("trade_date"))
        if snapshot_day and snapshot_day > today:
            snapshot = {}
        daily = {}
        try:
            latest = await di.read_latest("CN", "daily_quotes", code6, as_of_date=today)
            if latest and latest.get("period") == "daily":
                daily = latest
            elif latest:
                # read_latest 可能命中周线或无周期旧行。回到日线仓储按日去重，显式日线优先。
                day = normalize_day(latest.get("trade_date"))
                rows = await self.get_daily_quotes(
                    "CN", code6, start_date=day if latest.get("period") is None else None,
                    end_date=today, limit=1,
                )
                daily = rows[-1] if rows else {}
        except Exception as exc:
            logger.warning("读取日线失败 %s (%s)", code6, type(exc).__name__)

        basic = await self.get_stock_info("CN", code6) or {}
        if not snapshot and not daily and not basic:
            return None

        daily_day = normalize_day(daily.get("trade_date"))
        if snapshot and daily and snapshot_day != daily_day:
            # 无交易日的盘中快照可独立展示价格，不能把上一交易日标到快照上。
            if (snapshot_day and daily_day and snapshot_day < daily_day) or _number(
                snapshot.get("last_price"), snapshot.get("close"),
            ) is None:
                snapshot = {}
            else:
                daily = {}

        trade_date = snapshot_day if snapshot else daily_day
        primary = snapshot or daily

        def value(field):
            return _number(snapshot.get(field), daily.get(field))

        close = _number(snapshot.get("last_price"), value("close"))
        pct = value("pct_chg")
        prev_close = value("pre_close")
        if prev_close is None and close is not None and pct is not None and pct > -100:
            prev_close = round(close / (1.0 + pct / 100.0), 4)

        # 价格和换手率可能来自不同的标准域与供应商，分别保留归属。
        turnover_source, turnover_record = "market_quotes", snapshot
        turnover_rate = _number(snapshot.get("turnover_rate"))
        if turnover_rate is None:
            turnover_source, turnover_record = "daily_quotes", daily
            turnover_rate = _number(daily.get("turnover_rate"))
        if turnover_rate is None and trade_date:
            indicators = await _latest_indicators(di, code6, trade_date)
            if indicators.get("trade_date") == trade_date:
                turnover_source, turnover_record = "daily_indicators", indicators
                turnover_rate = _number(indicators.get("turnover_rate"))

        amplitude = None
        high, low = value("high"), value("low")
        if high is not None and low is not None and prev_close is not None and prev_close > 0:
            amplitude = round((high - low) / prev_close * 100, 2)

        return {
            "symbol": code6,
            "name": basic.get("name"),
            "market": basic.get("market"),
            "price": close,
            "change_percent": pct,
            "amount": value("amount"),
            "volume": value("volume"),
            "open": value("open"),
            "high": high,
            "low": low,
            "prev_close": prev_close,
            "turnover_rate": turnover_rate,
            "turnover_rate_source": turnover_source if turnover_rate is not None else None,
            "turnover_rate_data_source": turnover_record.get("data_source") if turnover_rate is not None else None,
            "amplitude": amplitude,
            "trade_date": trade_date,
            "updated_at": primary.get("updated_at"),
            "data_source": (primary or basic).get("data_source"),
        }

    async def get_cn_fundamentals(
        self, code6: str, source: Optional[str] = None,
    ) -> Optional[Dict]:
        """读取最近可见的 A 股日指标及财务数据。详情市值单位为亿元。"""
        di = self._di()
        basic = await self.get_stock_info("CN", code6)
        if not basic:
            return None

        today = datetime.now(get_market_timezone("CN")).date().isoformat()
        daily = await _latest_indicators(di, code6, today)
        # 日指标按整行选择，不能用无法判定交易日的旧值补齐新记录中的空字段。
        values = daily or basic
        source_domain = "daily_indicators" if daily else "basic_info"

        def market_value(amount):
            if amount is None:
                return None
            # 正式仓储存元，旧基础资料写入时已转换为亿元。
            return round(amount / 1e8, 2) if daily else amount

        financial = {}
        try:
            result = await di.read("CN", "financial_data", symbol=code6, filters={"limit": 1})
            rows = result.get("data") or {}
            financial = rows[0] if isinstance(rows, list) else rows
        except Exception as exc:
            logger.warning("读取财务数据失败 %s (%s)", code6, type(exc).__name__)

        ratios = financial.get("financial_indicators") or {}
        total_mv = _number(values.get("total_mv"))
        ps_ttm = _number(values.get("ps_ttm"))
        ps = _number(ps_ttm, values.get("ps"))
        if ps is None and total_mv is not None and total_mv > 0:
            revenue_ttm = _number(financial.get("revenue_ttm"))
            has_ttm = revenue_ttm is not None and revenue_ttm > 0
            revenue = revenue_ttm if has_ttm else _number(financial.get("revenue"))
            if revenue is not None and revenue > 0:
                # 比率使用原始市值，不能把已按亿元舍入的显示值再放大。
                ps = round((total_mv if daily else total_mv * 1e8) / revenue, 2)
                if has_ttm:
                    ps_ttm = ps

        return {
            "symbol": code6,
            "name": basic.get("name"),
            "industry": basic.get("industry"),
            "market": basic.get("market"),
            "sector": basic.get("market"),
            "pe": _number(values.get("pe"), values.get("pe_ttm")),
            "pb": _number(values.get("pb")),
            "pe_ttm": _number(values.get("pe_ttm")),
            "pb_mrq": _number(values.get("pb_mrq")),
            "ps": ps,
            "ps_ttm": ps_ttm,
            "pe_source": source_domain,
            "pe_is_realtime": False,
            "pe_updated_at": daily.get("updated_at"),
            "indicator_trade_date": daily.get("trade_date"),
            "indicator_data_source": values.get("data_source"),
            "roe": _number(ratios.get("roe"), financial.get("roe"), basic.get("roe")),
            "debt_ratio": _number(
                ratios.get("debt_to_assets"), ratios.get("debt_ratio"),
                financial.get("debt_to_assets"), financial.get("debt_ratio"),
            ),
            "total_mv": market_value(total_mv),
            "circ_mv": market_value(_number(values.get("circ_mv"))),
            "mv_is_realtime": False,
            "turnover_rate": _number(values.get("turnover_rate")),
            "volume_ratio": _number(values.get("volume_ratio")),
            "updated_at": basic.get("updated_at"),
            "data_source": basic.get("data_source"),
        }

    async def get_market_quotes_raw(self, code: str) -> Optional[Dict]:
        result = await self._di().read("CN", "market_quotes", symbol=code)
        return result.get("data")

    async def get_supported_markets(self) -> List[Dict]:
        """获取支持的市场列表。"""
        from app.engine.config.runtime_settings import get_timezone_name

        return [
            {"code": "CN", "name": "A股", "name_en": "China A-Share",
             "currency": "CNY", "timezone": get_timezone_name()},
            {"code": "HK", "name": "港股", "name_en": "Hong Kong Stock",
             "currency": "HKD", "timezone": "Asia/Hong_Kong"},
            {"code": "US", "name": "美股", "name_en": "US Stock",
             "currency": "USD", "timezone": "America/New_York"},
        ]
