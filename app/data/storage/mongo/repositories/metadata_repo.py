"""元数据仓储 — sync_checkpoints / sync_events / source_health / system_configs。

命名迁移（source → data_source）兼容窗口约定：
- 对外标准键为 `data_source`；唯一键仍含 source 的 sync_checkpoints 与
  source_health 同步写同值 `source` 别名，使唯一索引按来源区分；sync_events
  等无此唯一键的集合保持原契约；
- 读/写匹配优先 `data_source`，仅当 `data_source` 缺失或为空时用 legacy
  `source` 兜底；双键同时存在但不一致的矛盾文档不参与匹配，避免串源；
- 并发首次写同源遇 DuplicateKeyError 时，按同一身份条件重试一次并确认命中，
  未命中则抛出；
- 方法名与参数名（如 `source`）是调用方 API，不改；只有文档键是字段方言。
  窗口期结束后移除投影、别名与 legacy 匹配（连同迁移脚本 scripts/rename_metadata_source_field.py）。
"""

from datetime import datetime, timezone
from typing import Dict, List, Optional

from pymongo.errors import DuplicateKeyError

from app.data.storage.mongo.client import get_motor_db

# 标准键/别名缺失、为 null 或为空字符串都视为“未写”。
_EMPTY_SOURCE = {"$in": [None, ""]}


def _standard_source_filter(base: Dict, source: str) -> Dict:
    """仅兼容同值、空或缺失的旧别名，不能把矛盾的双键记录转给另一来源。"""
    return {**base, "data_source": source, "source": {"$in": [None, "", source]}}


def _legacy_source_filter(base: Dict, source: str) -> Dict:
    """仅在标准键缺失或为空时按旧键兜底。"""
    return {**base, "source": source, "data_source": _EMPTY_SOURCE}

def _project_source_compat(doc: Optional[Dict]) -> Optional[Dict]:
    """兼容期读投影：data_source / source 双键互补，原键保留不删。"""
    if doc is None:
        return None
    ds, legacy = doc.get("data_source"), doc.get("source")
    ds_missing = ds is None or ds == ""
    legacy_missing = legacy is None or legacy == ""
    if ds_missing and not legacy_missing:
        doc["data_source"] = legacy
    elif legacy_missing and not ds_missing:
        doc["source"] = ds
    return doc


async def _find_one_compat(coll, base: Dict, source: str) -> Optional[Dict]:
    """先按标准键查，再按 legacy 兜底；返回含双键的投影文档。"""
    for query in (
        _standard_source_filter(base, source),
        _legacy_source_filter(base, source),
    ):
        doc = await coll.find_one(query, {"_id": 0})
        if doc is not None:
            return _project_source_compat(doc)
    return None


async def _update_or_upsert_compat(
    coll, base: Dict, source: str, set_fields: Dict
) -> None:
    """标准键优先、legacy 兜底更新同身份记录，不存在则 upsert 双键文档。

    upsert 因同源并发触发 DuplicateKeyError 时，按同一身份条件重试更新一次；
    重试未命中说明是其他冲突（如矛盾双键占用唯一键），原样抛出。
    """
    primary = _standard_source_filter(base, source)
    legacy = _legacy_source_filter(base, source)
    for query in (primary, legacy):
        result = await coll.update_one(query, {"$set": set_fields})
        if result.matched_count:
            return
    # 旧唯一索引不约束 data_source。若标准键已有矛盾别名，不能再插一条同源记录。
    existing = await coll.find_one({**base, "data_source": source}, {"source": 1})
    if existing and existing.get("source") not in (None, "", source):
        raise ValueError("元数据来源字段冲突，请核对来源别名")
    try:
        await coll.update_one(
            {**base, "source": source, "data_source": source}, {"$set": set_fields}, upsert=True
        )
    except DuplicateKeyError:
        retried = await coll.update_one({"$or": [primary, legacy]}, {"$set": set_fields})
        if not retried.matched_count:
            raise


