"""真实设置 API、运行缓存、Worker 和批量任务的配置契约。"""

import asyncio
from uuid import uuid4

import pytest
from bson import ObjectId

from app.models.analysis import AnalysisParameters, BatchAnalysisRequest, SingleAnalysisRequest
from app.models.config import LLMConfig, SystemConfig
from app.services.analysis import AnalysisService
from app.services.chat.chat_service import ChatService
from app.services.config_provider import provider
from app.services.config_service import config_service
from app.services.queue import BATCH_TASKS_PREFIX, READY_LIST, TASK_PREFIX
from app.services.screening.insight_service import ScreeningInsightService
from app.worker.analysis_worker import AnalysisWorker
from tests.utils.environment import env_vars

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def configured_db(threaded_mongo_db):
    """在独立 MongoDB 中保留旧版嵌套设置，退出时失效进程级缓存。"""
    provider.invalidate()
    settings = {
        "config": {"config": {"analyst_model": "qwen-plus", "debate_model": "qwen-max"}},
        "debate_model": "deepseek-reasoner",
        "app_timezone": "UTC",
        "enable_monitoring": True,
        "log_level": "WARNING",
        "max_concurrent_tasks_per_user": 2,
        "max_concurrent_tasks": 9,
        "default_analysis_timeout": 720,
        "worker_heartbeat_interval_seconds": 17,
        "queue_poll_interval_seconds": 0.75,
        "queue_cleanup_interval_seconds": 88,
        "ta_use_app_cache": True,
        "future_setting": "preserved",
    }
    env = {key.upper(): None for key in settings if key != "config"}
    env.update({
        "ANALYST_MODEL": None, "ENABLE_MONITORING": "false", "QUEUE_POLL_INTERVAL_SECONDS": "1.25",
        "DEFAULT_USER_CONCURRENT_LIMIT": None, "GLOBAL_CONCURRENT_LIMIT": None, "QUEUE_VISIBILITY_TIMEOUT": None,
    })
    try:
        with env_vars(env):
            assert await config_service.save_system_config(
                SystemConfig(
                    config_name="runtime", config_type="system", system_settings=settings,
                    llm_configs=[
                        LLMConfig(model_name="qwen-plus", suitable_roles=["analyst"]),
                        LLMConfig(model_name="deepseek-reasoner", suitable_roles=["debate"]),
                        LLMConfig(model_name="qwen-turbo", suitable_roles=["analyst"], priority=10),
                        LLMConfig(model_name="qwen-max", suitable_roles=["debate"], priority=10),
                    ],
                )
            )
            yield threaded_mongo_db
    finally:
        provider.invalidate()


async def test_settings_api_keeps_envelope_and_invalidates_runtime_values(configured_db, admin_client):
    response = await admin_client.get("/api/config/settings")
    assert response.status_code == 200
    first = response.json()
    assert set(first) == {"config", "version", "cached_at"} and first["cached_at"]
    assert first["config"]["enable_monitoring"] is False
    assert first["config"]["analyst_model"] == "qwen-plus"
    assert first["config"]["debate_model"] == "deepseek-reasoner"
    assert "config" not in first["config"]
    runtime = await provider.get_runtime_settings()
    assert runtime == first["config"]
    runtime["app_timezone"] = "modified"
    assert await provider.get_effective_system_settings() == first
    meta = await admin_client.get("/api/config/settings/meta")
    assert meta.status_code == 200
    items = {item["key"]: item for item in meta.json()["data"]["items"]}
    assert items["enable_monitoring"]["source"] == "environment"
    assert not items["enable_monitoring"]["editable"] and items["enable_monitoring"]["has_value"]
    assert items["log_level"]["editable"]

    saved = await admin_client.put("/api/config/settings", json={"log_level": "ERROR"})
    assert saved.status_code == 200
    effective = await provider.get_runtime_settings()
    assert effective["log_level"] == "ERROR" and effective["app_timezone"] == "UTC"
    assert effective["enable_monitoring"] is False
    latest = (await admin_client.get("/api/config/settings")).json()
    assert latest["config"] == effective and latest["version"] > first["version"]
    stored = (await configured_db.system_configs.find_one({"is_active": True}))["system_settings"]
    assert stored["ta_use_app_cache"] is True and stored["future_setting"] == "preserved"
    assert stored["enable_monitoring"] is True and "version" not in stored and "cached_at" not in stored


