"""验证任务默认模型解析：未显式传模型时写入可用的引擎默认模型（真实测试库）。"""

import uuid

import pytest

from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db


@pytest.mark.asyncio
async def test_create_task_fills_default_models_from_engine_config(threaded_mongo_db):
    db = threaded_mongo_db
    marker = f"u-models-{uuid.uuid4().hex[:8]}"
    # 同步解析与异步创建任务共用一份空白测试库，与整套测试的运行顺序无关。
    assert not await db.system_configs.count_documents({})
    await db.system_configs.insert_one(
        {
            "is_active": True,
            "version": 1,
            "system_settings": {},
            "llm_configs": [
                {
                    "model_name": "test-verif-model",
                    "provider": "openai",
                    "enabled": True,
                    "api_key": "test-key",
                    "api_base": "http://127.0.0.1:9/v1",
                }
            ],
        }
    )
    svc = VerificationService()
    req = CreateVerificationRequest(
        symbol="999771",
        market="CN",
        as_of_date="2026-12-04",
        horizon="short",
        parameters={"horizon": "short", "range_mode": "target_based"},
    )
    try:
        out = await svc.create_task(req, marker)
        params = out["parameters"]
        assert params.get("analyst_model") == "test-verif-model"
        assert params.get("debate_model") == "test-verif-model"
        # 落库快照与返回一致，执行阶段 _build_analysis_request 会带上模型
        doc = await svc._coll().find_one({"task_id": out["task_id"]})
        assert doc["parameters"]["analyst_model"] == params["analyst_model"]
        assert doc["parameters"]["debate_model"] == params["debate_model"]
    finally:
        await db.verification_tasks.delete_many({"user_id": marker})
        await db.analysis_tasks.delete_many({"user_id": marker})


@pytest.fixture
async def role_configs(threaded_mongo_db):
    """仅配置角色和优先级，任务创建及候选列表不连接模型。"""
    from app.models.config import LLMConfig, SystemConfig
    from app.services.config_provider import provider
    from app.services.config_service import config_service
    from tests.utils.environment import env_vars

    provider.invalidate()
    try:
        with env_vars({"ANALYST_MODEL": None, "DEBATE_MODEL": None}):
            assert await config_service.save_system_config(SystemConfig(
                config_name="roles", config_type="system",
                system_settings={"analyst_model": "chosen", "debate_model": "vector"},
                llm_configs=[
                    LLMConfig(model_name="disabled", enabled=False, priority=10),
                    LLMConfig(model_name="vector", model_type="embedding", priority=10),
                    LLMConfig(model_name="ranked", suitable_roles=["analyst"], priority=9),
                    LLMConfig(model_name="chosen", suitable_roles=["analyst"], priority=1),
                    LLMConfig(model_name="discuss", suitable_roles=["debate"], priority=8),
                ],
            ))
            yield threaded_mongo_db
    finally:
        provider.invalidate()


@pytest.mark.asyncio
async def test_member_gets_role_choices_without_management_access(role_configs, user_client):
    """分析页仅需候选模型，不能依赖管理员权限或供应商连接参数。"""
    assert (await user_client.get("/api/config/llm")).status_code == 403
    response = await user_client.get("/api/model-capabilities/options")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["analyst"] == ["ranked", "chosen"]
    assert data["debate"] == ["discuss"]
    assert (data["analyst_model"], data["debate_model"]) == ("chosen", "discuss")
    assert set(data) == {"analyst", "debate", "labels", "analyst_model", "debate_model"}
    assert set(data["labels"]) == {"ranked", "chosen", "discuss"}
    for metadata in data["labels"].values():
        assert set(metadata) <= {"model_display_name", "provider", "capability_level"}
    recommended = await user_client.post("/api/model-capabilities/recommend")
    assert recommended.status_code == 200
    assert recommended.json()["data"]["analyst_model"] == data["analyst_model"]
    assert recommended.json()["data"]["debate_model"] == data["debate_model"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("params", "expected"), [
    ({"debate_model": "default"}, ("chosen", "discuss")),
    ({"analyst_model": "  ranked  "}, ("ranked", "discuss")),
    ({"debate_model": "custom-chat"}, ("chosen", "custom-chat")),
])
async def test_verification_freezes_active_role_defaults(role_configs, params, expected):
    """入库时补足角色，执行时不覆盖已选的一侧，不把占位名变成真实名称。"""
    svc = VerificationService()
    task = await svc.create_task(
        CreateVerificationRequest(symbol="000001", as_of_date="2026-01-09", parameters=params),
        "role-owner",
    )
    doc = await role_configs.verification_tasks.find_one({"task_id": task["task_id"]})
    request = svc._build_analysis_request(doc)
    for saved in (doc["parameters"], task["parameters"], request.parameters.model_dump()):
        assert (saved["analyst_model"], saved["debate_model"]) == expected


@pytest.mark.asyncio
async def test_options_are_empty_without_a_model_and_recommendation_is_rejected(threaded_mongo_db, user_client):
    """空库不会向新用户伪造默认选项，旧推荐接口给出可处理的客户端错误。"""
    from app.services.config_provider import provider
    from tests.utils.environment import env_vars

    provider.invalidate()
    try:
        with env_vars({"ARK_API_KEY": "", "ANALYST_MODEL": None, "DEBATE_MODEL": None}):
            response = await user_client.get("/api/model-capabilities/options")
            assert response.status_code == 200
            assert response.json()["data"] == {
                "analyst": [], "debate": [], "labels": {}, "analyst_model": None, "debate_model": None,
            }
            response = await user_client.post("/api/model-capabilities/recommend")
            assert response.status_code == 400
    finally:
        provider.invalidate()


@pytest.mark.asyncio
async def test_model_capability_supports_aggregate_names(role_configs, user_client):
    """组合渠道使用带斜杠的模型名，能力查询保留原始标识。"""
    response = await user_client.get("/api/model-capabilities/model/openai%2Fgpt-4o")
    assert response.status_code == 200
    assert response.json()["data"]["model_name"] == "openai/gpt-4o"


@pytest.mark.asyncio
async def test_role_client_does_not_silently_switch_when_override_is_unavailable(role_configs):
    """缺凭据与模型退役都应在调用前失败，问答和研判不能被换到另一个厂家。"""
    from app.llm.core.errors import MissingModelKeyError
    from app.llm.providers import UnavailableAnalysisModel
    from app.services.model_capability_service import resolve_role_bundle
    from tests.utils.environment import env_vars

    with env_vars({"ARK_API_KEY": ""}):
        with pytest.raises(MissingModelKeyError):
            await resolve_role_bundle("analyst")
        with pytest.raises(UnavailableAnalysisModel):
            await resolve_role_bundle("analyst", "vector")
        with pytest.raises(UnavailableAnalysisModel):
            await resolve_role_bundle("debate", "disabled")
