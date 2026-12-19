"""用户优先级配置 — YAML 默认 + MongoDB 用户覆盖 + 30s TTL 缓存。"""

import logging
from collections.abc import Iterable

from app.data.config import load_yaml
from app.data.storage.cache.memory_cache import TTLCache

logger = logging.getLogger(__name__)

_cache = TTLCache(default_ttl=30)


def _resolve_sources(config: dict, default: list) -> list[str]:
    value = config.get("value")
    # 保存后旧顶层字段可能仍在，嵌套的空列表表示显式重置。
    sources = value["sources"] if isinstance(value, dict) and "sources" in value else config.get("sources")
    if isinstance(sources, list) and sources and all(isinstance(s, str) and s.strip() for s in sources):
        return sources.copy()
    return default.copy() if isinstance(default, list) else []


class PriorityConfig:
    """管理页和执行侧共享的数据源优先级。"""

    async def load_priorities(self, market: str, domains: Iterable[str]) -> dict[str, list[str]]:
        """批量读取并刷新执行缓存。读库异常上抛，不能将临时降级写入缓存。"""
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        domains = list(dict.fromkeys(domains))
        configs = await MetadataRepo().get_priority_configs(market, domains)
        defaults = load_yaml("default_priorities.yaml").get(market, {})
        result = {}
        for domain in domains:
            sources = _resolve_sources(configs.get(domain, {}), defaults.get(domain, []))
            _cache.set(f"priority:{market}:{domain}", tuple(sources))
            result[domain] = sources
        return result

    async def get_priority(self, market: str, domain: str) -> list[str]:
        """执行时优先读缓存，读库失败仅本次回退到 YAML。"""
        cached = _cache.get(f"priority:{market}:{domain}")
        if cached is not None:
            return list(cached)
        try:
            return (await self.load_priorities(market, [domain]))[domain]
        except Exception as exc:
            logger.warning("读取 %s/%s 优先级失败，临时使用默认配置 (%s)", market, domain, type(exc).__name__)
            return self.get_default_sources(market, domain)

    def get_default_sources(self, market: str, domain: str = "basic_info") -> list[str]:
        """返回 YAML 默认数据源的副本，不查 MongoDB。"""
        defaults = load_yaml("default_priorities.yaml").get(market, {})
        return _resolve_sources({}, defaults.get(domain, []))

    def invalidate_cache(self, market: str, domain: str | None = None) -> None:
        """保存成功后失效单域缓存，未指定域时失效整个市场。"""
        if domain:
            _cache.invalidate(f"priority:{market}:{domain}")
        else:
            _cache.invalidate_pattern(f"priority:{market}:")
