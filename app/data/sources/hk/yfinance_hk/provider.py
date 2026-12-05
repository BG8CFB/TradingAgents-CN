"""yfinance HK Provider — 委托 api/ 子模块调用 yfinance 港股 API。

异常口径（空结果 vs 故障约定）：api 层已分类的 DataSourceError 子类原样
上抛（EmptyResultError = 业务性空结果，其余 = 故障，路由/熔断器据此判定）；
未预期异常在 provider 层转成 DataSourceUnavailableError 上抛——不得吞成
None 返回，None 会被路由当业务空结果豁免熔断，坏源永远不暴露。
"""

import logging

import pandas as pd

from app.data.sources.base.exceptions import DataSourceError, DataSourceUnavailableError
from app.data.sources.base.provider import BaseProvider

logger = logging.getLogger(__name__)


class YFinanceHKProvider(BaseProvider):
    """yfinance 港股数据源 Provider。"""

    def __init__(self):
        super().__init__(name="yfinance_hk", market="HK")

    async def connect(self) -> bool:
        self.connected = True
        return True

    def is_available(self) -> bool:
        try:
            import yfinance as yf  # noqa: F401
            return True
        except ImportError:
            return False

    async def get_stock_list(self, **kwargs) -> pd.DataFrame:
        raise NotImplementedError(f"{self.name} 不支持 get_stock_list")

    async def get_daily_quotes(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from app.data.sources.hk.yfinance_hk.api.daily_quotes import (
            fetch_daily_quotes,
        )

        try:
            return await fetch_daily_quotes(symbol, start_date, end_date)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance_hk", "daily_quotes", f"{symbol}: {e}"
            ) from e

    async def get_corporate_actions(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        from app.data.sources.hk.yfinance_hk.api.corporate_actions import (
            fetch_corporate_actions,
        )

        try:
            return await fetch_corporate_actions(symbol, start_date, end_date)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance_hk", "corporate_actions", f"{symbol}: {e}"
            ) from e

    async def get_financial_data(
        self, symbol: str, start_date: str, end_date: str,
        statement_type: str = "", **kwargs
    ) -> pd.DataFrame:
        from app.data.sources.hk.yfinance_hk.api.financial_data import (
            fetch_financial_data,
        )

        try:
            return await fetch_financial_data(
                symbol,
                statement_type=statement_type or "income",
                start_date=start_date or None,
                end_date=end_date or None,
            )
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance_hk", "financial_data", f"{symbol}: {e}"
            ) from e
