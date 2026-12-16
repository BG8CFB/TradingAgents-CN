"""数据更正审计（data_revisions）：覆盖写入前比较旧值，字段级留痕，历史可追溯。

设计：docs/design/01-data-layer-update.md §5.2「历史数据不可污染与版本」。
- 仅在 update_strategy.yaml 对域开启 revision_audit 时启用（业务仓储 upsert_many 调用）
- 不变式：只记录已存在文档的字段值变化（新增文档/首次插入不写审计）
- 忽略 updated_at（每次写入必然变化）与 NaN 等值噪声
- 记录形状：{rev_id, collection, domain, market, natural_key, field, old_value, new_value,
  changed_at, data_source, actor, task_id}
"""

import json
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name

logger = logging.getLogger(__name__)

REVISION_COLLECTION = "data_revisions"
_IGNORED_FIELDS = frozenset({"updated_at", "_id"})
_SENTINEL = object()


def _eq(old: Any, new: Any) -> bool:
    """字段值等值判断：NaN 视作相等，其余用 ==（容器类型退化到 JSON 串比较）。"""
    if old is _SENTINEL:
        return False
    if isinstance(old, float) and isinstance(new, float):
        if math.isnan(old) and math.isnan(new):
            return True
    if isinstance(old, (dict, list)) or isinstance(new, (dict, list)):
        try:
            return json.dumps(old, sort_keys=True, default=str) == json.dumps(
                new, sort_keys=True, default=str
            )
        except Exception:  # noqa: BLE001 - 极端对象退化到 ==
            return old == new
    return old == new


def key_tuple(doc: Dict[str, Any], key_fields: Sequence[str]) -> Tuple[Any, ...]:
    return tuple(doc.get(k) for k in key_fields)


def diff_records(
    *,
    old_docs: Iterable[Dict[str, Any]],
    records: Iterable[Dict[str, Any]],
    key_fields: Sequence[str],
    domain: str,
    market: str,
    changed_at: str | None = None,
) -> List[Dict[str, Any]]:
    """纯函数：比较旧文档与待写入记录，返回字段级更正审计行。"""
    old_map = {key_tuple(d, key_fields): d for d in old_docs if d}
    ts = changed_at or datetime.now(timezone.utc).isoformat()
    coll_name = get_collection_name(domain, market)
    rows: List[Dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        key = key_tuple(rec, key_fields)
        old = old_map.get(key)
        if old is None:
            continue
        changed: List[Tuple[str, Any, Any]] = []
        for field, new_val in rec.items():
            if field in _IGNORED_FIELDS:
                continue
            old_val = old.get(field, _SENTINEL)
            if old_val is _SENTINEL:
                if new_val is None:
                    continue
            elif _eq(old_val, new_val):
                continue
            changed.append((field, None if old_val is _SENTINEL else old_val, new_val))
        if not changed:
            continue
        natural_key = {k: rec.get(k) for k in key_fields}
        for field, old_val, new_val in changed:
            rows.append(
                {
                    "rev_id": uuid.uuid4().hex,
                    "collection": coll_name,
                    "domain": domain,
                    "market": market,
                    "natural_key": natural_key,
                    "field": field,
                    "old_value": old_val,
                    "new_value": new_val,
                    "changed_at": ts,
                    "data_source": rec.get("data_source"),
                    "actor": "",
                    "task_id": "",
                }
            )
    return rows


async def record_changes(
    *,
    old_docs: List[Dict[str, Any]],
    records: List[Dict[str, Any]],
    key_fields: Sequence[str],
    domain: str,
    market: str,
) -> int:
    """比较并落库审计行（无变化不写；写失败由调用方决定是否阻断）。"""
    rows = diff_records(
        old_docs=old_docs,
        records=records,
        key_fields=key_fields,
        domain=domain,
        market=market,
    )
    if not rows:
        return 0
    await get_motor_db()[REVISION_COLLECTION].insert_many(rows)
    return len(rows)


async def list_revisions(
    domain: str,
    market: str = "CN",
    *,
    natural_key: Dict[str, Any] | None = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """查询某域/自然键的更正历史（新→旧）。"""
    query: Dict[str, Any] = {"domain": domain, "market": market}
    if natural_key:
        for k, v in natural_key.items():
            query[f"natural_key.{k}"] = v
    cursor = (
        get_motor_db()[REVISION_COLLECTION]
        .find(query, {"_id": 0})
        .sort([("changed_at", -1), ("rev_id", -1)])
        .limit(limit)
    )
    return await cursor.to_list(length=limit)
