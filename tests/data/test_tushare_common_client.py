"""Tushare 共享层的离线契约。

DataApi.query 会直接发起外部请求，业务失败只抛带消息的 Exception。
带 code 的兼容分支单独验证，模板走 SDK 本地计算、pandas 和本机 TCP。
"""

import socket

import pandas as pd
import pytest
from pymongo.errors import OperationFailure
from tushare.pro import client as pro_client
from tushare.util import formula

from app.data.sources.base.exceptions import (
    DataNotFoundError,
    DataSourceUnavailableError,
    EmptyResultError,
    InsufficientCreditsError,
    NetworkError,
    RateLimitedError,
    TokenInvalidError,
)
from app.data.sources.base.mappers import map_tushare_code
from app.data.sources.cn.tushare.api.connection import TushareConnection
from app.data.sources.tushare_common.caller import _resolve_api, call_tushare
from app.data.sources.tushare_common.client import (
    TushareClient,
    classify_tushare_error,
)


class TestClassifyTushareError:
    """classify_tushare_error — 错误码优先、消息关键字兜底。"""

    @pytest.mark.parametrize(
        "code, message, source, domain, expected",
        [
            (10001, "用户未登录或token无效", "tushare_hk", "daily_quotes", TokenInvalidError),
            (5003, "频次超限", "tushare", "daily_quotes", RateLimitedError),
            (40203, "积分不足", "tushare_us", "fina_indicator", InsufficientCreditsError),
            (40002, "无数据", "tushare_hk", "adj_factors", DataNotFoundError),
            (5003, "token 频次超限", "tushare", "daily_quotes", RateLimitedError),
            (10001, "积分查询失败", "tushare_us", "daily_quotes", TokenInvalidError),
        ],
    )
    def test_business_code_precedes_message(self, code, message, source, domain, expected):
        # OperationFailure 自带数值 code，适于验证分类器的异常接口。数字按 Tushare 的码表解释。
        exc = OperationFailure(message, code=code)
        classified = classify_tushare_error(exc, source, domain)
        mapped = map_tushare_code(exc.code, source, domain, str(exc))
        for err in (classified, mapped):
            assert isinstance(err, expected)
            assert (err.source, err.domain, err.message) == (source, domain, message)

    def test_message_keyword_token_fallback(self):
        # 无 code：消息含 "token" → TokenInvalidError
        err = classify_tushare_error(Exception("invalid token provided"), "tushare", "daily_quotes")
        assert isinstance(err, TokenInvalidError)

    def test_message_keyword_credits_fallback(self):
        err = classify_tushare_error(Exception("抱歉，您积分不足"), "tushare_hk", "daily_quotes", min_credits=2000)
        assert isinstance(err, InsufficientCreditsError)
        assert err.required == 2000

    def test_unrecognized_returns_none(self):
        err = classify_tushare_error(Exception("some unknown failure"), "tushare", "daily_quotes")
        assert err is None

    def test_code_zero_returns_none(self):
        # code=0 是 Tushare 成功响应，不应映射为异常
        err = classify_tushare_error(OperationFailure("ok", code=0), "tushare", "daily_quotes")
        assert err is None


