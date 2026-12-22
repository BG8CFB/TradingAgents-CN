"""CN 个股新闻直连通道的两条口径（纯函数，不联网）。

- 东方财富搜索：响应里找不到 jsonp 载荷是通道失败，不是「没有匹配的新闻」；
- 新浪搜索：Unix 时间戳换算成北京时间钟面，与宿主机 / 容器的系统时区无关。
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.data.sources.base.exceptions import DataNotFoundError, DataSourceUnavailableError
from app.data.sources.cn.shared.news_channels import (
    _em_notice_publish_time,
    _em_search_payload,
    _sina_publish_time,
)


class TestEmSearchPayload:
    def test_jsonp_body_is_parsed(self):
        body = 'jQuery123({"result": {"cmsArticleWebOld": {"list": []}}});'
        assert _em_search_payload(body, "平安银行") == {
            "result": {"cmsArticleWebOld": {"list": []}}
        }

    @pytest.mark.parametrize("body", ["<html>请求被拦截</html>", "", '{"result": {}}'])
    def test_body_without_jsonp_payload_is_a_channel_failure(self, body):
        """错误页、空响应、裸 JSON 都取不到载荷：必须按通道失败上抛，不能当成无新闻。"""
        with pytest.raises(DataSourceUnavailableError) as excinfo:
            _em_search_payload(body, "平安银行")

        assert not isinstance(excinfo.value, DataNotFoundError), "通道故障不是业务空结果"
        assert "搜索响应不是 jsonp 载荷" in str(excinfo.value)


class TestSinaPublishTime:
    def test_is_beijing_wall_clock_regardless_of_host_timezone(self):
        ts = 1730000000  # 2024-10-27 03:33:20 UTC
        expected = (
            datetime.fromtimestamp(ts, tz=timezone.utc)
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .strftime("%Y-%m-%d %H:%M:%S")
        )

        assert expected == "2024-10-27 11:33:20"
        assert _sina_publish_time(str(ts)) == expected
        assert _sina_publish_time(ts) == expected

    @pytest.mark.parametrize("bad", ["", None, "abc", 1e30])
    def test_invalid_values_give_empty(self, bad):
        assert _sina_publish_time(bad) == ""



class TestEmNoticePublishTime:
    """东财公告的 as-of 时间取实际披露时间，不能取归属交易日的 00:00:00。"""

    def test_prefers_display_time_and_normalizes_milliseconds(self):
        notice = {
            "display_time": "2026-12-21 18:53:06:386",
            "notice_date": "2026-12-22 00:00:00",
        }
        assert _em_notice_publish_time(notice) == "2026-12-21 18:53:06"
        assert _em_notice_publish_time({
            "display_time": "2026-12-21 18:53:06.386",
            "notice_date": "2026-12-22 00:00:00",
        }) == "2026-12-21 18:53:06"

    def test_falls_back_to_notice_date_when_display_time_missing_or_invalid(self):
        assert _em_notice_publish_time({"notice_date": "2026-12-22 00:00:00"}) == "2026-12-22 00:00:00"
        assert _em_notice_publish_time({
            "display_time": "not-a-timestamp",
            "notice_date": "2026-12-22 00:00:00",
        }) == "2026-12-22 00:00:00"

    def test_missing_time_returns_empty(self):
        assert _em_notice_publish_time({}) == ""
        assert _em_notice_publish_time({"display_time": "", "notice_date": None}) == ""
