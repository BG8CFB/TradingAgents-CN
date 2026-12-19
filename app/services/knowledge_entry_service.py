# data-access-exempt: 应用层集合（knowledge_entries/knowledge_entry_revisions/knowledge_injection_logs）直查属架构豁免
"""经验知识条目服务（方向五：学习进化机制与知识库）。

职责：
- 知识条目 CRUD、过滤查询（分页）、版本修订（knowledge_entry_revisions）；
- 生命周期：submit → pending_review，approve / reject / reopen，expire（手动/到期），
  merge（源条目 → merged + superseded_by 目标，citation 合并），conflict（双向标记）；
- 检索与注入：search_entries（仅 approved + as-of 防前视 + 注入长度控制，embedding
  不可用降级关键词过滤并返回 semantic=False）；注入台账 knowledge_injection_logs 记录/查询；
- 索引同步：reindex_entries / 审核通过时写入/更新 Chroma `kb_entries`；
- 效果评估 get_eval：注入任务 vs 未注入任务的方向命中率/平均收益/样本数，以及条目统计。

向量索引/检索实现在数据层 `app/data/knowledge/entries.py`。
"""

import asyncio
import hashlib
import logging
import math
import time
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from app.core.database import get_mongo_db
from app.data.knowledge import entries as kb_entries
from app.data.knowledge.config import KBEmbeddingNotConfigured  # noqa: F401
from app.data.knowledge.util import end_of_day_ts, parse_publish_ts
from app.models.knowledge_entry import (
    KnowledgeEntryCreate,
    KnowledgeEntryUpdate,
)

logger = logging.getLogger(__name__)

ENTRIES_COLLECTION = "knowledge_entries"
REVISIONS_COLLECTION = "knowledge_entry_revisions"
INJECTION_LOGS_COLLECTION = "knowledge_injection_logs"


class KnowledgeError(Exception):
    """知识条目服务异常基类。"""


class KnowledgeNotFoundError(KnowledgeError, LookupError):
    """知识条目不存在。"""


class KnowledgeValidationError(KnowledgeError, ValueError):
    """请求参数/字段校验失败。"""


class KnowledgeStateError(KnowledgeError, RuntimeError):
    """条目状态不允许当前操作。"""


_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_shanghai_iso() -> str:
    """发布可见区间使用上海时间 ISO 串（读侧按同一约定解析）。"""
    return datetime.now(_SHANGHAI_TZ).isoformat()


def _today_str() -> str:
    return datetime.now(_SHANGHAI_TZ).date().isoformat()


def _now_ts() -> float:
    return time.time()


def _public(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        k: v
        for k, v in doc.items()
        if k not in ("_id", "created_ts", "updated_ts", "publication_history")
    }
    return out