@pytest.mark.asyncio
class TestCallTushare:
    """调用模板的前置校验、真实返回值与异常转换。"""

    async def test_none_api_returns_none(self):
        result = await call_tushare(None, "daily", "tushare_hk", "daily_quotes")
        assert result is None

    async def test_missing_method_returns_none(self):
        result = await call_tushare(formula, "no_such_endpoint", "tushare_hk", "daily_quotes")
        assert result is None

    async def test_empty_dataframe_raises_data_not_found(self):
        with pytest.raises(DataNotFoundError, match=r"00700\.HK") as caught:
            await call_tushare(
                formula,
                "MACD",
                "tushare_hk",
                "daily_quotes",
                "00700.HK",
                DF=pd.Series(dtype=float),
                FAST=12,
                SLOW=26,
                MID=9,
            )
        assert isinstance(caught.value, EmptyResultError)

    async def test_none_result_raises_data_not_found(self):
        frame = pd.DataFrame({"ts_code": ["00700.HK"]})
        assert frame.get("close") is None
        with pytest.raises(DataNotFoundError, match=r"00700\.HK") as caught:
            await call_tushare(frame, "get", "tushare_hk", "daily_quotes", "00700.HK", key="close")
        assert isinstance(caught.value, EmptyResultError)

    async def test_sdk_missing_token_argument_uses_message_fallback(self):
        # SDK 构造器缺少必填参数，本地即抛出含 token 的 TypeError。
        with pytest.raises(TokenInvalidError) as caught:
            await call_tushare(pro_client, "DataApi", "tushare_us", "daily_quotes")
        assert isinstance(caught.value.__context__, TypeError)
        assert "token" in str(caught.value.__context__)

    async def test_connection_error_maps_to_network_error(self):
        # 自己保留且不监听的回环端口，连接不会交给其他进程。
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            with pytest.raises(NetworkError) as caught:
                await call_tushare(
                    socket, "create_connection", "tushare", "daily_quotes", address=reserved.getsockname(), timeout=5
                )
        assert isinstance(caught.value.__context__, ConnectionRefusedError)

    async def test_unknown_error_maps_to_unavailable(self):
        with pytest.raises(DataSourceUnavailableError, match=r"00700\.HK") as caught:
            await call_tushare(
                formula,
                "MACD",
                "tushare_hk",
                "daily_quotes",
                "00700.HK",
                DF=pd.Series([300.0]),
                FAST=-1,
                SLOW=26,
                MID=9,
            )
        assert isinstance(caught.value.__context__, ValueError)

    async def test_valid_dataframe_returned(self):
        # SDK 的 IF 会原地更新 V1；校验参数透传且模板没有拷贝返回表。
        df = pd.DataFrame([[300.0]])
        replacement = pd.DataFrame([[301.0]])
        result = await call_tushare(
            formula, "IF", "tushare_hk", "daily_quotes", "00700.HK", COND=False, V1=df, V2=replacement
        )
        assert result is df
        pd.testing.assert_frame_equal(result, replacement)

    async def test_call_tushare_dispatches_requested_sdk_method(self):
        """通过真实公式输出校验模板按传入方法名调用。"""
        df = await call_tushare(
            formula, "MACD", "tushare_hk", "daily_quotes", "00700.HK", DF=pd.Series([300.0]), FAST=1, SLOW=2, MID=1
        )
        assert len(df) == 1
        assert list(df.columns) == ["DIFF", "DEA", "MACD"]
        assert df.iloc[0].tolist() == [0.0, 0.0, 0.0]


class TestTushareClientTokenUnconfigured:
    """同步客户端只查本例空库和未注册的数据源，不触发上游连接。"""

    @pytest.fixture
    def client(self, isolated_mongo_db):
        """让同步配置读取与异步库指向同一独立数据库，结束时恢复原连接。"""
        from app.core import database

        previous = database.get_mongo_db_sync()
        database._sync_mongo_db = previous.client[isolated_mongo_db.name]
        try:
            assert database.get_mongo_db_sync().system_configs.count_documents({}) == 0
            yield TushareClient(source_name="tushare_no_such_source_xyz", probe_endpoint="stock_basic")
        finally:
            database._sync_mongo_db = previous

    def test_connect_sync_fails_when_token_missing(self, client):
        assert client.resolve_token() is None
        assert client.connect_sync() is False
        assert client.is_available() is False
        assert client.get_api() is None

    async def test_unavailable_client_and_cn_connection_skip_query(self, client):
        connection = TushareConnection(client)
        assert await call_tushare(connection, "daily", "tushare", "daily_quotes") is None
        assert await call_tushare(client, "daily", "tushare", "daily_quotes") is None
        assert client._rebuild_count == 1

    def test_invalidate_then_single_rebuild(self, client):
        # 仅初始化缓存状态，不调用远端探测接口。
        api = pro_client.DataApi(token="")
        client.api = api
        client.connected = True
        assert client.get_api() is api
        assert _resolve_api(TushareConnection(client)) is api

        client.invalidate()
        assert client.api is None and client.connected is False
        # 第一次重建尝试（Token 缺失 → 失败返回 None）
        assert client.get_api() is None
        # 第二次起不再重建（_rebuild_count 已达上限）
        assert client.get_api() is None
        assert client._rebuild_count == 1


class TestResolveApiAgainstDataApiMagic:
    """_resolve_api 必须免疫 tushare DataApi 的万能 __getattr__。

    DataApi.__getattr__ 对任意属性返回 partial(query, name)，
    历史 bug：getattr(api, "get_api") 变成执行 query("get_api") →
    服务端报"请指定正确的接口名" → HK/US 全部 fetch 静默失败。
    用真实 tushare DataApi 实例（不发网络请求）回归。
    """

    def test_bare_data_api_passthrough(self):
        api = pro_client.DataApi(token="")
        # 关键：getattr(api, "get_api") 是 callable（__getattr__ 魔法），
        # _resolve_api 必须原样返回 DataApi 而不是误调 query("get_api")
        assert callable(getattr(api, "get_api"))
        assert _resolve_api(api) is api

    def test_bare_data_api_binds_hk_basic(self):
        """检查原生绑定的查询方法与接口名，不执行需要在线授权的查询。"""
        api = pro_client.DataApi(token="")
        endpoint = _resolve_api(api).hk_basic
        assert endpoint.func == api.query
        assert endpoint.args == ("hk_basic",)
