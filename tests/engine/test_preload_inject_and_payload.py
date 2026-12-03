"""预加载日志判定的守卫测试。

预加载结果若是**错误载荷**（工具不抛异常、只返回 {"status":"error",...}），
必须能被识别出来，否则日志会把错误载荷记成「预加载成功」。
"""

from app.engine.orchestrator.agents import _looks_like_error_payload


class TestErrorPayloadDetection:
    """错误载荷识别（决定日志记「成功」还是「返回错误载荷」）。"""

    def test_detects_status_error_payload(self):
        assert _looks_like_error_payload(
            '{\n  "status": "error",\n  "data": "指数行情数据暂不可用: 002747（请先同步 market_quotes 数据）",\n'
            '  "error_code": "DATA_FETCH_ERROR"\n}'
        )

    def test_detects_compact_error_payload(self):
        assert _looks_like_error_payload('{"status":"error","error_code":"DATA_FETCH_ERROR"}')

    def test_real_data_is_not_flagged(self):
        assert not _looks_like_error_payload(
            "[{\"ts_code\": \"002747.SZ\", \"trade_date\": \"20261008\", \"close\": 26.86}]"
        )
        assert not _looks_like_error_payload("# Index: 000001.SH\nclose=3842.19")
