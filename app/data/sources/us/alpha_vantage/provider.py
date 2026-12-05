"""Alpha Vantage US Provider — 25/天免费层，仅兜底。

异常口径（空结果 vs 故障约定）：上游明确返回空（JSON 无对应数据键且无
错误/限流提示）抛 EmptyResultError；API Key 未配置、HTTP 错误、JSON 中带
"Error Message"/"Note"/"Information"（无效 Key / 超额限流 / 停用接口）抛
DataSourceError 族故障——不得吞成 None 返回，None 会被路由当业务空结果
豁免熔断，坏源永远不暴露。
"""

import asyncio
import logging

import pandas as pd

from app.data.sources.base.exceptions import (
    DataSourceError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.provider import BaseProvider
from app.utils.ds_key_utils import get_datasource_api_key

logger = logging.getLogger(__name__)

AV_BASE_URL = "https://www.alphavantage.co/query"

# JSON 载荷中带这些键 = 上游明确报错/限流，不是「无数据」
_AV_FAULT_KEYS = ("Error Message", "Note", "Information")


def _redact_apikey(text: str) -> str:
    """脱敏文本中的 apikey 参数，防止异常 traceback 泄漏 API Key 到日志。"""
    import re

    return re.sub(r"apikey=[^&\"\s]+", "apikey=REDACTED", text)


def _safe_urlopen(url: str, timeout: int = 30):
    """封装 urlopen，捕获 HTTPError 并对含 apikey 的 URL 脱敏后重新抛出。

    urllib.error.HTTPError 的 filename 属性保存请求 URL（含明文 apikey），
    若不处理，异常 traceback / 代理日志会泄漏 API Key。
    """
    import urllib.request
    import urllib.error

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # HTTPError.filename 存储完整请求 URL（含 apikey），脱敏后重新抛出
        raise Exception(_redact_apikey(str(exc))) from None


def _require_api_key() -> str:
    """未配置 API Key 属「数据源未配置」：按故障上抛，不伪装成空结果。"""
    api_key = get_datasource_api_key("alpha_vantage") or ""
    if not api_key:
        raise DataSourceUnavailableError(
            "alpha_vantage", "", "Alpha Vantage API Key 未配置，请在 Web UI 配置管理中添加"
        )
    return api_key


def _load_json(url: str) -> dict:
    """请求并解析 JSON；HTTP / 解析失败抛含脱敏信息的异常（由上层包装）。"""
    import json

    with _safe_urlopen(url, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _check_payload(data: dict, domain: str) -> None:
    """区分「上游报错/限流」与「正常返回但无数据」。"""
    for key in _AV_FAULT_KEYS:
        if key in data:
            raise DataSourceUnavailableError(
                "alpha_vantage", domain, _redact_apikey(str(data.get(key)))
            )


class AlphaVantageUSProvider(BaseProvider):
    """Alpha Vantage 美股数据源 Provider。"""

    def __init__(self):
        super().__init__(name="alpha_vantage", market="US")

    async def connect(self) -> bool:
        self.connected = True
        return True

    def is_available(self) -> bool:
        return bool(get_datasource_api_key("alpha_vantage") or "")

    async def get_daily_quotes(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        api_key = _require_api_key()
        url = f"{AV_BASE_URL}?function=TIME_SERIES_DAILY&symbol={symbol.upper()}&outputsize=full&apikey={api_key}"

        def _fetch():
            data = _load_json(url)
            _check_payload(data, "daily_quotes")
            return data.get("Time Series (Daily)")

        try:
            ts = await asyncio.to_thread(_fetch)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "alpha_vantage", "daily_quotes", f"{symbol}: {_redact_apikey(str(e))}"
            ) from e
        if not ts:
            raise EmptyResultError("alpha_vantage", "daily_quotes", f"{symbol} 无日线索")

        records = []
        for date_str, values in ts.items():
            if start_date <= date_str <= end_date:
                records.append(
                    {
                        "trade_date": date_str,
                        "open": values.get("1. open"),
                        "high": values.get("2. high"),
                        "low": values.get("3. low"),
                        "close": values.get("4. close"),
                        "volume": values.get("5. volume"),
                        "symbol": symbol.upper(),
                    }
                )
        # 区间过滤后为空 = 该股区间内无交易日（业务常态）
        return pd.DataFrame(records)

    async def get_financial_data(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        statement_type: str = "",
        **kwargs,
    ) -> pd.DataFrame:
        api_key = _require_api_key()
        func_map = {
            "income": "INCOME_STATEMENT",
            "balance": "BALANCE_SHEET",
            "cashflow": "CASH_FLOW",
        }
        func = func_map.get(statement_type, "INCOME_STATEMENT")
        url = f"{AV_BASE_URL}?function={func}&symbol={symbol.upper()}&apikey={api_key}"

        def _fetch():
            data = _load_json(url)
            _check_payload(data, "financial_data")
            return data.get("annualReports") or data.get("quarterlyReports") or []

        try:
            reports = await asyncio.to_thread(_fetch)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "alpha_vantage", "financial_data", f"{symbol}: {_redact_apikey(str(e))}"
            ) from e
        if not reports:
            raise EmptyResultError("alpha_vantage", "financial_data", f"{symbol} 无报表")
        for r in reports:
            r["symbol"] = symbol.upper()
        return pd.DataFrame(reports)

    async def get_corporate_actions(
        self, symbol: str, start_date: str, end_date: str, **kwargs
    ) -> pd.DataFrame:
        api_key = _require_api_key()
        url = f"{AV_BASE_URL}?function=DIVIDENDS&symbol={symbol.upper()}&apikey={api_key}"

        def _fetch():
            data = _load_json(url)
            _check_payload(data, "corporate_actions")
            return data.get("data", [])

        try:
            divs = await asyncio.to_thread(_fetch)
        except DataSourceError:
            raise
        except Exception as e:
            raise DataSourceUnavailableError(
                "alpha_vantage", "corporate_actions", f"{symbol}: {_redact_apikey(str(e))}"
            ) from e
        if not divs:
            raise EmptyResultError("alpha_vantage", "corporate_actions", f"{symbol} 无分红记录")

        records = []
        for d in divs:
            ex_date = d.get("ex_dividend_date", "")
            if start_date <= ex_date <= end_date:
                records.append(
                    {
                        "date": ex_date,
                        "action_type": "cash_dividend",
                        "amount": d.get("amount"),
                        "symbol": symbol.upper(),
                    }
                )
        # 区间过滤后为空 = 区间内无分红（业务常态）
        return pd.DataFrame(records)
