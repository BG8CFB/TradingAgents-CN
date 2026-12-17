"""经验知识条目：向量索引（Chroma `kb_entries`）+ 检索（as-of 防前视）+ 注入台账。

与新闻语料（`kb_news_{market}`）分开：这里是经人工审核通过的历史经验/教训条目，
供后续分析按场景检索注入，并受 as-of 时点隔离约束。

分层与 `retrieval.py` 一致：同步实现（Chroma / embedding 为阻塞调用），
调用方负责放线程池。embedding 未配置或检索异常时，降级为 Mongo 关键词/标签过滤
（返回 semantic=False），不抛未处理异常。

as-of 语义：
- `created_ts <= as_of`（as_of 为日期时取当日 23:59:59 Asia/Shanghai）
- `valid_from_ts <= as_of`（有 valid_from 时）
- `as_of <= valid_until_ts`（有 valid_until 且已过期则排除）
- 仅 `review_status == "approved"` 的条目可被检索

注入日志写 `knowledge_injection_logs`（同步 pymongo，供分析工作线程直接调用）。
"""

import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.data.knowledge.config import embed_texts
from app.data.knowledge.util import end_of_day_ts, parse_publish_ts

logger = logging.getLogger(__name__)

ENTRY_COLLECTION = "kb_entries"
ENTRY_MONGO_COLLECTION = "knowledge_entries"
INJECTION_LOG_COLLECTION = "knowledge_injection_logs"

DEFAULT_TOP_K = 3
DEFAULT_MAX_CHARS = 1500
DEFAULT_MIN_SCORE = 0.35

# valid_until 为空时写入 Chroma 的“永不过期”哨兵值（2100-01-01）
FAR_FUTURE_TS = 4102444800.0

_client = None
_client_path: Optional[str] = None
_collection = None
_collection_path: Optional[str] = None
_lock = threading.Lock()


# ── Chroma 客户端（进程内单例；测试可改 KB_CHROMA_DIR 后 reset_client） ───────


def reset_client() -> None:
    """重置 Chroma 客户端缓存（测试切换持久化目录 / 重建索引后调用）。"""
    global _client, _client_path, _collection, _collection_path
    with _lock:
        _client = None
        _client_path = None
        _collection = None
        _collection_path = None


def _resolve_chroma_path() -> str:
    from app.core.config import settings

    return settings.resolve_runtime_path(settings.KB_CHROMA_DIR)


def _get_collection():
    global _client, _client_path, _collection, _collection_path
    path = _resolve_chroma_path()
    with _lock:
        if _client is None or _client_path != path:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            _client = chromadb.PersistentClient(
                path=path,
                settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True),
            )
            _client_path = path
            _collection = None
            _collection_path = None
        if _collection is None or _collection_path != path:
            _collection = _client.get_or_create_collection(
                name=ENTRY_COLLECTION, metadata={"hnsw:space": "cosine"}
            )
            _collection_path = path
        return _collection


# ── 时间与元数据 ────────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_of_bounds(as_of: Optional[str]):
    """返回 (created_cutoff_ts, as_of_floor_ts)；as_of 空返回 (None, None)。"""
    if not as_of:
        return None, None
    raw = str(as_of).strip()
    if not raw:
        return None, None
    if len(raw) <= 10:
        cutoff = end_of_day_ts(raw)
        floor = parse_publish_ts(raw)
    else:
        cutoff = parse_publish_ts(raw)
        floor = cutoff
    if cutoff is None:
        return None, None
    return cutoff, floor if floor is not None else cutoff


def _entry_text(entry: Dict[str, Any]) -> str:
    return str(entry.get("lesson") or "").strip()


def _source_json(entry: Dict[str, Any]) -> str:
    return json.dumps(entry.get("source") or {}, ensure_ascii=False)


def _tags_json(entry: Dict[str, Any]) -> str:
    return json.dumps(list(entry.get("tags") or []), ensure_ascii=False)


