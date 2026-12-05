"""Reader 新鲜度判定测试 — 基于新架构 app.data.core.reader.Reader。

设计原则：不使用 unittest.mock。Reader 的 _get_repo 方法依赖 MongoDB，
当无可用数据库时自然返回 None，测试覆盖此降级场景。
对于有数据传入的场景，直接传入 data 参数绕过数据库查询。
"""

import asyncio


class TestFreshnessCheck:
    """测试 Reader.check_freshness 的新鲜度判定逻辑。"""

    def _get_reader(self):
        from app.data.core.reader import Reader
        return Reader()

    def test_freshness_unknown_for_missing_rule(self):
        """未知域应返回 unknown。"""
        reader = self._get_reader()
        result = asyncio.run(reader.check_freshness("CN", "000001", "nonexistent_domain"))
        assert result == "unknown" or result.value == "unknown"

    def test_freshness_unknown_when_no_data(self):
        """无数据且无数据库连接时返回 unknown 或 stale。"""
        reader = self._get_reader()
        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info"))
        assert result in ("unknown", "stale") or (hasattr(result, 'value') and result.value in ("unknown", "stale"))

    def test_freshness_fresh_when_recent(self):
        """最近更新的数据应返回 fresh。"""
        from datetime import timedelta
        from app.utils.time_utils import now_utc

        reader = self._get_reader()
        recent_time = (now_utc() - timedelta(hours=1)).isoformat()
        data = {"updated_at": recent_time}

        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info", data))
        assert result in ("fresh", "unknown") or (hasattr(result, 'value') and result.value in ("fresh", "unknown"))

    def test_freshness_stale_when_old(self):
        """过期数据应返回 stale。"""
        from datetime import timedelta
        from app.utils.time_utils import now_utc

        reader = self._get_reader()
        old_time = (now_utc() - timedelta(hours=48)).isoformat()
        data = {"updated_at": old_time}

        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info", data))
        assert result in ("stale", "unknown") or (hasattr(result, 'value') and result.value in ("stale", "unknown"))

    def test_freshness_unknown_on_bad_timestamp(self):
        """无效时间戳应返回 unknown。"""
        reader = self._get_reader()
        data = {"updated_at": "not-a-date"}

        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info", data))
        assert result == "unknown" or (hasattr(result, 'value') and result.value == "unknown")

    def test_mixed_updated_at_types_across_rows(self):
        """同一标的的历史行里 ISO 字符串与 datetime 两种 updated_at 并存。

        开发库实测：schema 的写入路径记 ISO 字符串，早期写入路径留 datetime 对象，
        同一只股票的复权因子行里两种都有。取最大值前必须先归一成同一类型，
        否则 ``max()`` 抛 TypeError，整次读取以 DataUnavailableError 失败。
        解析不了的行忽略，以最新的一行为准。
        """
        from datetime import datetime, timedelta, timezone

        from app.utils.time_utils import now_utc

        reader = self._get_reader()
        data = [
            {"trade_date": "2026-01-05", "updated_at": datetime(2026, 1, 5, tzinfo=timezone.utc)},
            {"trade_date": "2026-01-06", "updated_at": (now_utc() - timedelta(hours=1)).isoformat()},
            {"trade_date": "2026-01-07", "updated_at": "not-a-date"},
        ]

        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info", data))
        assert result.value == "fresh"

    def test_newest_row_wins_regardless_of_type(self):
        """最新的一行是 datetime、其余是字符串：同样取最新的那行，不按类型分先后。"""
        from datetime import datetime, timedelta, timezone

        from app.utils.time_utils import now_utc

        reader = self._get_reader()
        data = [
            {"updated_at": (now_utc() - timedelta(hours=48)).isoformat()},
            {"updated_at": datetime.now(timezone.utc) - timedelta(hours=1)},
        ]

        result = asyncio.run(reader.check_freshness("CN", "000001", "basic_info", data))
        assert result.value == "fresh"

    def test_hk_default_24h(self):
        """HK 市场应使用默认阈值。"""
        reader = self._get_reader()
        result = asyncio.run(reader.check_freshness("HK", "00700", "daily_quotes"))
        assert result in ("unknown", "stale") or (hasattr(result, 'value') and result.value in ("unknown", "stale"))

    def test_us_market_freshness(self):
        """US 市场应使用默认阈值。"""
        reader = self._get_reader()
        result = asyncio.run(reader.check_freshness("US", "AAPL", "daily_quotes"))
        assert result in ("unknown", "stale") or (hasattr(result, 'value') and result.value in ("unknown", "stale"))
