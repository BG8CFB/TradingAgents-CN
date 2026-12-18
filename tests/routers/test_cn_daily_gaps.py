"""A 股日线缺口检查路由回归（真实 MongoDB + 真实管理员 JWT 鉴权，无 mock）。"""

import uuid

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.requires_db

from app.routers.cn.sync import router as cn_sync_router
from app.utils.passwords import hash_password
from app.utils.time_utils import now_utc

TRADE_CALENDAR = "trade_calendar"
DAILY_QUOTES = "stock_daily_quotes"
EXCHANGE = "SSE"


def _symbol() -> str:
    return f"9{uuid.uuid4().int % 100000:05d}"


def _calendar_doc(day: str, is_open: bool) -> dict:
    return {"exchange": EXCHANGE, "cal_date": day, "is_open": is_open}


async def _drop_calendar(db, ids):
    if ids:
        await db[TRADE_CALENDAR].delete_many({"_id": {"$in": list(ids)}})


@pytest.fixture
async def gaps_env(real_mongo_db):
    """真实库管理员用户 + 真实 JWT，请求走完整 require_admin 鉴权路径。"""
    from app.services.auth_service import AuthService
    from app.services.user_service import user_service

    db = real_mongo_db
    username = f"daily_gaps_admin_{uuid.uuid4().hex[:8]}"
    user_id = f"{uuid.uuid4().hex[:24]}"
    original_user_db = user_service.db
    await db.users.insert_one({
        "_id": user_id,  # 24 位十六进制，与 Mongo ObjectId 形态一致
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
        app.include_router(cn_sync_router)
        yield {
            "db": db,
            "user_id": user_id,
            "app": app,
            "headers": {"Authorization": f"Bearer {token}"},
        }
    finally:
        user_service.set_database(original_user_db)
        await db.users.delete_one({"_id": user_id})


async def _post(client, env, symbol: str, payload: dict):
    return await client.post(
        f"/api/cn/data/daily-gaps/{symbol}",
        json=payload,
        headers=env["headers"],
    )


async def test_daily_gaps_requires_admin(gaps_env):
    """验证登录前、降为普通用户后，均不能启动补采。"""
    await gaps_env["db"].users.update_one(
        {"_id": gaps_env["user_id"]}, {"$set": {"is_admin": False}}
    )
    payload = {"start_date": "1975-09-01", "end_date": "1975-09-02", "repair": True}
    async with AsyncClient(
        transport=ASGITransport(app=gaps_env["app"]), base_url="http://test"
    ) as client:
        anonymous = await client.post("/api/cn/data/daily-gaps/900001", json=payload)
        denied = await _post(client, gaps_env, "900001", payload)
    assert anonymous.status_code == 401
    assert denied.status_code == 403


async def test_admin_check_defaults_to_no_repair(gaps_env):
    """管理员检查默认只报告缺口，不触发上游补采。"""
    db = gaps_env["db"]
    symbol = _symbol()
    cal_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many([
                _calendar_doc("1975-09-01", True),
                _calendar_doc("1975-09-02", True),
            ])
        ).inserted_ids

        async with AsyncClient(
            transport=ASGITransport(app=gaps_env["app"]), base_url="http://test"
        ) as client:
            resp = await _post(
                client,
                gaps_env,
                symbol,
                {"start_date": "1975-09-01", "end_date": "1975-09-02"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        data = body["data"]
        assert data["status"] == "gaps"
        assert data["missing_dates"] == ["1975-09-01", "1975-09-02"]
        assert data["inserted"] == 0
        assert data["data_source"] is None
    finally:
        await _drop_calendar(db, cal_ids)


async def test_unknown_calendar_blocks_repair(gaps_env):
    """日历存在未知日期时，即使 repair=true 也不得补采或写行情。"""
    db = gaps_env["db"]
    symbol = _symbol()
    cal_ids = []
    try:
        cal_ids = (
            await db[TRADE_CALENDAR].insert_many([
                _calendar_doc("1975-10-01", True),
            ])
        ).inserted_ids

        async with AsyncClient(
            transport=ASGITransport(app=gaps_env["app"]), base_url="http://test"
        ) as client:
            resp = await _post(
                client,
                gaps_env,
                symbol,
                {
                    "start_date": "1975-10-01",
                    "end_date": "1975-10-02",
                    "repair": True,
                },
            )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == "calendar_incomplete"
        assert data["open_days"] == 1
        assert data["missing_dates"] == ["1975-10-01"]
        assert data["unknown_dates"] == ["1975-10-02"]
        assert data["inserted"] == 0
        assert data["data_source"] is None
        assert await db[DAILY_QUOTES].count_documents(
            {"symbol": symbol, "trade_date": "1975-10-01"}
        ) == 0
    finally:
        await _drop_calendar(db, cal_ids)


@pytest.mark.parametrize(
    "symbol,payload",
    [
        (
            "12345",
            {"start_date": "1975-09-01", "end_date": "1975-09-02"},
        ),
        (
            "900001",
            {"start_date": "1975-9-1", "end_date": "1975-09-02"},
        ),
        (
            "900001",
            {"start_date": "1975-09-01", "end_date": "1975-09-02", "repair": 1},
        ),
        (
            "900001",
            {"start_date": "1975-09-01", "end_date": "1975-09-02", "repair": "false"},
        ),
    ],
)
async def test_invalid_code_date_and_non_strict_repair_return_422(
    gaps_env, symbol, payload
):
    async with AsyncClient(
        transport=ASGITransport(app=gaps_env["app"]), base_url="http://test"
    ) as client:
        resp = await _post(client, gaps_env, symbol, payload)

    assert resp.status_code == 422
