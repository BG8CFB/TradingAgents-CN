"""CN 公司行动抽样/刷新/状态路由与字典翻页去重（真实 MongoDB + 真实 JWT，无 mock）。"""

import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.requires_db

from app.routers.cn.data import router as cn_data_router
from app.routers.cn.sync import RefreshRequest, _refresh_timeout, router as cn_sync_router
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

ACTIONS = "stock_corporate_actions"
BASIC_INFO = "stock_basic_info"
SYMBOL = "600519"


def _action(
    symbol: str,
    ex_date: str,
    announce_date,
    *,
    action_type: str = "cash_dividend",
    market: str = "CN",
    amount: float = 2.5,
) -> dict:
    doc = {
        "symbol": symbol,
        "market": market,
        "ex_date": ex_date,
        "announce_date": announce_date,
        "action_type": action_type,
        "data_source": "tushare",
        "updated_at": now_utc(),
    }
    if action_type == "cash_dividend":
        doc["amount"] = amount
        doc["currency"] = "CNY"
    else:
        doc["ratio_from"] = 1.0
        doc["ratio_to"] = 1.1
    return doc


@pytest.fixture
async def cn_env(patrol_db):
    """真实隔离 Mongo 库 + 真实管理员用户与 JWT，路由走完整鉴权路径。"""
    from app.services.auth_service import AuthService
    from app.services.user_service import user_service

    db = patrol_db
    username = f"cn_actions_admin_{uuid.uuid4().hex[:8]}"
    user_id = f"{uuid.uuid4().hex[:24]}"
    original_user_db = user_service.db
    await db.users.insert_one({
        "_id": user_id,
        "username": username,
        "email": f"{username}@test.com",
        "hashed_password": hash_password(uuid.uuid4().hex),
        "is_admin": True,
        "is_active": True,
        "created_at": now_utc(),
        "preferences": {},
    })
    try:
        user_service.set_database(db)
        token = AuthService.create_access_token(sub=username)
        app = FastAPI()
        app.include_router(cn_data_router)
        app.include_router(cn_sync_router)
        yield {
            "db": db,
            "user_id": user_id,
            "app": app,
            "headers": {"Authorization": f"Bearer {token}"},
        }
    finally:
        user_service.set_database(original_user_db)


@pytest.mark.parametrize(
    ("start", "expected"),
    [(None, ["2024-06-20", "2023-06-20"]), ("2024-01-01", ["2024-06-20"])],
)
async def test_get_corporate_actions_as_of_excludes_late_or_invalid(cn_env, start, expected):
    """as_of 要求 ex_date 与公告日均合法且不晚于截止；缺失/非法/更晚记录不可见。"""
    db = cn_env["db"]
    await db[ACTIONS].insert_many([
        _action(SYMBOL, "2024-06-20", "2024-06-12"),
        _action(SYMBOL, "2024-07-05", "2024-06-25"),
        _action(SYMBOL, "2024-06-10", "2024-07-02"),
        _action(SYMBOL, "2024-06-11", "2024-02-30"),
        _action(SYMBOL, "2024-06-12", None),
        _action(SYMBOL, "2023-06-20", "2023-06-12"),
    ])
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        resp = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params={
                "domain": "corporate_actions", "as_of": "2024-06-30",
                **({"start_date": start} if start else {}),
            },
            headers=cn_env["headers"],
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    payload = body["data"]["corporate_actions"]
    assert payload["total"] == len(expected)
    assert [item["ex_date"] for item in payload["items"]] == expected
    assert payload["as_of"] == "2024-06-30"
    assert payload["data_cutoff"] == "2024-06-20"
    assert payload["freshness"] in ("fresh", "stale", "unknown")


async def test_get_corporate_actions_range_and_as_of_cap(cn_env):
    """起止日筛选除权区间；as_of 存在时超过截止的止日不得扩大可见范围。"""
    db = cn_env["db"]
    await db[ACTIONS].insert_many([
        _action(SYMBOL, "2024-06-20", "2024-06-12"),
        _action(SYMBOL, "2024-07-05", "2024-06-25"),
    ])
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        capped = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params={
                "domain": "corporate_actions",
                "start_date": "2024-06-01",
                "end_date": "2024-12-31",
                "as_of": "2024-06-30",
            },
            headers=cn_env["headers"],
        )
        ranged = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params={
                "domain": "corporate_actions",
                "start_date": "2024-06-01",
                "end_date": "2024-06-30",
            },
            headers=cn_env["headers"],
        )
    assert capped.status_code == 200
    capped_payload = capped.json()["data"]["corporate_actions"]
    assert capped_payload["total"] == 1
    assert [item["ex_date"] for item in capped_payload["items"]] == ["2024-06-20"]
    assert ranged.status_code == 200
    ranged_payload = ranged.json()["data"]["corporate_actions"]
    assert ranged_payload["total"] == 1
    assert [item["ex_date"] for item in ranged_payload["items"]] == ["2024-06-20"]


