"""消费层领域读取边界测试 — 真实 MongoDB + 真实 PriorityConfig，自造唯一标记并只清理自建记录。"""

import uuid
from datetime import datetime, timezone

import pytest

from app.data.core.registry.priority import PriorityConfig
from app.data.knowledge.indexer import load_news_stats
from app.data.query.screening_query import ScreeningQueryService
from app.data.storage.mongo.collections import get_collection_name
from app.services import knowledge_service
from app.services.chat import tools as chat_tools
from app.services.enhanced_screening_service import EnhancedScreeningService
from app.services.screening.strategy_service import StrategyService

pytestmark = pytest.mark.requires_db


async def _priority_sources() -> list:
    raw = await PriorityConfig().get_priority("CN", "basic_info")
    return list(dict.fromkeys(
        src.strip() for src in (raw or [])
        if isinstance(src, str) and src.strip()
    ))


async def test_list_industries_trim_merge_filter_and_sort(real_mongo_db):
    sources = await _priority_sources()
    assert sources, "真实 PriorityConfig 应返回至少一个 CN basic_info 数据源"
    source = sources[0]
    tag = uuid.uuid4().hex[:10]
    name_a = f"ZZTEST_{tag}_A"
    name_b = f"ZZTEST_{tag}_B"
    name_c = f"ZZTEST_{tag}_C"
    symbols = [f"TSTCB{tag}{i}" for i in range(10)]
    coll = real_mongo_db[get_collection_name("basic_info", "CN")]
    base = {"name": "消费边界测试", "data_source": source}
    docs = [
        {**base, "symbol": symbols[0], "industry": f"  {name_a}  "},
        {**base, "symbol": symbols[1], "industry": name_a},
        {**base, "symbol": symbols[2], "industry": name_b},
        {**base, "symbol": symbols[3], "industry": name_b},
        {**base, "symbol": symbols[4], "industry": name_c},
        {**base, "symbol": symbols[5], "industry": None},
        {**base, "symbol": symbols[6], "industry": ""},
        {**base, "symbol": symbols[7], "industry": "   "},
        {**base, "symbol": symbols[8], "industry": 123},
    ]
    try:
        await coll.insert_many(docs)
        result = await ScreeningQueryService().list_industries(market="CN")
        assert result["source"] == source
        by_name = {item["value"]: item for item in result["industries"]}
        assert by_name[name_a]["count"] == 2
        assert by_name[name_b]["count"] == 2
        assert by_name[name_c]["count"] == 1
        assert by_name[name_a]["label"] == name_a
        assert result["total"] == len(result["industries"])

        expected_order = sorted(
            result["industries"], key=lambda it: (-it["count"], it["value"])
        )
        assert result["industries"] == expected_order
        values = [item["value"] for item in result["industries"]]
        assert values.index(name_a) < values.index(name_b)
        for item in result["industries"]:
            assert isinstance(item["value"], str)
            assert item["value"] and item["value"] == item["value"].strip()

        enhanced = await EnhancedScreeningService().get_industries()
        assert enhanced == result
    finally:
        await coll.delete_many({"symbol": {"$in": symbols}})


async def test_list_industries_source_priority_and_fallback(real_mongo_db):
    sources = await _priority_sources()
    assert len(sources) >= 2, "真实 PriorityConfig 应返回至少两个 CN basic_info 数据源"
    first, second = sources[0], sources[1]
    service = ScreeningQueryService()
    baseline = await service.list_industries(market="CN")

    tag = uuid.uuid4().hex[:10]
    marker = f"ZZPRI_{tag}"
    first_symbols = [f"TSTPR{tag}F{i}" for i in range(3)]
    second_symbols = [f"TSTPR{tag}S{i}" for i in range(2)]
    symbols = first_symbols + second_symbols
    coll = real_mongo_db[get_collection_name("basic_info", "CN")]
    base = {"name": "消费边界测试"}
    docs = [
        {**base, "symbol": first_symbols[0], "industry": None, "data_source": first},
        {**base, "symbol": first_symbols[1], "industry": "   ", "data_source": first},
        {**base, "symbol": first_symbols[2], "industry": 456, "data_source": first},
        {**base, "symbol": second_symbols[0], "industry": marker, "data_source": second},
        {**base, "symbol": second_symbols[1], "industry": marker, "data_source": second},
    ]
    try:
        await coll.insert_many(docs)
        result = await service.list_industries(market="CN")
        by_name = {item["value"]: item for item in result["industries"]}
        if baseline["source"] == first:
            # 高优先级源已有有效行业时，不受低优先级源数据影响
            assert result["source"] == first
            assert marker not in by_name
        else:
            # 高优先级源只有无效行业，回退到下一个有有效行业的源
            assert result["source"] == second
            assert by_name[marker]["count"] == 2
    finally:
        await coll.delete_many({"symbol": {"$in": symbols}})


async def test_news_stats_and_knowledge_overview_keep_fields(real_mongo_db):
    coll = real_mongo_db[get_collection_name("news", "CN")]
    tag = uuid.uuid4().hex
    hashes = [f"testcb-{tag}-{i}" for i in range(2)]
    times = [datetime(2099, 12, 30, 9, 30, tzinfo=timezone.utc), datetime(2099, 12, 31, 15, 0, tzinfo=timezone.utc)]
    docs = [
        {
            "symbol": f"TSTNW{tag[:8]}",
            "title": f"新闻统计边界 {i}",
            "content": "测试正文",
            "content_hash": content_hash,
            "publish_time": publish_time,
            "type": "news",
            "source": "消费边界测试",
        }
        for i, (content_hash, publish_time) in enumerate(zip(hashes, times))
    ]
    baseline = await load_news_stats("CN")
    try:
        await coll.insert_many(docs)
        stats = await load_news_stats("CN")
        assert stats["corpus_count"] == baseline["corpus_count"] + 2
        assert stats["latest_publish_time"] == times[1]

        overview = await knowledge_service.get_overview()
        cn = next(item for item in overview["markets"] if item["market"] == "CN")
        assert cn["corpus_count"] == stats["corpus_count"]
        assert cn["latest_publish_time"] == stats["latest_publish_time"]
        assert "index_state" in cn
    finally:
        await coll.delete_many({"content_hash": {"$in": hashes}})


async def test_chat_query_stock_factors_uses_latest_resolved_factor_date(real_mongo_db):
    tag = uuid.uuid4().hex[:8]
    symbol = f"TSTCF{tag}"
    factor_date = "2999-12-31"
    coll = real_mongo_db[get_collection_name("factor_scores", "CN")]
    doc = {
        "symbol": symbol,
        "trade_date": factor_date,
        "name": "因子边界测试",
        "industry": "消费边界测试",
        "bias_ma20": 1.5,
        "score_short_term": 88.0,
        "data_source": "test",
    }
    try:
        await coll.insert_one(doc)
        resolved = await StrategyService.resolve_factor_date(None)
        assert resolved == factor_date
        text = await chat_tools.query_stock_factors(symbol)
        assert f"因子日期:{factor_date}" in text
        assert "bias_ma20=1.5" in text
        assert "score_short_term=88" in text
    finally:
        await coll.delete_many({"symbol": symbol, "trade_date": factor_date})
