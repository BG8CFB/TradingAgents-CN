"""analysis_date 后端校验：不得晚于当前日期（Asia/Shanghai 本地日期，允许今天）。"""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.models.analysis import AnalysisParameters, SingleAnalysisRequest

SH = ZoneInfo("Asia/Shanghai")


def _today():
    return datetime.now(SH).date()


def test_none_allowed():
    assert AnalysisParameters(analysis_date=None).analysis_date is None


def test_today_allowed():
    today = _today()
    params = AnalysisParameters(analysis_date=datetime.combine(today, time(0, 0)))
    assert params.analysis_date is not None
    assert params.analysis_date.date() == today


def test_past_allowed():
    params = AnalysisParameters(analysis_date=datetime(2024, 12, 31))
    assert params.analysis_date == datetime(2024, 12, 31)


def test_tomorrow_rejected():
    tomorrow = _today() + timedelta(days=1)
    with pytest.raises(ValidationError, match="analysis_date 不得晚于当前日期"):
        AnalysisParameters(analysis_date=datetime.combine(tomorrow, time(0, 0)))


def test_zoned_analysis_date_matches_the_shanghai_day_stored_with_the_task():
    """UTC 前一晚和本地当日是同一分析日，存入 Mongo 时也不能再跨一天。"""
    from app.services.analysis.executor import _resolve_prefetch_as_of

    params = AnalysisParameters(analysis_date="2024-12-30T16:30:00+00:00")
    request = SingleAnalysisRequest(symbol="000001", parameters=params)
    assert params.model_dump()["analysis_date"] == datetime(2024, 12, 31)
    assert _resolve_prefetch_as_of(request) == "2024-12-31"


def test_string_future_date_rejected():
    tomorrow = (_today() + timedelta(days=1)).isoformat()
    with pytest.raises(ValidationError, match="analysis_date 不得晚于当前日期"):
        AnalysisParameters(analysis_date=tomorrow)


def test_request_with_future_analysis_date_rejected():
    tomorrow = (_today() + timedelta(days=1)).isoformat()
    with pytest.raises(ValidationError, match="analysis_date 不得晚于当前日期"):
        SingleAnalysisRequest(
            symbol="000001",
            parameters=AnalysisParameters(analysis_date=tomorrow),
        )


def test_timezone_aware_compared_by_shanghai_local_date():
    """UTC 上仍属今天、但上海时间已是明天的时刻必须拒绝。"""
    tomorrow = _today() + timedelta(days=1)
    tomorrow_early_sh = datetime.combine(tomorrow, time(0, 30), tzinfo=SH)
    as_utc = tomorrow_early_sh.astimezone(timezone.utc)
    # 该时刻的 UTC 日期可能仍是今天，但上海本地日期是明天
    assert as_utc.astimezone(SH).date() == tomorrow
    with pytest.raises(ValidationError, match="analysis_date 不得晚于当前日期"):
        AnalysisParameters(analysis_date=as_utc)

    today = _today()
    today_sh = datetime.combine(today, time(10, 0), tzinfo=SH).astimezone(timezone.utc)
    assert AnalysisParameters(analysis_date=today_sh).analysis_date is not None
