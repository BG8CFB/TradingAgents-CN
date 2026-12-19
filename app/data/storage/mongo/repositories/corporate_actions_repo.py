"""公司行为仓储 — CN 已实施事件与 HK/US 历史兼容。"""

from dataclasses import fields
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from pymongo import UpdateOne

from app.data.core.as_of import (
    as_of_timestamp,
    is_record_visible,
    mongo_as_of_filter,
    normalize_as_of,
)
from app.data.schema.domains.corporate_actions import CorporateActionsSchema
from app.data.storage.mongo.bulk_utils import batched_bulk_write
from app.data.storage.mongo.repositories.base import MongoBaseRepo
from app.data.storage.mongo.repositories.key_spec import (
    build_filter,
    get_domain_key,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_VERSION_FIELD = "_ca_versions"
_PRIVATE_FIELDS = ("_ca_versions", "_id")
_KEY_FIELDS = get_domain_key("corporate_actions")
_SCHEMA_FIELDS = tuple(f.name for f in fields(CorporateActionsSchema))
_COMPARE_FIELDS = tuple(
    name for name in _SCHEMA_FIELDS if name != "updated_at"
)

def _is_empty(value: Any) -> bool:
    """缺失、None 与空字符串在业务比较与快照中按空值等价处理。"""
    return value is None or (isinstance(value, str) and value == "")


def _snapshot(record: Dict[str, Any]) -> Dict[str, Any]:
    """按 CorporateActionsSchema + CommonFields 取完整业务快照。"""
    return {
        name: record[name]
        for name in _SCHEMA_FIELDS
        if name in record and not _is_empty(record[name])
    }


def _as_of_cutoff_utc(as_of: str) -> datetime:
    """把项目秒精度的北京时间上限换算成 UTC datetime。"""
    ts = as_of_timestamp(as_of)
    if not ts:
        raise ValueError(f"非法 as_of: {as_of!r}")
    local = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=_SHANGHAI
    )
    return local.astimezone(timezone.utc)


def _versions_expr() -> Dict[str, Any]:
    """未版本化的历史数据按首次观测的快照处理。"""
    field = f"${_VERSION_FIELD}"
    return {"$cond": [{"$isArray": field}, field, []]}


def _restore_history_stage(cutoff: datetime) -> Dict[str, Any]:
    """同秒写入按该秒结束时的状态读取，刚好在下一秒发生的更正不可见。"""
    candidates = {
        "$filter": {
            "input": _versions_expr(),
            "as": "ver",
            "cond": {"$and": [
                {"$eq": [{"$type": "$$ver.until"}, "date"]},
                {"$gte": ["$$ver.until", cutoff + timedelta(seconds=1)]},
                {"$eq": [{"$type": "$$ver.doc"}, "object"]},
            ]},
            "limit": 1,
        }
    }
    return {"$replaceWith": {"$let": {
        "vars": {"first": {"$arrayElemAt": [candidates, 0]}},
        "in": {"$ifNull": ["$$first.doc", "$$ROOT"]},
    }}}


def _business_entries(doc: Any) -> Dict[str, Any]:
    """构造忽略空值与键序的业务键值对；分项按事件顺序对应，仅规范其对象键序。"""
    selected = {"$filter": {
        "input": {"$objectToArray": doc},
        "as": "kv",
        "cond": {"$and": [
            {"$in": ["$$kv.k", list(_COMPARE_FIELDS)]},
            {"$ne": ["$$kv.v", None]},
            {"$ne": ["$$kv.v", ""]},
        ]},
    }}
    ordered_components = {"$map": {
        "input": "$$kv.v",
        "as": "part",
        "in": {"$cond": [
            {"$eq": [{"$type": "$$part"}, "object"]},
            {"$sortArray": {"input": {"$objectToArray": "$$part"}, "sortBy": {"k": 1}}},
            "$$part",
        ]},
    }}
    return {"$map": {
        "input": selected,
        "as": "kv",
        "in": {"$cond": [
            {"$and": [{"$eq": ["$$kv.k", "components"]}, {"$isArray": "$$kv.v"}]},
            {"k": "components", "v": ordered_components},
            "$$kv",
        ]},
    }}