def entry_metadata(entry: Dict[str, Any]) -> Dict[str, Any]:
    """条目 → Chroma 扁平元数据（字符串/数值；时间戳数值用于 where 比较）。"""
    source = entry.get("source") or {}
    scene = entry.get("scene") or {}
    attribution = entry.get("attribution") or {}
    created_ts = parse_publish_ts(entry.get("created_at")) or entry.get("created_ts") or 0.0
    valid_from = entry.get("valid_from")
    valid_until = entry.get("valid_until")
    valid_from_ts = parse_publish_ts(valid_from) if valid_from else 0.0
    valid_until_ts = end_of_day_ts(valid_until) if valid_until else FAR_FUTURE_TS
    return {
        "entry_id": str(entry.get("entry_id") or ""),
        "status": str(entry.get("review_status") or entry.get("status") or "draft"),
        "symbol": str(source.get("symbol") or ""),
        "market": str(source.get("market") or ""),
        "source_type": str(source.get("type") or ""),
        "industry": str(scene.get("industry") or ""),
        "horizon": str(scene.get("horizon") or ""),
        "strategy": str(scene.get("strategy") or ""),
        "market_regime": str(scene.get("market_regime") or ""),
        "attribution_category": str(attribution.get("category") or ""),
        "tags_json": _tags_json(entry),
        "source_json": _source_json(entry),
        "confidence": float(entry.get("confidence") or 0.0),
        "version": int(entry.get("version") or 1),
        "created_ts": float(created_ts or 0.0),
        "valid_from_ts": float(valid_from_ts or 0.0),
        "valid_until_ts": float(valid_until_ts or 0.0),
    }


# ── Chroma 索引写入 ──────────────────────────────────────────────────────────


def index_entries(
    entries: Sequence[Dict[str, Any]],
    embeddings: Optional[Sequence[Sequence[float]]] = None,
) -> int:
    """写入/更新条目向量（embeddings 为空时调用真实 embedding 配置）。"""
    items = [e for e in entries if e.get("entry_id") and _entry_text(e)]
    if not items:
        return 0
    texts = [_entry_text(e) for e in items]
    if embeddings is None:
        vectors = embed_texts(texts)
    else:
        vectors = [list(v) for v in embeddings]
        if len(vectors) != len(items):
            raise ValueError(
                f"vectors 数量({len(vectors)})与条目数量({len(items)})不一致"
            )
    ids = [str(e.get("entry_id")) for e in items]
    metadatas = [entry_metadata(e) for e in items]
    col = _get_collection()
    col.upsert(ids=ids, documents=texts, embeddings=vectors, metadatas=metadatas)
    return len(ids)


def remove_entry(entry_id: str) -> bool:
    """从向量集合移除单个条目（失败只记日志）。"""
    try:
        _get_collection().delete(ids=[str(entry_id)])
        return True
    except Exception as e:  # noqa: BLE001 - 索引清理不影响主流程
        logger.warning(f"[kb-entries] 移除索引失败 entry_id={entry_id}: {e}")
        return False


def clear_index() -> None:
    """清空条目向量集合（重建索引用；删集合避免旧维度残留）。"""
    global _collection, _collection_path
    path = _resolve_chroma_path()
    with _lock:
        client = _client if _client_path == path else None
        if client is not None:
            try:
                client.delete_collection(name=ENTRY_COLLECTION)
            except Exception as e:  # noqa: BLE001 - 集合本不存在
                logger.debug(f"[kb-entries] 删除集合失败（忽略）: {e}")
        _collection = None
        _collection_path = None


def index_count() -> int:
    try:
        return int(_get_collection().count())
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[kb-entries] 读取索引数量失败: {e}")
        return 0


# ── 过滤与 as-of 判定 ────────────────────────────────────────────────────────


def _matches_filters(
    item: Dict[str, Any],
    *,
    symbol: Optional[str] = None,
    market: Optional[str] = None,
    industry: Optional[str] = None,
    horizon: Optional[str] = None,
    attribution_category: Optional[str] = None,
    tag: Optional[str] = None,
    source_type: Optional[str] = None,
) -> bool:
    if symbol and str(item.get("symbol") or "") != str(symbol):
        return False
    if market and str(item.get("market") or "").upper() != str(market).upper():
        return False
    if industry and str(item.get("industry") or "") != str(industry):
        return False
    if horizon and str(item.get("horizon") or "") != str(horizon):
        return False
    if attribution_category and str(item.get("attribution_category") or "") != str(attribution_category):
        return False
    if source_type and str(item.get("source_type") or "") != str(source_type):
        return False
    if tag:
        tags = item.get("tags")
        if tags is None:
            tags = item.get("tags_json") or []
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except Exception:  # noqa: BLE001
                tags = []
        if str(tag) not in [str(t) for t in tags]:
            return False
    return True


