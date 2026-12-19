# data-access-exempt: 应用层集合（review_records/improvement_actions/verification_tasks 只读）直查属架构豁免
"""复盘记录与改进动作服务（方向五：学习进化机制）。

职责：
- create_from_verification：读取 verification_tasks，按规则模板生成 review_records 草稿
  （why_right / why_wrong / summary 草稿 + 可控/不可控因素归类初稿，status=draft，幂等）；
- 复盘记录编辑 / 提交 / 审核通过 / 列表查询；
- 改进动作 CRUD（状态/关联 commit/file/验证时间）；
- promote：由复盘记录生成知识条目（pending_review，origin=auto_draft 或 human，
  source 带 verification/task/symbol/as_of），并回填 knowledge_entry_ids。

知识条目的落库与审核交给 `app/services/knowledge_entry_service.py`。
"""

import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from pydantic import ValidationError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.database import get_mongo_db
from app.models.knowledge_entry import (
    ATTRIBUTION_CATEGORIES,
    KnowledgeAttribution,
    KnowledgeEntryCreate,
    KnowledgeSource,
    KnowledgeScene,
)
from app.models.review import (
    REVIEW_VERDICTS,
    ImprovementActionCreate,
    ImprovementActionUpdate,
    PromoteRequest,
    ReviewRecordCreate,
    ReviewRecordUpdate,
)
from app.services.knowledge_entry_service import (
    KnowledgeEntryService,
    KnowledgeValidationError,
    get_knowledge_entry_service,
)

logger = logging.getLogger(__name__)

REVIEW_RECORDS_COLLECTION = "review_records"
IMPROVEMENT_ACTIONS_COLLECTION = "improvement_actions"
VERIFICATION_TASKS_COLLECTION = "verification_tasks"


class ReviewError(Exception):
    """复盘服务异常基类。"""


class ReviewNotFoundError(ReviewError, LookupError):
    """复盘记录/改进动作/验证任务不存在。"""


class ReviewValidationError(ReviewError, ValueError):
    """请求参数/字段校验失败。"""


class ReviewStateError(ReviewError, RuntimeError):
    """状态不允许当前操作。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ts() -> float:
    return time.time()


def _public(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("_id", "created_ts", "updated_ts")}


# ── 验证任务字段 → 复盘初稿映射 ──────────────────────────────────────────────

_VERIFICATION_TO_CONTROL = {
    "data_missing": "data",
    "info_lag": "data",
    "reasoning_bias": "prompt",
    "rule_defect": "rule",
    "model_limit": "other",
    "other": "other",
}
_KNOWN_UNCONTROLLABLE = ("external_event", "market_regime", "other")


def _map_controllable_factor(raw: Any) -> Optional[str]:
    """验证任务因素键/中文标签 → 复盘可控因素枚举。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s in ("data", "prompt", "role", "rule", "flow", "screening", "other"):
        return s
    if s in _VERIFICATION_TO_CONTROL:
        return _VERIFICATION_TO_CONTROL[s]
    # 中文标签（verification.CONTROLLABLE_FACTOR_LABELS 同口径）
    label_map = {
        "数据缺失": "data",
        "信息滞后": "data",
        "推理偏差": "prompt",
        "规则缺陷": "rule",
        "模型局限": "other",
        "其他": "other",
    }
    if s in label_map:
        return label_map[s]
    if s == "外部事件":
        return None  # 归入不可控 external_event
    return "other"


