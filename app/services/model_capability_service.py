"""分析角色的模型选择和公开能力查询。"""
# data-access-exempt: 应用层集合（模型能力配置）

import logging
from typing import Any, Literal

from app.constants.model_capabilities import DEFAULT_MODEL_CAPABILITIES, ModelFeature, ModelRole, parse_aggregator_model
from app.llm.providers import EngineClientBundle, analysis_model_options, get_engine_clients, model_name_or_none
from app.services.config_provider import provider as config_provider

logger = logging.getLogger(__name__)


async def resolve_analysis_models(
    analyst_model: str | None = None,
    debate_model: str | None = None,
    *,
    options: dict[str, list[str]] | None = None,
) -> tuple[str | None, str | None]:
    """独立保留显式模型，缺项依次取有效运行设置、角色优先级和可用环境模型。"""
    analyst = model_name_or_none(analyst_model)
    debate = model_name_or_none(debate_model)
    if analyst and debate:
        return analyst, debate

    settings = await config_provider.get_runtime_settings()
    if options is None:
        options = await analysis_model_options()

    def choose(role: str) -> str | None:
        preferred = model_name_or_none(settings.get(f"{role}_model"))
        candidates = options.get(role, [])
        return preferred if preferred in candidates else next(iter(candidates), None)

    return analyst or choose("analyst"), debate or choose("debate")


async def resolve_role_bundle(
    role: Literal["analyst", "debate"], model: str | None = None
) -> EngineClientBundle:
    """为问答、研判或结算单独取一个角色。明确指定的模型失效时直接报错。"""
    name = model_name_or_none(model)
    if not name:
        settings = await config_provider.get_runtime_settings()
        preferred = model_name_or_none(settings.get(f"{role}_model"))
        if preferred and preferred in (await analysis_model_options())[role]:
            name = preferred
    clients = await get_engine_clients(roles=(role,), task_config={f"{role}_llm": name})
    return clients[role]


class ModelCapabilityService:
    """模型能力管理服务"""

    def get_model_config(self, model_name: str) -> dict[str, Any]:
        """仅查询模型公开能力，旧聚合渠道沿用原型号的能力映射。"""
        from app.core.database import get_mongo_db_sync

        fields = ("model_name", "capability_level", "suitable_roles", "features", "performance_metrics")
        doc = get_mongo_db_sync().system_configs.find_one(
            {"is_active": True},
            {f"llm_configs.{field}": 1 for field in fields},
            sort=[("version", -1)],
        )
        for config in (doc or {}).get("llm_configs") or []:
            if not isinstance(config, dict) or config.get("model_name") != model_name:
                continue
            # 老配置可能含已下线的枚举值。保留可识别项，没有角色时兼容两用。
            roles = [item for item in ModelRole if item.value in (config.get("suitable_roles") or [])]
            features = [item for item in ModelFeature if item.value in (config.get("features") or [])]
            return {
                "model_name": model_name,
                "capability_level": config.get("capability_level", 2),
                "suitable_roles": roles or [ModelRole.BOTH],
                "features": features,
                "performance_metrics": config.get("performance_metrics"),
            }

        if model_name in DEFAULT_MODEL_CAPABILITIES:
            return DEFAULT_MODEL_CAPABILITIES[model_name]

        _, original_model = parse_aggregator_model(model_name)
        if original_model and original_model in DEFAULT_MODEL_CAPABILITIES:
            return {**DEFAULT_MODEL_CAPABILITIES[original_model], "model_name": model_name, "_mapped_from": original_model}

        logger.warning(f"未找到模型 {model_name} 的配置，使用默认配置")
        return {
            "model_name": model_name,
            "capability_level": 2,
            "suitable_roles": [ModelRole.BOTH],
            "features": [ModelFeature.TOOL_CALLING],
            "performance_metrics": {"speed": 3, "cost": 3, "quality": 3}
        }


_model_capability_service = ModelCapabilityService()


def get_model_capability_service() -> ModelCapabilityService:
    """获取模型能力服务单例"""
    return _model_capability_service
