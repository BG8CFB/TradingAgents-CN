"""Tencent HK Provider — 通过腾讯财经接口获取港股准实时行情。

仅用于 market_quotes 域的准实时更新（交易时段每 30 秒）。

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


class TencentHKProvider(BaseProvider):
    """腾讯 港股准实时行情 Provider。"""

    def __init__(self):
        super().__init__(name="tencent_hk", market="HK")

    async def connect(self) -> bool:
        self.connected = True
        return True

    def is_available(self) -> bool:
        return True

    async def get_market_quotes(
        self, symbols=None, **kwargs
    ) -> pd.DataFrame:
        from app.data.sources.hk.tencent_hk.api.market_quotes import fetch_market_quotes

        try:
            return await fetch_market_quotes(list(symbols) if symbols else [])
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "tencent_hk", "market_quotes", f"行情获取失败: {e}"
            ) from e
