"""Tushare CN Provider — 调用 api/ 子模块获取原始数据。"""

import asyncio
import logging

import pandas as pd

from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import DataSourceError, DataSourceUnavailableError
from app.data.sources.base.provider import BaseProvider

logger = logging.getLogger(__name__)


class TushareCNProvider(BaseProvider):
    """Tushare A 股数据源 Provider。"""

    def __init__(self):
        super().__init__(name="tushare", market="CN")
        self._conn = None

    def _get_conn(self):
        if self._conn is None:
            from .api.connection import get_tushare_api

            self._conn = get_tushare_api()
        return self._conn

    async def connect(self) -> bool:
        try:
            conn = self._get_conn()
            self.connected = await conn.connect()
            return self.connected
        except Exception as e:
            logger.error(f"Tushare 连接失败: {e}", exc_info=True)
            self.connected = False
            return False

    def is_available(self) -> bool:
        try:
            return self._get_conn().is_available()
        except Exception as e:
            logger.debug(f"Tushare可用性检查失败: {e}")
            return False

    async def get_stock_list(self, **kwargs) -> pd.DataFrame:
        from .api.stock_basic import fetch_stock_list

        # market=CN 显式传递：fetch_stock_list 依赖它决定是否追加北交所列表
        return await fetch_stock_list(self._get_conn(), market=kwargs.get("market", "CN"))

    async def get_trade_calendar(
        self,
        exchange: str = "SSE",
        start_date: str = "1970-01-01",
        end_date: str = "2099-12-31",
        **kwargs,
    ) -> pd.DataFrame:
        from .api.trade_calendar import fetch_trade_calendar

        return await fetch_trade_calendar(
            self._get_conn(), exchange, start_date, end_date
        )

    async def get_daily_quotes(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.daily_quotes import fetch_daily_quotes

        ts_code = self._to_ts_code(symbol)
        return await fetch_daily_quotes(self._get_conn(), ts_code, start_date, end_date)

    async def get_daily_quotes_batch(
        self, trade_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.daily_quotes import fetch_daily_quotes_batch

        return await fetch_daily_quotes_batch(self._get_conn(), trade_date)

    async def get_index_quotes(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.index_quotes import fetch_index_quotes

        # 指数规范码即 ts_code 形态（000300.SH 等），不做 _to_ts_code 换算
        return await fetch_index_quotes(self._get_conn(), symbol, start_date, end_date)

    async def get_daily_indicators(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.daily_indicators import fetch_daily_indicators_by_symbol

        ts_code = self._to_ts_code(symbol)
        return await fetch_daily_indicators_by_symbol(
            self._get_conn(), ts_code, start_date, end_date
        )

    async def get_daily_indicators_batch(
        self, trade_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.daily_indicators import fetch_daily_indicators

        return await fetch_daily_indicators(self._get_conn(), trade_date)

    async def get_financial_data(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        statement_type: str = "",
        **kwargs,
    ) -> pd.DataFrame:
        from .api.financial import fetch_financial_data

        ts_code = self._to_ts_code(symbol)
        result = await fetch_financial_data(
            self._get_conn(),
            ts_code,
            start_date=start_date or None,
            end_date=end_date or None,
        )
        if result is None:
            return None
        if isinstance(result, dict):
            return pd.DataFrame([result])
        return result

    async def get_financial_data_batch(self, **kwargs) -> pd.DataFrame:
        from app.data.sources.cn.reporting import recent_report_periods
        from .api.financial import fetch_financial_data_batch

        return await fetch_financial_data_batch(
            self._get_conn(), recent_report_periods(5)
        )

    async def get_adj_factors(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.adj_factors import fetch_adj_factors

        ts_code = self._to_ts_code(symbol)
        return await fetch_adj_factors(self._get_conn(), ts_code, start_date, end_date)

    async def get_adj_factors_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        """按交易日批量获取全市场复权因子（调度全量同步用）。"""
        from .api.adj_factors import fetch_adj_factors_by_date

        return await fetch_adj_factors_by_date(self._get_conn(), trade_date)

    async def get_corporate_actions(
        self,
        symbol: str = None,
        start_date: str = None,
        end_date: str = None,
        **kwargs,
    ) -> pd.DataFrame:
        """A 股已实施公司行动（Tushare dividend）。

        symbol 为 None / "__all__" 时走批量（按 ex_date 逐日），否则转为
        ts_code 单股拉取；as_of 透传为可见性截止日。
        """
        from .api.corporate_actions import fetch_corporate_actions

        raw_symbol = str(symbol).strip() if symbol is not None else ""
        if symbol is None or not raw_symbol or raw_symbol == "__all__":
            ts_code = None
        else:
            ts_code = self._to_ts_code(symbol)
        # 首次获取连接会同步试探上游。配置缺失可跳过，已配置但试探失败必须报告。
        conn = await asyncio.to_thread(self._get_conn)
        if not conn.is_available():
            if not conn.token_source:
                raise DataSourceError(
                    DataErrorCode.NOT_SUPPORTED, self.name, "corporate_actions",
                    "本地未启用 Tushare 公司行动接口",
                )
            if not await conn.connect():
                raise DataSourceUnavailableError(self.name, "corporate_actions", "Tushare 连接失败")
        return await fetch_corporate_actions(
            conn,
            ts_code,
            start_date,
            end_date,
            as_of=kwargs.get("as_of"),
            request_runner=kwargs.get("request_runner"),
        )

    async def get_news(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from .api.news import fetch_news

        result = await fetch_news(
            self._get_conn(),
            symbol=symbol,
            limit=50,
            start_date=start_date or None,
            end_date=end_date or None,
        )
        if result and isinstance(result, list):
            return pd.DataFrame(result)
        return None

    async def get_market_quotes(self, symbols=None, **kwargs) -> pd.DataFrame:
        from .api.daily_quotes import fetch_realtime_batch

        return await fetch_realtime_batch(self._get_conn())

    async def get_money_flow(
        self, symbol: str, start_date: str = None, end_date: str = None, **kwargs
    ) -> pd.DataFrame:
        from .api.money_flow import fetch_money_flow

        ts_code = self._to_ts_code(symbol)
        return await fetch_money_flow(self._get_conn(), ts_code, start_date, end_date)

    async def get_money_flow_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        from .api.money_flow import fetch_money_flow_by_date

        return await fetch_money_flow_by_date(self._get_conn(), trade_date)

    async def get_margin_trading(
        self, symbol: str, start_date: str = None, end_date: str = None, **kwargs
    ) -> pd.DataFrame:
        from .api.margin_trading import fetch_margin_detail

        ts_code = self._to_ts_code(symbol)
        return await fetch_margin_detail(
            self._get_conn(), ts_code, start_date, end_date
        )

    async def get_margin_trading_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        """按交易日批量获取全市场融资融券明细（调度全量同步用）。"""
        from .api.margin_trading import fetch_margin_detail_by_date

        return await fetch_margin_detail_by_date(self._get_conn(), trade_date)

    async def get_dragon_tiger(
        self,
        symbol: str = None,
        trade_date: str = None,
        start_date: str = None,
        end_date: str = None,
        **kwargs,
    ) -> pd.DataFrame:
        """龙虎榜（Tushare top_list）。

        参数契约：全市场按日同步必须走 trade_date（或 start/end_date）且
        symbol=None —— top_list 官方语义就是「按交易日拉当日全市场榜单」，
        单日全市场一次取回。symbol 单标的查询时，trade_date 单日优先；
        指定起止日期时由 api 层按闭区间逐日扫描并复核返回身份与日期；
        无任何日期参数才走旧的 30 天兼容入口。传入 "__all__" 之类的哨兵
        会拼出无效 ts_code，_to_ts_code 对非数字输入直接抛 ValueError。
        """
        from .api.dragon_tiger import fetch_dragon_tiger

        ts_code = self._to_ts_code(symbol) if symbol else None
        return await fetch_dragon_tiger(
            self._get_conn(),
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            ts_code=ts_code,
        )

    async def get_block_trade(
        self,
        symbol: str = None,
        trade_date: str = None,
        start_date: str = None,
        end_date: str = None,
        **kwargs,
    ) -> pd.DataFrame:
        """大宗交易（Tushare block_trade）。

        参数契约与 get_dragon_tiger 一致：全市场按日同步传 trade_date 且
        symbol=None（block_trade 官方支持「代码与日期至少一个」，单次上限
        1000 行，api 层分页取全）；symbol 只用于单标的查询。
        """
        from .api.block_trade import fetch_block_trade

        ts_code = self._to_ts_code(symbol) if symbol else None
        return await fetch_block_trade(
            self._get_conn(),
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
        )

    async def get_intraday_quotes(
        self,
        symbol: str,
        start_date: str = "",
        end_date: str = "",
        freq: str = "30min",
        **kwargs,
    ) -> pd.DataFrame:
        from .api.intraday_quotes import fetch_intraday_quotes

        ts_code = self._to_ts_code(symbol)
        return await fetch_intraday_quotes(self._get_conn(), ts_code, freq=freq)

    @staticmethod
    def _to_ts_code(symbol: str) -> str:
        """标准 6 位数字代码 → Tushare ts_code（可容忍已带 .SH/.SZ/.BJ 后缀）。

        只接受数字标的代码；全市场哨兵（如 "__all__"）、指数代码等非数字
        输入直接抛 ValueError——若继续执行会拼出 "__all__.SZ" 这类无效
        ts_code，触发上游 30 天逐日扫描等 30 次无效调用后才以「无记录」
        收场。全市场批量取数应走 get_*_batch(trade_date=...) 系列方法。
        """
        raw = str(symbol).strip()
        if "." in raw:
            raw = raw.split(".")[0]
        if not raw.isdigit() or not 1 <= len(raw) <= 6:
            raise ValueError(
                f"_to_ts_code 只接受 1-6 位数字代码，收到 {symbol!r}；"
                "全市场同步请改用按 trade_date 的批量方法（symbol 传 None）"
            )
        code = raw.zfill(6)
        # 沪市：60/68 股票、90 B股，以及 5 开头的基金/ETF（50/51/52/56/58…）
        # 注意：5 开头不可漏，否则 510xxx/588xxx 等沪市 ETF 会被误判为深市 → 取不到数
        if code.startswith(("60", "68", "90", "5")):
            return f"{code}.SH"
        elif code.startswith(("0", "3", "20")):
            return f"{code}.SZ"
        elif code.startswith(("4", "8", "92")):
            # 北交所：老代码 43x/83x/87x + 2024-11 起启用的 920 段。
            # 920xxx 落到 .SZ 会查询无数据，导致同步尾段三源全部失败。
            return f"{code}.BJ"
        return f"{code}.SZ"
