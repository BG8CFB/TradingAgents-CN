"""BaseProvider: 数据源原始 API 调用基类。

职责：纯粹的数据获取，返回原始格式（DataFrame / Dict）。
不感知 Schema、不做字段映射、不做单位转换、不写数据库。
"""

import logging
from abc import ABC, abstractmethod
from typing import List, Optional

import pandas as pd


class BaseProvider(ABC):
    """数据源原始 API 调用基类。"""

    def __init__(self, name: str, market: str):
        self.name = name
        self.market = market
        self.connected = False
        self.logger = logging.getLogger(f"sources.{market}.{name}")

    @abstractmethod
    async def connect(self) -> bool:
        """连接到数据源，返回是否成功。

        Raises:
            TokenInvalidError: 凭据无效（如 Tushare Token 非法）。
            InsufficientCreditsError: 数据源积分/配额不足。
        """

    @abstractmethod
    def is_available(self) -> bool:
        """检查数据源是否可用（已连接且有凭据）。"""

    async def get_stock_list(self, **kwargs) -> pd.DataFrame:
        """获取股票列表。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_stock_list")

    async def get_trade_calendar(self, exchange: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取交易日历。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_trade_calendar")

    async def get_daily_quotes(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取日线行情。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_daily_quotes")

    async def get_daily_quotes_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        """获取日线行情（按日期批量模式，一次获取全市场）。

        供调度全量同步使用：把逐 symbol 调用（数千次配额消耗）收敛为
        按交易日的少量分页调用。不支持批量模式的源不覆写即可（路由
        通过基类比较判定 _BATCH_NOT_SUPPORTED）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_daily_quotes_batch")

    async def get_daily_indicators(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取每日指标（per-symbol 模式）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_daily_indicators")

    async def get_daily_indicators_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        """获取每日指标（按日期批量模式，一次获取全市场）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_daily_indicators_batch")

    async def get_financial_data(self, symbol: str, start_date: str, end_date: str,
                                statement_type: str = "", **kwargs) -> pd.DataFrame:
        """获取财务数据。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_financial_data")

    async def get_financial_data_batch(self, **kwargs) -> pd.DataFrame:
        """获取财务数据（按报告期批量模式，一次获取全市场最近数期）。

        报告期窗口由实现方决定（fina_indicator 类接口按期查询）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_financial_data_batch")

    async def get_adj_factors(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取复权因子。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_adj_factors")

    async def get_corporate_actions(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取公司行为。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_corporate_actions")

    async def get_news(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取新闻公告。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_news")

    async def get_market_quotes(self, symbols: Optional[List[str]] = None, **kwargs) -> pd.DataFrame:
        """获取市场快照。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_market_quotes")

    async def get_intraday_quotes(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取分钟线行情。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_intraday_quotes")

    async def get_money_flow(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取资金流向。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_money_flow")

    async def get_money_flow_batch(self, trade_date: str, **kwargs) -> pd.DataFrame:
        """获取资金流向（按交易日批量模式，一次获取全市场）。

        仅当日数据可查的源（如东财排名接口）对历史日期应抛 DataNotFoundError，
        由调用方按日循环时跳过。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_money_flow_batch")

    async def get_margin_trading(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取融资融券明细。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_margin_trading")

    async def get_dragon_tiger(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取龙虎榜数据。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_dragon_tiger")

    async def get_block_trade(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取大宗交易。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_block_trade")

    async def get_index_quotes(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取指数日线（基准宇宙，symbol 为指数规范码如 000300.SH / HSI / SPX）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_index_quotes")

    async def get_sector_quotes(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取板块行情快照（行业/概念板块，symbol 为全市场批量口径）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_sector_quotes")

    async def get_dividend(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取分红送配方案（symbol 为 __all__ 时按报告期返回全市场）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_dividend")

    async def get_shareholder(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取股东股本（十大股东/十大流通股东/股东户数）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_shareholder")

    async def get_research_reports(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取个股研报评级。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_research_reports")

    async def get_announcements(self, symbol: str, start_date: str, end_date: str, **kwargs) -> pd.DataFrame:
        """获取公告元数据（symbol 为 __all__ 时为全市场按日公告）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_announcements")

    async def get_macro(self, symbol: str = "__all__", start_date: str = "", end_date: str = "", **kwargs) -> pd.DataFrame:
        """获取宏观指标（symbol 为 __all__ 时返回已接入的全部指标族）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_macro")

    async def get_concepts(self, symbol: str = "__all__", start_date: str = "", end_date: str = "", **kwargs) -> pd.DataFrame:
        """获取概念题材成分（symbol 为 __all__ 时全市场概念+成分，或指定概念代码/名称）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_concepts")

    async def get_trading_suspensions(self, symbol: str = "__all__", start_date: str = "", end_date: str = "", **kwargs) -> pd.DataFrame:
        """获取停复牌信息（symbol 为 __all__ 时全市场）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_trading_suspensions")

    async def get_earnings_forecast(self, symbol: str = "__all__", start_date: str = "", end_date: str = "", **kwargs) -> pd.DataFrame:
        """获取业绩预告（symbol 为 __all__ 时全市场按报告期）。

        Raises:
            NetworkError / DataFormatError / DataNotFoundError / DataSourceUnavailableError
        """
        raise NotImplementedError(f"{self.name} 不支持 get_earnings_forecast")
