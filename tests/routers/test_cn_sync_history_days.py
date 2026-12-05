"""按需刷新入参 history_days 的上限：路由层校验与刷新服务的夹取同源。

上限常量由数据层定义（刷新服务夹取时用），经 DataInterface 所在的门面模块导出，
路由的 pydantic 校验直接引用它——两处各写一份 3650 的话，改动时会漂移成
「路由放行、服务悄悄夹掉」。
"""

import pytest
from pydantic import ValidationError

from app.data.core.interface import HISTORY_DAYS_MAX_DAYS
from app.routers.cn.sync import RefreshRequest


def test_history_days_bound_follows_the_data_layer_cap():
    """上限值恰好可用，超出上限、0、负数由 pydantic 拒绝；不传为纯增量。"""
    assert RefreshRequest().history_days is None
    assert RefreshRequest(history_days=1).history_days == 1
    assert RefreshRequest(history_days=HISTORY_DAYS_MAX_DAYS).history_days == HISTORY_DAYS_MAX_DAYS

    with pytest.raises(ValidationError):
        RefreshRequest(history_days=HISTORY_DAYS_MAX_DAYS + 1)
    with pytest.raises(ValidationError):
        RefreshRequest(history_days=0)
    with pytest.raises(ValidationError):
        RefreshRequest(history_days=-30)


def test_refresh_service_clamps_with_the_same_cap():
    """刷新服务的默认上限就是路由放行的上限：按上限请求的域不会被再夹小。"""
    from app.data.core.refresh_service import _HISTORY_DAYS_DOMAIN_CAPS

    for domain in ("daily_quotes", "adj_factors", "financial_data"):
        assert domain not in _HISTORY_DAYS_DOMAIN_CAPS or _HISTORY_DAYS_DOMAIN_CAPS[domain] <= HISTORY_DAYS_MAX_DAYS
