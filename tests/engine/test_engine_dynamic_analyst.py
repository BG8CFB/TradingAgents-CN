"""测试 DynamicAnalystFactory 完整方法

配置源已 DB 化（agent_specs 集合，2026-09 工作流通用化）：fixture 经 store
真实写入测试条目（替代旧临时 YAML 注入），验证工厂方法的查找、映射和进度功能。
"""

import pytest

from app.engine.agents.analysts.dynamic_analyst import DynamicAnalystFactory
from app.engine.orchestrator import registry

pytestmark = pytest.mark.requires_db


@pytest.fixture
def sample_config(isolated_mongo_db):
    """让工作流的同步客户端只读写本用例的真实临时库。"""
    from app.core import database
    from app.engine.orchestrator.workflow import store

    entries = [
        {
            "slug": "market-analyst",
            "name": "市场技术分析师",
            "roleDefinition": "分析市场技术指标",
            "data_tools": ["daily_quotes"],
        },
        {"slug": "news-analyst", "name": "新闻分析师", "roleDefinition": "分析新闻舆情", "icon": "📣"},
        {"slug": "fundamentals-analyst", "name": "基本面分析师", "roleDefinition": "分析基本面数据"},
    ]
    previous = database.get_mongo_db_sync()
    database._sync_mongo_db = previous.client[isolated_mongo_db.name]
    try:
        registry.clear_registry_cache()
        store.replace_phase_agent_specs(1, entries)
        yield None  # config_path 仅为签名兼容，加载实际走 agent_specs。
    finally:
        database._sync_mongo_db = previous
        store.invalidate_store_cache()
        registry.clear_registry_cache()


class TestBuildLookupMap:
    def test_map_contains_slug_key(self, sample_config):
        lookup = DynamicAnalystFactory.build_lookup_map(sample_config)
        assert "market-analyst" in lookup

    def test_map_contains_internal_key(self, sample_config):
        lookup = DynamicAnalystFactory.build_lookup_map(sample_config)
        assert "market" in lookup

    def test_map_contains_name_key(self, sample_config):
        lookup = DynamicAnalystFactory.build_lookup_map(sample_config)
        assert "市场技术分析师" in lookup

    def test_all_agents_have_lookup_entries(self, sample_config):
        lookup = DynamicAnalystFactory.build_lookup_map(sample_config)
        assert "news-analyst" in lookup
        assert "fundamentals-analyst" in lookup


class TestAnalystProgress:
    def test_registry_loads_all_configured_nodes(self, sample_config):
        nodes = {identity.node_name for identity in registry.load_identities() if identity.is_analyst}
        assert nodes == {"Market Analyst", "News Analyst", "Fundamentals Analyst"}

    def test_progress_uses_configured_icon_or_default(self, sample_config):
        assert registry.progress_text("Market Analyst") == "📊 市场技术分析师"
        assert registry.progress_text("News Analyst") == "📣 新闻分析师"
        assert registry.progress_text("Fundamentals Analyst") == "💼 基本面分析师"
        assert all(isinstance(i.progress_name, str) and i.progress_name for i in registry.load_identities())

    def test_auxiliary_nodes_have_no_progress_label(self, sample_config):
        for key in ("market", "news", "fundamentals"):
            assert registry.progress_text(f"tools_{key}") is None
            assert registry.progress_text(f"Msg Clear {key.title()}") is None


class TestInferToolKey:
    def test_market_slug(self):
        result = DynamicAnalystFactory._infer_tool_key("market-analyst", "市场分析师")
        assert isinstance(result, str)

    def test_news_slug(self):
        result = DynamicAnalystFactory._infer_tool_key("news-analyst", "新闻分析师")
        assert isinstance(result, str)


class TestClearCache:
    def test_clear_cache_no_error(self):
        DynamicAnalystFactory.clear_cache()

    def test_load_after_clear(self, sample_config):
        DynamicAnalystFactory.clear_cache()
        result = DynamicAnalystFactory.load_config(sample_config)
        assert "customModes" in result