async def test_worker_applies_queue_and_interval_settings_without_starting_loops(configured_db, real_app_redis):
    worker = AnalysisWorker()
    await worker._configure_queue()
    assert worker.queue_service.user_concurrent_limit == 2
    assert worker.queue_service.global_concurrent_limit == 9
    assert worker.queue_service.visibility_timeout == 720
    assert worker.heartbeat_interval == 17
    assert worker.poll_interval == 1.25
    assert worker.cleanup_interval == 88


async def test_environment_only_settings_are_locked_without_copying_them_into_old_configs(configured_db, admin_client):
    """旧库未出现的业务键也可由环境管理，不能把整个进程环境暴露给设置接口。"""
    with env_vars({
        "CHAT_ENABLED": "false", "CHAT_DAILY_LIMIT": "7", "SCREENING_DAILY_INSIGHT_ENABLED": "off",
        "RUNTIME_UNRELATED_FLAG": "unrelated", "FUTURE_SETTING": "environment-only",
    }):
        response = await admin_client.get("/api/config/settings")
        assert response.status_code == 200
        config = response.json()["config"]
        assert config["chat_enabled"] is False and config["screening_daily_insight_enabled"] is False
        assert "runtime_unrelated_flag" not in config and "RUNTIME_UNRELATED_FLAG" not in config
        assert config["future_setting"] == "preserved"
        assert (await ChatService().get_settings())["daily_limit"] == 7
        meta = await admin_client.get("/api/config/settings/meta")
        assert meta.status_code == 200
        items = {item["key"]: item for item in meta.json()["data"]["items"]}
        for key in ("chat_enabled", "chat_daily_limit", "screening_daily_insight_enabled"):
            assert not items[key]["editable"] and items[key]["source"] == "environment"
        assert (await admin_client.put("/api/config/settings", json={"chat_system_prompt": "简洁回答"})).status_code == 200
        stored = (await configured_db.system_configs.find_one({"is_active": True}))["system_settings"]
        assert stored["chat_system_prompt"] == "简洁回答"
        assert not {"chat_enabled", "chat_daily_limit", "screening_daily_insight_enabled"} & stored.keys()


async def test_invalid_worker_interval_does_not_break_other_settings(configured_db, real_app_redis):
    worker = AnalysisWorker()
    original = worker.poll_interval
    with env_vars({"QUEUE_POLL_INTERVAL_SECONDS": "nan"}):
        await worker._configure_queue()
    assert worker.poll_interval == original
    assert worker.heartbeat_interval == 17 and worker.cleanup_interval == 88


async def test_assistant_switches_follow_environment_and_read_fresh_database_settings(configured_db):
    """开关须在下次读取时反映变化，检查配置不调用模型或调度器。"""
    chat, insight = ChatService(), ScreeningInsightService()
    switches = {"chat_enabled": True, "chat_enable_mcp": True, "screening_daily_insight_enabled": True}
    assert await config_service.update_system_settings({**switches, "chat_daily_limit": 0})
    with env_vars({key.upper(): "false" for key in switches}):
        settings = await chat.get_settings()
        assert settings["enabled"] is False and settings["enable_mcp"] is False
        assert settings["daily_limit"] == 0
        assert (await insight.get_settings())["daily_enabled"] is False
    with env_vars({key.upper(): None for key in switches}):
        assert (await chat.get_settings())["enabled"] is True
        assert (await insight.get_settings())["daily_enabled"] is True
        assert await config_service.update_system_settings({key: "false" for key in switches})
        assert (await chat.get_settings())["enabled"] is False
        assert (await insight.get_settings())["daily_enabled"] is False


