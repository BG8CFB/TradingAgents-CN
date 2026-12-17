"""数据域展示元数据覆盖测试：能力矩阵中每个域都须有中文名与业务描述。"""

from app.data.config import load_yaml
from app.data.core.domain_meta import (
    DOMAIN_META,
    attach_domain_meta,
    get_domain_description,
    get_domain_label,
    get_domain_meta_map,
)


def test_every_capability_matrix_domain_has_label_and_description():
    matrix = load_yaml("capability_matrix.yaml")
    missing = []
    for market, domains in matrix.items():
        if not isinstance(domains, dict):
            continue
        for domain in domains:
            meta = DOMAIN_META.get(domain)
            if not meta or not meta.get("label") or not meta.get("description"):
                missing.append(f"{market}:{domain}")
    assert missing == []


def test_known_domain_meta_nonempty_and_not_raw_key():
    for domain, meta in DOMAIN_META.items():
        assert meta["label"].strip()
        assert meta["label"] != domain
        assert meta["description"].strip()
        assert get_domain_label(domain) == meta["label"]
        assert get_domain_description(domain) == meta["description"]


def test_unknown_domain_uses_safe_fallback():
    assert get_domain_label("not_a_domain") == "未命名数据域"
    assert get_domain_description("not_a_domain") == "该数据域提供相关的专业数据支撑。"


def test_attach_domain_meta_keeps_original_fields_and_order():
    items = [
        {"domain": "announcements", "status": "healthy", "record_count": 909},
        {"domain": "dividend", "status": "healthy", "record_count": 9234},
    ]
    enriched = attach_domain_meta(items)
    assert [e["domain"] for e in enriched] == ["announcements", "dividend"]
    assert enriched[0]["label"] == "公司公告"
    assert enriched[0]["description"] == DOMAIN_META["announcements"]["description"]
    assert enriched[1]["record_count"] == 9234
    assert "label" not in items[0]


def test_meta_map_limited_to_requested_domains():
    mapping = get_domain_meta_map(["macro", "concepts"])
    assert list(mapping.keys()) == ["macro", "concepts"]
    assert mapping["macro"]["label"] == "宏观指标"
    assert mapping["concepts"]["description"]