class MetadataRepo:
    """统一元数据仓储，操作 4 个元数据集合。"""

    # ── sync_checkpoints ──

    async def get_checkpoint(self, market: str, domain: str, source: str) -> Optional[Dict]:
        db = get_motor_db()
        return await _find_one_compat(
            db["sync_checkpoints"], {"market": market, "domain": domain}, source
        )

    async def update_checkpoint(
        self, market: str, domain: str, source: str,
        last_sync_date: str, record_count: int, status: str = "success",
        duration_ms: Optional[int] = None,
        scope: Optional[str] = None,
        trigger: Optional[str] = None,
        symbol: Optional[str] = None,
        trade_count: Optional[int] = None,
    ) -> None:
        db = get_motor_db()
        coll = db["sync_checkpoints"]
        set_fields: Dict = {
            "market": market,
            "domain": domain,
            "data_source": source,
            "source": source,
            "last_sync_date": last_sync_date,
            "last_sync_time": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "record_count": record_count,
        }
        if market == "CN" and domain == "block_trade":
            set_fields["trade_count"] = trade_count
        if duration_ms is not None:
            set_fields["duration_ms"] = duration_ms
        if scope is not None:
            set_fields["scope"] = scope
        if trigger is not None:
            set_fields["trigger"] = trigger
        if symbol is not None:
            set_fields["symbol"] = symbol
        await _update_or_upsert_compat(
            coll, {"market": market, "domain": domain}, source, set_fields
        )

    async def get_all_checkpoints(
        self, market: str, domain: Optional[str] = None,
        trigger: Optional[str] = None,
    ) -> List[Dict]:
        """查询指定市场的所有同步检查点。

        trigger: 仅返回该触发类型的检查点（manual/scheduled），None=不过滤。
        """
        db = get_motor_db()
        coll = db["sync_checkpoints"]
        query: Dict = {"market": market}
        if domain:
            query["domain"] = domain
        if trigger:
            query["trigger"] = trigger
        cursor = coll.find(query, {"_id": 0}).sort("last_sync_time", -1)
        return [_project_source_compat(d) for d in await cursor.to_list(length=None)]

    # ── sync_events ──

    async def insert_event(self, event: Dict) -> None:
        # 兼容收口：尚未改到 data_source 的写入方（如一次性脚本）传 legacy
        # source 键时，在这里补标准键，保证入库事件双键齐全。
        if "data_source" not in event and event.get("source") is not None:
            event["data_source"] = event["source"]
        db = get_motor_db()
        coll = db["sync_events"]
        if "created_at" not in event:
            event["created_at"] = datetime.now(timezone.utc).isoformat()
        await coll.insert_one(event)

    async def get_events(
        self, market: str, domain: Optional[str] = None, limit: int = 50
    ) -> List[Dict]:
        db = get_motor_db()
        coll = db["sync_events"]
        query = {"market": market}
        if domain:
            query["domain"] = domain
        cursor = coll.find(query, {"_id": 0}).sort("created_at", -1).limit(limit)
        return [_project_source_compat(d) for d in await cursor.to_list(length=None)]

    # ── source_health ──

    async def get_health(self, market: str, source: str, domain: str) -> Optional[Dict]:
        db = get_motor_db()
        return await _find_one_compat(
            db["source_health"], {"market": market, "domain": domain}, source
        )

    async def upsert_health(self, market: str, source: str, domain: str, data: Dict) -> None:
        db = get_motor_db()
        coll = db["source_health"]
        # 身份字段以方法参数为准，载荷不得覆盖来源、市场、域。
        set_fields = {
            **data,
            "market": market,
            "domain": domain,
            "data_source": source,
            "source": source,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        await _update_or_upsert_compat(
            coll, {"market": market, "domain": domain}, source, set_fields
        )

    async def get_all_health(self, market: str) -> List[Dict]:
        db = get_motor_db()
        coll = db["source_health"]
        cursor = coll.find({"market": market}, {"_id": 0})
        return [_project_source_compat(d) for d in await cursor.to_list(length=None)]

    # ── system_configs ──

    async def get_config(
        self,
        config_type: str,
        market: str,
        domain: Optional[str] = None,
        config_key: Optional[str] = None,
    ) -> Optional[Dict]:
        db = get_motor_db()
        coll = db["system_configs"]
        query = {"config_type": config_type, "market": market}
        if domain:
            query["domain"] = domain
        if config_key:
            query["config_key"] = config_key
        return await coll.find_one(query, {"_id": 0})

    async def upsert_config(
        self,
        config_type: str,
        market: str,
        domain: str,
        value: Dict,
        updated_by: str = "system",
        config_key: str = "default",
    ) -> None:
        db = get_motor_db()
        coll = db["system_configs"]
        await coll.update_one(
            {
                "config_type": config_type,
                "market": market,
                "domain": domain,
                "config_key": config_key,
            },
            {
                "$set": {
                    "value": value,
                    "config_key": config_key,
                    "updated_by": updated_by,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            },
            upsert=True,
        )
