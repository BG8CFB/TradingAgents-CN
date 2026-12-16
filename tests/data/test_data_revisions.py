"""数据更正审计（data_revisions）：纯函数差异比对 + 真实仓储 upsert 留痕（无 mock）。"""

import pytest

from app.data.storage.mongo.revisions import diff_records, list_revisions

pytestmark = pytest.mark.requires_db


def test_diff_records_detects_field_changes_and_ignores_insert_and_updated_at():
    old_docs = [{"symbol": "000001", "trade_date": "2026-01-05", "close": 10.0, "updated_at": "a"}]
    records = [
        {"symbol": "000001", "trade_date": "2026-01-05", "close": 10.5, "updated_at": "b", "data_source": "akshare"},
        {"symbol": "000002", "trade_date": "2026-01-05", "close": 20.0},  # 新文档不记审计
    ]
    rows = diff_records(
        old_docs=old_docs,
        records=records,
        key_fields=["symbol", "trade_date"],
        domain="daily_quotes",
        market="CN",
        changed_at="2026-01-06T00:00:00+00:00",
    )
    fields = {r["field"] for r in rows}
    assert "close" in fields
    assert "updated_at" not in fields
    close_row = next(r for r in rows if r["field"] == "close")
    assert close_row["old_value"] == 10.0 and close_row["new_value"] == 10.5
    assert close_row["natural_key"] == {"symbol": "000001", "trade_date": "2026-01-05"}
    assert all(r["natural_key"]["symbol"] != "000002" for r in rows)
    assert all(r["changed_at"] == "2026-01-06T00:00:00+00:00" for r in rows)


def test_diff_records_nan_equivalent_and_unchanged_no_rows():
    old_docs = [{"symbol": "000001", "trade_date": "2026-01-05", "pe": float("nan"), "name": "A"}]
    records = [{"symbol": "000001", "trade_date": "2026-01-05", "pe": float("nan"), "name": "A"}]
    assert diff_records(
        old_docs=old_docs, records=records, key_fields=["symbol", "trade_date"],
        domain="daily_quotes", market="CN",
    ) == []


async def test_upsert_logs_revision_on_overwrite(real_mongo_db):
    from app.data.storage.mongo.repositories.daily_quotes_repo import DailyQuotesRepo

    repo = DailyQuotesRepo()
    symbol, trade_date = "000999", "2099-01-01"
    base = {"symbol": symbol, "trade_date": trade_date, "period": "daily", "market": "CN", "data_source": "tushare"}
    try:
        await repo.upsert_many([{**base, "close": 10.0, "volume": 1000}], "CN")
        await repo.upsert_many([{**base, "close": 11.0, "volume": 1000}], "CN")

        revs = await list_revisions("daily_quotes", "CN", natural_key={"symbol": symbol, "trade_date": trade_date})
        close_revs = [r for r in revs if r["field"] == "close"]
        assert len(close_revs) == 1
        assert close_revs[0]["old_value"] == 10.0
        assert close_revs[0]["new_value"] == 11.0
        assert close_revs[0]["collection"] == "stock_daily_quotes"
        assert not any(r["field"] == "volume" for r in revs)
    finally:
        await real_mongo_db["stock_daily_quotes"].delete_many({"symbol": symbol, "trade_date": trade_date})
        await real_mongo_db["data_revisions"].delete_many({"natural_key.symbol": symbol})
