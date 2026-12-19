"""A 股公司行动双日期历史可见性、ex_date 排序与港美遗留兼容回归。

所有 I/O 用例使用独立真实测试库（patrol_db，用例结束即 drop），并通过
唯一 symbol 与 data_source 标记隔离、finally 清理自身数据，不使用 mock。
"""

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.data.core.as_of import is_record_visible, mongo_as_of_filter
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.corporate_actions_repo import (
    CorporateActionsRepo,
)
from app.data.storage.mongo.revisions import (
    REVISION_COLLECTION,
    list_revisions,
)

_MISSING = object()
_AS_OF = "2025-12-31"


def _symbol() -> str:
    """生成 6 位数字 symbol，避免与真实标的或其他用例碰撞。"""
    return str(900000 + uuid.uuid4().int % 100000)


def _marker() -> str:
    return f"test-ca-{uuid.uuid4().hex[:12]}"


def _doc(
    symbol: str,
    marker: str,
    tag: str,
    *,
    market=_MISSING,
    ex_date=_MISSING,
    announce_date=_MISSING,
    action_type: str = "cash_dividend",
) -> dict:
    doc = {
        "symbol": symbol,
        "action_type": action_type,
        "data_source": marker,
        "tag": tag,
        "updated_at": "2025-01-01T00:00:00+00:00",
    }
    if market is not _MISSING:
        doc["market"] = market
    if ex_date is not _MISSING:
        doc["ex_date"] = ex_date
    if announce_date is not _MISSING:
        doc["announce_date"] = announce_date
    return doc


async def _cleanup(patrol_db, markets, marker: str) -> None:
    for market in markets:
        coll = patrol_db[get_collection_name("corporate_actions", market)]
        await coll.delete_many({"data_source": marker})


class TestCorporateActionVisibilityContract:
    def test_cn_requires_both_valid_dates_not_after_as_of(self):
        base = {"symbol": "900001", "market": "CN", "action_type": "cash_dividend"}
        visible = {**base, "ex_date": "2025-06-01", "announce_date": "2025-05-20"}
        assert is_record_visible("corporate_actions", visible, _AS_OF)

        boundary = {**base, "ex_date": _AS_OF, "announce_date": _AS_OF}
        assert is_record_visible("corporate_actions", boundary, _AS_OF)

        assert not is_record_visible(
            "corporate_actions",
            {**base, "ex_date": "2025-06-01", "announce_date": "2026-01-02"},
            _AS_OF,
        )
        assert not is_record_visible(
            "corporate_actions",
            {**base, "ex_date": "2026-01-05", "announce_date": "2025-05-20"},
            _AS_OF,
        )

        bad_values = (
            None, "", "   ", "not-a-date", "2025-02-30",
            "2025/06/01", "20250601", 20250601, {},
        )
        for bad in bad_values:
            assert not is_record_visible(
                "corporate_actions",
                {**base, "ex_date": "2025-06-01", "announce_date": bad},
                _AS_OF,
            ), bad
            assert not is_record_visible(
                "corporate_actions",
                {**base, "ex_date": bad, "announce_date": "2025-05-20"},
                _AS_OF,
            ), bad

        assert not is_record_visible(
            "corporate_actions",
            {**base, "ex_date": "2025-06-01"},
            _AS_OF,
        )
        assert not is_record_visible(
            "corporate_actions",
            {**base, "announce_date": "2025-05-20"},
            _AS_OF,
        )

    def test_hk_us_and_marketless_legacy_keep_single_date_rule(self):
        for market, symbol in (("HK", "00700"), ("US", "AAPL")):
            record = {
                "symbol": symbol,
                "market": market,
                "ex_date": "2025-06-01",
                "action_type": "cash_dividend",
            }
            assert is_record_visible("corporate_actions", record, _AS_OF)
            # 港美股原有口径不看公告日：晚公告仍按 ex_date 可见
            assert is_record_visible(
                "corporate_actions",
                {**record, "announce_date": "2026-06-01"},
                _AS_OF,
            )
            assert not is_record_visible(
                "corporate_actions",
                {**record, "ex_date": "2026-01-05"},
                _AS_OF,
            )

        legacy = {
            "symbol": "00700",
            "ex_date": "2025-06-01",
            "action_type": "cash_dividend",
        }
        assert is_record_visible("corporate_actions", legacy, _AS_OF)
        assert not is_record_visible(
            "corporate_actions",
            {**legacy, "ex_date": "2026-01-05"},
            _AS_OF,
        )

    def test_known_cn_market_does_not_downgrade_on_record_market(self):
        records = (
            {"symbol": "900001", "ex_date": "2025-06-01"},
            {"symbol": "900001", "market": "HK", "ex_date": "2025-06-01"},
            {
                "symbol": "900001", "market": "US",
                "ex_date": "2025-06-01", "announce_date": "2026-01-02",
            },
            {
                "symbol": "900001", "market": "CN",
                "ex_date": "2025-06-01", "announce_date": "2025-02-30",
            },
            {
                "symbol": "900001", "market": "CN",
                "ex_date": "2025-06-01", "announce_date": "2025/05/20",
            },
        )
        for record in records:
            assert not is_record_visible(
                "corporate_actions", record, _AS_OF, market="CN"
            ), record
        assert is_record_visible(
            "corporate_actions",
            {
                "symbol": "900001", "ex_date": "2025-06-01",
                "announce_date": "2025-05-20",
            },
            _AS_OF, market="CN",
        )
        # 已知 CN 的下推条件只看双日期，不要求记录带 market=CN。
        assert set(mongo_as_of_filter(
            "corporate_actions", _AS_OF, market="CN"
        )) == {"$expr"}
        assert set(mongo_as_of_filter(
            "corporate_actions", _AS_OF, market="HK"
        )) == {"$expr"}

    def test_other_domains_unchanged(self):
        assert is_record_visible(
            "daily_quotes", {"trade_date": "2025-06-01"}, _AS_OF
        )
        assert not is_record_visible(
            "daily_quotes", {"trade_date": "2026-01-05"}, _AS_OF
        )
        assert mongo_as_of_filter("daily_quotes", _AS_OF) == {
            "trade_date": {
                "$exists": True, "$nin": [None, ""], "$lte": _AS_OF,
            }
        }


