"""应用记录领域仓储测试 — 真实 MongoDB 写入/读取/仅清理自建样本。

覆盖 DataInterface 公开的五个应用记录领域对象、服务经 DataInterface 读写、
实例重置后仍从同一集合回读，以及原有归属过滤与配额口径。
"""

import asyncio
from datetime import timedelta

import pytest

pytestmark = pytest.mark.requires_db

from app.data.core.interface import ChatRepo, DataInterface
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.services.chat import ChatService
from app.services.chat import conversation_runner as runner
from app.services.screening import run_service
from app.services.screening.insight_service import ScreeningInsightService
from app.services.screening.strategy_service import (
    StrategyNotFoundError,
    StrategyService,
)
from app.utils.timezone import now_tz


async def test_interface_exposes_stateless_application_repositories(real_mongo_db):
    """五个应用记录领域对象公开在 DataInterface，重置后重建且类型不变。"""
    di = DataInterface.get_instance()
    names = (
        "chat",
        "screening_runs",
        "screening_insights",
        "screening_recommendations",
        "screening_templates",
    )
    expected_types = [
        "ChatRepo",
        "ScreeningRunsRepo",
        "ScreeningInsightsRepo",
        "ScreeningRecommendationsRepo",
        "ScreeningStrategyTemplatesRepo",
    ]
    assert [type(getattr(di, name)).__name__ for name in names] == expected_types
    assert isinstance(di.chat, ChatRepo)
    first = [getattr(di, name) for name in names]

    DataInterface.reset_instance()
    di2 = DataInterface.get_instance()
    assert di2 is not di
    assert [type(getattr(di2, name)).__name__ for name in names] == expected_types
    assert all(a is not b for a, b in zip(first, (getattr(di2, name) for name in names)))


async def test_chat_service_and_interface_readback_after_reset(real_mongo_db):
    """会话、消息、审计经服务落库，领域对象可读，重置后仍可回读且归属过滤保留。"""
    user = "test_apprepo_chat_user"
    other = "test_apprepo_chat_other"
    db = get_motor_db()

    async def cleanup():
        await db["chat_messages"].delete_many({"user_id": {"$in": [user, other]}})
        await db["chat_sessions"].delete_many({"user_id": {"$in": [user, other]}})
        await db["chat_usage_audit"].delete_many({"user_id": {"$in": [user, other]}})

    await cleanup()
    try:
        svc = ChatService()
        created = await svc.create_session(user)
        sid = created["session_id"]
        await svc.append_message(sid, user, "user", "问题一")
        await asyncio.sleep(0.01)
        await svc.append_message(
            sid, user, "assistant", "回答一", run_meta={"turns": 1}
        )
        await svc.touch_session(sid, title="首条问题", preview="回答一")
        await svc.record_audit(
            user, sid, status="done", question_digest="问题一", tokens_used=7
        )

        di = DataInterface.get_instance()
        sessions, total = await di.chat.list_sessions(user)
        assert total == 1 and sessions[0]["session_id"] == sid
        assert await di.chat.count_today_done(user, now_tz().strftime("%Y-%m-%d")) == 1
        history = await runner._build_history(sid)
        assert [m.content for m in history] == ["问题一", "回答一"]

        DataInterface.reset_instance()
        svc2 = ChatService()
        items, total_after = await svc2.list_sessions(user)
        assert total_after == 1 and items[0]["session_id"] == sid
        assert await svc2.get_session(sid, other) is None
        session = await svc2.get_session(sid, user)
        assert session["title"] == "首条问题"[:20]
        assert session["message_count"] == 2
        assert [m["content"] for m in await svc2.list_messages(sid)] == [
            "问题一",
            "回答一",
        ]
    finally:
        await cleanup()


async def test_screening_run_service_and_interface_readback_after_reset(real_mongo_db):
    """筛选运行记录落库后，领域对象与导出可读；重置后仍可回读并保留用户过滤。"""
    user = "test_apprepo_runs_user"
    other = "test_apprepo_runs_other"
    db = get_motor_db()
    coll = db[get_collection_name("screening_runs", "CN")]

    async def cleanup():
        await coll.delete_many({"user_id": {"$in": [user, other]}})

    await cleanup()
    try:
        run_id = await run_service.persist_run(
            user_id=user,
            kind="custom",
            total=2,
            items=[
                {"symbol": "TESTS001", "score": 1.5},
                {"symbol": "TESTS002", "score": 2.5},
            ],
        )
        di = DataInterface.get_instance()
        found = await di.screening_runs.get_run(run_id, user_id=user)
        assert found is not None and found["run_id"] == run_id and found["total"] == 2
        listed = await di.screening_runs.list_runs(user, skip=0, limit=10)
        assert listed["total"] == 1
        assert listed["items"][0]["run_id"] == run_id
        assert "items" not in listed["items"][0]
        assert await run_service.get_run(run_id, other) is None
        exported = await run_service.export_run(run_id, user, fmt="json")
        assert exported["items"][0]["symbol"] == "TESTS001"
        csv_doc = await run_service.export_run(run_id, user, fmt="csv")
        assert "TESTS001" in csv_doc["csv"]
        assert csv_doc["filename"] == f"screening_{run_id}.csv"

        DataInterface.reset_instance()
        after = await run_service.get_run(run_id, user)
        assert after is not None and after["total"] == 2
        listed_after = await run_service.list_runs(user)
        assert listed_after["total"] == 1
    finally:
        await cleanup()