@pytest.mark.parametrize("explicit", [None, "qwen-max"])
async def test_single_freezes_role_models_without_mutating_request(configured_db, real_app_redis, explicit):
    service = AnalysisService()
    params = AnalysisParameters(debate_model=explicit) if explicit else None
    request = SingleAnalysisRequest(symbol="000001", parameters=params)
    original = request.model_copy(deep=True)
    task_id = None
    try:
        task_id = (await service.create_analysis_task(uuid4().hex, request))["task_id"]
        stored = await configured_db.analysis_tasks.find_one({"task_id": task_id})
        assert stored["parameters"]["analyst_model"] == "qwen-plus"
        assert stored["parameters"]["debate_model"] == (explicit or "deepseek-reasoner")
        assert (await service.memory_manager.get_task(task_id)).parameters == stored["parameters"]
        assert request == original
    finally:
        if task_id:
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_chat_role_options_filter_inactive_and_legacy_rows(configured_db):
    """角色、厂家、模型用途和优先级必须同时生效，旧条目没有角色时支持两侧。"""
    from app.llm.core.errors import MissingModelKeyError
    from app.llm.providers import (
        UnavailableAnalysisModel, analysis_model_catalog, get_engine_clients, resolve_provider,
    )
    from app.services.model_capability_service import get_model_capability_service, resolve_analysis_models, resolve_role_bundle

    await configured_db.llm_providers.insert_one({"name": "local", "is_active": False})
    rows = [
        {"model_name": "qwen-plus", "provider": "local", "priority": 80},
        {"model_name": "deepseek-reasoner", "model_type": "embedding", "priority": 70},
        {"model_name": "qwen-max", "enabled": False, "priority": 60},
        {"model_name": "qwen-turbo", "api_key": "***", "priority": 50},
        {"model_name": "default", "priority": 40},
        {"model_name": "gpt-4o-mini"},
        {
            "model_name": "deepseek-chat", "suitable_roles": ["analyst"], "priority": 20, "provider": "deepseek",
            "model_display_name": "分析专用", "capability_level": 4, "api_base": "http://localhost:8100",
        },
        {"model_name": "o4-mini", "suitable_roles": ["debate"], "priority": 30},
    ]
    await configured_db.system_configs.update_one({"is_active": True}, {"$set": {"llm_configs": rows}})
    options, labels = await analysis_model_catalog()
    assert options == {"analyst": ["deepseek-chat", "gpt-4o-mini"], "debate": ["o4-mini", "gpt-4o-mini"]}
    assert set(labels) == {"deepseek-chat", "gpt-4o-mini", "o4-mini"}
    assert labels["deepseek-chat"] == {"model_display_name": "分析专用", "capability_level": 4, "provider": "deepseek"}
    assert all(set(label) == {"model_display_name", "capability_level", "provider"} for label in labels.values())
    service = get_model_capability_service()
    info = await asyncio.to_thread(service.get_model_config, "deepseek-chat")
    assert info["capability_level"] == 4 and info["suitable_roles"] == ["analyst"]
    assert set(info) == {"model_name", "capability_level", "suitable_roles", "features", "performance_metrics"}
    mapped = await asyncio.to_thread(service.get_model_config, "openai/gpt-4")
    assert mapped["model_name"] == "openai/gpt-4" and mapped["_mapped_from"] == "gpt-4"
    assert await resolve_analysis_models(options=options) == ("deepseek-chat", "o4-mini")
    assert await resolve_analysis_models("  gpt-4o-mini  ", " ") == ("gpt-4o-mini", "o4-mini")
    assert await resolve_analysis_models(options={}) == (None, None)
    for role in ("analyst", "debate"):
        assert resolve_provider([rows[5]], role).model == "gpt-4o-mini"
        assert resolve_provider(rows, role, {"local": {"is_active": False}}).model == options[role][0]
    with env_vars({"ARK_API_KEY": " "}):
        for name in ("qwen-plus", "deepseek-reasoner", "qwen-max", "qwen-turbo"):
            with pytest.raises(UnavailableAnalysisModel):
                await resolve_role_bundle("analyst", name)
            with pytest.raises(UnavailableAnalysisModel):
                await get_engine_clients(task_config={"analyst_llm": name})
        with pytest.raises(MissingModelKeyError):
            await get_engine_clients(task_config={"analyst_llm": "deepseek-chat"})