@pytest.mark.parametrize(
    "params",
    [
        {"domain": "corporate_actions", "as_of": "2024-02-30"},
        {"domain": "corporate_actions", "as_of": "2024/06/30"},
        {"domain": "corporate_actions", "as_of": "20240630"},
        {"domain": "corporate_actions", "as_of": "2024-06-30T00:00:00"},
        {"domain": "corporate_actions", "as_of": "not-a-date"},
        {"domain": "corporate_actions", "start_date": "2024-6-1"},
        {"domain": "corporate_actions", "start_date": "2024-06-30", "end_date": "2024-06-01"},
        {"domain": "corporate_actions", "start_date": "2024-06-01", "as_of": "2024-05-31"},
    ],
)
async def test_get_rejects_invalid_or_reversed_dates(cn_env, params):
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        resp = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params=params,
            headers=cn_env["headers"],
        )
    assert resp.status_code == 422


async def test_basic_info_single_dict_not_repeated_on_later_pages(cn_env):
    """单条字典记录只出现在第 1 页，后续页为空而不是重复同一条。"""
    await cn_env["db"][BASIC_INFO].insert_one({
        "symbol": SYMBOL,
        "market": "CN",
        "name": "贵州茅台",
        "updated_at": now_utc(),
    })
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        first = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params={"domain": "basic_info", "page": 1, "page_size": 20},
            headers=cn_env["headers"],
        )
        second = await client.get(
            f"/api/cn/data/stock/{SYMBOL}",
            params={"domain": "basic_info", "page": 2, "page_size": 20},
            headers=cn_env["headers"],
        )
    assert first.status_code == 200
    assert second.status_code == 200
    page1 = first.json()["data"]["basic_info"]
    page2 = second.json()["data"]["basic_info"]
    assert page1["total"] == 1 and len(page1["items"]) == 1
    assert page2["total"] == 1 and page2["items"] == []


async def test_auth_admin_guard_unchanged(cn_env):
    """未登录 401；普通用户刷新 403；GET 仍要求登录。"""
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        anon_get = await client.get(
            f"/api/cn/data/stock/{SYMBOL}", params={"domain": "corporate_actions"}
        )
        anon_refresh = await client.post(
            f"/api/cn/data/refresh/{SYMBOL}", json={"domains": ["corporate_actions"]}
        )
        await cn_env["db"].users.update_one(
            {"_id": cn_env["user_id"]}, {"$set": {"is_admin": False}}
        )
        denied_refresh = await client.post(
            f"/api/cn/data/refresh/{SYMBOL}",
            json={"domains": ["corporate_actions"]},
            headers=cn_env["headers"],
        )
    assert anon_get.status_code == 401
    assert anon_refresh.status_code == 401
    assert denied_refresh.status_code == 403


async def test_refresh_request_validation_and_timeout_rule(cn_env):
    """仅 domains 恰为 ['corporate_actions'] 用 90 秒；非法 as_of/history_days 返回 422。"""
    assert _refresh_timeout(["corporate_actions"]) == 90
    assert _refresh_timeout(["corporate_actions", "daily_quotes"]) == 30
    assert _refresh_timeout(["daily_quotes"]) == 30
    assert _refresh_timeout(None) == 30
    assert _refresh_timeout([]) == 30
    assert RefreshRequest(as_of="2024-06-30").as_of == "2024-06-30"

    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        bad_as_of = await client.post(
            f"/api/cn/data/refresh/{SYMBOL}",
            json={
                "domains": ["corporate_actions"],
                "force": True,
                "history_days": 365,
                "as_of": "2024-02-30",
            },
            headers=cn_env["headers"],
        )
        bad_history = await client.post(
            f"/api/cn/data/refresh/{SYMBOL}",
            json={"domains": ["corporate_actions"], "history_days": 0},
            headers=cn_env["headers"],
        )
    assert bad_as_of.status_code == 422
    assert bad_history.status_code == 422


async def test_refresh_status_includes_corporate_actions(cn_env):
    async with AsyncClient(
        transport=ASGITransport(app=cn_env["app"]), base_url="http://test"
    ) as client:
        resp = await client.get(
            f"/api/cn/data/refresh/{SYMBOL}/status", headers=cn_env["headers"]
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert "corporate_actions" in body["data"]["domains"]