def _freeze_publication_lower_bound(
    entry_id: str, doc: Dict[str, Any], set_fields: Dict[str, Any]
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """元数据更新冻结已批准条目的可见下限，返回 (set_fields, filter)。

    旧的 v>1 已批准条目没有 published_at 时可见下限取自 updated_at，单纯抬高
    updated_at 会让历史回放区间漂移。写入前把原可见起点落到 published_at，读取
    侧优先使用该字段。filter 在状态/版本条件外要求 published_at 仍为读取时的值
    （缺失时允许仍缺失或等于刚冻结的值），避免并发版本变更/元数据更新被旧值覆盖；
    调用方在 $set 之外的 $inc 等操作保持不变。
    """
    filt = _state_filter(entry_id, doc)
    existing = doc.get("published_at")
    fields = set_fields
    if doc.get("review_status") == "approved" and not existing:
        start = kb_entries.publication_start(doc)
        if start:
            fields = {**set_fields, "published_at": start}
            filt["$or"] = [{"published_at": None}, {"published_at": start}]
        else:
            filt["published_at"] = None
    elif existing:
        filt["published_at"] = existing
    else:
        filt["published_at"] = None
    return fields, filt


def _publication_entry(doc: Dict[str, Any], now: str) -> Optional[Dict[str, Any]]:
    """生成归档引用；非 approved 条目不可归档。"""
    if doc.get("review_status") != "approved":
        return None
    start = kb_entries.publication_start(doc)
    if not start:
        return None
    return {
        "version": int(doc.get("version") or 1),
        "from_at": start,
        "until_at": now,
    }


def _archive_update(
    set_fields: Dict[str, Any], doc: Dict[str, Any], now: str
) -> Dict[str, Any]:
    """状态/版本变更的 Mongo 更新体：$set 字段 + 必要时同一次 $push 归档引用。"""
    update: Dict[str, Any] = {"$set": set_fields}
    item = _publication_entry(doc, now)
    if item is not None:
        update["$push"] = {"publication_history": item}
    return update


def _state_filter(entry_id: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    """按读取时的状态与版本做条件更新，防止并发覆盖。"""
    filt: Dict[str, Any] = {"entry_id": entry_id}
    if "review_status" in doc:
        filt["review_status"] = doc.get("review_status")
    if "version" in doc:
        filt["version"] = doc.get("version")
    return filt


def _ensure_matched(result: Any, entry_id: str) -> None:
    if getattr(result, "matched_count", 0) != 1:
        raise KnowledgeStateError(f"知识条目 {entry_id} 并发修改冲突，请重试")


def _eval_cutoff(as_of: Optional[str]) -> Optional[float]:
    """日期含整个上海自然日，带时间的输入按精确时点截断。"""
    if as_of is None:
        return None
    ts = end_of_day_ts(as_of) if len(as_of) <= 10 else parse_publish_ts(as_of)
    if ts is None:
        raise KnowledgeValidationError("评估截止日期无效")
    return ts


def _resolved_by(start: Any, end: Any, cutoff: float) -> bool:
    """只有日期粒度的收益按出场日日终可知，无法证明时序的记录不进入历史评估。"""
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        return False
    if first.isoformat() != start or last.isoformat() != end or first > last:
        return False
    return end_of_day_ts(end) <= cutoff


class KnowledgeEntryService:
    """知识条目业务服务（应用层集合 knowledge_entries）。"""

    def __init__(self):
        self.collection = ENTRIES_COLLECTION
        self.revisions_collection = REVISIONS_COLLECTION
        self.logs_collection = INJECTION_LOGS_COLLECTION
        self._indexes_ready = False

    # ── 基础设施 ──────────────────────────────────────────────────────

    def _coll(self):
        return get_mongo_db()[self.collection]

    def _rev_coll(self):
        return get_mongo_db()[self.revisions_collection]

    def _logs_coll(self):
        return get_mongo_db()[self.logs_collection]

    async def _ensure_indexes(self) -> None:
        if self._indexes_ready:
            return
        try:
            await self._coll().create_index([("entry_id", 1)], unique=True, name="idx_kentry_id")
            await self._coll().create_index(
                [("review_status", 1), ("created_ts", -1)], name="idx_kentry_status_created"
            )
            await self._coll().create_index([("source.symbol", 1)], name="idx_kentry_symbol")
            await self._coll().create_index(
                [("source.verification_id", 1)], name="idx_kentry_verification"
            )
            await self._coll().create_index([("source.task_id", 1)], name="idx_kentry_task")
            await self._rev_coll().create_index(
                [("entry_id", 1), ("version", 1)], unique=True, name="idx_krev_entry_version"
            )
            await self._logs_coll().create_index([("task_id", 1)], name="idx_kinj_task")
            await self._logs_coll().create_index([("created_ts", -1)], name="idx_kinj_created")
            self._indexes_ready = True
        except Exception as e:  # noqa: BLE001 - 索引失败不阻断业务
            logger.warning(f"knowledge_entries 索引创建失败(忽略): {e}")

    async def _load(self, entry_id: str) -> Dict[str, Any]:
        doc = await self._coll().find_one({"entry_id": entry_id})
        if not doc:
            raise KnowledgeNotFoundError(f"知识条目不存在: entry_id={entry_id}")
        return doc

    async def _write_revision(self, doc: Dict[str, Any], actor: Optional[str]) -> None:
        snapshot = _public(doc)
        await self._rev_coll().insert_one(
            {
                "entry_id": doc["entry_id"],
                "version": int(doc.get("version") or 1),
                "snapshot": snapshot,
                "actor": actor,
                "created_at": _now_iso(),
            }
        )

    async def _sync_index(self, doc: Dict[str, Any]) -> int:
        """写入/更新单条向量索引；embedding 不可用时跳过（不抛异常）。"""
        try:
            public = _public(doc)
            return await asyncio.to_thread(kb_entries.index_entries, [public])
        except Exception as e:  # noqa: BLE001 - 索引是增强路径
            logger.warning(
                f"[kb-entries] 索引同步跳过 entry_id={doc.get('entry_id')}: {e}"
            )
            return 0

    async def _remove_index(self, entry_id: str) -> None:
        try:
            await asyncio.to_thread(kb_entries.remove_entry, entry_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-entries] 移除索引跳过 entry_id={entry_id}: {e}")

    # ── CRUD ─────────────────────────────────────────────────────────

    async def create_entry(
        self,
        payload: Any,
        actor: Optional[str] = None,
        *,
        review_status: Optional[str] = None,
        origin: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """创建知识条目（默认 draft / human；promote 传 pending_review / auto_draft）。

        idempotency_key 仅供内部调用方（如复盘晋升）使用：由调用方摘要生成确定性
        entry_id，已有同标识条目直接返回，不改其版本/审核状态；并发插入撞唯一索引时
        按同标识回读，其他写入错误原样抛出。
        """
        await self._ensure_indexes()
        if isinstance(payload, KnowledgeEntryCreate):
            req = payload
        elif isinstance(payload, dict):
            data = dict(payload)
            if review_status is not None:
                data["review_status"] = review_status
            if origin is not None:
                data["origin"] = origin
            try:
                req = KnowledgeEntryCreate.model_validate(data)
            except ValidationError as e:
                raise KnowledgeValidationError(f"创建知识条目参数非法: {e}") from e
        else:
            raise KnowledgeValidationError(
                f"创建知识条目参数非法: 期望 KnowledgeEntryCreate/dict，收到 {type(payload).__name__}"
            )
        status = review_status or req.review_status
        if status not in ("draft", "pending_review", "approved", "rejected", "expired", "merged"):
            raise KnowledgeValidationError(f"review_status 非法: {status}")
        deterministic = idempotency_key is not None
        if deterministic:
            key = str(idempotency_key).strip()
            if not key:
                raise KnowledgeValidationError("idempotency_key 不能为空")
            entry_id = f"kb-idem-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}"
            existing = await self._coll().find_one({"entry_id": entry_id})
            if existing is not None:
                return _public(existing)
        else:
            entry_id = f"kb-{uuid.uuid4().hex[:16]}"
        now = _now_iso()
        doc: Dict[str, Any] = {
            "entry_id": entry_id,
            "source": req.source.model_dump(),
            "scene": req.scene.model_dump(),
            "attribution": req.attribution.model_dump(),
            "lesson": req.lesson,
            "applicability": req.applicability.model_dump(),
            "valid_from": req.valid_from,
            "valid_until": req.valid_until,
            "confidence": req.confidence,
            "tags": list(req.tags),
            "version": 1,
            "review_status": status,
            "superseded_by": None,
            "conflict_with": [],
            "origin": origin or req.origin,
            "citation_count": 0,
            "created_at": now,
            "updated_at": now,
            "created_ts": _now_ts(),
            "updated_ts": _now_ts(),
            "reviewed_by": None,
            "reviewed_at": None,
            "publication_history": [],
        }
        try:
            await self._coll().insert_one(doc)
        except DuplicateKeyError:
            if not deterministic:
                raise
            existing = await self._coll().find_one({"entry_id": entry_id})
            if existing is None:
                raise
            return _public(existing)
        await self._write_revision(doc, actor)
        if status == "approved":
            await self._sync_index(doc)
        return _public(doc)

    async def get_entry(self, entry_id: str) -> Dict[str, Any]:
        await self._ensure_indexes()
        return _public(await self._load(entry_id))

    async def list_entries(
        self,
        *,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        market: Optional[str] = None,
        industry: Optional[str] = None,
        horizon: Optional[str] = None,
        attribution_category: Optional[str] = None,
        tag: Optional[str] = None,
        source_type: Optional[str] = None,
        verification_id: Optional[str] = None,
        task_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        await self._ensure_indexes()
        query: Dict[str, Any] = {}
        if status:
            query["review_status"] = status
        if symbol:
            query["source.symbol"] = symbol
        if market:
            query["source.market"] = market.upper()
        if source_type:
            query["source.type"] = source_type
        if verification_id:
            query["source.verification_id"] = verification_id
        if task_id:
            query["source.task_id"] = task_id
        if industry:
            query["scene.industry"] = industry
        if horizon:
            query["scene.horizon"] = horizon
        if attribution_category:
            query["attribution.category"] = attribution_category
        if tag:
            query["$or"] = [{"tags": tag}, {"scene.tags": tag}]
        if date_from or date_to:
            rng: Dict[str, Any] = {}
            if date_from:
                ts = parse_publish_ts(date_from)
                if ts is None:
                    raise KnowledgeValidationError(f"date_from 非法: {date_from}")
                rng["$gte"] = ts
            if date_to:
                ts = end_of_day_ts(date_to) if len(date_to) <= 10 else parse_publish_ts(date_to)
                if ts is None:
                    raise KnowledgeValidationError(f"date_to 非法: {date_to}")
                rng["$lte"] = ts
            query["created_ts"] = rng

        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or 20), 200))
        total = await self._coll().count_documents(query)
        cursor = (
            self._coll()
            .find(query, {"_id": 0})
            .sort("created_ts", -1)
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        items = [_public(d) async for d in cursor]
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    async def update_entry(
        self, entry_id: str, patch: Any, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """编辑条目：有实际变更时递增 version 并写修订快照；approved 同步向量索引。"""
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        if doc.get("review_status") == "merged":
            raise KnowledgeStateError(f"知识条目 {entry_id} 已合并（merged），不可编辑")
        if isinstance(patch, KnowledgeEntryUpdate):
            model = patch
        elif isinstance(patch, dict):
            try:
                model = KnowledgeEntryUpdate.model_validate(patch)
            except ValidationError as e:
                raise KnowledgeValidationError(f"编辑知识条目参数非法: {e}") from e
        else:
            raise KnowledgeValidationError(
                f"编辑知识条目参数非法: 期望 dict/KnowledgeEntryUpdate，收到 {type(patch).__name__}"
            )

        raw = model.model_dump(exclude_unset=True)
        updates: Dict[str, Any] = {}
        for key, value in raw.items():
            if key in ("valid_from", "valid_until"):
                updates[key] = value  # 显式 null 可清空有效期
            elif value is not None:
                updates[key] = value
        if not updates:
            return _public(doc)

        merged = {**doc, **updates}
        if merged.get("valid_from") and merged.get("valid_until") and merged["valid_from"] > merged["valid_until"]:
            raise KnowledgeValidationError(
                f"valid_from({merged['valid_from']}) 不得晚于 valid_until({merged['valid_until']})"
            )
        changed = any(doc.get(k) != merged.get(k) for k in updates)
        if not changed:
            return _public(doc)

        new_version = int(doc.get("version") or 1) + 1
        approved = doc.get("review_status") == "approved"
        now = _now_shanghai_iso() if approved else _now_iso()
        set_fields = {**updates, "version": new_version, "updated_at": now, "updated_ts": _now_ts()}
        if approved:
            set_fields["published_at"] = now
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), _archive_update(set_fields, doc, now)
        )
        _ensure_matched(result, entry_id)
        updated = {**doc, **set_fields}
        await self._write_revision(updated, actor)
        if updated.get("review_status") == "approved":
            await self._sync_index(updated)
        else:
            await self._remove_index(entry_id)
        return _public(updated)

    # ── 生命周期 ─────────────────────────────────────────────────────

    async def submit_entry(self, entry_id: str, actor: Optional[str] = None) -> Dict[str, Any]:
        """提交审核：draft/rejected → pending_review（已 pending_review 幂等返回）。"""
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        status = doc.get("review_status")
        if status == "pending_review":
            return _public(doc)
        if status not in ("draft", "rejected"):
            raise KnowledgeStateError(
                f"知识条目 {entry_id} 当前状态 {status}，仅 draft/rejected 可提交审核"
            )
        now = _now_iso()
        set_fields = {
            "review_status": "pending_review",
            "reviewed_by": None,
            "reviewed_at": None,
            "updated_at": now,
            "updated_ts": _now_ts(),
        }
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), {"$set": set_fields}
        )
        _ensure_matched(result, entry_id)
        return _public({**doc, **set_fields})

    async def approve_entry(self, entry_id: str, actor: Optional[str] = None) -> Dict[str, Any]:
        """审核通过：pending_review → approved，并写入/更新向量索引。

        人工通过的可见起点即 reviewed_at，不冗余写 published_at。
        """
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        if doc.get("review_status") != "pending_review":
            raise KnowledgeStateError(
                f"知识条目 {entry_id} 当前状态 {doc.get('review_status')}，仅 pending_review 可通过审核"
            )
        now = _now_shanghai_iso()
        set_fields = {
            "review_status": "approved",
            "reviewed_by": actor,
            "reviewed_at": now,
            "updated_at": now,
            "updated_ts": _now_ts(),
        }
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), {"$set": set_fields}
        )
        _ensure_matched(result, entry_id)
        updated = {**doc, **set_fields}
        await self._sync_revision_approval(
            entry_id, int(doc.get("version") or 1), updated
        )
        await self._sync_index(updated)
        return _public(updated)

    async def _sync_revision_approval(
        self, entry_id: str, version: int, approved: Dict[str, Any]
    ) -> None:
        """让当前版本修订快照带上批准信息（不新增版本、不改动 actor/created_at）。

        条目文档与修订快照分属两个集合，无跨集合事务：若快照更新失败或旧数据缺失
        同版本修订记录，只记告警，审批状态仍以条目文档为准，快照保留原状。
        """
        try:
            result = await self._rev_coll().update_one(
                {"entry_id": entry_id, "version": version},
                {
                    "$set": {
                        "snapshot.review_status": "approved",
                        "snapshot.reviewed_by": approved.get("reviewed_by"),
                        "snapshot.reviewed_at": approved.get("reviewed_at"),
                        "snapshot.updated_at": approved.get("updated_at"),
                    }
                },
            )
            if getattr(result, "matched_count", 0) != 1:
                logger.warning(
                    f"知识条目 {entry_id} v{version} 修订快照缺失，未写入批准信息"
                )
        except Exception as e:  # noqa: BLE001 - 审批已落库，快照同步失败不回滚
            logger.warning(
                f"知识条目 {entry_id} v{version} 修订快照写入批准信息失败: {e}"
            )

    async def reject_entry(
        self, entry_id: str, actor: Optional[str] = None, comment: Optional[str] = None
    ) -> Dict[str, Any]:
        """审核驳回：pending_review → rejected，并移除向量索引。"""
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        if doc.get("review_status") != "pending_review":
            raise KnowledgeStateError(
                f"知识条目 {entry_id} 当前状态 {doc.get('review_status')}，仅 pending_review 可驳回"
            )
        now = _now_iso()
        set_fields = {
            "review_status": "rejected",
            "reviewed_by": actor,
            "reviewed_at": now,
            "updated_at": now,
            "updated_ts": _now_ts(),
        }
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), {"$set": set_fields}
        )
        _ensure_matched(result, entry_id)
        await self._remove_index(entry_id)
        return _public({**doc, **set_fields})

    async def reopen_entry(self, entry_id: str, actor: Optional[str] = None) -> Dict[str, Any]:
        """重新打开：rejected → draft（可编辑后重新提交）。"""
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        if doc.get("review_status") != "rejected":
            raise KnowledgeStateError(
                f"知识条目 {entry_id} 当前状态 {doc.get('review_status')}，仅 rejected 可重新打开"
            )
        now = _now_iso()
        set_fields = {
            "review_status": "draft",
            "reviewed_by": None,
            "reviewed_at": None,
            "updated_at": now,
            "updated_ts": _now_ts(),
        }
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), {"$set": set_fields}
        )
        _ensure_matched(result, entry_id)
        return _public({**doc, **set_fields})

    async def review_entry(
        self,
        entry_id: str,
        action: str,
        actor: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> Dict[str, Any]:
        """审核动作分发（submit / approve / reject / reopen）。"""
        if action == "submit":
            return await self.submit_entry(entry_id, actor=actor)
        if action == "approve":
            return await self.approve_entry(entry_id, actor=actor)
        if action == "reject":
            return await self.reject_entry(entry_id, actor=actor, comment=comment)
        if action == "reopen":
            return await self.reopen_entry(entry_id, actor=actor)
        raise KnowledgeValidationError(f"未知审核动作: {action}")

    async def expire_entry(
        self, entry_id: str, actor: Optional[str] = None, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        """手动失效：review_status → expired，并移除向量索引。"""
        await self._ensure_indexes()
        doc = await self._load(entry_id)
        if doc.get("review_status") == "merged":
            raise KnowledgeStateError(f"知识条目 {entry_id} 已合并（merged），不可失效")
        if doc.get("review_status") == "expired":
            return _public(doc)
        now = _now_shanghai_iso()
        set_fields = {
            "review_status": "expired",
            "updated_at": now,
            "updated_ts": _now_ts(),
            "expire_reason": reason,
            "expired_by": actor,
        }
        result = await self._coll().update_one(
            _state_filter(entry_id, doc), _archive_update(set_fields, doc, now)
        )
        _ensure_matched(result, entry_id)
        await self._remove_index(entry_id)
        return _public({**doc, **set_fields})

    async def expire_due(self, as_of: Optional[str] = None) -> int:
        """按 valid_until 批量标记到期条目（valid_until < as_of 的 approved 条目）。"""
        await self._ensure_indexes()
        day = as_of or _today_str()
        cursor = self._coll().find(
            {
                "review_status": "approved",
                "valid_until": {"$ne": None, "$lt": day},
            },
            {
                "entry_id": 1,
                "version": 1,
                "review_status": 1,
                "published_at": 1,
                "reviewed_at": 1,
                "created_at": 1,
                "updated_at": 1,
            },
        )
        docs = [d async for d in cursor if d.get("entry_id")]
        if not docs:
            return 0
        now = _now_shanghai_iso()
        expired_ids: List[str] = []
        for doc in docs:
            eid = doc["entry_id"]
            set_fields = {
                "review_status": "expired",
                "updated_at": now,
                "updated_ts": _now_ts(),
                "expire_reason": "valid_until",
            }
            filt = {
                "entry_id": eid,
                "review_status": "approved",
                "valid_until": {"$ne": None, "$lt": day},
            }
            if "version" in doc:
                filt["version"] = doc["version"]
            result = await self._coll().update_one(
                filt, _archive_update(set_fields, doc, now)
            )
            if getattr(result, "matched_count", 0) == 1:
                expired_ids.append(eid)
        for eid in expired_ids:
            await self._remove_index(eid)
        return len(expired_ids)

    async def merge_entry(
        self, source_id: str, target_id: str, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """合并：源条目 → merged + superseded_by=target，citation_count 并入目标。"""
        await self._ensure_indexes()
        if not target_id:
            raise KnowledgeValidationError("target_entry_id 不能为空")
        if source_id == target_id:
            raise KnowledgeValidationError("不能将条目合并到自身")
        source = await self._load(source_id)
        target = await self._load(target_id)
        if source.get("review_status") == "merged":
            if source.get("superseded_by") == target_id:
                return {"source": _public(source), "target": _public(target)}
            raise KnowledgeStateError(
                f"知识条目 {source_id} 已合并到 {source.get('superseded_by')}"
            )
        if target.get("review_status") == "merged":
            raise KnowledgeStateError(f"目标条目 {target_id} 已被合并，不可作为合并目标")

        now = _now_shanghai_iso()
        source_citations = int(source.get("citation_count") or 0)
        target_citations = int(target.get("citation_count") or 0)
        src_fields = {
            "review_status": "merged",
            "superseded_by": target_id,
            "citation_count": 0,
            "updated_at": now,
            "updated_ts": _now_ts(),
        }
        tgt_fields, tgt_filter = _freeze_publication_lower_bound(
            target_id,
            target,
            {"updated_at": now, "updated_ts": _now_ts()},
        )
        src_result = await self._coll().update_one(
            _state_filter(source_id, source), _archive_update(src_fields, source, now)
        )
        _ensure_matched(src_result, source_id)
        tgt_result = await self._coll().update_one(
            tgt_filter,
            {"$set": tgt_fields, "$inc": {"citation_count": source_citations}},
        )
        _ensure_matched(tgt_result, target_id)
        await self._remove_index(source_id)
        updated_target = {
            **target,
            **tgt_fields,
            "citation_count": target_citations + source_citations,
        }
        if updated_target.get("review_status") == "approved":
            await self._sync_index(updated_target)
        return {"source": _public({**source, **src_fields}), "target": _public(updated_target)}

    async def mark_conflict(
        self, entry_id: str, other_entry_id: str, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """标记冲突：双向写入 conflict_with（去重）。"""
        await self._ensure_indexes()
        if not other_entry_id:
            raise KnowledgeValidationError("other_entry_id 不能为空")
        if entry_id == other_entry_id:
            raise KnowledgeValidationError("不能将条目标记为与自身冲突")
        doc = await self._load(entry_id)
        other = await self._load(other_entry_id)
        now = _now_iso()
        c1 = list(doc.get("conflict_with") or [])
        if other_entry_id not in c1:
            c1.append(other_entry_id)
        c2 = list(other.get("conflict_with") or [])
        if entry_id not in c2:
            c2.append(entry_id)
        fields1, filter1 = _freeze_publication_lower_bound(
            entry_id,
            doc,
            {"conflict_with": c1, "updated_at": now, "updated_ts": _now_ts()},
        )
        fields2, filter2 = _freeze_publication_lower_bound(
            other_entry_id,
            other,
            {"conflict_with": c2, "updated_at": now, "updated_ts": _now_ts()},
        )
        res1 = await self._coll().update_one(filter1, {"$set": fields1})
        _ensure_matched(res1, entry_id)
        res2 = await self._coll().update_one(filter2, {"$set": fields2})
        _ensure_matched(res2, other_entry_id)
        return _public({**doc, **fields1})

    async def get_revisions(self, entry_id: str) -> List[Dict[str, Any]]:
        """修订历史（按 version 升序）。"""
        await self._ensure_indexes()
        await self._load(entry_id)
        cursor = self._rev_coll().find({"entry_id": entry_id}, {"_id": 0}).sort("version", 1)
        return [d async for d in cursor]

    # ── 检索与索引 ───────────────────────────────────────────────────

    async def search_entries(self, query: str = "", as_of: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """检索已审核通过且未过期的经验条目（线程池执行同步数据层检索）。

        数据层对非法 as_of 抛 ValueError，这里转为 KnowledgeValidationError，
        使路由按参数错误（4xx）返回而非 500。
        """
        await self._ensure_indexes()
        try:
            return await asyncio.to_thread(kb_entries.search_entries, query, as_of, **kwargs)
        except KnowledgeValidationError:
            raise
        except ValueError as e:
            raise KnowledgeValidationError(f"检索参数非法: {e}") from e

    async def reindex_entries(self) -> Dict[str, Any]:
        """重建条目向量索引：清空集合后写入全部 approved 条目。"""
        await self._ensure_indexes()
        docs = [d async for d in self._coll().find({}, {"_id": 0})]
        approved = [_public(d) for d in docs if d.get("review_status") == "approved"]

        def _rebuild() -> Dict[str, Any]:
            try:
                kb_entries.clear_index()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[kb-entries] 清空索引失败: {e}")
            if not approved:
                return {"indexed": 0, "total": len(docs), "error": None}
            try:
                n = kb_entries.index_entries(approved)
                return {"indexed": n, "total": len(docs), "error": None}
            except KBEmbeddingNotConfigured as e:
                return {"indexed": 0, "total": len(docs), "error": str(e)}
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[kb-entries] 重建索引失败: {e}")
                return {"indexed": 0, "total": len(docs), "error": str(e)}

        result = await asyncio.to_thread(_rebuild)
        result["approved"] = len(approved)
        return result

    async def index_status(self) -> Dict[str, Any]:
        """当前条目向量集合计数。"""
        try:
            count = await asyncio.to_thread(kb_entries.index_count)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-entries] 读取索引计数失败: {e}")
            count = 0
        return {"collection": kb_entries.ENTRY_COLLECTION, "indexed_count": count}

    # ── 注入台账 ─────────────────────────────────────────────────────

    async def record_injection(
        self,
        task_id: Optional[str] = None,
        entry_ids: Optional[List[str]] = None,
        scores: Optional[List[float]] = None,
        injected_chars: int = 0,
        symbol: Optional[str] = None,
        as_of: Optional[str] = None,
        agent_key: Optional[str] = None,
        entry_versions: Optional[List[int]] = None,
        entry_previews: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """记录一次知识注入（写 knowledge_injection_logs + 递增 citation_count）。

        `entry_versions` / `entry_previews` 可选，与 `entry_ids` 顺序对齐；缺省时由
        数据层按当前条目补全并冻结。
        """
        await self._ensure_indexes()
        doc = await asyncio.to_thread(
            kb_entries.record_injection,
            task_id,
            list(entry_ids or []),
            list(scores or []),
            int(injected_chars or 0),
            symbol,
            as_of,
            agent_key,
            entry_versions=list(entry_versions) if entry_versions is not None else None,
            entry_previews=list(entry_previews) if entry_previews is not None else None,
        )
        if doc is None:
            return None
        return {k: v for k, v in doc.items() if k != "_id"}

    async def list_injection_logs(
        self,
        task_id: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """查询注入台账（最新在前；as_of 截断 created_ts）。"""
        await self._ensure_indexes()
        until_ts = None
        if as_of:
            until_ts = end_of_day_ts(as_of) if len(as_of) <= 10 else parse_publish_ts(as_of)
        return await asyncio.to_thread(
            kb_entries.query_injection_logs, task_id, symbol, limit, None, until_ts
        )

    # ── 效果评估 ─────────────────────────────────────────────────────

    @staticmethod
    def _group_stats(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(items)
        hit_items = [i for i in items if isinstance(i.get("direction_hit"), bool)]
        hit_n = sum(1 for i in hit_items if i["direction_hit"])
        rets = [
            float(i["return_pct"])
            for i in items
            if isinstance(i.get("return_pct"), (int, float))
            and not isinstance(i["return_pct"], bool) and math.isfinite(i["return_pct"])
        ]
        return {
            "n": n,
            "hit_n": hit_n,
            "hit_denominator": len(hit_items),
            "hit_rate": round(hit_n / len(hit_items), 4) if hit_items else None,
            "return_n": len(rets),
            "avg_return_pct": round(sum(rets) / len(rets), 4) if rets else None,
        }

    async def _load_outcomes(self, as_of: Optional[str]) -> List[Dict[str, Any]]:
        """读取验证任务（带 task 别名）与在线结算的方向命中/收益结果。"""
        db = get_mongo_db()
        cutoff = _eval_cutoff(as_of)
        cutoff_date = (
            datetime.fromtimestamp(cutoff, ZoneInfo("Asia/Shanghai")).date().isoformat()
            if cutoff is not None else None
        )
        outcomes: List[Dict[str, Any]] = []
        seen = set()

        vquery: Dict[str, Any] = {"status": {"$in": ["scored", "reviewed"]}}
        if cutoff_date:
            vquery["as_of_date"] = {"$lte": cutoff_date}
            vquery["outcome.exit_date"] = {"$lte": cutoff_date}
            # 出场日不代表系统已经知道结果。旧记录以最后更新时点作保守上界。
            available = {"$lte": datetime.fromtimestamp(cutoff, timezone.utc)}
            vquery["$or"] = [
                {"scored_at": available},
                {"scored_at": {"$exists": False}, "updated_at": available},
            ]
        # 评估只需要结果和来源，不读取长报告、事件列表或审核意见。
        verification_fields = {
            "_id": 0, "task_id": 1, "analysis_task_id": 1, "as_of_date": 1,
            "decision.summary_fallback": 1, "decision.signal_source": 1, "decision.signal": 1,
            "prelim_score.direction_hit": 1, "outcome.exit_date": 1, "outcome.return_pct": 1,
        }
        async for doc in db["verification_tasks"].find(vquery, verification_fields):
            decision = doc.get("decision") if isinstance(doc.get("decision"), dict) else {}
            # 兼容未记录标记的旧任务。明确为占位摘要时只认可独立交易决策。
            if decision.get("summary_fallback") is True and (
                decision.get("signal_source") != "decision" or decision.get("signal") not in ("Buy", "Sell", "Hold")
            ):
                continue
            prelim = doc.get("prelim_score") or {}
            outcome = doc.get("outcome") or {}
            if cutoff is not None and not _resolved_by(doc.get("as_of_date"), outcome.get("exit_date"), cutoff):
                continue
            direction_hit = prelim.get("direction_hit")
            return_pct = outcome.get("return_pct")
            if direction_hit is None and return_pct is None:
                continue
            aliases = [str(a) for a in (doc.get("task_id"), doc.get("analysis_task_id")) if a]
            for a in aliases:
                seen.add(a)
            outcomes.append(
                {
                    "task_ids": aliases,
                    "direction_hit": direction_hit,
                    "return_pct": return_pct,
                    "source": "verification",
                }
            )

        squery: Dict[str, Any] = {
            "status": "settled",
            "channel": {"$ne": "backtest"},
        }
        if cutoff_date:
            squery["decision_date"] = {"$lte": cutoff_date}
            squery["exit_date"] = {"$lte": cutoff_date}
            squery["settled_at"] = {"$lte": datetime.fromtimestamp(cutoff, timezone.utc)}
        settlement_fields = {
            "_id": 0, "task_id": 1, "decision_date": 1, "exit_date": 1,
            "direction_hit": 1, "return_pct": 1,
        }
        async for doc in db["decision_settlements"].find(squery, settlement_fields):
            if cutoff is not None and not _resolved_by(doc.get("decision_date"), doc.get("exit_date"), cutoff):
                continue
            task_id = str(doc.get("task_id") or "")
            if not task_id or task_id in seen:
                continue
            direction_hit = doc.get("direction_hit")
            return_pct = doc.get("return_pct")
            if direction_hit is None and return_pct is None:
                continue
            outcomes.append(
                {
                    "task_ids": [task_id],
                    "direction_hit": direction_hit,
                    "return_pct": return_pct,
                    "source": "settlement",
                }
            )
        return outcomes

    async def get_eval(self, as_of: Optional[str] = None) -> Dict[str, Any]:
        """效果评估：注入任务 vs 未注入任务的方向命中率/平均收益/样本数 + 条目统计。"""
        await self._ensure_indexes()
        cutoff_ts = _eval_cutoff(as_of)
        # 列表接口最多返回 1000 条。评估须遍历全部台账，否则早期注入任务会被误归为对照组。
        query = {"created_ts": {"$lte": cutoff_ts}} if cutoff_ts is not None else {}
        logs = self._logs_coll().find(
            query, {"task_id": 1, "entry_ids": 1, "entry_versions": 1, "entry_previews": 1, "_id": 0}
        )
        base = {
            "has_data": False,
            "note": "",
            "as_of": as_of,
            "log_count": 0,
        }
        log_task_ids = set()
        entry_inj_count: Dict[str, int] = {}
        entry_tasks: Dict[str, set] = {}
        snapshots: Dict[str, Optional[tuple[int, str]]] = {}
        async for log in logs:
            ids = log.get("entry_ids")
            if not isinstance(ids, list):
                continue
            unique = set()
            for index, value in enumerate(ids):
                if not isinstance(value, str) or not (eid := value.strip()):
                    continue
                unique.add(eid)
                # 按编号去重计数前先逐项核对。任何一次缺失或冲突都不能用其他次的正文代替。
                snapshot = kb_entries.frozen_injection_snapshot(log, index)
                if snapshots.setdefault(eid, snapshot) != snapshot:
                    snapshots[eid] = None
            if not unique:
                continue
            base["log_count"] += 1
            tid = str(log.get("task_id") or "").strip()
            if tid:
                log_task_ids.add(tid)
            for eid in unique:
                entry_inj_count[eid] = entry_inj_count.get(eid, 0) + 1
                if tid:
                    entry_tasks.setdefault(eid, set()).add(tid)

        if not base["log_count"]:
            base["note"] = (
                f"截至 {as_of} 暂无知识注入记录，无法评估知识注入效果"
                if as_of
                else "暂无知识注入记录，无法评估知识注入效果（请先执行带经验注入的分析/验证任务）"
            )
        outcomes = await self._load_outcomes(as_of)
        injected_group: List[Dict[str, Any]] = []
        not_injected_group: List[Dict[str, Any]] = []
        # 记录原始标识覆盖率，同时将验证号、关联分析号映射到同一条结果。
        results_by_id: dict[str, set[int]] = {}
        for index, item in enumerate(outcomes):
            matched_ids = log_task_ids.intersection(item["task_ids"])
            if matched_ids:
                for task_id in matched_ids:
                    results_by_id.setdefault(task_id, set()).add(index)
                injected_group.append(item)
            else:
                not_injected_group.append(item)

        injected_stats = self._group_stats(injected_group)
        not_injected_stats = self._group_stats(not_injected_group)

        hit_diff = None
        if injected_stats["hit_rate"] is not None and not_injected_stats["hit_rate"] is not None:
            hit_diff = round(injected_stats["hit_rate"] - not_injected_stats["hit_rate"], 4)
        ret_diff = None
        if injected_stats["avg_return_pct"] is not None and not_injected_stats["avg_return_pct"] is not None:
            ret_diff = round(injected_stats["avg_return_pct"] - not_injected_stats["avg_return_pct"], 4)

        # citation_count 是历史注入计数；无法据此断言正文实际引用。
        entries_map: Dict[str, Dict[str, Any]] = {}
        if entry_inj_count:
            entry_filter: Dict[str, Any] = {"entry_id": {"$in": list(entry_inj_count)}}
            if cutoff_ts is not None:
                # 条目后续可能改写正文或审核状态，不将当前版本倒灌到旧评估中。
                entry_filter["updated_ts"] = {"$lte": cutoff_ts}
            async for doc in self._coll().find(
                entry_filter, {"_id": 0, "entry_id": 1, "review_status": 1, "citation_count": 1}
            ):
                entries_map[str(doc["entry_id"])] = doc

        entry_stats: List[Dict[str, Any]] = []
        for eid, count in sorted(entry_inj_count.items(), key=lambda kv: (-kv[1], kv[0])):
            doc = entries_map.get(eid) or {}
            snapshot = snapshots[eid]
            task_ids = entry_tasks.get(eid) or set()
            indices = {i for task_id in task_ids for i in results_by_id.get(task_id, ())}
            stats = self._group_stats([outcomes[i] for i in sorted(indices)])
            entry_stats.append(
                {
                    "entry_id": eid,
                    "lesson_preview": snapshot[1] if snapshot else "",
                    "injection_count": count,
                    "cited_count": count if cutoff_ts is not None else int(doc.get("citation_count") or 0),
                    "review_status": doc.get("review_status"),
                    "task_n": stats["n"],
                    "hit_denominator": stats["hit_denominator"],
                    "return_n": stats["return_n"],
                    "hit_n": stats["hit_n"],
                    "hit_rate": stats["hit_rate"],
                    "avg_return_pct": stats["avg_return_pct"],
                }
            )

        if base["log_count"] and not injected_group:
            base["note"] = "已有注入记录，但尚无可匹配的已评分验证或已结算分析结果。"
        base.update(
            {
                "has_data": base["log_count"] > 0,
                "injected_task_n": len(log_task_ids),
                "unmatched_task_n": len(log_task_ids - results_by_id.keys()),
                "injected": injected_stats,
                "not_injected": not_injected_stats,
                "lift": {"hit_rate_diff": hit_diff, "avg_return_diff": ret_diff},
                "entries": entry_stats,
            }
        )
        return base


def get_knowledge_entry_service() -> KnowledgeEntryService:
    """依赖注入工厂（FastAPI Depends 用）。"""
    return KnowledgeEntryService()
