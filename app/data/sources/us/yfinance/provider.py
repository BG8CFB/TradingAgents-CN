"""yfinance US Provider — 全市场主源，覆盖所有美股。

异常口径（空结果 vs 故障约定）：上游明确返回空（空 DataFrame / 空记录）
抛 EmptyResultError 或原样返回空帧，由路由按业务空结果处理；能力缺口
（不提供的域）抛 NOT_SUPPORTED（路由豁免熔断）；其余异常抛
DataSourceUnavailableError——不得吞成 None 返回，None 会被路由当业务
空结果豁免熔断，坏源永远不暴露。
"""

import asyncio
import logging

import pandas as pd

from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import (
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.provider import BaseProvider

logger = logging.getLogger(__name__)


class YFinanceUSProvider(BaseProvider):
    """yfinance 美股数据源 Provider。"""

    def __init__(self):
        super().__init__(name="yfinance", market="US")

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
        try:
            import yfinance as yf
            ticker = symbol.upper()
            end = pd.to_datetime(end_date) + pd.DateOffset(days=1)

            def _fetch():
                t = yf.Ticker(ticker)
                return t.history(start=start_date, end=end.strftime("%Y-%m-%d"))

            df = await asyncio.to_thread(_fetch)
            if df is not None and not df.empty:
                # 添加 symbol 列
                df["symbol"] = ticker
            return df
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance", "daily_quotes", f"{symbol}: {e}"
            ) from e

    async def get_corporate_actions(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        try:
            import yfinance as yf
            ticker = symbol.upper()

            def _fetch():
                t = yf.Ticker(ticker)
                return {"dividends": t.dividends, "splits": t.splits}

            result = await asyncio.to_thread(_fetch)
            records = []
            divs = result.get("dividends")
            if divs is not None and not divs.empty:
                for date, val in divs.items():
                    ds = str(date)[:10]
                    if start_date <= ds <= end_date:
                        records.append({
                            "date": ds, "action_type": "cash_dividend",
                            "amount": val, "symbol": ticker,
                        })
            splits = result.get("splits")
            if splits is not None and not splits.empty:
                for date, val in splits.items():
                    ds = str(date)[:10]
                    if start_date <= ds <= end_date:
                        action = "stock_split" if val > 1 else "reverse_split"
                        records.append({
                            "date": ds, "action_type": action,
                            "ratio": val, "symbol": ticker,
                        })
            # 区间内无分红/拆分是业务常态：空帧交路由按业务空结果处理
            return pd.DataFrame(records)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance", "corporate_actions", f"{symbol}: {e}"
            ) from e

    async def get_daily_indicators(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        # yfinance 不直接提供 PE/PB 等指标（Ticker.info 非时间序列）：
        # 本地能力判断、请求未发出，NOT_SUPPORTED 豁免熔断
        raise DataSourceError(
            DataErrorCode.NOT_SUPPORTED, "yfinance", "daily_indicators",
            "yfinance 不提供每日指标时间序列",
        )

    async def get_financial_data(
        self, symbol: str, start_date: str, end_date: str,
        statement_type: str = "", **kwargs
    ) -> pd.DataFrame:
        try:
            import yfinance as yf
            ticker = symbol.upper()

            def _fetch():
                t = yf.Ticker(ticker)
                return t.financials

            df = await asyncio.to_thread(_fetch)
            if df is not None and not df.empty:
                df.attrs["symbol"] = ticker
            return df
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance", "financial_data", f"{symbol}: {e}"
            ) from e

    async def get_news(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        # 市场级新闻（symbol=None）：复用 CN 的全球财经快讯（覆盖美股）
        if not symbol:
            from app.data.sources.cn.akshare.api.news import fetch_market_news
            try:
                return pd.DataFrame(await fetch_market_news(limit=100))
            except DataSourceError:
                raise
            except Exception as e:
                raise DataSourceUnavailableError(
                    "yfinance", "news", f"市场级新闻获取失败: {e}"
                ) from e
        # 个股新闻：yfinance 限流频繁，市场级路径已覆盖——本地能力判断，
        # NOT_SUPPORTED 豁免熔断（路由转试次源）
        raise DataSourceError(
            DataErrorCode.NOT_SUPPORTED, "yfinance", "news",
            "yfinance 个股新闻不走此源（限流频繁），由市场级路径覆盖",
        )

    async def get_market_quotes(
        self, symbols=None, **kwargs
    ) -> pd.DataFrame:
        # 单只快照：仅支持单 symbol 形态（全市场批量走 get_stock_list 族）
        if not symbols or len(symbols) != 1:
            raise DataSourceError(
                DataErrorCode.NOT_SUPPORTED, "yfinance", "market_quotes",
                "yfinance 快照仅支持单 symbol",
            )
        import yfinance as yf
        symbol = symbols[0].upper()

        def _fetch():
            t = yf.Ticker(symbol)
            info = t.info
            if not info:
                return None
            return pd.DataFrame([{
                "symbol": symbol,
                "price": info.get("currentPrice") or info.get("regularMarketPrice"),
                "volume": info.get("volume"),
                "market_cap": info.get("marketCap"),
            }])

        try:
            df = await asyncio.to_thread(_fetch)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "yfinance", "market_quotes", f"{symbol}: {e}"
            ) from e
        if df is None:
            # info 为空 = 上游明确无此标的快照
            raise EmptyResultError("yfinance", "market_quotes", f"{symbol} 无快照")
        return df