def _map_uncontrollable_factor(raw: Any) -> Optional[str]:
    """不可控因素自由文本 → 复盘不可控因素枚举（external_event/market_regime/other）。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s in _KNOWN_UNCONTROLLABLE:
        return s
    if s in ("外部事件", "黑天鹅", "政策", "突发", "公告", "战争"):
        return "external_event"
    if any(k in s for k in ("大盘", "市场", "行情", "指数", "流动性", "宏观", "经济", "行业", "板块")):
        return "market_regime"
    if any(k in s for k in ("事件", "突发", "政策", "监管", "地缘", "自然灾害")):
        return "external_event"
    return "other"


def _dedupe(values: List[str]) -> List[str]:
    out: List[str] = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return out


def _fmt_num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, (int, float)):
        return f"{round(float(value), 2)}"
    return str(value)


def _confirmed_revision(doc: Dict[str, Any]) -> str:
    """按已确认的审核快照生成稳定版本，不能把机器方向分数当成人工判定。"""
    review = doc.get("review") or {}
    if (
        doc.get("status") not in ("scored", "reviewed")
        or not isinstance(review, dict)
        or review.get("review_status") != "reviewed"
        or review.get("verdict") not in REVIEW_VERDICTS
    ):
        raise ReviewStateError("请先在预测验证中选择判定并确认复核，再生成复盘。")
    snapshot = {
        "verification_id": doc["task_id"],
        "analysis_task_id": doc.get("analysis_task_id"),
        "review": {
            field: review.get(field)
            for field in (
                "verdict", "reason", "controllable_factors", "uncontrollable_factors",
                "reviewer", "reviewed_at",
            )
        },
    }
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _build_draft_fields(doc: Dict[str, Any]) -> Dict[str, Any]:
    """按 verification_tasks 文档生成复盘草稿字段（规则模板，无 LLM）。"""
    review = doc.get("review") if isinstance(doc.get("review"), dict) else {}
    outcome = doc.get("outcome") if isinstance(doc.get("outcome"), dict) else {}
    prelim = doc.get("prelim_score") if isinstance(doc.get("prelim_score"), dict) else {}
    decision = doc.get("decision") if isinstance(doc.get("decision"), dict) else {}

    verdict = review["verdict"]
    direction_hit = prelim.get("direction_hit")
    range_hit = prelim.get("range_hit")
    calibrated = prelim.get("confidence_calibrated")
    signal = decision.get("signal")
    actual = outcome.get("actual_direction")
    ret = outcome.get("return_pct")
    alpha = outcome.get("alpha_pct")
    failure_reason = outcome.get("failure_reason")
    review_reason = str(review.get("reason") or "").strip()
    analysis_summary = str(decision.get("summary") or "").strip()

    why_right_parts: List[str] = []
    if direction_hit is True:
        why_right_parts.append(f"方向判断命中（信号 {signal or '—'}，实际走势 {actual or '—'}）")
    if range_hit is True:
        why_right_parts.append("价格区间/目标价命中")
    if calibrated is True:
        why_right_parts.append("置信度校准良好")
    if isinstance(ret, (int, float)) and ret > 0:
        why_right_parts.append(f"持有期收益 {_fmt_num(ret)}%")
    if isinstance(alpha, (int, float)) and alpha > 0:
        why_right_parts.append(f"超额收益 {_fmt_num(alpha)}%")
    if analysis_summary and verdict in ("accurate", "partial"):
        why_right_parts.append(f"当时结论：{analysis_summary[:200]}")
    if review_reason and verdict == "accurate":
        why_right_parts.append(f"人工审核意见：{review_reason[:200]}")

    why_wrong_parts: List[str] = []
    if direction_hit is False:
        why_wrong_parts.append(f"方向判断偏离（信号 {signal or '—'}，实际走势 {actual or '—'}）")
    if range_hit is False:
        why_wrong_parts.append("价格区间/目标价未命中")
    if calibrated is False:
        why_wrong_parts.append("置信度校准偏差")
    if isinstance(ret, (int, float)) and ret < 0:
        why_wrong_parts.append(f"持有期收益 {_fmt_num(ret)}%")
    if failure_reason:
        why_wrong_parts.append(f"结算失败原因：{str(failure_reason)[:200]}")
    if analysis_summary and verdict in ("inaccurate", "partial"):
        why_wrong_parts.append(f"当时结论：{analysis_summary[:200]}")
    if review_reason and verdict in ("inaccurate", "partial"):
        why_wrong_parts.append(f"人工审核意见：{review_reason[:200]}")

    why_right = "；".join(part.rstrip("。；") for part in why_right_parts) + ("。" if why_right_parts else "")
    why_wrong = "；".join(part.rstrip("。；") for part in why_wrong_parts) + ("。" if why_wrong_parts else "")

    # 可控/不可控因素初稿
    ctrl: List[str] = []
    unctrl: List[str] = []
    raw_ctrl = list(review.get("controllable_factors") or [])
    raw_unctrl = list(review.get("uncontrollable_factors") or [])
    if raw_ctrl or raw_unctrl:
        for item in raw_ctrl:
            key = str(item).strip()
            if key == "external_event":
                unctrl.append("external_event")
                continue
            mapped = _map_controllable_factor(item)
            if mapped:
                ctrl.append(mapped)
        for item in raw_unctrl:
            mapped = _map_uncontrollable_factor(item)
            if mapped:
                unctrl.append(mapped)
    else:
        if direction_hit is True and range_hit is False:
            ctrl.append("rule")
        if calibrated is False:
            ctrl.append("prompt")
        if verdict == "inaccurate" and not ctrl:
            ctrl.append("other")
        if verdict in ("inaccurate", "partial") and outcome.get("settlement_status") == "settled":
            unctrl.append("market_regime")
    ctrl = _dedupe(ctrl)
    unctrl = _dedupe(unctrl)

    direction_text = {True: "命中", False: "偏离"}.get(direction_hit, "未判定")
    summary = (
        f"{doc.get('symbol') or ''}（{doc.get('market') or ''}）"
        f"{doc.get('as_of_date') or ''} {doc.get('horizon') or ''} 期限验证复盘："
        f"判定 {verdict}；方向{direction_text}；"
        f"收益 {_fmt_num(ret)}%；基准 {_fmt_num(outcome.get('benchmark_return_pct'))}%；"
        f"alpha {_fmt_num(alpha)}%。"
    )
    if review_reason:
        summary += f"审核意见：{review_reason[:200]}"
    summary = summary[:600]

    return {
        "verdict": verdict,
        "why_right": why_right,
        "why_wrong": why_wrong,
        "controllable_factors": ctrl,
        "uncontrollable_factors": unctrl,
        "summary": summary,
        "task_id": doc.get("analysis_task_id") or doc.get("task_id"),
    }


def _derive_category(record: Dict[str, Any]) -> str:
    """由复盘记录的可控/不可控因素推导知识归因分类（缺省 other）。"""
    controllable_map = {
        "data": "data_missing",
        "prompt": "reasoning_bias",
        "role": "reasoning_bias",
        "rule": "rule_defect",
        "flow": "rule_defect",
        "screening": "rule_defect",
        "other": "other",
    }
    for f in record.get("controllable_factors") or []:
        cat = controllable_map.get(str(f))
        if cat and cat != "other":
            return cat
    for f in record.get("uncontrollable_factors") or []:
        if str(f) in ("external_event", "market_regime"):
            return "external_event"
    return "other"


def _next_day(date_str: Optional[str]) -> Optional[str]:
    if not date_str:
        return None
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return (d + timedelta(days=1)).isoformat()


class ReviewService:
    """复盘记录与改进动作服务（应用层集合 review_records / improvement_actions）。"""

    def __init__(self, entry_service: Optional[KnowledgeEntryService] = None):
        self.collection = REVIEW_RECORDS_COLLECTION
        self.actions_collection = IMPROVEMENT_ACTIONS_COLLECTION
        self._entry_service = entry_service
        self._indexes_ready = False

    @property
    def entry_service(self) -> KnowledgeEntryService:
        return self._entry_service or get_knowledge_entry_service()

    def _coll(self):
        return get_mongo_db()[self.collection]

    def _actions(self):
        return get_mongo_db()[self.actions_collection]

    def _verification_coll(self):
        return get_mongo_db()[VERIFICATION_TASKS_COLLECTION]

    async def _ensure_indexes(self) -> None:
        if self._indexes_ready:
            return
        try:
            await self._coll().create_index([("record_id", 1)], unique=True, name="idx_rr_id")
            await self._coll().create_index(
                [("verification_id", 1)], name="idx_rr_verification"
            )
            await self._coll().create_index(
                [("status", 1), ("created_ts", -1)], name="idx_rr_status_created"
            )
            await self._actions().create_index(
                [("action_id", 1)], unique=True, name="idx_ia_id"
            )
            await self._actions().create_index(
                [("review_record_id", 1)], name="idx_ia_record"
            )
            self._indexes_ready = True
        except Exception as e:  # noqa: BLE001 - 索引失败不阻断业务
            logger.warning(f"review_records 索引创建失败(忽略): {e}")

    async def _load_record(self, record_id: str) -> Dict[str, Any]:
        doc = await self._coll().find_one({"record_id": record_id})
        if not doc:
            raise ReviewNotFoundError(f"复盘记录不存在: record_id={record_id}")
        return doc

    async def _load_action(self, action_id: str) -> Dict[str, Any]:
        doc = await self._actions().find_one({"action_id": action_id})
        if not doc:
            raise ReviewNotFoundError(f"改进动作不存在: action_id={action_id}")
        return doc

    # ── 复盘记录：由验证任务生成 ───────────────────────────────────────

    async def _confirmed_source(self, verification_id: str) -> tuple[dict, str]:
        source = await self._verification_coll().find_one({"task_id": verification_id})
        if not source:
            raise ReviewNotFoundError(f"验证任务不存在: verification_id={verification_id}")
        return source, _confirmed_revision(source)

    async def _check_source(self, record: dict) -> None:
        """旧记录缺少确认版本时只保留查阅和编辑，不沿用无法复核的结论。"""
        if verification_id := record.get("verification_id"):
            _, version = await self._confirmed_source(verification_id)
            if record.get("source_review_version") != version:
                raise ReviewStateError("验证任务的确认版本已变化或原版本不可核对，请从已确认的验证重新生成复盘。")

    async def _write_record(self, doc: dict, updates: dict) -> dict:
        """只更新读取时的同一状态及修订，避免覆盖已确认或他人刚保存的内容。"""
        before = {key: doc.get(key) for key in ("record_id", "status", "updated_at", "updated_ts")}
        saved = await self._coll().find_one_and_update(
            before, {"$set": updates}, return_document=ReturnDocument.AFTER
        )
        if not saved:
            raise ReviewStateError("复盘记录已发生变化，请刷新后核对再操作。")
        return _public(saved)

    async def create_from_verification(
        self, verification_id: str, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """由人工确认版本生成复盘。同版重试只取已存内容，不覆盖后续编辑。"""
        await self._ensure_indexes()
        vid = str(verification_id or "").strip()
        if not vid:
            raise ReviewValidationError("verification_id 不能为空")
        vdoc, version = await self._confirmed_source(vid)
        draft = _build_draft_fields(vdoc)
        now = _now_iso()
        confirmed_at = vdoc["review"].get("reviewed_at")
        record_id = f"rr-v-{version}"
        doc: Dict[str, Any] = {
            "record_id": record_id,
            "verification_id": vid,
            "source_review_version": version,
            "source_reviewed_at": confirmed_at.isoformat() if isinstance(confirmed_at, datetime) else confirmed_at,
            "task_id": draft["task_id"],
            "symbol": vdoc.get("symbol"),
            "market": vdoc.get("market"),
            "as_of_date": vdoc.get("as_of_date"),
            "horizon": vdoc.get("horizon"),
            "verdict": draft["verdict"],
            "why_right": draft["why_right"],
            "why_wrong": draft["why_wrong"],
            "controllable_factors": draft["controllable_factors"],
            "uncontrollable_factors": draft["uncontrollable_factors"],
            "summary": draft["summary"],
            "knowledge_entry_ids": [],
            "improvement_action_ids": [],
            "status": "draft",
            "created_by": actor,
            "created_at": now,
            "updated_at": now,
            "created_ts": _now_ts(),
            "updated_ts": _now_ts(),
        }
        # 固定 _id 使多进程首次生成也只插入一条，不依赖索引初始化顺序。
        selector = {"_id": record_id}
        try:
            record = await self._coll().find_one_and_update(
                selector, {"$setOnInsert": doc}, upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            record = await self._coll().find_one(selector)
            if record is None:
                raise
        await self._check_source(record)
        return _public(record)

    async def create_review_record(
        self, payload: Any, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """手动创建复盘记录；带 verification_id 时走验证任务草稿（幂等）并叠加显式字段。"""
        await self._ensure_indexes()
        if isinstance(payload, ReviewRecordCreate):
            req = payload
        elif isinstance(payload, dict):
            try:
                req = ReviewRecordCreate.model_validate(payload)
            except ValidationError as e:
                raise ReviewValidationError(f"创建复盘记录参数非法: {e}") from e
        else:
            raise ReviewValidationError(
                f"创建复盘记录参数非法: 期望 ReviewRecordCreate/dict，收到 {type(payload).__name__}"
            )
        if req.verification_id:
            record = await self.create_from_verification(req.verification_id, actor=actor)
            explicit = req.model_fields_set - {"verification_id"}
            if explicit:
                patch = req.model_dump(include=explicit)
                record = await self.update_review_record(record["record_id"], patch, actor=actor)
            return record

        now = _now_iso()
        record_id = f"rr-{uuid.uuid4().hex[:16]}"
        doc: Dict[str, Any] = {
            "record_id": record_id,
            "verification_id": None,
            "task_id": req.task_id,
            "symbol": req.symbol,
            "market": req.market,
            "as_of_date": req.as_of_date,
            "horizon": req.horizon,
            "verdict": req.verdict,
            "why_right": req.why_right,
            "why_wrong": req.why_wrong,
            "controllable_factors": list(req.controllable_factors),
            "uncontrollable_factors": list(req.uncontrollable_factors),
            "summary": req.summary,
            "knowledge_entry_ids": [],
            "improvement_action_ids": [],
            "status": "draft",
            "created_by": actor,
            "created_at": now,
            "updated_at": now,
            "created_ts": _now_ts(),
            "updated_ts": _now_ts(),
        }
        await self._coll().insert_one(doc)
        return _public(doc)

    async def get_review_record(self, record_id: str) -> Dict[str, Any]:
        """返回复盘详情和该记录的最新改进动作，列表查询只携带关联编号。"""
        await self._ensure_indexes()
        record = _public(await self._load_record(record_id))
        # 按动作外键读取，旧记录并发更新丢失的编号也能在详情中恢复。
        cursor = self._actions().find({"review_record_id": record_id}).sort([("created_at", 1), ("_id", 1)])
        record["actions"] = [_public(action) async for action in cursor]
        return record

    async def list_review_records(
        self,
        *,
        status: Optional[str] = None,
        verdict: Optional[str] = None,
        symbol: Optional[str] = None,
        market: Optional[str] = None,
        verification_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        await self._ensure_indexes()
        query: Dict[str, Any] = {}
        if status:
            query["status"] = status
        if verdict:
            query["verdict"] = verdict
        if symbol:
            query["symbol"] = symbol
        if market:
            query["market"] = market.upper()
        if verification_id:
            query["verification_id"] = verification_id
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

    async def update_review_record(
        self, record_id: str, patch: Any, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """编辑复盘记录（approved 不可改；draft/submitted 可改）。"""
        await self._ensure_indexes()
        doc = await self._load_record(record_id)
        if doc.get("status") == "approved":
            raise ReviewStateError(f"复盘记录 {record_id} 已审核通过（approved），不可编辑")
        if isinstance(patch, ReviewRecordUpdate):
            model = patch
        elif isinstance(patch, dict):
            try:
                model = ReviewRecordUpdate.model_validate(patch)
            except ValidationError as e:
                raise ReviewValidationError(f"编辑复盘记录参数非法: {e}") from e
        else:
            raise ReviewValidationError(
                f"编辑复盘记录参数非法: 期望 dict/ReviewRecordUpdate，收到 {type(patch).__name__}"
            )
        raw = model.model_dump(exclude_unset=True)
        updates = {k: v for k, v in raw.items() if v is not None}
        if not updates:
            return _public(doc)
        updates["updated_at"] = _now_iso()
        updates["updated_ts"] = _now_ts()
        return await self._write_record(doc, updates)

    async def submit_review_record(self, record_id: str, actor: Optional[str] = None) -> Dict[str, Any]:
        """提交审核：draft → submitted。"""
        await self._ensure_indexes()
        doc = await self._load_record(record_id)
        if doc.get("status") != "draft":
            raise ReviewStateError(
                f"复盘记录 {record_id} 当前状态 {doc.get('status')}，仅 draft 可提交"
            )
        await self._check_source(doc)
        now = _now_iso()
        updates = {"status": "submitted", "updated_at": now, "updated_ts": _now_ts()}
        return await self._write_record(doc, updates)

    async def approve_review_record(self, record_id: str, actor: Optional[str] = None) -> Dict[str, Any]:
        """审核通过：submitted → approved。"""
        await self._ensure_indexes()
        doc = await self._load_record(record_id)
        if doc.get("status") != "submitted":
            raise ReviewStateError(
                f"复盘记录 {record_id} 当前状态 {doc.get('status')}，仅 submitted 可审核通过"
            )
        await self._check_source(doc)
        now = _now_iso()
        updates = {"status": "approved", "updated_at": now, "updated_ts": _now_ts()}
        return await self._write_record(doc, updates)

    # ── 改进动作 ─────────────────────────────────────────────────────

    async def create_improvement_action(
        self, record_id: str, payload: Any, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """为复盘记录创建改进动作，并回填 record.improvement_action_ids。"""
        await self._ensure_indexes()
        await self._load_record(record_id)
        if isinstance(payload, ImprovementActionCreate):
            req = payload
        elif isinstance(payload, dict):
            try:
                req = ImprovementActionCreate.model_validate(payload)
            except ValidationError as e:
                raise ReviewValidationError(f"创建改进动作参数非法: {e}") from e
        else:
            raise ReviewValidationError(
                f"创建改进动作参数非法: 期望 ImprovementActionCreate/dict，收到 {type(payload).__name__}"
            )
        now = _now_iso()
        action_id = f"act-{uuid.uuid4().hex[:16]}"
        doc: Dict[str, Any] = {
            "action_id": action_id,
            "review_record_id": record_id,
            "type": req.type,
            "target": req.target,
            "description": req.description,
            "acceptance": req.acceptance,
            "status": req.status,
            "linked_commit": req.linked_commit,
            "linked_file": req.linked_file,
            "verified_at": req.verified_at,
            "created_at": now,
            "updated_at": now,
        }
        await self._actions().insert_one(doc)
        await self._coll().update_one(
            {"record_id": record_id},
            {
                "$addToSet": {"improvement_action_ids": action_id},
                "$set": {"updated_at": now, "updated_ts": _now_ts()},
            },
        )
        return _public(doc)

    async def get_improvement_action(self, action_id: str) -> Dict[str, Any]:
        await self._ensure_indexes()
        return _public(await self._load_action(action_id))

    async def update_improvement_action(
        self, action_id: str, patch: Any, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """更新改进动作（状态/关联 commit/file/验证时间等）。"""
        await self._ensure_indexes()
        doc = await self._load_action(action_id)
        if isinstance(patch, ImprovementActionUpdate):
            model = patch
        elif isinstance(patch, dict):
            try:
                model = ImprovementActionUpdate.model_validate(patch)
            except ValidationError as e:
                raise ReviewValidationError(f"更新改进动作参数非法: {e}") from e
        else:
            raise ReviewValidationError(
                f"更新改进动作参数非法: 期望 dict/ImprovementActionUpdate，收到 {type(patch).__name__}"
            )
        raw = model.model_dump(exclude_unset=True)
        updates = {k: v for k, v in raw.items() if v is not None}
        if not updates:
            return _public(doc)
        updates["updated_at"] = _now_iso()
        await self._actions().update_one({"action_id": action_id}, {"$set": updates})
        return _public({**doc, **updates})

    # ── 晋升为知识条目 ───────────────────────────────────────────────

    async def promote(
        self, record_id: str, payload: Any = None, actor: Optional[str] = None
    ) -> Dict[str, Any]:
        """由复盘记录生成知识条目（pending_review）并回填 knowledge_entry_ids。"""
        await self._ensure_indexes()
        record = await self._load_record(record_id)
        await self._check_source(record)
        if payload is None:
            req = PromoteRequest()
        elif isinstance(payload, PromoteRequest):
            req = payload
        elif isinstance(payload, dict):
            try:
                req = PromoteRequest.model_validate(payload)
            except ValidationError as e:
                raise ReviewValidationError(f"晋升知识条目参数非法: {e}") from e
        else:
            raise ReviewValidationError(
                f"晋升知识条目参数非法: 期望 dict/PromoteRequest，收到 {type(payload).__name__}"
            )

        lesson = (req.lesson or "").strip() or str(
            record.get("summary") or record.get("why_wrong") or record.get("why_right") or ""
        ).strip()
        if not lesson:
            raise ReviewValidationError(
                f"复盘记录 {record_id} 缺少可沉淀的经验正文（summary/why_wrong/why_right 均为空），"
                "请在请求中提供 lesson 或先编辑复盘记录"
            )

        category = req.category if req.category in ATTRIBUTION_CATEGORIES else None
        if category is None:
            category = _derive_category(record)

        source = KnowledgeSource(
            type="review",
            task_id=record.get("task_id"),
            verification_id=record.get("verification_id"),
            review_record_id=record_id,
            symbol=record.get("symbol"),
            market=record.get("market"),
            as_of_date=record.get("as_of_date"),
        )
        scene = KnowledgeScene(
            market_regime=req.market_regime,
            industry=req.industry,
            horizon=record.get("horizon"),
            strategy=req.strategy,
            tags=list(req.tags or []),
        )
        attribution = KnowledgeAttribution(
            category=category,
            sub_category=req.sub_category,
            detail=req.detail or record.get("why_wrong") or record.get("why_right") or record.get("summary"),
        )
        markets = [record["market"]] if record.get("market") else []
        horizons = [record["horizon"]] if record.get("horizon") else []
        industries = [req.industry] if req.industry else []
        strategies = [req.strategy] if req.strategy else []
        applicability = dict(req.applicability or {
            "markets": markets,
            "industries": industries,
            "horizons": horizons,
            "strategies": strategies,
        })
        valid_from = req.valid_from if req.valid_from is not None else _next_day(record.get("as_of_date"))
        entry_payload = KnowledgeEntryCreate(
            source=source,
            scene=scene,
            attribution=attribution,
            lesson=lesson,
            applicability=applicability,
            valid_from=valid_from,
            valid_until=req.valid_until,
            confidence=req.confidence if req.confidence is not None else 0.5,
            tags=list(req.tags or []),
            origin=req.origin or "auto_draft",
            review_status="pending_review",
        )
        normalized_payload = entry_payload.model_dump(mode="json")
        normalized_payload["tags"] = sorted(normalized_payload.get("tags") or [])
        normalized_payload["scene"]["tags"] = sorted(normalized_payload["scene"].get("tags") or [])
        for field in ("markets", "industries", "horizons", "strategies"):
            normalized_payload["applicability"][field] = sorted(
                normalized_payload["applicability"].get(field) or []
            )
        canonical = json.dumps(
            {"record_id": record_id, "payload": normalized_payload},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        promotion_key = (
            f"review-promote:{record_id}:"
            f"{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
        )
        try:
            entry = await self.entry_service.create_entry(
                entry_payload,
                actor=actor,
                review_status="pending_review",
                origin=req.origin or "auto_draft",
                idempotency_key=promotion_key,
            )
        except KnowledgeValidationError as e:
            raise ReviewValidationError(str(e)) from e

        await self._coll().update_one(
            {"record_id": record_id},
            {
                "$addToSet": {"knowledge_entry_ids": entry["entry_id"]},
                "$set": {"updated_at": _now_iso(), "updated_ts": _now_ts()},
            },
        )
        updated_record = _public(await self._load_record(record_id))
        return {"entry": entry, "review_record": updated_record}


def get_review_service() -> ReviewService:
    """依赖注入工厂（FastAPI Depends 用）。"""
    return ReviewService()