def _versioned_update_pipeline(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """用同一次原子更新保存旧业务快照与新值，任何版本都不递归携带历史数组。"""
    incoming = {"$literal": snapshot}
    same = {"$setEquals": [_business_entries("$$ROOT"), _business_entries(incoming)]}
    # upsert 对不存在的记录先填入过滤器的唯一键；它不是可回放的旧记录。
    old_fields = {"$filter": {
        "input": {"$objectToArray": "$$ROOT"},
        "as": "kv",
        "cond": {"$not": [{"$in": ["$$kv.k", list(_PRIVATE_FIELDS)]}]},
    }}
    existing = {"$gt": [{"$size": old_fields}, len(_KEY_FIELDS)]}
    versions = _versions_expr()
    history = {"$cond": [
        existing,
        {"$concatArrays": [
            versions, [{"until": "$$NOW", "doc": {"$arrayToObject": old_fields}}],
        ]},
        versions,
    ]}
    # 业务内容未变时保留历史扩展字段与原始键序，只更新实际提供的采集时间。
    metadata = {"updated_at": snapshot["updated_at"]} if "updated_at" in snapshot else {}
    unchanged = {"$mergeObjects": ["$$ROOT", {"$literal": metadata}]}
    return [{"$replaceWith": {"$cond": [
        {"$and": [existing, same]},
        unchanged,
        {"$mergeObjects": [incoming, {"_id": "$_id", _VERSION_FIELD: history}]},
    ]}}]


class CorporateActionsRepo(MongoBaseRepo):

    domain = "corporate_actions"

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        """CN 写入按业务字段原子追加旧版本并整快照替换；港美沿用基类。

        调用方不得注入内部版本数组；审计仍走独立 data_revisions 旁路。
        """
        for rec in records:
            if isinstance(rec, dict) and _VERSION_FIELD in rec:
                raise ValueError(
                    "调用方不得注入内部版本字段 _ca_versions"
                )
        if str(market).upper() != "CN":
            return await super().upsert_many(records, market)
        if not records:
            return 0
        coll = self._coll(market)
        ops = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            try:
                filter_doc = build_filter(self.domain, rec)
            except KeyError:
                continue
            pipeline = _versioned_update_pipeline(_snapshot(rec))
            ops.append(UpdateOne(filter_doc, pipeline, upsert=True))
        if not ops:
            return 0
        await self._audit_revisions(coll, market, records)
        return await batched_bulk_write(coll, ops)

    def visibility_pipeline(
        self, market: str, query: Dict, as_of: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """公司行为读取管道：先匹配，再按 as_of 恢复历史版本并清理私有字段，最后下推可见性。

        不包含排序与投影，由调用方在返回的管道后追加。
        """
        normalized = normalize_as_of(as_of)
        stages: List[Dict[str, Any]] = [{"$match": query}]
        if str(market).upper() == "CN" and normalized:
            stages.append(
                _restore_history_stage(_as_of_cutoff_utc(normalized))
            )
        stages.append({"$unset": list(_PRIVATE_FIELDS)})
        if normalized:
            visibility = mongo_as_of_filter(
                self.domain, normalized, market=market
            )
            if visibility:
                stages.append({"$match": visibility})
        return stages

    async def get_by_symbol_and_range(
        self, symbol: str, market: str, start_date: str, end_date: str,
        *, as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol + ex_date 闭区间读取（ex_date 降序，不含内部字段）。

        走 visibility_pipeline 先恢复 as_of 时点已知版本，再按所选版本的
        公告日与除权日过滤；CN 强制双日期，港美股沿用单日期口径。
        """
        query: Dict = {
            "symbol": symbol,
            "ex_date": {"$gte": start_date, "$lte": end_date},
        }
        pipeline = self.visibility_pipeline(market, query, as_of=as_of)
        pipeline.append({"$sort": {"ex_date": -1}})
        rows = await self._coll(market).aggregate(pipeline).to_list(
            length=None
        )
        if as_of:
            normalized = normalize_as_of(as_of)
            if normalized:
                rows = [
                    row for row in rows
                    if is_record_visible(
                        self.domain, row, normalized, market=market
                    )
                ]
        return rows