async def test_analysis_models_frozen_while_waiting_and_legacy_blanks_filled(configured_db, real_app_redis):
    """任务排队期间更改默认设置，已保存模型保持不变，旧档只补缺失角色。"""
    from app.services.analysis import lifecycle
    from app.services.model_capability_service import resolve_analysis_models

    service = AnalysisService()
    owner, run_id = uuid4().hex, uuid4().hex
    req = SingleAnalysisRequest(symbol="000001", parameters=AnalysisParameters(selected_nodes=["market-analyst"]))
    task_id = None
    try:
        task_id = (await service.create_analysis_task(owner, req))["task_id"]
        await configured_db.system_configs.update_one(
            {"is_active": True},
            {"$set": {"system_settings": {"analyst_model": "qwen-turbo", "debate_model": "qwen-max"}}},
        )
        provider.invalidate()
        assert await resolve_analysis_models() == ("qwen-turbo", "qwen-max")
        assert await lifecycle.claim(task_id, run_id)
        frozen = await service._execution_parameters(task_id, run_id, req)
        assert (frozen.analyst_model, frozen.debate_model) == ("qwen-plus", "deepseek-reasoner")
        await configured_db.analysis_tasks.update_one(
            {"task_id": task_id}, {"$set": {"parameters.analyst_model": "default"}},
        )
        assert await service._execution_parameters(task_id, "old-run", req) is None
        recovered = await service._execution_parameters(task_id, run_id, req)
        assert (recovered.analyst_model, recovered.debate_model) == ("qwen-turbo", "deepseek-reasoner")
        saved = await configured_db.analysis_tasks.find_one({"task_id": task_id})
        assert saved["parameters"]["analyst_model"] == "qwen-turbo"
        assert saved["parameters"]["debate_model"] == "deepseek-reasoner"
        assert saved["parameters"]["selected_nodes"] == ["market-analyst"]
        assert req.parameters.analyst_model is None and req.parameters.debate_model is None
    finally:
        if task_id:
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_provider_read_failure_never_reenables_a_disabled_provider(isolated_mongo_db, user_client):
    """厂家表查询失败期间不能将未知启停状态当作启用。"""
    db = isolated_mongo_db
    await db.system_configs.insert_one({
        "is_active": True, "version": 1, "llm_configs": [{"model_name": "qwen-plus", "provider": "local"}],
    })
    await db.imports.insert_one({"name": "local", "is_active": False, "date": "invalid-date"})
    await db.create_collection(
        "llm_providers", viewOn="imports",
        pipeline=[{"$match": {"$expr": {"$ne": [{"$toDate": "$date"}, None]}}}],
    )
    provider.invalidate()
    try:
        with env_vars({"ARK_API_KEY": " "}):
            assert (await user_client.get("/api/model-capabilities/options")).status_code == 503
            await db.imports.update_one({"name": "local"}, {"$set": {"date": "2025-01-01"}})
            recovered = (await user_client.get("/api/model-capabilities/options")).json()["data"]
            assert recovered["analyst"] == recovered["debate"] == []
            assert recovered["labels"] == {}
    finally:
        provider.invalidate()


@pytest.mark.parametrize("explicit", [None, "qwen-turbo"])
async def test_direct_batch_keeps_explicit_model_and_resolves_omitted_defaults(
    configured_db, real_app_redis, explicit,
):
    """显式传入与旧模型默认恰好相同的值时，仍以请求为准。"""
    service = AnalysisService()
    params = AnalysisParameters(analyst_model=explicit) if explicit else None
    request = BatchAnalysisRequest(title="验证批次默认模型", symbols=["000001", "600000"], parameters=params)
    original = request.model_copy(deep=True)
    created = None
    try:
        created = await service.create_direct_batch(uuid4().hex, request)
        for task_id, child in zip(created["task_ids"], created["requests"], strict=True):
            stored = await configured_db.analysis_tasks.find_one({"task_id": task_id})
            assert child.parameters.analyst_model == stored["parameters"]["analyst_model"] == (explicit or "qwen-plus")
            assert child.parameters.debate_model == stored["parameters"]["debate_model"] == "deepseek-reasoner"
        assert created["requests"][0].parameters is not created["requests"][1].parameters
        assert request == original
    finally:
        for task_id in (created or {}).get("task_ids", []):
            await service.memory_manager.remove_task(task_id)
        service._shutdown_pool(wait=True)


async def test_redis_batch_uses_same_models_as_saved_child_without_mutating_request(configured_db, real_app_redis):
    """仅按本批任务号读回投递结果，不从全局队列领取任务。"""
    request = BatchAnalysisRequest(
        title="投递模型快照", symbols=["000001"], parameters=AnalysisParameters(debate_model="qwen-max"),
    )
    service = AnalysisService()
    owner = ObjectId()
    try:
        response = await service.submit_batch_analysis(str(owner), request)
        row = await configured_db.analysis_tasks.find_one({"batch_id": response["batch_id"]})
        queued = await service.queue_service.get_task(row["task_id"])
        for params in (row["parameters"], queued["parameters"]):
            assert params["analyst_model"] == "qwen-plus" and params["debate_model"] == "qwen-max"
        assert "analyst_model" not in request.parameters.model_fields_set
    finally:
        query = {"user_id": {"$in": [owner, str(owner)]}}
        async for row in configured_db.analysis_tasks.find(query, {"task_id": 1, "batch_id": 1}):
            await real_app_redis.lrem(READY_LIST, 0, row["task_id"])
            await real_app_redis.delete(TASK_PREFIX + row["task_id"], BATCH_TASKS_PREFIX + row["batch_id"])
        service._shutdown_pool(wait=True)