def _matches_as_of(
    item: Dict[str, Any],
    created_cutoff: Optional[float],
    as_of_floor: Optional[float],
    *,
    created_key: str = "created_ts",
) -> bool:
    if created_cutoff is not None:
        created_ts = float(item.get(created_key) or 0.0)
        if created_ts > created_cutoff:
            return False
    if as_of_floor is not None:
        valid_from_ts = float(item.get("valid_from_ts") or 0.0)
        valid_until_ts = float(item.get("valid_until_ts") or 0.0)
        if valid_from_ts > as_of_floor and valid_from_ts > 0.0:
            # valid_from 是当日 00:00；as_of 当日日终允许当天生效条目
            return False
        if valid_until_ts and valid_until_ts < as_of_floor:
            return False
    return True


def _where_clause(
    created_cutoff: Optional[float],
    as_of_floor: Optional[float],
    *,
    symbol: Optional[str] = None,
    market: Optional[str] = None,
    industry: Optional[str] = None,
    horizon: Optional[str] = None,
    attribution_category: Optional[str] = None,
    source_type: Optional[str] = None,
) -> Dict[str, Any]:
    conds: List[Dict[str, Any]] = [{"status": {"$eq": "approved"}}]
    if created_cutoff is not None:
        conds.append({"created_ts": {"$lte": float(created_cutoff)}})
    if as_of_floor is not None:
        conds.append({"valid_from_ts": {"$lte": float(as_of_floor)}})
        conds.append({"valid_until_ts": {"$gte": float(as_of_floor)}})
    for key, value in (
        ("symbol", symbol),
        ("market", market.upper() if market else None),
        ("industry", industry),
        ("horizon", horizon),
        ("attribution_category", attribution_category),
        ("source_type", source_type),
    ):
        if value:
            conds.append({key: {"$eq": str(value)}})
    return {"$and": conds} if len(conds) > 1 else conds[0]


# ── 关键词降级 ───────────────────────────────────────────────────────────────


def _tokenize(text: str) -> List[str]:
    tokens: List[str] = []
    seen = set()
    s = (text or "").lower()
    for m in re.findall(r"[a-z0-9_.]+", s):
        if len(m) >= 2 and m not in seen:
            seen.add(m)
            tokens.append(m)
    for run in re.findall(r"[一-鿿]+", s):
        if len(run) <= 2:
            cands = [run]
        else:
            cands = [run] + [run[i:i + 2] for i in range(len(run) - 1)]
        for c in cands:
            if c not in seen:
                seen.add(c)
                tokens.append(c)
    return tokens


def _keyword_haystack(entry: Dict[str, Any]) -> str:
    source = entry.get("source") or {}
    scene = entry.get("scene") or {}
    attribution = entry.get("attribution") or {}
    parts = [
        str(entry.get("lesson") or ""),
        " ".join(str(t) for t in (entry.get("tags") or [])),
        " ".join(str(t) for t in (scene.get("tags") or [])),
        str(scene.get("industry") or ""),
        str(scene.get("horizon") or ""),
        str(scene.get("strategy") or ""),
        str(scene.get("market_regime") or ""),
        str(attribution.get("category") or ""),
        str(source.get("symbol") or ""),
    ]
    return " ".join(parts).lower()


def _keyword_score(query: str, tokens: List[str], haystack: str) -> float:
    if not (query or "").strip():
        return 1.0
    if not tokens:
        return 0.0
    matched = sum(1 for t in tokens if t in haystack)
    return matched / len(tokens)


def _get_sync_db():
    from app.core.database import get_mongo_db_sync

    return get_mongo_db_sync()


