"""
模型配置 → 客户端解析（后端"添加模型"配置驱动，双协议通用端点）

- 请求协议（anthropic | openai）在厂家配置（llm_providers.protocol）上填写；
  厂家未填时按厂家名推断（infer_protocol）
- API Key / base_url 解析优先级（与 test_llm_config 语义一致）：
  模型配置自身 > 厂家配置（llm_providers 集合的 api_key / default_base_url）> .env 回退
- providers.py 把启用的模型配置解析为 EngineClientBundle：
  primary（priority 最高）+ fallback（次高，限流连续 3 次时切换，对齐 claude-code
  query.ts 的 fallbackModel 模式）+ 每模型参数（max_tokens/temperature/timeout/retry）
- .env ARK_* 作为回退（数据库不可用/未配置时）
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

import logging

from app.utils.api_key_utils import is_placeholder_api_key, is_valid_api_key

from .config import load_config
from .core.base import BaseLLMClient
from .core.errors import MissingModelKeyError
from .core.factory import create_client

logger = logging.getLogger("app.llm.providers")

# 系统配置加载器：应用层启动时注入（config_service.get_system_config）。
# llm 层不 import services（依赖方向：应用层 → llm）；未注入时走 .env 回退。
_system_config_loader = None


def set_system_config_loader(loader) -> None:
    """注入系统配置加载器（async，返回 system_config 或抛异常）。"""
    global _system_config_loader
    _system_config_loader = loader


# provider → 默认协议推断（仅 anthropic 原生走 anthropic 协议，其余全部 openai 兼容）
_PROVIDER_PROTOCOL = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "ark": "anthropic",
    "volcengine": "anthropic",
}
DEFAULT_PROTOCOL = "openai"


@dataclass
class ResolvedProvider:
    protocol: str
    model: str
    api_key: str = field(repr=False)
    base_url: Optional[str] = field(repr=False)
    source: str  # "db" | "env"
    # 厂家名（数据库 provider 字段）：烙入客户端实例，思考档位方言判定用
    provider: Optional[str] = None
    # 每模型参数（来自"添加模型"表单，缺省回退协议客户端默认值）
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    timeout: Optional[int] = None
    retry_times: Optional[int] = None
    context_window: Optional[int] = None
    thinking_budget: Optional[int] = None  # >0 开启推理思考（Anthropic opt-in，优先于档位换算）
    thinking_effort: Optional[str] = None  # canonical 思考档位（thinking.py 方言映射）
    max_concurrency: Optional[int] = None  # 模型级并发上限（同时在途请求数）


@dataclass
class EngineClientBundle:
    """引擎用客户端束：primary + fallback（可选）+ 每模型参数。

    __getattr__ 转发 primary，鸭子类型兼容一切按 BaseLLMClient 使用的地方
    （.model / .chat / .chat_stream / .count_tokens 等）。
    """

    primary: BaseLLMClient
    fallback: Optional[BaseLLMClient] = None
    retry_times: Optional[int] = None
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    context_window: Optional[int] = None
    upper_limit: Optional[int] = None  # 截断升级封顶（limits.py 解析）
    max_concurrency: Optional[int] = None  # 模型级并发上限（None=不限）
    _meta: Dict[str, Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        # dataclass 字段未命中时转发 primary（仅 __getattr__ 兜底，不影响已有属性）
        return getattr(self.primary, name)

    @classmethod
    def from_client(cls, client: BaseLLMClient) -> "EngineClientBundle":
        """裸 client（任务级 config 覆盖路径）→ 无 fallback 的 bundle"""
        return cls(primary=client)


def infer_protocol(provider: str, protocol: Optional[str] = None) -> str:
    """协议解析：厂家显式 protocol 优先，否则按厂家名推断"""
    if protocol:
        p = protocol.strip().lower()
        if p in ("anthropic", "openai"):
            return p
        logger.warning(f"⚠️ [providers] 未知 protocol '{protocol}'，按厂家名推断")
    return _PROVIDER_PROTOCOL.get((provider or "").strip().lower(), DEFAULT_PROTOCOL)


def model_name_or_none(value: Any) -> str | None:
    """去除空白和旧的默认占位名称，保留用户明确指定的模型。"""
    name = value.strip() if isinstance(value, str) else ""
    return name if name and name.lower() not in {"default", "placeholder", "***"} else None


def _enabled(value: Any) -> bool:
    """旧库也可能以字符串保存开关，不能把 'false' 判为启用。"""
    return value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes", "on"})


def chat_candidates(
    configs: List[Dict[str, Any]], role: str | None = "both", provider_defaults: dict | None = None,
) -> List[Dict[str, Any]]:
    """角色匹配的启用配置，按 priority 降序（首位为 primary，次位为 fallback）。

    model_type=embedding 的条目是向量模型（知识库/记忆用），不参与对话角色解析；
    与 suitable_roles 分开承载，避免给角色字段加值导致前端「全选折叠为 both」
    与 analyst/debate 过滤器掉进折叠分支。
    """
    candidates = []
    for cfg in configs:
        if not _enabled(cfg.get("enabled", True)) or (cfg.get("model_type") or "chat") != "chat":
            continue
        roles = cfg.get("suitable_roles") or ["both"]
        if isinstance(roles, str):
            roles = [roles]
        if role and role not in roles and "both" not in roles:
            continue
        defaults = (provider_defaults or {}).get((cfg.get("provider") or "openai").strip().lower()) or {}
        if not _enabled(defaults.get("is_active", True)) or not model_name_or_none(cfg.get("model_name")):
            continue
        if _configured_key(cfg.get("api_key"), defaults.get("api_key")) is not None:
            candidates.append(cfg)
    return sorted(candidates, key=lambda c: c.get("priority") or 0, reverse=True)


def _configured_key(*values: Optional[str]) -> Optional[str]:
    """按显式、模型、厂家顺序选值。仅有旧占位符时返回 None，未填写时保留空值回退语义。"""
    placeholder = False
    for value in values:
        if not value or not value.strip():
            continue
        if is_placeholder_api_key(value):
            placeholder = True
        else:
            return value
    return None if placeholder else ""


def resolve_provider(
    configs: List[Dict[str, Any]],
    role: str | None = "both",
    provider_defaults: Optional[Dict[str, Dict[str, Any]]] = None,
    *,
    fallback_for: Optional[str] = None,
) -> Optional[ResolvedProvider]:
    """数据库配置 → ResolvedProvider；无可用配置返回 None。

    主模型可继承环境配置，备选必须有独立配置，并跳过所有与主模型同名的项。

    provider_defaults：{provider_name: {"api_key":…, "default_base_url":…, "protocol":…}}（厂家配置），
    模型配置缺 key/base_url 时按 provider 回退，协议取厂家级 protocol（与 llm_service.test_llm_config 同语义）。
    """
    for cfg in chat_candidates(configs, role, provider_defaults):
        if fallback_for is not None and cfg.get("model_name") == fallback_for:
            continue
        defaults = (provider_defaults or {}).get((cfg.get("provider") or "openai").strip().lower()) or {}
        api_key = _configured_key(cfg.get("api_key"), defaults.get("api_key"))
        if api_key is not None and (api_key or fallback_for is None):
            break
    else:
        return None
    base_url = cfg.get("api_base") or cfg.get("custom_endpoint") or defaults.get("default_base_url") or None
    return ResolvedProvider(
        protocol=infer_protocol(cfg.get("provider", ""), defaults.get("protocol")),
        model=cfg["model_name"],
        api_key=api_key,
        base_url=base_url,
        source="db",
        provider=cfg.get("provider"),
        max_tokens=cfg.get("max_tokens"),
        temperature=cfg.get("temperature"),
        timeout=cfg.get("timeout"),
        retry_times=cfg.get("retry_times"),
        context_window=cfg.get("context_window"),
        thinking_budget=cfg.get("thinking_budget"),
        thinking_effort=cfg.get("thinking_effort"),
        max_concurrency=cfg.get("max_concurrency"),
    )


def resolve_from_env(protocol_hint: str = "anthropic") -> ResolvedProvider:
    """.env 回退（ARK_*）"""
    env_cfg = load_config()
    return ResolvedProvider(
        protocol=protocol_hint,
        model=env_cfg.default_model,
        api_key=env_cfg.api_key,
        base_url=(
            env_cfg.anthropic_base_url if protocol_hint == "anthropic" else env_cfg.openai_base_url
        ),
        source="env",
        provider="ark",
    )


def _environment_model(defaults: dict, model: str | None = None) -> ResolvedProvider | None:
    """仅使用启用厂家下的完整环境配置，指定名称时不能换成其它模型。"""
    env = resolve_from_env()
    name = model_name_or_none(env.model)
    if not name or (model and name != model) or not is_valid_api_key(env.api_key):
        return None
    if not _enabled(defaults.get(env.provider, {}).get("is_active", True)):
        return None
    env.model = name
    return env


def build_client(resolved: ResolvedProvider) -> BaseLLMClient:
    """ResolvedProvider → 协议客户端（每模型参数随实例化烙入，含思考参数）。

    思考参数烙入实例默认后：压缩器/子代理等内部调用自动继承，
    fallback 切换时备模型用自己的思考配置（互不串味）。
    """
    return create_client(
        resolved.protocol,
        model=resolved.model,
        api_key=resolved.api_key,
        base_url=resolved.base_url,
        max_tokens=resolved.max_tokens,
        timeout=resolved.timeout,
        temperature=resolved.temperature,
        thinking_budget=resolved.thinking_budget,
        thinking_effort=resolved.thinking_effort,
        provider=resolved.provider,
    )


# ── 数据库读取（motor 异步 + pymongo 同步双路径） ──────────────────────────
# 分析在工作线程 asyncio.run 新循环执行，motor 客户端绑定主事件循环会抛
# "attached to a different loop"，因此提供 pymongo 同步回退。

_CONFIG_FIELDS = (
    "provider", "model_name", "model_display_name", "capability_level", "api_key", "api_base", "custom_endpoint",
    "enabled", "suitable_roles", "priority",
    # 每模型参数（表单采集，此前未消费）
    "max_tokens", "temperature", "timeout", "retry_times", "context_window",
    "thinking_budget", "thinking_effort", "max_concurrency",
    # 模型用途分类：chat（对话）| embedding（向量，知识库用）；缺省 chat
    "model_type", "embedding_dimension",
)


def _normalize_llm_configs(raw_configs: Any) -> List[Dict[str, Any]]:
    """llm_configs 原始数据 → 可序列化白名单字段列表"""
    configs: List[Dict[str, Any]] = []
    for c in raw_configs or []:
        if not isinstance(c, dict) or not (name := model_name_or_none(c.get("model_name"))):
            continue
        item = {k: c.get(k) for k in _CONFIG_FIELDS}
        item["model_name"] = name
        item["provider"] = (c.get("provider") or "openai").strip()
        item["api_base"] = c.get("api_base") or c.get("custom_endpoint")
        item["enabled"] = c.get("enabled", True)
        item["suitable_roles"] = c.get("suitable_roles") or ["both"]
        try:
            item["priority"] = int(c.get("priority") or 0)
        except (TypeError, ValueError):
            item["priority"] = 0
        configs.append(item)
    return configs


def _normalize_provider_defaults(provider_docs: Any) -> Dict[str, Dict[str, Any]]:
    """按厂家标识归并启用状态、协议及其模型可继承的连接参数。"""
    defaults: Dict[str, Dict[str, Any]] = {}
    for p in provider_docs or []:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        defaults[str(p["name"]).strip().lower()] = {
            "is_active": _enabled(p.get("is_active", True)),
            "api_key": p.get("api_key") or "",
            "default_base_url": p.get("default_base_url") or None,
            "protocol": p.get("protocol") or None,
        }
    return defaults


def _build_catalog_index(catalog_docs: Any) -> Dict[str, Dict[str, Optional[int]]]:
    """model_catalog 文档 → {(provider|model): {"context_length", "max_tokens"}}"""
    index: Dict[str, Dict[str, Optional[int]]] = {}
    for doc in catalog_docs or []:
        if not isinstance(doc, dict):
            continue
        provider = (doc.get("provider") or "").strip().lower()
        for m in doc.get("models") or []:
            name = m.get("name")
            if not name:
                continue
            length = m.get("context_length")
            max_tokens = m.get("max_tokens")
            index[f"{provider}|{name}"] = {
                "context_length": length if isinstance(length, int) and length > 0 else None,
                "max_tokens": max_tokens if isinstance(max_tokens, int) and max_tokens > 0 else None,
            }
    return index


async def _load_catalog_index_async() -> Dict[str, Dict[str, Optional[int]]]:
    """motor 异步读取 model_catalog（主路径）；失败返回空 dict 由 limits 兜底。"""
    try:
        from app.core.database import get_mongo_db

        db = get_mongo_db()
        cursor = db.model_catalog.find(
            {},
            {"provider": 1, "models.name": 1, "models.max_tokens": 1, "models.context_length": 1},
        )
        docs = await cursor.to_list(200)
        return _build_catalog_index(docs)
    except Exception as e:  # noqa: BLE001 - catalog 不可用不阻断，limits 常量兜底
        logger.warning(f"[providers] 异步读取 model_catalog 失败: {e}")
        return {}


_PROVIDER_FIELDS = {"name": 1, "api_key": 1, "default_base_url": 1, "protocol": 1, "is_active": 1}


async def _load_provider_defaults_async() -> Dict[str, Dict[str, Any]]:
    """读取厂家设置，失败时必须上抛，避免把未知启停状态当作启用。"""
    from app.core.database import get_mongo_db

    docs = await get_mongo_db().llm_providers.find({}, _PROVIDER_FIELDS).to_list(200)
    return _normalize_provider_defaults(docs)


async def _analysis_configs() -> tuple[list[dict], dict]:
    from app.core.database import get_mongo_db

    doc = await get_mongo_db().system_configs.find_one(
        {"is_active": True}, {"llm_configs": 1}, sort=[("version", -1)]
    )
    configs = _normalize_llm_configs((doc or {}).get("llm_configs"))
    defaults = await _load_provider_defaults_async()
    return configs, defaults


async def analysis_model_catalog() -> tuple[dict[str, list[str]], dict[str, dict]]:
    """一次读取可选角色和公开标签，不能返回凭据、路由地址或管理配置。"""
    configs, defaults = await _analysis_configs()
    options, labels = {}, {}
    for role in ("analyst", "debate"):
        options[role] = []
        for cfg in chat_candidates(configs, role, defaults):
            name = cfg["model_name"]
            if name not in options[role]:
                options[role].append(name)
                labels.setdefault(name, {
                    "model_display_name": cfg.get("model_display_name") or name,
                    "capability_level": cfg.get("capability_level") or 2,
                    "provider": cfg.get("provider") or "openai",
                })
    if not all(options.values()) and (env := _environment_model(defaults)):
        if not any(c["model_name"] == env.model for c in configs):
            for names in options.values():
                if not names:
                    names.append(env.model)
    return options, labels


async def analysis_model_options() -> dict[str, list[str]]:
    """仅返回按角色排序的聊天模型名称，供未传模型的分析请求使用。"""
    options, _ = await analysis_model_catalog()
    return options


class UnavailableAnalysisModel(ValueError):
    """指定模型不存在或不能用于聊天，不应改用其他名称的模型。"""


def _named_provider(
    model: str, configs: list[dict], defaults: dict, *, provider: str | None = None,
    api_key: str | None = None, base_url: str | None = None,
) -> ResolvedProvider | None:
    """只解析指定的模型。任务级参数可覆盖同厂家配置，不能从另一个厂家借用凭据。"""
    name = model_name_or_none(model)
    if not name:
        return None
    matches = [c for c in configs if c["model_name"] == name]
    if provider and matches:
        matches = [c for c in matches if (c.get("provider") or "openai").lower() == provider.lower()]
        if not matches and not (is_valid_api_key(api_key) and base_url):
            return None
    if not matches and (is_valid_api_key(api_key) or (provider and defaults.get(provider.lower()))):
        matches = [{"model_name": name, "provider": provider or "openai"}]
    resolved = None
    if matches:
        if is_valid_api_key(api_key):
            matches = [dict(c, api_key=api_key) for c in matches]
        resolved = resolve_provider(matches, None, defaults)
        if resolved is None:
            return None
        if base_url:
            resolved.base_url = base_url
        if resolved.api_key:
            return resolved
    # 环境客户端与其端点成对使用，不能把环境凭据发往未配置的其他模型或地址。
    return resolved if base_url else _environment_model(defaults, name) or resolved


async def analysis_model_providers(analyst_model: str | None, debate_model: str | None) -> dict[str, str]:
    """执行前核验两个模型的可用性，只向分析服务提供厂家名，不构建客户端。"""
    if not analyst_model or not debate_model:
        raise UnavailableAnalysisModel("未配置可用的分析或辩论聊天模型")
    configs, defaults = await _analysis_configs()
    resolved = {
        role: _named_provider(model, configs, defaults)
        for role, model in (("analyst", analyst_model), ("debate", debate_model))
    }
    if not all(resolved.values()):
        raise UnavailableAnalysisModel("未配置可用的分析或辩论聊天模型")
    if any(not item.api_key for item in resolved.values()):
        raise MissingModelKeyError("分析模型缺少可用的凭据")
    return {role: item.provider or "openai" for role, item in resolved.items()}


def _load_all_sync() -> tuple:
    """pymongo 同步读取（llm_configs + llm_providers + model_catalog）"""
    try:
        from app.core.database import get_mongo_db_sync

        db = get_mongo_db_sync()
        doc = db.system_configs.find_one({"is_active": True}, sort=[("version", -1)])
        configs = _normalize_llm_configs((doc or {}).get("llm_configs"))
        provider_docs = list(db.llm_providers.find({}, _PROVIDER_FIELDS).limit(200))
        catalog_docs = list(db.model_catalog.find({}, {"provider": 1, "models": 1}).limit(200))
        return configs, _normalize_provider_defaults(provider_docs), _build_catalog_index(catalog_docs)
    except Exception as e:  # noqa: BLE001 - 数据库不可用（独立测试场景）
        logger.warning(f"[providers] 同步读取数据库配置失败: {e}")
        return [], {}, {}


async def _resolve_role_bundle(
    role: str,
    configs: List[Dict[str, Any]],
    provider_defaults: Dict[str, Dict[str, Any]],
    catalog_index: Dict[str, Dict[str, Optional[int]]],
    *,
    override: ResolvedProvider | None = None,
) -> EngineClientBundle:
    """单角色解析：primary + fallback + 参数；DB 无配置时 .env 回退。

    输出上限/窗口经 limits.resolve_output_limits 统一解析（显式配置 >
    model_catalog > 环境变量 > 常量兜底），并注入全局 catalog 索引供
    runner 截断升级等后续解析使用。
    """
    from .limits import resolve_output_limits, set_catalog_index

    if catalog_index:
        set_catalog_index(catalog_index)

    resolved = override or resolve_provider(configs, role, provider_defaults)
    if not resolved or not is_valid_api_key(resolved.api_key):
        env = None if override else _environment_model(provider_defaults, resolved.model if resolved else None)
        if not env:
            raise MissingModelKeyError("分析模型缺少可用的凭据")
        if resolved is None and any(c["model_name"] == env.model for c in configs):
            raise UnavailableAnalysisModel("当前模型不适用于该聊天角色")
        resolved = env

    provider = (resolved.provider or "").strip().lower()
    limits_ = resolve_output_limits(
        resolved.model,
        provider or None,
        db_max_tokens=resolved.max_tokens,
        db_context_window=resolved.context_window,
    )
    bundle_max_tokens = resolved.max_tokens or limits_.max_tokens
    bundle_context_window = resolved.context_window or limits_.context_window
    logger.info(
        f"[providers] role={role} → {resolved.protocol}:{resolved.model} "
        f"(配置来源={resolved.source}, "
        f"max_tokens={bundle_max_tokens}, upper_limit={limits_.upper_limit}, "
        f"context_window={bundle_context_window or '未知'})"
    )

    # 显式选定的模型不能悄悄切换到另一家；未指定模型的角色沿用独立备选。
    fallback_resolved = None if override else resolve_provider(
        configs, role, provider_defaults, fallback_for=resolved.model
    )
    if override:
        resolved.max_tokens = bundle_max_tokens
        resolved.context_window = bundle_context_window
    fallback_client = None
    if fallback_resolved is not None:
        try:
            fallback_client = build_client(fallback_resolved)
            logger.info(
                f"[providers] role={role} fallback → {fallback_resolved.protocol}:{fallback_resolved.model}"
            )
        except Exception as e:  # noqa: BLE001 - fallback 构建失败不阻断主链路
            logger.warning(f"⚠️ [providers] role={role} fallback 客户端构建失败: {e}")

    return EngineClientBundle(
        primary=build_client(resolved),
        fallback=fallback_client,
        retry_times=resolved.retry_times,
        max_tokens=bundle_max_tokens,
        temperature=resolved.temperature,
        context_window=bundle_context_window,
        upper_limit=limits_.upper_limit,
        max_concurrency=resolved.max_concurrency,
        _meta={"limit_key": f"{provider}|{resolved.model}".strip('|').lower(), "model": resolved.model},
    )


# ── 向量模型配置解析（知识库 / 记忆 embedding 用） ──────────────────────────


@dataclass
class EmbeddingResolved:
    """解析后的向量模型配置（OpenAI 兼容 /v1/embeddings 通用协议）"""

    provider: str
    model_name: str
    api_key: str
    base_url: Optional[str]  # 空 = OpenAI 官方默认地址
    dimension: Optional[int] = None  # 空 = 模型默认维度
    source: str = "db"


def resolve_embedding_config() -> Optional[EmbeddingResolved]:
    """读取 model_type=embedding 的启用模型配置（priority 最高者）。

    同步 pymongo 路径：调用方（知识库索引/检索、记忆 embedding 解析）
    多运行在工作线程，motor 绑定主循环会抛跨循环异常。
    无可用配置返回 None（调用方自行降级或禁用）。
    """
    try:
        from app.core.database import get_mongo_db_sync

        db = get_mongo_db_sync()
        doc = db.system_configs.find_one({"is_active": True}, sort=[("version", -1)])
        configs = _normalize_llm_configs((doc or {}).get("llm_configs"))
        provider_docs = list(
            db.llm_providers.find(
                {}, {"name": 1, "api_key": 1, "default_base_url": 1, "protocol": 1}
            ).limit(200)
        )
        defaults = _normalize_provider_defaults(provider_docs)
    except Exception as e:  # noqa: BLE001 - 数据库不可用（独立测试场景）
        logger.info(f"[providers] 读取向量模型配置失败: {e}")
        return None

    candidates = [
        c for c in configs
        if c.get("enabled", True) and c.get("model_type") == "embedding"
    ]
    candidates.sort(key=lambda c: c.get("priority", 0), reverse=True)
    if not candidates:
        return None

    cfg = candidates[0]
    defaults_ = defaults.get((cfg.get("provider") or "").strip().lower()) or {}
    return EmbeddingResolved(
        provider=cfg.get("provider") or "custom",
        model_name=cfg["model_name"],
        api_key=cfg.get("api_key") or defaults_.get("api_key") or "",
        base_url=cfg.get("api_base") or defaults_.get("default_base_url") or None,
        dimension=cfg.get("embedding_dimension"),
    )


async def _load_runtime_configs() -> tuple[list[dict], dict, dict]:
    """同一轮解析共用模型、厂家和上限配置，工作线程跨事件循环时使用同步客户端。"""
    try:
        if _system_config_loader is None:
            configs, defaults = await _analysis_configs()
        else:
            system = await _system_config_loader()
            if system is None:
                return _load_all_sync()
            configs = _normalize_llm_configs([c.model_dump() for c in (system.llm_configs or [])])
            defaults = await _load_provider_defaults_async()
    except RuntimeError as exc:
        # 分析线程有独立事件循环，Motor 跨循环或独立脚本未初始化时改用同步连接。
        logger.info("异步模型配置连接不可用，使用同步连接 (%s)", type(exc).__name__)
        return _load_all_sync()
    return configs, defaults, await _load_catalog_index_async()


async def get_engine_clients(
    *,
    task_config: dict | None = None,
    roles: tuple[Literal["analyst", "debate"], ...] = ("analyst", "debate"),
) -> Dict[str, EngineClientBundle]:
    """只为实际参与的角色构建客户端。指定模型不可用时抛错，禁止静默替换。"""
    configs, provider_defaults, catalog_index = await _load_runtime_configs()
    task = task_config or {}
    bundles: Dict[str, EngineClientBundle] = {}
    for role in roles:
        override = None
        if model := model_name_or_none(task.get(f"{role}_llm")):
            override = _named_provider(
                model, configs, provider_defaults,
                provider=task.get(f"{role}_provider") or task.get("llm_provider"),
                api_key=task.get(f"{role}_api_key") or task.get("api_key"),
                base_url=task.get(f"{role}_backend_url") or task.get("backend_url"),
            )
            if not override:
                raise UnavailableAnalysisModel("指定模型不可用于聊天")
        bundles[role] = await _resolve_role_bundle(role, configs, provider_defaults, catalog_index, override=override)
    return bundles
