from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from app.core.env import has_env_var, get_raw_env
from app.services.config import config_service
from app.utils.time_utils import now_utc


def _flatten_config(settings: Dict[str, Any]) -> Dict[str, Any]:
    """兼容旧配置的多层 config 包裹，同名字段以最近写入的外层为准。"""
    nested = settings.get("config")
    flat = _flatten_config(nested) if isinstance(nested, dict) else {}
    flat.update((key, value) for key, value in settings.items() if key != "config")
    return flat


# 旧库可能尚未保存某些开关。只为已知业务字段读取环境，不能把库中的任意键当作环境变量名。
_BOOLEAN_SETTINGS = {"enable_monitoring", "screening_daily_insight_enabled", "chat_enabled", "chat_enable_mcp"}
_ENV_SETTINGS = _BOOLEAN_SETTINGS | {
    "analyst_model", "debate_model", "app_timezone", "log_level",
    "max_concurrent_tasks", "max_concurrent_tasks_per_user", "default_analysis_timeout",
    "worker_heartbeat_interval_seconds", "queue_poll_interval_seconds", "queue_cleanup_interval_seconds",
    "screening_manual_insight_daily_limit", "screening_insight_model", "screening_insight_prompt",
    "chat_daily_limit", "chat_model", "chat_system_prompt",
}


# 部署模板沿用队列组件命名，系统设置历史键仍优先。
_QUEUE_ENV_KEYS = {
    "max_concurrent_tasks_per_user": "DEFAULT_USER_CONCURRENT_LIMIT",
    "max_concurrent_tasks": "GLOBAL_CONCURRENT_LIMIT",
    "default_analysis_timeout": "QUEUE_VISIBILITY_TIMEOUT",
}


def _env_override(key: str) -> Optional[str]:
    """按原键、大写键的顺序读取已支持的环境覆盖，保留显式空值。"""
    if key not in _ENV_SETTINGS:
        return None
    for name in (key, key.upper(), _QUEUE_ENV_KEYS.get(key)):
        if name and has_env_var(name):
            return get_raw_env(name)
    return None


def _setting_value(key: str, stored: Any, override: Optional[str]) -> Any:
    """只解析开关字段，保留模型名和提示词等自由文本的原值。"""
    value = stored if override is None else override
    if isinstance(value, str) and (key in _BOOLEAN_SETTINGS or isinstance(stored, bool)):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return value


class ConfigProvider:
    """Effective configuration provider with simple env→DB merge and TTL cache.

    - Priority: ENV > DB
    - Cache TTL: configurable (default 60s)
    - Invalidate on writes: caller should invoke `invalidate()` after writes
    - Version tracking: each config update increments version to detect changes
    """

    def __init__(self, ttl_seconds: int = 60) -> None:
        self._ttl = timedelta(seconds=ttl_seconds)
        self._cache_settings: Optional[Dict[str, Any]] = None
        self._cache_meta: Dict[str, Dict[str, Any]] = {}
        self._cache_time: Optional[datetime] = None
        self._cache_version: int = 0  # 🔧 添加版本号追踪配置变更

    def invalidate(self) -> None:
        """失效缓存并递增版本号"""
        self._cache_settings = None
        self._cache_meta = {}
        self._cache_time = None
        self._cache_version += 1  # 🔧 版本号递增，确保所有服务感知到变更

    @property
    def current_version(self) -> int:
        """获取当前配置版本号"""
        return self._cache_version

    def _is_cache_valid(self) -> bool:
        return (
            self._cache_settings is not None
            and self._cache_time is not None
            and now_utc() - self._cache_time < self._ttl
        )

    async def get_runtime_settings(self, *, refresh: bool = False) -> Dict[str, Any]:
        """返回环境优先的扁平设置副本。实时开关传 refresh，重新读库并同步更新只读信息。"""
        if refresh or not self._is_cache_valid():
            cfg = await config_service.get_system_config()
            base = _flatten_config(cfg.system_settings or {}) if cfg else {}
            values = {}
            metadata = {}
            for key in (*base, *sorted(_ENV_SETTINGS.difference(base))):
                override = _env_override(key)
                if key not in base and override is None:
                    continue
                stored = base.get(key)
                values[key] = _setting_value(key, stored, override)
                source = "environment" if override is not None else ("database" if stored is not None else "default")
                sensitive = any(word in key.lower() for word in ("key", "secret", "password", "token"))
                metadata[key] = {
                    "sensitive": sensitive,
                    "editable": not sensitive and source != "environment",
                    "source": source,
                    "has_value": values[key] not in (None, ""),
                }
            self._cache_settings = values
            self._cache_meta = metadata
            self._cache_time = now_utc()
        return dict(self._cache_settings or {})

    async def get_effective_system_settings(self) -> Dict[str, Any]:
        """保留 /settings 的响应格式，版本和缓存时间不混入业务设置。"""
        return {
            "config": await self.get_runtime_settings(),
            "version": self._cache_version,
            "cached_at": self._cache_time.isoformat() if self._cache_time else None,
        }

    async def get_system_settings_meta(self) -> Dict[str, Dict[str, Any]]:
        """返回与当前有效值一致的来源、可编辑性和是否有值，不包含设置内容。"""
        await self.get_runtime_settings()
        return {key: dict(meta) for key, meta in self._cache_meta.items()}


provider = ConfigProvider(ttl_seconds=60)