def _load_approved_entries_sync() -> List[Dict[str, Any]]:
    try:
        coll = _get_sync_db()[ENTRY_MONGO_COLLECTION]
        return list(coll.find({"review_status": "approved"}, {"_id": 0}))
    except Exception as e:  # noqa: BLE001 - 降级路径失败返回空
        logger.warning(f"[kb-entries] 读取 approved 条目失败: {e}")
        return []


def _preview(text: str, limit: int = 160) -> str:
    s = str(text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _entry_view_from_doc(entry: Dict[str, Any], score: float) -> Dict[str, Any]:
    source = entry.get("source") or {}
    scene = entry.get("scene") or {}
    attribution = entry.get("attribution") or {}
    lesson = str(entry.get("lesson") or "")
    return {
        "entry_id": str(entry.get("entry_id") or ""),
        "lesson": lesson,
        "summary": _preview(lesson),
        "preview": _preview(lesson),
        "score": round(float(score), 4),
        "source": dict(source) if isinstance(source, dict) else {},
        "attribution": dict(attribution) if isinstance(attribution, dict) else {},
        "scene": {
            "industry": scene.get("industry"),
            "horizon": scene.get("horizon"),
            "strategy": scene.get("strategy"),
            "market_regime": scene.get("market_regime"),
        },
        "tags": list(entry.get("tags") or []),
        "confidence": float(entry.get("confidence") or 0.0),
        "version": int(entry.get("version") or 1),
    }


def _compose_injection(
    entries: List[Dict[str, Any]], max_chars: int
) -> Tuple[str, List[Dict[str, Any]]]:
    """按 max_chars 拼装注入文本（超长截断/截断首条），返回 (文本, 实际注入条目)。"""
    max_chars = max(1, int(max_chars))
    lines: List[str] = []
    used: List[Dict[str, Any]] = []
    total = 0
    for idx, entry in enumerate(entries, 1):
        prefix = f"经验{idx}（{entry['entry_id']}）: "
        line = prefix + str(entry.get("lesson") or "")
        sep = "\n" if lines else ""
        if total + len(sep) + len(line) <= max_chars:
            lines.append(line)
            total += len(sep) + len(line)
            used.append(entry)
            continue
        if not lines:
            remaining = max_chars - len(prefix)
            if remaining > 0:
                truncated = dict(entry)
                truncated["lesson"] = str(entry.get("lesson") or "")[:remaining]
                lines.append(prefix + truncated["lesson"])
                total = len(prefix) + len(truncated["lesson"])
                used.append(truncated)
        break
    return "\n".join(lines), used


# ── 检索入口 ─────────────────────────────────────────────────────────────────


def search_entries(
    query: str = "",
    as_of: Optional[str] = None,
    *,
    symbol: Optional[str] = None,
    market: Optional[str] = None,
    industry: Optional[str] = None,
    horizon: Optional[str] = None,
    attribution_category: Optional[str] = None,
    tag: Optional[str] = None,
    source_type: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
    max_chars: int = DEFAULT_MAX_CHARS,
    min_score: float = DEFAULT_MIN_SCORE,
    query_embedding: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """检索已审核通过且未过期的经验条目（as-of 防前视 + 注入长度控制）。

    Returns:
        {
          "entries": [{entry_id, lesson, summary, preview, score, source, ...}],
          "injected_text": str,
          "injected_chars": int,
          "semantic": bool,
          "count": int,
        }

    embedding 不可用/向量检索异常 → 降级 Mongo 关键词/标签过滤（semantic=False）。
    """
    top_k = max(1, int(top_k or DEFAULT_TOP_K))
    max_chars = max(1, int(max_chars or DEFAULT_MAX_CHARS))
    min_score = float(min_score if min_score is not None else DEFAULT_MIN_SCORE)
    query = str(query or "").strip()
    market_u = market.upper() if market else None
    created_cutoff, as_of_floor = _as_of_bounds(as_of)

    filters = {
        "symbol": symbol,
        "market": market_u,
        "industry": industry,
        "horizon": horizon,
        "attribution_category": attribution_category,
        "tag": tag,
        "source_type": source_type,
    }

    results: Optional[List[Dict[str, Any]]] = None
    semantic = False

    # 1) 语义检索（Chroma + embedding）
    try:
        embedding = list(query_embedding) if query_embedding is not None else (
            embed_texts([query or " "])[0] if query else None
        )
        if embedding is not None:
            where = _where_clause(
                created_cutoff,
                as_of_floor,
                symbol=symbol,
                market=market_u,
                industry=industry,
                horizon=horizon,
                attribution_category=attribution_category,
                source_type=source_type,
            )
            col = _get_collection()
            count = int(col.count())
            if count > 0:
                n_results = min(max(top_k * 5, 20), count)
                res = col.query(
                    query_embeddings=[embedding],
                    n_results=n_results,
                    where=where,
                    include=["documents", "metadatas", "distances"],
                )
                docs = (res.get("documents") or [[]])[0]
                metas = (res.get("metadatas") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                scored: List[Dict[str, Any]] = []
                for doc, meta, dist in zip(docs, metas, dists):
                    meta = meta or {}
                    score = 1.0 - float(dist)
                    if score < min_score:
                        continue
                    if not _matches_as_of(meta, created_cutoff, as_of_floor):
                        continue
                    if not _matches_filters(meta, **filters):
                        continue
                    try:
                        source = json.loads(meta.get("source_json") or "{}")
                    except Exception:  # noqa: BLE001
                        source = {}
                    try:
                        tags = json.loads(meta.get("tags_json") or "[]")
                    except Exception:  # noqa: BLE001
                        tags = []
                    entry = {
                        "entry_id": str(meta.get("entry_id") or ""),
                        "lesson": str(doc or ""),
                        "source": source,
                        "attribution": {"category": meta.get("attribution_category") or "other"},
                        "scene": {
                            "industry": meta.get("industry") or None,
                            "horizon": meta.get("horizon") or None,
                            "strategy": meta.get("strategy") or None,
                            "market_regime": meta.get("market_regime") or None,
                        },
                        "tags": tags,
                        "confidence": float(meta.get("confidence") or 0.0),
                        "version": int(meta.get("version") or 1),
                    }
                    scored.append(_entry_view_from_doc(entry, score))
                scored.sort(key=lambda x: (-x["score"], -x["confidence"]))
                results = scored[:top_k]
                semantic = True
        # 未配置 embedding / 无 query 且无向量 → 落到关键词降级
    except Exception as e:  # noqa: BLE001 - 检索增强路径失败降级关键词
        logger.warning(f"[kb-entries] 语义检索失败，降级关键词过滤: {e}")
        results = None
        semantic = False

    # 2) 关键词/标签过滤降级（embedding 不可用或向量检索无结果）
    if results is None or (not results and not semantic):
        docs = _load_approved_entries_sync()
        tokens = _tokenize(query)
        scored_docs: List[Dict[str, Any]] = []
        for doc in docs:
            meta = entry_metadata(doc)
            if not _matches_as_of(meta, created_cutoff, as_of_floor):
                continue
            if not _matches_filters(meta, **filters):
                continue
            score = _keyword_score(query, tokens, _keyword_haystack(doc))
            if query and score <= 0.0:
                continue
            if query and score < min_score:
                continue
            scored_docs.append(_entry_view_from_doc(doc, score))
        scored_docs.sort(key=lambda x: (-x["score"], -x["confidence"], x["entry_id"]))
        results = scored_docs[:top_k]
        semantic = False

    entries = list(results or [])[:top_k]
    injected_text, used = _compose_injection(entries, max_chars)
    return {
        "entries": used,
        "injected_text": injected_text,
        "injected_chars": len(injected_text),
        "semantic": semantic,
        "count": len(used),
    }


# ── 注入台账（同步 pymongo，分析工作线程可直接写） ────────────────────────────


def record_injection(
    task_id: Optional[str] = None,
    entry_ids: Optional[Sequence[str]] = None,
    scores: Optional[Sequence[float]] = None,
    injected_chars: int = 0,
    symbol: Optional[str] = None,
    as_of: Optional[str] = None,
    agent_key: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """写入一条注入记录并递增命中条目的 citation_count（失败只记日志返回 None）。"""
    ids = [str(e) for e in (entry_ids or [])]
    doc = {
        "task_id": str(task_id) if task_id else None,
        "agent_key": str(agent_key) if agent_key else None,
        "symbol": symbol,
        "as_of": as_of,
        "entry_ids": ids,
        "scores": [float(s) for s in (scores or [])],
        "injected_chars": int(injected_chars or 0),
        "created_at": _now_iso(),
        "created_ts": time.time(),
    }
    try:
        db = _get_sync_db()
        db[INJECTION_LOG_COLLECTION].insert_one(doc)
        if ids:
            db[ENTRY_MONGO_COLLECTION].update_many(
                {"entry_id": {"$in": ids}}, {"$inc": {"citation_count": 1}}
            )
        return doc
    except Exception as e:  # noqa: BLE001 - 台账写入失败不影响分析主链路
        logger.warning(f"[kb-entries] 注入台账写入失败 task_id={task_id}: {e}")
        return None


def query_injection_logs(
    task_id: Optional[str] = None,
    symbol: Optional[str] = None,
    limit: int = 100,
    since_ts: Optional[float] = None,
    until_ts: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """查询注入台账（最新在前）。"""
    try:
        query: Dict[str, Any] = {}
        if task_id:
            query["task_id"] = task_id
        if symbol:
            query["symbol"] = symbol
        if since_ts is not None or until_ts is not None:
            rng: Dict[str, Any] = {}
            if since_ts is not None:
                rng["$gte"] = float(since_ts)
            if until_ts is not None:
                rng["$lte"] = float(until_ts)
            query["created_ts"] = rng
        cursor = (
            _get_sync_db()[INJECTION_LOG_COLLECTION]
            .find(query, {"_id": 0})
            .sort("created_ts", -1)
            .limit(max(1, min(int(limit or 100), 1000)))
        )
        return list(cursor)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-entries] 注入台账查询失败: {e}")
        return []


def list_injections(task_id: Optional[str]) -> List[Dict[str, Any]]:
    """按 task_id 查询注入台账（按注入时间升序；只读，精确匹配保证任务隔离）。"""
    if not task_id:
        return []
    try:
        cursor = (
            _get_sync_db()[INJECTION_LOG_COLLECTION]
            .find({"task_id": str(task_id)}, {"_id": 0})
            .sort("created_ts", 1)
        )
        return list(cursor)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-entries] 注入台账按任务查询失败 task_id={task_id}: {e}")
        return []


def build_experience_refs(task_id: Optional[str]) -> List[Dict[str, str]]:
    """汇总某任务注入过的历史经验，返回 [{entry_id, summary}]（去重、保持注入顺序）。

    注入台账只存 entry_ids，这里回查 knowledge_entries 取 lesson 摘要；条目记录
    缺失时 summary 留空但仍保留 entry_id，以体现真实注入清单。
    """
    logs = list_injections(task_id)
    entry_ids: List[str] = []
    seen = set()
    for log in logs:
        for raw in log.get("entry_ids") or []:
            eid = str(raw or "").strip()
            if eid and eid not in seen:
                seen.add(eid)
                entry_ids.append(eid)
    if not entry_ids:
        return []
    entries: Dict[str, Dict[str, Any]] = {}
    try:
        docs = _get_sync_db()[ENTRY_MONGO_COLLECTION].find(
            {"entry_id": {"$in": entry_ids}}, {"_id": 0, "entry_id": 1, "lesson": 1}
        )
        entries = {str(d.get("entry_id")): d for d in docs}
    except Exception as e:  # noqa: BLE001 - 回查失败仍返回 entry_id（summary 为空）
        logger.warning(f"[kb-entries] 读取注入经验条目失败 task_id={task_id}: {e}")
    return [
        {
            "entry_id": eid,
            "summary": _preview(str((entries.get(eid) or {}).get("lesson") or "")),
        }
        for eid in entry_ids
    ]


def load_all_entries_sync() -> List[Dict[str, Any]]:
    """同步读取全部条目（重建索引用）。"""
    try:
        return list(_get_sync_db()[ENTRY_MONGO_COLLECTION].find({}, {"_id": 0}))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-entries] 读取条目失败: {e}")
        return []