async def test_screening_insight_service_via_interface_and_reset(real_mongo_db):
    """洞察审计经领域对象读写，配额口径保留；服务失败审计落库且重置后可读。"""
    user = "test_apprepo_insights_user"
    fail_user = "test_apprepo_insights_fail_user"
    db = get_motor_db()
    coll = db[get_collection_name("screening_insights", "CN")]

    async def cleanup():
        await coll.delete_many({"user_id": {"$in": [user, fail_user]}})

    await cleanup()
    try:
        di = DataInterface.get_instance()
        today = now_tz().strftime("%Y-%m-%d")
        yesterday = (now_tz() - timedelta(days=1)).strftime("%Y-%m-%d")
        base = {
            "user_id": user,
            "trigger": "manual",
            "symbols": ["TESTS001"],
            "insights": {},
            "trade_date": None,
        }
        await di.screening_insights.insert_one(
            {**base, "created_at": f"{today}T09:00:00+08:00", "status": "done"}
        )
        await di.screening_insights.insert_one(
            {
                **base,
                "created_at": f"{today}T10:00:00+08:00",
                "status": "failed",
                "error": "x",
            }
        )
        await di.screening_insights.insert_one(
            {**base, "created_at": f"{yesterday}T09:00:00+08:00", "status": "done"}
        )
        assert await di.screening_insights.count_today_done(user, today) == 1

        svc = ScreeningInsightService()
        settings = await svc.get_settings()
        expected = max(0, settings["manual_daily_limit"] - 1)
        assert await svc.quota_remaining(user) == expected

        DataInterface.reset_instance()
        di2 = DataInterface.get_instance()
        assert await di2.screening_insights.count_today_done(user, today) == 1

        with pytest.raises(ValueError):
            await svc.generate_manual(["TSTAPPNOSUCH"], user_id=fail_user)
        assert await di2.screening_insights.count_today_done(fail_user, today) == 0
        failed = await coll.find_one(
            {"user_id": fail_user, "status": "failed", "symbols": "TSTAPPNOSUCH"}
        )
        assert failed is not None
    finally:
        await cleanup()


async def test_strategy_service_and_interface_readback_after_reset(real_mongo_db):
    """策略模板与每日推荐经领域对象和服务互通，重置后仍可回读并保留过滤。"""
    user = "test_apprepo_strategy_user"
    slug = "testapprepo_strategy_tpl"
    strategy_id = "testapprepo_daily_strategy"
    missing_id = "testapprepo_missing_strategy"
    db = get_motor_db()
    tpl_coll = db[get_collection_name("screening_strategy_templates", "CN")]
    rec_coll = db[get_collection_name("screening_recommendations", "CN")]

    async def cleanup():
        await tpl_coll.delete_many({"$or": [{"slug": slug}, {"created_by": user}]})
        await rec_coll.delete_many(
            {"strategy_id": {"$in": [strategy_id, missing_id]}}
        )

    await cleanup()
    try:
        svc = StrategyService()
        created = await svc.create_custom_strategy(
            {
                "slug": slug,
                "name": "接口测试策略",
                "style": "balanced",
                "top_n": 5,
            },
            user,
        )
        template_id = created["id"]
        assert created["slug"] == slug and created["is_custom"] is True
        di = DataInterface.get_instance()
        assert (await di.screening_templates.get_by_slug(slug))["id"] == template_id
        assert any(
            t["id"] == template_id for t in await svc.list_custom_strategies()
        )
        updated = await svc.update_custom_strategy(slug, {"name": "更新策略"})
        assert updated["name"] == "更新策略"

        await di.screening_recommendations.upsert_daily(
            {
                "strategy_id": strategy_id,
                "trade_date": "2026-12-19",
                "strategy_name": "接口测试策略",
                "style": "balanced",
                "total": 1,
                "items": [{"symbol": "TESTS001", "score": 88.0, "name": "甲"}],
                "insight_status": "none",
                "generated_at": now_tz().isoformat(),
                "data_source": "computed",
            },
            market="CN",
        )

        daily = await svc.get_daily(strategy_id)
        assert daily["trade_date"] == "2026-12-19"
        assert daily["strategies"][0]["items"][0]["symbol"] == "TESTS001"
        assert (await svc.get_daily(missing_id))["strategies"] == []

        DataInterface.reset_instance()
        di2 = DataInterface.get_instance()
        stored = await di2.screening_templates.get_by_id_or_slug(slug)
        assert stored is not None and stored["name"] == "更新策略"
        daily_after = await StrategyService().get_daily(strategy_id)
        assert daily_after["trade_date"] == "2026-12-19"
        await StrategyService().delete_custom_strategy(slug)
        with pytest.raises(StrategyNotFoundError):
            await StrategyService().get_custom_strategy(slug)
        assert await di2.screening_templates.get_by_id_or_slug(slug) is None
    finally:
        await cleanup()