class TestCnCorporateActionReads:
    async def test_get_data_dual_date_filter_and_ex_date_desc(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        symbol, marker = _symbol(), _marker()
        docs = [
            _doc(symbol, marker, "visible_old", market="CN",
                 ex_date="2024-06-01", announce_date="2024-05-20"),
            _doc(symbol, marker, "visible_mid", market="CN",
                 ex_date="2025-06-01", announce_date="2025-05-20"),
            _doc(symbol, marker, "visible_boundary", market="CN",
                 ex_date="2025-12-31", announce_date="2025-12-31"),
            _doc(symbol, marker, "late_announce", market="CN",
                 ex_date="2025-11-01", announce_date="2026-01-02"),
            _doc(symbol, marker, "late_ex", market="CN",
                 ex_date="2026-01-05", announce_date="2025-05-20"),
            _doc(symbol, marker, "missing_announce", market="CN",
                 ex_date="2025-07-01"),
            _doc(symbol, marker, "empty_announce", market="CN",
                 ex_date="2025-07-02", announce_date=""),
            _doc(symbol, marker, "invalid_announce", market="CN",
                 ex_date="2025-07-03", announce_date="2025-02-30"),
            _doc(symbol, marker, "invalid_ex", market="CN",
                 ex_date="2025-02-30", announce_date="2025-01-01"),
            _doc(symbol, marker, "missing_ex", market="CN",
                 announce_date="2025-01-01"),
        ]
        await coll.insert_many(docs)
        try:
            filters = {"start_date": "2020-01-01", "end_date": "2026-12-31"}
            env = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol, as_of=_AS_OF, **filters
            )
            assert [d["tag"] for d in env["data"]] == [
                "visible_boundary", "visible_mid", "visible_old",
            ]
            assert [d["ex_date"] for d in env["data"]] == [
                "2025-12-31", "2025-06-01", "2024-06-01",
            ]
            assert env["data_cutoff"] == "2025-12-31"

            env_dt = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol,
                as_of="2025-12-31T15:00:00", **filters,
            )
            assert [d["tag"] for d in env_dt["data"]] == [
                "visible_boundary", "visible_mid", "visible_old",
            ]

            # Mongo 下推条件与 is_record_visible 同口径：下推是超集，
            # 复核后得到完全一致的可见集合。
            visibility = mongo_as_of_filter("corporate_actions", _AS_OF)
            matched = await coll.find(
                {"symbol": symbol, **visibility}, {"_id": 0}
            ).to_list(length=None)
            expected = {
                d["tag"] for d in docs
                if is_record_visible("corporate_actions", d, _AS_OF)
            }
            assert expected == {"visible_boundary", "visible_mid", "visible_old"}
            assert expected <= {d["tag"] for d in matched}
            assert {
                d["tag"] for d in matched
                if is_record_visible("corporate_actions", d, _AS_OF)
            } == expected

            # 无 as_of 保持既有行为：不按双日期过滤，仅按 ex_date 区间。
            env_all = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol, **filters
            )
            assert len(env_all["data"]) == 9
            assert "missing_ex" not in {d["tag"] for d in env_all["data"]}
        finally:
            await _cleanup(patrol_db, ["CN"], marker)

    async def test_read_latest_skips_hidden_newer_records(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        symbol, marker = _symbol(), _marker()
        docs = [
            _doc(symbol, marker, "visible_old", market="CN",
                 ex_date="2025-06-01", announce_date="2025-05-01"),
            _doc(symbol, marker, "hidden_late_announce", market="CN",
                 ex_date="2025-11-01", announce_date="2026-01-05"),
            _doc(symbol, marker, "hidden_missing_announce", market="CN",
                 ex_date="2025-12-01"),
            _doc(symbol, marker, "hidden_invalid_announce", market="CN",
                 ex_date="2025-12-15", announce_date="2025-02-30"),
            _doc(symbol, marker, "hidden_future_ex", market="CN",
                 ex_date="2026-01-05", announce_date="2025-01-01"),
        ]
        await coll.insert_many(docs)
        try:
            latest = await data_interface.read_latest(
                "CN", "corporate_actions", symbol, as_of_date=_AS_OF
            )
            assert latest is not None
            assert latest["tag"] == "visible_old"
            assert latest["ex_date"] == "2025-06-01"

            projected = await data_interface.read_latest(
                "CN", "corporate_actions", symbol,
                projection={"tag": 1, "ex_date": 1}, as_of_date=_AS_OF,
            )
            assert projected == {"tag": "visible_old", "ex_date": "2025-06-01"}

            latest_any = await data_interface.read_latest(
                "CN", "corporate_actions", symbol
            )
            assert latest_any is not None
            assert latest_any["tag"] == "hidden_future_ex"
            assert latest_any["ex_date"] == "2026-01-05"
        finally:
            await _cleanup(patrol_db, ["CN"], marker)

    async def test_cn_reads_force_dual_dates_ignoring_record_market(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        symbol, marker = _symbol(), _marker()
        docs = [
            _doc(symbol, marker, "visible_missing_market",
                 ex_date="2025-06-01", announce_date="2025-05-01"),
            _doc(symbol, marker, "visible_wrong_market", market="HK",
                 ex_date="2025-05-01", announce_date="2025-04-01"),
            _doc(symbol, marker, "hidden_missing_market_no_announce",
                 ex_date="2025-07-01"),
            _doc(symbol, marker, "hidden_wrong_market_late_announce",
                 market="US", ex_date="2025-08-01",
                 announce_date="2026-01-05"),
            _doc(symbol, marker, "hidden_invalid_calendar", market="CN",
                 ex_date="2025-02-30", announce_date="2025-01-01"),
            _doc(symbol, marker, "hidden_compact", market="CN",
                 ex_date="20250601", announce_date="2025-01-01"),
            _doc(symbol, marker, "hidden_int", market="CN",
                 ex_date=20250601, announce_date="2025-01-01"),
            _doc(symbol, marker, "hidden_slash_announce", market="CN",
                 ex_date="2025-09-01", announce_date="2025/05/01"),
        ]
        await coll.insert_many(docs)
        try:
            filters = {"start_date": "2020-01-01", "end_date": "2026-12-31"}
            env = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol, as_of=_AS_OF, **filters
            )
            assert [d["tag"] for d in env["data"]] == [
                "visible_missing_market", "visible_wrong_market",
            ]
            assert env["data_cutoff"] == "2025-06-01"

            visibility = mongo_as_of_filter(
                "corporate_actions", _AS_OF, market="CN"
            )
            matched = await coll.find(
                {"symbol": symbol, **visibility}, {"_id": 0}
            ).to_list(length=None)
            assert {d["tag"] for d in matched} == {
                "visible_missing_market", "visible_wrong_market",
            }

            latest = await data_interface.read_latest(
                "CN", "corporate_actions", symbol, as_of_date=_AS_OF
            )
            assert latest is not None
            assert latest["tag"] == "visible_missing_market"
        finally:
            await _cleanup(patrol_db, ["CN"], marker)

    async def test_read_latest_projection_returns_at_most_one_visible_doc(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        symbol, marker = _symbol(), _marker()
        docs = [
            _doc(symbol, marker, "visible_new", market="CN",
                 ex_date="2025-08-01", announce_date="2025-07-01"),
            _doc(symbol, marker, "visible_old", market="CN",
                 ex_date="2025-05-01", announce_date="2025-04-01"),
            _doc(symbol, marker, "hidden_late", market="CN",
                 ex_date="2025-09-01", announce_date="2026-01-05"),
            _doc(symbol, marker, "hidden_bad_calendar",
                 ex_date="2025-12-30", announce_date="2025-02-30"),
            _doc(symbol, marker, "hidden_bad_shape",
                 ex_date="2025-12-31", announce_date="2025/01/01"),
        ]
        await coll.insert_many(docs)
        try:
            latest = await data_interface.read_latest(
                "CN", "corporate_actions", symbol, as_of_date=_AS_OF
            )
            assert latest is not None
            assert latest["tag"] == "visible_new"
            assert latest["ex_date"] == "2025-08-01"
            assert "_id" not in latest

            included = await data_interface.read_latest(
                "CN", "corporate_actions", symbol,
                projection={"tag": 1}, as_of_date=_AS_OF,
            )
            assert included == {"tag": "visible_new"}

            excluded = await data_interface.read_latest(
                "CN", "corporate_actions", symbol,
                projection={"data_source": 0}, as_of_date=_AS_OF,
            )
            assert excluded is not None
            assert excluded["tag"] == "visible_new"
            assert "data_source" not in excluded
            assert "action_type" not in included
            assert "ex_date" not in included
        finally:
            await _cleanup(patrol_db, ["CN"], marker)


class TestHkUsCorporateActionCompatibility:
    async def test_hk_reads_with_market_and_without_market(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "HK")]
        symbol = f"{uuid.uuid4().int % 100000:05d}"
        marker = _marker()
        docs = [
            _doc(symbol, marker, "hk_market", market="HK",
                 ex_date="2025-06-01"),
            _doc(symbol, marker, "hk_legacy_no_market",
                 ex_date="2025-07-01", announce_date="2026-06-01"),
            _doc(symbol, marker, "hk_future", market="HK",
                 ex_date="2026-01-05"),
            _doc(symbol, marker, "hk_invalid_slash", market="HK",
                 ex_date="2025/09/01"),
        ]
        await coll.insert_many(docs)
        try:
            env = await data_interface.read(
                "HK", "corporate_actions", symbol=symbol,
                start_date="2020-01-01", end_date="2026-12-31", as_of=_AS_OF,
            )
            assert [d["tag"] for d in env["data"]] == [
                "hk_legacy_no_market", "hk_market",
            ]
            assert env["data_cutoff"] == "2025-07-01"

            latest = await data_interface.read_latest(
                "HK", "corporate_actions", symbol, as_of_date=_AS_OF
            )
            assert latest is not None
            assert latest["tag"] == "hk_legacy_no_market"

            projected = await data_interface.read_latest(
                "HK", "corporate_actions", symbol,
                projection={"tag": 1}, as_of_date=_AS_OF,
            )
            assert projected == {"tag": "hk_legacy_no_market"}
        finally:
            await _cleanup(patrol_db, ["HK"], marker)

    async def test_us_reads_with_market_and_without_market(
        self, patrol_db, data_interface
    ):
        coll = patrol_db[get_collection_name("corporate_actions", "US")]
        symbol = f"ZZ{uuid.uuid4().hex[:6].upper()}"
        marker = _marker()
        docs = [
            _doc(symbol, marker, "us_market", market="US",
                 ex_date="2025-06-01"),
            _doc(symbol, marker, "us_legacy_no_market",
                 ex_date="2025-08-01", announce_date="2026-06-01"),
            _doc(symbol, marker, "us_future", market="US",
                 ex_date="2026-02-01"),
        ]
        await coll.insert_many(docs)
        try:
            env = await data_interface.read(
                "US", "corporate_actions", symbol=symbol,
                start_date="2020-01-01", end_date="2026-12-31", as_of=_AS_OF,
            )
            assert [d["tag"] for d in env["data"]] == [
                "us_legacy_no_market", "us_market",
            ]

            latest = await data_interface.read_latest(
                "US", "corporate_actions", symbol, as_of_date=_AS_OF
            )
            assert latest is not None
            assert latest["tag"] == "us_legacy_no_market"

            projected = await data_interface.read_latest(
                "US", "corporate_actions", symbol,
                projection={"tag": 1}, as_of_date=_AS_OF,
            )
            assert projected == {"tag": "us_legacy_no_market"}
        finally:
            await _cleanup(patrol_db, ["US"], marker)


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RANGE_START = "2020-01-01"
_RANGE_END = "2030-01-01"


def _ca_record(
    symbol: str,
    marker: str,
    *,
    amount: float = 0.5,
    ex_date: str = "2024-06-20",
    announce_date: str = "2024-06-10",
    updated_at: str = "2026-01-01T00:00:00+00:00",
) -> dict:
    return {
        "symbol": symbol,
        "market": "CN",
        "data_source": marker,
        "action_type": "cash_dividend",
        "ex_date": ex_date,
        "announce_date": announce_date,
        "record_date": "2024-06-19",
        "pay_date": "2024-06-20",
        "amount": amount,
        "currency": "CNY",
        "components": [
            {
                "report_period": "2023-12-31",
                "distribution": "年度分红",
                "announce_date": announce_date,
                "per_share": amount,
            }
        ],
        "updated_at": updated_at,
    }


def _old_doc(symbol: str, marker: str, amount: float) -> dict:
    return _ca_record(symbol, marker, amount=amount)


def _query(symbol: str, start: str = _RANGE_START, end: str = _RANGE_END) -> dict:
    return {"symbol": symbol, "ex_date": {"$gte": start, "$lte": end}}


def _until_day_before(until: datetime) -> str:
    dt = until.replace(tzinfo=timezone.utc) if until.tzinfo is None else until
    return (dt.astimezone(_SHANGHAI).date() - timedelta(days=1)).isoformat()


async def _aggregate(patrol_db, repo, market, query, as_of=None):
    pipeline = repo.visibility_pipeline(market, query, as_of=as_of)
    assert isinstance(pipeline, list) and pipeline
    coll = patrol_db[get_collection_name("corporate_actions", market)]
    return pipeline, await coll.aggregate(pipeline).to_list(length=None)


async def _cleanup_versions(patrol_db, symbols) -> None:
    coll = patrol_db[get_collection_name("corporate_actions", "CN")]
    revisions = patrol_db[REVISION_COLLECTION]
    for symbol in symbols:
        await coll.delete_many({"symbol": symbol})
        await revisions.delete_many({"natural_key.symbol": symbol})


class TestCnActionVersionRestore:
    async def test_multiple_corrections_restore_each_version(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol, sample_symbol = _symbol(), _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.75)], "CN")
            await repo.upsert_many([_ca_record(symbol, marker, amount=1.0)], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            versions = stored.get("_ca_versions") or []
            assert [v["doc"]["amount"] for v in versions] == [0.5, 0.75]
            assert all(isinstance(v["until"], datetime) for v in versions)
            assert all(
                "_id" not in v["doc"] and "_ca_versions" not in v["doc"]
                for v in versions
            )
            old_as_of = _until_day_before(versions[0]["until"])
            old_rows = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END, as_of=old_as_of
            )
            assert [r["amount"] for r in old_rows] == [0.5]
            assert "_ca_versions" not in old_rows[0]
            current_rows = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END
            )
            assert [r["amount"] for r in current_rows] == [1.0]
            assert "_ca_versions" not in current_rows[0]

            # 独立历史样例：明确 UTC until，不依赖本机时钟验证中间版本。
            until1 = datetime(2025, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
            until2 = datetime(2025, 2, 10, 0, 0, 0, tzinfo=timezone.utc)
            sample = _ca_record(sample_symbol, marker, amount=0.9)
            sample["_ca_versions"] = [
                {"until": until1, "doc": _old_doc(sample_symbol, marker, 0.5)},
                {"until": until2, "doc": _old_doc(sample_symbol, marker, 0.7)},
            ]
            await coll.insert_one(sample)
            for as_of, expected in (
                ("2025-01-05", 0.5),
                ("2025-01-20", 0.7),
                ("2025-03-01", 0.9),
            ):
                _, rows = await _aggregate(
                    patrol_db, repo, "CN", _query(sample_symbol), as_of=as_of
                )
                assert [r["amount"] for r in rows] == [expected], as_of
                assert "_ca_versions" not in rows[0]
        finally:
            await _cleanup_versions(patrol_db, [symbol, sample_symbol])

    async def test_later_announce_date_is_filtered_after_restore(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            corrected = _ca_record(
                symbol, marker, amount=0.75, announce_date="2099-12-31"
            )
            await repo.upsert_many([corrected], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            as_of = _until_day_before(stored["_ca_versions"][0]["until"])
            _, rows = await _aggregate(
                patrol_db, repo, "CN", _query(symbol), as_of=as_of
            )
            assert [
                (r["amount"], r["announce_date"]) for r in rows
            ] == [(0.5, "2024-06-10")]
            assert "_ca_versions" not in rows[0]
            current = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END
            )
            assert [
                (r["amount"], r["announce_date"]) for r in current
            ] == [(0.75, "2099-12-31")]
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_equal_reordered_repeat_does_not_add_version(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        natural_key = {
            "symbol": symbol,
            "ex_date": "2024-06-20",
            "action_type": "cash_dividend",
        }
        try:
            base = _ca_record(symbol, marker, amount=0.5)
            await repo.upsert_many([base], "CN")
            reordered_equal = {
                "rights_price": None,
                "components": [dict(reversed(tuple(base["components"][0].items())))],
                "updated_at": "2026-01-02T00:00:00+00:00",
                "currency": "CNY",
                "amount": 0.5,
                "pay_date": "2024-06-20",
                "record_date": "2024-06-19",
                "announce_date": "2024-06-10",
                "ex_date": "2024-06-20",
                "action_type": "cash_dividend",
                "data_source": marker,
                "market": "CN",
                "symbol": symbol,
            }
            await repo.upsert_many([reordered_equal], "CN")
            await repo.upsert_many([dict(base)], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            assert not stored.get("_ca_versions")
            assert stored["amount"] == 0.5
            assert await list_revisions(
                "corporate_actions", "CN", natural_key=natural_key, limit=50
            ) == []
            rows = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END
            )
            assert [r["amount"] for r in rows] == [0.5]
            assert "_ca_versions" not in rows[0]
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_removing_optional_field_replaces_full_snapshot(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            corrected = _ca_record(symbol, marker, amount=0.5)
            corrected.pop("pay_date")
            corrected["updated_at"] = "2026-01-02T00:00:00+00:00"
            await repo.upsert_many([corrected], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            assert "pay_date" not in stored
            versions = stored["_ca_versions"]
            assert len(versions) == 1
            assert versions[0]["doc"]["pay_date"] == "2024-06-20"
            old_as_of = _until_day_before(versions[0]["until"])
            old_rows = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END, as_of=old_as_of
            )
            assert old_rows[0]["pay_date"] == "2024-06-20"
            current_rows = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END
            )
            assert "pay_date" not in current_rows[0]
            _, current_agg = await _aggregate(
                patrol_db, repo, "CN", _query(symbol)
            )
            assert "pay_date" not in current_agg[0]
            assert "_ca_versions" not in current_agg[0]
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_dollar_prefixed_strings_survive_restore(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        data_source = f"${marker}"
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            old = _ca_record(symbol, data_source, amount=0.5)
            old["components"] = [
                {
                    "report_period": "$$NOW",
                    "distribution": "$年度分红",
                    "announce_date": "2024-06-10",
                    "per_share": 0.5,
                }
            ]
            new = _ca_record(symbol, data_source, amount=0.75)
            new["components"] = [
                {
                    "report_period": "$reportPeriod",
                    "distribution": "$$ROOT",
                    "announce_date": "2024-06-10",
                    "per_share": 0.75,
                }
            ]
            await repo.upsert_many([old], "CN")
            await repo.upsert_many([new], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            old_as_of = _until_day_before(stored["_ca_versions"][0]["until"])
            _, rows = await _aggregate(
                patrol_db, repo, "CN", _query(symbol), as_of=old_as_of
            )
            assert rows[0]["data_source"] == data_source
            assert rows[0]["components"][0]["report_period"] == "$$NOW"
            assert rows[0]["components"][0]["distribution"] == "$年度分红"
            assert rows[0]["amount"] == 0.5
            assert "_ca_versions" not in rows[0]
            current = await repo.get_by_symbol_and_range(
                symbol, "CN", _RANGE_START, _RANGE_END
            )
            assert current[0]["data_source"] == data_source
            assert current[0]["components"][0]["distribution"] == "$$ROOT"
            assert current[0]["amount"] == 0.75
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_until_cutoff_second_precision_and_pipeline_contract(
        self, patrol_db
    ):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        until = datetime(2025, 3, 10, 6, 30, 45, tzinfo=timezone.utc)
        sample = _ca_record(symbol, marker, amount=0.75)
        sample["_ca_versions"] = [
            {"until": until, "doc": _old_doc(symbol, marker, 0.5)}
        ]
        try:
            await coll.insert_one(sample)
            query = _query(symbol)
            as_of = "2025-03-10T14:30:44"
            pipeline, rows = await _aggregate(
                patrol_db, repo, "CN", query, as_of=as_of
            )
            assert pipeline[0] == {"$match": query}
            visibility = mongo_as_of_filter(
                "corporate_actions", as_of, market="CN"
            )
            assert pipeline[-1] == {"$match": visibility}
            assert all(
                "$sort" not in stage and "$project" not in stage
                for stage in pipeline
            )
            assert [r["amount"] for r in rows] == [0.5]
            for case_as_of, expected in (
                ("2025-03-09", 0.5),
                ("2025-03-10T14:30:44", 0.5),
                ("2025-03-10T14:30:45", 0.75),
                ("2025-03-10", 0.75),
                ("2025-03-10T06:30:44Z", 0.5),
                ("2025-03-10T06:30:45Z", 0.75),
            ):
                _, got = await _aggregate(
                    patrol_db, repo, "CN", query, as_of=case_as_of
                )
                assert [r["amount"] for r in got] == [expected], case_as_of
                assert "_ca_versions" not in got[0]
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_reader_latest_projection_and_reads_hide_private(
        self, patrol_db, data_interface
    ):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.75)], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            old_as_of = _until_day_before(stored["_ca_versions"][0]["until"])
            latest_old = await data_interface.read_latest(
                "CN", "corporate_actions", symbol, as_of_date=old_as_of
            )
            assert latest_old["amount"] == 0.5
            assert "_ca_versions" not in latest_old and "_id" not in latest_old
            projected = await data_interface.read_latest(
                "CN", "corporate_actions", symbol,
                projection={"amount": 1, "ex_date": 1},
                as_of_date=old_as_of,
            )
            assert projected == {"amount": 0.5, "ex_date": "2024-06-20"}
            excluded = await data_interface.read_latest(
                "CN", "corporate_actions", symbol,
                projection={"data_source": 0}, as_of_date=old_as_of,
            )
            assert excluded["amount"] == 0.5
            assert "data_source" not in excluded
            assert "_ca_versions" not in excluded
            latest_now = await data_interface.read_latest(
                "CN", "corporate_actions", symbol
            )
            assert latest_now["amount"] == 0.75
            assert "_ca_versions" not in latest_now
            latest_projected_now = await data_interface.read_latest(
                "CN", "corporate_actions", symbol, projection={"amount": 1}
            )
            assert latest_projected_now == {"amount": 0.75}
            history = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol,
                start_date=_RANGE_START, end_date=_RANGE_END, as_of=old_as_of,
            )
            assert [r["amount"] for r in history["data"]] == [0.5]
            assert "_ca_versions" not in history["data"][0]
            normal = await data_interface.read(
                "CN", "corporate_actions", symbol=symbol,
                start_date=_RANGE_START, end_date=_RANGE_END,
            )
            assert [r["amount"] for r in normal["data"]] == [0.75]
            assert "_ca_versions" not in normal["data"][0]
        finally:
            await _cleanup_versions(patrol_db, [symbol])

    async def test_batch_reads_and_pipeline_hide_private_fields(
        self, patrol_db, data_interface
    ):
        repo = CorporateActionsRepo()
        first = _symbol()
        second = first
        while second == first:
            second = _symbol()
        symbols = [first, second]
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            for symbol in symbols:
                await repo.upsert_many(
                    [_ca_record(symbol, marker, amount=0.5)], "CN"
                )
                await repo.upsert_many(
                    [_ca_record(symbol, marker, amount=0.75)], "CN"
                )
            batch = await data_interface.read_batch(
                "CN", "corporate_actions", symbols
            )
            assert {r["symbol"]: r["amount"] for r in batch} == {
                s: 0.75 for s in symbols
            }
            assert all(
                "_ca_versions" not in r and "_id" not in r for r in batch
            )
            latest_batch = await data_interface.read_latest_batch(
                "CN", "corporate_actions", symbols
            )
            assert {s: latest_batch[s]["amount"] for s in symbols} == {
                s: 0.75 for s in symbols
            }
            assert all(
                "_ca_versions" not in doc for doc in latest_batch.values()
            )
            projected_batch = await data_interface.read_batch(
                "CN", "corporate_actions", symbols,
                projection={"symbol": 1, "amount": 1},
            )
            assert all(
                set(doc) == {"symbol", "amount"} for doc in projected_batch
            )
            untils = []
            for symbol in symbols:
                stored = await coll.find_one(
                    {"symbol": symbol}, {"_id": 0, "_ca_versions": 1}
                )
                untils.append(stored["_ca_versions"][0]["until"])
            as_of = min(_until_day_before(u) for u in untils)
            query = {
                "symbol": {"$in": symbols},
                "ex_date": {"$gte": _RANGE_START, "$lte": _RANGE_END},
            }
            _, rows = await _aggregate(
                patrol_db, repo, "CN", query, as_of=as_of
            )
            assert len(rows) == 2
            assert {r["amount"] for r in rows} == {0.5}
            assert all("_ca_versions" not in r for r in rows)
        finally:
            await _cleanup_versions(patrol_db, symbols)

    async def test_upsert_rejects_caller_supplied_versions(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol, other = _symbol(), _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            injected = _ca_record(symbol, marker, amount=0.75)
            injected["_ca_versions"] = [
                {
                    "until": datetime(2025, 1, 1, tzinfo=timezone.utc),
                    "doc": _old_doc(symbol, marker, 0.1),
                }
            ]
            with pytest.raises(ValueError):
                await repo.upsert_many([injected], "CN")
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            assert stored["amount"] == 0.5
            assert not stored.get("_ca_versions")
            bad = _ca_record(other, marker, amount=0.9)
            bad["_ca_versions"] = []
            with pytest.raises(ValueError):
                await repo.upsert_many([bad], "CN")
            assert await coll.count_documents({"symbol": other}) == 0
        finally:
            await _cleanup_versions(patrol_db, [symbol, other])

    async def test_audit_compatible_with_versioned_writes(self, patrol_db):
        repo = CorporateActionsRepo()
        symbol = _symbol()
        marker = _marker()
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        natural_key = {
            "symbol": symbol,
            "ex_date": "2024-06-20",
            "action_type": "cash_dividend",
        }
        try:
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.5)], "CN")
            equal = _ca_record(
                symbol, marker, amount=0.5,
                updated_at="2026-01-02T00:00:00+00:00",
            )
            await repo.upsert_many([equal], "CN")
            assert await list_revisions(
                "corporate_actions", "CN", natural_key=natural_key, limit=50
            ) == []
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.6)], "CN")
            await repo.upsert_many([_ca_record(symbol, marker, amount=0.9)], "CN")
            rows = await list_revisions(
                "corporate_actions", "CN", natural_key=natural_key, limit=50
            )
            by_field = {}
            for row in rows:
                by_field.setdefault(row["field"], []).append(row)
            assert set(by_field) == {"amount", "components"}
            assert {
                (r["old_value"], r["new_value"]) for r in by_field["amount"]
            } == {(0.5, 0.6), (0.6, 0.9)}
            assert {
                (
                    r["old_value"][0]["per_share"],
                    r["new_value"][0]["per_share"],
                )
                for r in by_field["components"]
            } == {(0.5, 0.6), (0.6, 0.9)}
            assert all(
                r["field"] not in {"updated_at", "_id", "_ca_versions"}
                for r in rows
            )
            stored = await coll.find_one({"symbol": symbol}, {"_id": 0})
            assert [v["doc"]["amount"] for v in stored["_ca_versions"]] == [
                0.5,
                0.6,
            ]
        finally:
            await _cleanup_versions(patrol_db, [symbol])
