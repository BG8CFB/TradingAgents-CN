"""经验知识条目：向量索引（Chroma `kb_entries`）+ 检索（as-of 防前视）+ 注入台账。

与新闻语料（`kb_news_{market}`）分开：这里是经人工审核通过的历史经验/教训条目，
供后续分析按场景检索注入，并受 as-of 时点隔离约束。

分层与 `retrieval.py` 一致：同步实现（Chroma / embedding 为阻塞调用），
调用方负责放线程池。embedding 未配置或检索异常时，降级为 Mongo 关键词/标签过滤
（返回 semantic=False），不抛未处理异常。

as-of 语义：
- 无/空 as_of 取当前时刻；非法 as_of 直接抛 ValueError
- as_of 为日期时取当日 23:59:59 Asia/Shanghai（历史可见区间按该日终判定）
- `publication_history` 命中区间 [from_at, until_at) 时，从
  `knowledge_entry_revisions` 取对应版本 snapshot 回放，视为 approved，正文/有效期
  全用当时快照，不混入后来说明
- 未命中历史区间时回落到当前批准版本：下限取 published_at，其次 reviewed_at，
  再次 created_at；旧条目 version>1 且无 published_at 时再与 updated_at 取较大者；
  同时检查 created 与 valid_from/valid_until
- 仅 approved（或历史快照回放）条目可被检索
- Mongo 为权威：Chroma 命中需按 Mongo 可见 id/version 核对并使用快照正文；
  历史版本缺少匹配向量时改用历史快照正文做关键词匹配

注入日志写 `knowledge_injection_logs`（同步 pymongo，供分析工作线程直接调用）。
"""

import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.data.knowledge.config import embed_texts
from app.data.knowledge.util import end_of_day_ts, normalize_symbol, parse_publish_ts

logger = logging.getLogger(__name__)

ENTRY_COLLECTION = "kb_entries"
ENTRY_MONGO_COLLECTION = "knowledge_entries"
INJECTION_LOG_COLLECTION = "knowledge_injection_logs"

DEFAULT_TOP_K = 3
DEFAULT_MAX_CHARS = 1500
DEFAULT_MIN_SCORE = 0.35
CHROMA_WHERE_BATCH_SIZE = 256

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
    """返回 (created_cutoff_ts, as_of_floor_ts)；as_of 空返回 (None, None)，非法抛 ValueError。"""
    if as_of is None:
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
    if cutoff is None or floor is None:
        raise ValueError(f"非法 as_of: {as_of!r}")
    return cutoff, floor


def _ts_value(value: Any) -> Optional[float]:
    """ISO 串或 epoch 数值 → epoch 秒；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    return parse_publish_ts(str(value))


def _time_field(entry: Dict[str, Any], field: str) -> Any:
    """兼容只保存 epoch 的旧条目，明确无效的时间不能回退到更早的值。"""
    value = entry.get(field + "_at")
    return entry.get(field + "_ts") if value is None else value


def publication_start(entry: Dict[str, Any]) -> Optional[str]:
    """计算可验证的发布起点，供检索和版本归档共用。无有效时间证据时返回空。

    直接发布的第一版可使用创建时间。旧条目在编辑后未记载独立发布时间时，
    需要同时满足审核和最后一次内容更新的时间下限。
    """
    fields = [_time_field(entry, "created")]
    if entry.get("reviewed_at") is not None:
        fields.append(entry["reviewed_at"])
    if entry.get("published_at") is not None:
        fields.append(entry["published_at"])
    elif int(entry.get("version") or 1) > 1:
        fields.append(_time_field(entry, "updated"))
    timestamps = [_ts_value(value) for value in fields]
    if any(ts is None for ts in timestamps):
        return None
    latest = max(range(len(fields)), key=timestamps.__getitem__)
    raw = fields[latest]
    if isinstance(raw, (float, int)):
        try:
            return datetime.fromtimestamp(raw, timezone.utc).isoformat()
        except (OverflowError, ValueError, OSError):
            return None
    return str(raw)


def _pick_publication_interval(history: Any, cutoff: float) -> Optional[Dict[str, Any]]:
    """选命中的 publication_history 区间（左闭右开 [from_at, until_at)）。"""
    if not isinstance(history, list):
        return None
    best: Optional[Dict[str, Any]] = None
    best_from = 0.0
    for item in history:
        if not isinstance(item, dict):
            continue
        from_ts = _ts_value(item.get("from_at"))
        if from_ts is None:
            continue
        until_raw = item.get("until_at")
        if until_raw is None or (isinstance(until_raw, str) and not until_raw.strip()):
            until_ts = None
        else:
            until_ts = _ts_value(until_raw)
            if until_ts is None:
                continue
        if cutoff < from_ts:
            continue
        if until_ts is not None and cutoff >= until_ts:
            continue
        if best is None or from_ts >= best_from:
            best = item
            best_from = from_ts
    return best


def _earliest_publication_ts(history: Any) -> Optional[float]:
    if not isinstance(history, list):
        return None
    starts = [
        ts
        for item in history
        if isinstance(item, dict)
        for ts in (_ts_value(item.get("from_at")),)
        if ts is not None
    ]
    return min(starts) if starts else None


def _validity_ok(meta: Dict[str, Any], floor: float) -> bool:
    valid_from_ts = float(meta.get("valid_from_ts") or 0.0)
    valid_until_ts = float(meta.get("valid_until_ts") or 0.0)
    if valid_from_ts > floor and valid_from_ts > 0.0:
        return False
    if valid_until_ts and valid_until_ts < floor:
        return False
    return True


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


def _entry_time_visible(entry: Dict[str, Any], cutoff: float, floor: float) -> bool:
    created = _ts_value(_time_field(entry, "created"))
    if created is None or created > cutoff:
        return False
    return _validity_ok(entry_metadata(entry), floor)


def _resolve_visible_entries_sync(
    cutoff: float, floor: float, *, entry_ids: Optional[Sequence[str]] = None
) -> Tuple[Dict[str, Dict[str, Any]], set]:
    """解析 as-of 时刻在 Mongo 中可见的条目正文（批量查条目与修订，无 N+1）。

    Returns:
        (visible, historical_ids)：
        - visible: entry_id → 回放后的条目文档（历史命中时为快照正文，version 为当时版本）
        - historical_ids: 来自历史快照回放且与当前条目版本/状态不同的 entry_id 集合，
          用于判断是否缺少历史向量而需走历史关键词
    """
    try:
        db = _get_sync_db()
        query = {
            "$or": [
                {"review_status": "approved"},
                {"publication_history.0": {"$exists": True}},
            ]
        }
        if entry_ids is not None:
            query["entry_id"] = {"$in": list(entry_ids)}
        docs = list(db[ENTRY_MONGO_COLLECTION].find(query, {"_id": 0}))
    except Exception as e:  # noqa: BLE001 - 读取失败返回空
        logger.warning(f"[kb-entries] 读取候选条目失败: {e}")
        return {}, set()

    targets: Dict[str, Tuple[Dict[str, Any], int]] = {}
    for doc in docs:
        eid = str(doc.get("entry_id") or "")
        if not eid:
            continue
        item = _pick_publication_interval(doc.get("publication_history"), cutoff)
        if item is None:
            continue
        try:
            version = int(item.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version >= 1:
            targets[eid] = (doc, version)

    snapshots: Dict[Tuple[str, int], Dict[str, Any]] = {}
    if targets:
        try:
            eids = list(targets.keys())
            versions = sorted({v for _, v in targets.values()})
            cursor = db["knowledge_entry_revisions"].find(
                {"entry_id": {"$in": eids}, "version": {"$in": versions}},
                {"_id": 0, "entry_id": 1, "version": 1, "snapshot": 1},
            )
            for row in cursor:
                snap = row.get("snapshot")
                if isinstance(snap, dict):
                    snapshots[(str(row.get("entry_id")), int(row.get("version") or 0))] = snap
        except Exception as e:  # noqa: BLE001 - 快照读取失败则不回放对应条目
            logger.warning(f"[kb-entries] 批量读取条目修订快照失败: {e}")

    visible: Dict[str, Dict[str, Any]] = {}
    historical_ids: set = set()
    for doc in docs:
        eid = str(doc.get("entry_id") or "")
        if not eid:
            continue
        current_version = int(doc.get("version") or 1)
        target = targets.get(eid)
        if target is not None:
            version = target[1]
            snap = snapshots.get((eid, version))
            if snap is not None:
                resolved = dict(snap)
                resolved["entry_id"] = eid
                resolved["version"] = version
                resolved["review_status"] = "approved"
            elif version == current_version:
                resolved = dict(doc)
                resolved["version"] = version
                resolved["review_status"] = "approved"
            else:
                logger.warning(
                    f"[kb-entries] 历史版本快照缺失 entry_id={eid} version={version}，跳过"
                )
                continue
            if not _entry_time_visible(resolved, cutoff, floor):
                continue
            visible[eid] = resolved
            if version != current_version or doc.get("review_status") != "approved":
                historical_ids.add(eid)
            continue

        # 未命中历史区间：当前批准版本按发布下限 + created + 有效期判定
        if doc.get("review_status") != "approved":
            continue
        first_pub = _earliest_publication_ts(doc.get("publication_history"))
        if first_pub is not None and cutoff < first_pub:
            continue
        published = _ts_value(publication_start(doc))
        if published is None or published > cutoff:
            continue
        if not _entry_time_visible(doc, cutoff, floor):
            continue
        visible[eid] = dict(doc)
    return visible, historical_ids


def _indexed_versions(entry_ids: Sequence[str]) -> Optional[Dict[str, int]]:
    """一次批量查询 Chroma 中各条目的已索引版本；失败返回 None。"""
    if not entry_ids:
        return {}
    try:
        res = _get_collection().get(ids=[str(e) for e in entry_ids], include=["metadatas"])
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[kb-entries] 读取 Chroma 已索引版本失败: {e}")
        return None
    out: Dict[str, int] = {}
    for eid, meta in zip(res.get("ids") or [], res.get("metadatas") or []):
        try:
            out[str(eid)] = int((meta or {}).get("version") or 1)
        except (TypeError, ValueError):
            continue
    return out


def _preview(text: str, limit: int = 160) -> str:
    s = str(text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _entry_view_from_doc(
    entry: Dict[str, Any], score: float, *, match_reason: Optional[str] = None
) -> Dict[str, Any]:
    source = entry.get("source") or {}
    scene = entry.get("scene") or {}
    attribution = entry.get("attribution") or {}
    lesson = str(entry.get("lesson") or "")
    view = {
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
    if match_reason:
        view["match_reason"] = match_reason
    return view


def _normalize_prioritize_source(
    prioritize_source: Optional[Tuple[str, str]],
) -> Optional[Tuple[str, str]]:
    """规范化同股优先目标；市场或证券缺失时视为未启用。"""
    if not isinstance(prioritize_source, (tuple, list)) or len(prioritize_source) != 2:
        return None
    market = str(prioritize_source[0] or "").strip().upper()
    symbol = str(prioritize_source[1] or "").strip()
    if not market or not symbol:
        return None
    normalized = normalize_symbol(symbol, market)
    if not normalized:
        return None
    return market, normalized


def _matches_prioritize_source(
    entry: Dict[str, Any], target: Optional[Tuple[str, str]]
) -> bool:
    """仅同市场且规范化证券一致的条目视为同股；缺失市场不参与匹配。"""
    if target is None:
        return False
    source = entry.get("source")
    if not isinstance(source, dict):
        return False
    market = str(source.get("market") or "").strip().upper()
    raw_symbol = str(source.get("symbol") or "").strip()
    if not market or market != target[0] or not raw_symbol:
        return False
    return normalize_symbol(raw_symbol, market) == target[1]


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
                truncated["summary"] = _preview(truncated["lesson"])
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
    prioritize_source: Optional[Tuple[str, str]] = None,
    query_embedding: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """检索 as-of 时刻可见的已审核经验条目（历史版本回放 + 注入长度控制）。

    Returns:
        {
          "entries": [{entry_id, lesson, summary, preview, score, source, ...}],
          "injected_text": str,
          "injected_chars": int,
          "semantic": bool,
          "count": int,
        }

    Mongo 始终为权威：语义检索命中按 Mongo 可见 entry_id/version 核对并用快照正文；
    历史版本缺少匹配向量时对该条改用历史快照正文做关键词匹配。
    embedding 不可用/向量检索异常/语义结果为空 → 降级 Mongo 关键词/标签过滤（semantic=False）。
    传入 prioritize_source=(market, symbol) 时，先召回同市场同规范证券的可见条目并标记
    match_reason=same_symbol，再以普通检索补足并按 entry_id 去重；同股条目不套用文本分阈值，
    但保留真实分值，通用检索的阈值与结果不受影响。
    """
    top_k = max(1, int(top_k or DEFAULT_TOP_K))
    max_chars = max(1, int(max_chars or DEFAULT_MAX_CHARS))
    min_score = float(min_score if min_score is not None else DEFAULT_MIN_SCORE)
    query = str(query or "").strip()
    market_u = market.upper() if market else None
    created_cutoff, as_of_floor = _as_of_bounds(as_of)
    if created_cutoff is None:
        # 无日期取现在：当前可见性同样要过发布下限与有效期
        now_ts = time.time()
        cutoff, floor = now_ts, now_ts
    else:
        cutoff, floor = created_cutoff, (as_of_floor if as_of_floor is not None else created_cutoff)

    filters = {
        "symbol": symbol,
        "market": market_u,
        "industry": industry,
        "horizon": horizon,
        "attribution_category": attribution_category,
        "tag": tag,
        "source_type": source_type,
    }
    priority_target = _normalize_prioritize_source(prioritize_source)

    visible, historical_ids = _resolve_visible_entries_sync(cutoff, floor)
    filtered_visible: Dict[str, Dict[str, Any]] = {
        eid: doc
        for eid, doc in visible.items()
        if _matches_filters(entry_metadata(doc), **filters)
    }
    results: Optional[List[Dict[str, Any]]] = None
    semantic = False
    semantic_scores: Dict[str, float] = {}

    # 1) 语义检索（Chroma + embedding；where 限定为 Mongo 可见且版本匹配的 id）
    try:
        embedding = list(query_embedding) if query_embedding is not None else (
            embed_texts([query or " "])[0] if query else None
        )
        if embedding is not None:
            col = _get_collection()
            count = int(col.count())
            if count > 0:
                indexed = _indexed_versions(list(filtered_visible.keys()))
                semantic_ids = [
                    eid
                    for eid, doc in filtered_visible.items()
                    if indexed is None
                    or indexed.get(eid) == int(doc.get("version") or 1)
                ]
                best_scores: Dict[str, float] = {}
                all_scores: Dict[str, float] = {}
                for start in range(0, len(semantic_ids), CHROMA_WHERE_BATCH_SIZE):
                    batch = semantic_ids[start:start + CHROMA_WHERE_BATCH_SIZE]
                    res = col.query(
                        query_embeddings=[embedding],
                        n_results=min(max(top_k * 5, 20), len(batch)),
                        include=["documents", "metadatas", "distances"],
                        where={"entry_id": {"$in": batch}},
                    )
                    ids_res = (res.get("ids") or [[]])[0] or []
                    metas = (res.get("metadatas") or [[]])[0] or []
                    dists = (res.get("distances") or [[]])[0] or []
                    for idx in range(min(len(metas), len(dists))):
                        hit_id = ids_res[idx] if idx < len(ids_res) else ""
                        meta = metas[idx] or {}
                        dist = dists[idx]
                        eid = str(meta.get("entry_id") or hit_id or "")
                        resolved = filtered_visible.get(eid)
                        if resolved is None:
                            continue
                        if int(meta.get("version") or 1) != int(resolved.get("version") or 1):
                            # 索引里是新版本向量，旧版本不能套用新版本正文/分数
                            continue
                        score = 1.0 - float(dist)
                        if eid not in all_scores or score > all_scores[eid]:
                            all_scores[eid] = score
                        if score < min_score:
                            continue
                        if eid not in best_scores or score > best_scores[eid]:
                            best_scores[eid] = score
                scored: List[Dict[str, Any]] = [
                    _entry_view_from_doc(filtered_visible[eid], score)
                    for eid, score in best_scores.items()
                ]

                # 历史/未索引条目缺少匹配向量 → 用真实可见正文做关键词匹配
                tokens = _tokenize(query)
                for eid, resolved in filtered_visible.items():
                    if eid in best_scores:
                        continue
                    version = int(resolved.get("version") or 1)
                    if indexed is not None:
                        if indexed.get(eid) == version:
                            continue
                    elif eid not in historical_ids:
                        continue
                    score = _keyword_score(query, tokens, _keyword_haystack(resolved))
                    if eid not in all_scores or score > all_scores[eid]:
                        all_scores[eid] = score
                    if query and score <= 0.0:
                        continue
                    if query and score < min_score:
                        continue
                    scored.append(_entry_view_from_doc(resolved, score))

                if scored:
                    scored.sort(key=lambda x: (-x["score"], -x["confidence"], x["entry_id"]))
                    results = scored[:top_k]
                    semantic = True
                    semantic_scores = all_scores
                elif not filtered_visible:
                    results = []
                    semantic = True
                    semantic_scores = all_scores
        # 未配置 embedding / 无 query 且无向量 → 落到关键词降级
    except Exception as e:  # noqa: BLE001 - 检索增强路径失败降级关键词
        logger.warning(f"[kb-entries] 语义检索失败，降级关键词过滤: {e}")
        results = None
        semantic = False

    # 2) 关键词/标签过滤降级（embedding 不可用、向量检索异常或语义结果为空）
    if results is None:
        tokens = _tokenize(query)
        scored_docs: List[Dict[str, Any]] = []
        for doc in filtered_visible.values():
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
    if priority_target is not None:
        tokens = _tokenize(query)
        prioritized: List[Dict[str, Any]] = []
        for eid, doc in filtered_visible.items():
            if not _matches_prioritize_source(doc, priority_target):
                continue
            if semantic and eid in semantic_scores:
                score = semantic_scores[eid]
            else:
                score = _keyword_score(query, tokens, _keyword_haystack(doc))
            prioritized.append(
                _entry_view_from_doc(doc, score, match_reason="same_symbol")
            )
        if prioritized:
            prioritized.sort(key=lambda x: (-x["score"], -x["confidence"], x["entry_id"]))
            merged: List[Dict[str, Any]] = []
            seen_ids = set()
            for view in prioritized + entries:
                entry_id = view["entry_id"]
                if entry_id in seen_ids:
                    continue
                seen_ids.add(entry_id)
                merged.append(view)
            entries = merged[:top_k]
    injected_text, used = _compose_injection(entries, max_chars)
    return {
        "entries": used,
        "injected_text": injected_text,
        "injected_chars": len(injected_text),
        "semantic": semantic,
        "count": len(used),
    }


# ── 注入台账（同步 pymongo，分析工作线程可直接写） ────────────────────────────


INJECTION_PREVIEW_CHARS = 160


def _lesson_preview(text: Any) -> str:
    """注入台账里的正文快照：从 lesson 截取前 160 字，不随条目后续改版变化。"""
    return str(text or "").strip()[:INJECTION_PREVIEW_CHARS]


def _normalize_versions(raw: Sequence[Any], count: int) -> List[Optional[int]]:
    out: List[Optional[int]] = []
    for i in range(count):
        value = raw[i] if i < len(raw) else None
        if isinstance(value, bool) or value is None:
            out.append(None)
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            parsed = None
        out.append(parsed if parsed is not None and parsed >= 1 else None)
    return out


def _normalize_previews(raw: Sequence[Any], count: int) -> List[Optional[str]]:
    out: List[Optional[str]] = []
    for i in range(count):
        value = raw[i] if i < len(raw) else None
        out.append(_lesson_preview(value) if value is not None else None)
    return out


def record_injection(
    task_id: Optional[str] = None,
    entry_ids: Optional[Sequence[str]] = None,
    scores: Optional[Sequence[float]] = None,
    injected_chars: int = 0,
    symbol: Optional[str] = None,
    as_of: Optional[str] = None,
    agent_key: Optional[str] = None,
    entry_versions: Optional[Sequence[int]] = None,
    entry_previews: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """写入一条注入记录并递增命中条目的 citation_count（失败只记日志返回 None）。

    `entry_versions` / `entry_previews` 为可选快照字段，按索引与 `entry_ids` 严格对齐。
    缺少字段时只按注入时点的可见版本补全。无法核对的字段以 0 或空串占位。
    """
    ids = [str(e) for e in (entry_ids or [])]
    raw_versions = list(entry_versions or [])
    raw_previews = list(entry_previews or [])
    versions = _normalize_versions(raw_versions, len(ids))
    previews = _normalize_previews(raw_previews, len(ids))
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
        need = [eid for i, eid in enumerate(ids) if versions[i] is None or previews[i] is None]
        if need:
            cutoff, floor = _injection_replay_bounds(doc)
            if cutoff is not None and floor is not None:
                visible, _ = _resolve_visible_entries_sync(cutoff, floor, entry_ids=need)
                for i, eid in enumerate(ids):
                    item = visible.get(eid)
                    if item is None:
                        continue
                    version = int(item.get("version") or 1)
                    preview = _lesson_preview(item.get("lesson"))
                    # 一个版本号只能和同一时点的正文配对，显式传入的快照优先。
                    if versions[i] in (None, version) and previews[i] in (None, preview):
                        versions[i], previews[i] = version, preview
        doc["entry_versions"] = [int(v) if v is not None else 0 for v in versions]
        doc["entry_previews"] = [p if p is not None else "" for p in previews]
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


def _injection_replay_bounds(log: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    """显式截止日和记录时间取较早者。日期非法时不能降级为可读取今天的内容。"""
    created = _ts_value(log.get("created_at"))
    if created is None:
        created = _ts_value(log.get("created_ts"))
    try:
        cutoff, floor = _as_of_bounds(log.get("as_of"))
    except ValueError:
        return None, None
    if cutoff is None or (created is not None and created < cutoff):
        return created, created
    return cutoff, floor


def build_experience_refs(task_id: Optional[str]) -> List[Dict[str, Any]]:
    """汇总某任务注入过的历史经验，返回 [{entry_id, summary, version}]（去重、保持注入顺序）。

    有冻结快照（`entry_previews` / `entry_versions`）的日志直接使用该次记录，不回查
    当前正文；旧日志缺快照时按 as_of 回放历史可见版本，取不到历史时摘要留空但保留
    entry_id，避免把后来的改版正文展示成当时注入的内容。
    """
    logs = list_injections(task_id)
    if not logs:
        return []
    refs: List[Dict[str, Any]] = []
    seen = set()
    replay_cache: Dict[Tuple[float, float], Dict[str, Dict[str, Any]]] = {}
    for log in logs:
        ids = log.get("entry_ids") or []
        previews = log.get("entry_previews")
        versions = log.get("entry_versions")
        frozen_previews = previews if isinstance(previews, list) else None
        frozen_versions = versions if isinstance(versions, list) else None
        legacy_visible: Optional[Dict[str, Dict[str, Any]]] = None
        for idx, raw in enumerate(ids):
            eid = str(raw or "").strip()
            if not eid or eid in seen:
                continue
            seen.add(eid)
            version: Optional[int] = None
            if frozen_versions is not None and idx < len(frozen_versions):
                try:
                    parsed = int(frozen_versions[idx])
                except (TypeError, ValueError):
                    parsed = None
                if parsed is not None and parsed >= 1:
                    version = parsed
            if frozen_previews is not None and idx < len(frozen_previews):
                preview = frozen_previews[idx]
                if preview is not None:
                    refs.append(
                        {
                            "entry_id": eid,
                            "summary": _lesson_preview(preview),
                            "version": version,
                        }
                    )
                    continue
            if legacy_visible is None:
                cutoff, floor = _injection_replay_bounds(log)
                if cutoff is None or floor is None:
                    legacy_visible = {}
                else:
                    key = (cutoff, floor)
                    if key not in replay_cache:
                        replay_cache[key] = _resolve_visible_entries_sync(cutoff, floor)[0]
                    legacy_visible = replay_cache[key]
            doc = legacy_visible.get(eid)
            if doc is None or (version is not None and doc.get("version") != version):
                refs.append({"entry_id": eid, "summary": "", "version": version})
            else:
                refs.append(
                    {
                        "entry_id": eid,
                        "summary": _lesson_preview(doc.get("lesson")),
                        "version": int(doc.get("version") or 1),
                    }
                )
    return refs


def load_all_entries_sync() -> List[Dict[str, Any]]:
    """同步读取全部条目（重建索引用）。"""
    try:
        return list(_get_sync_db()[ENTRY_MONGO_COLLECTION].find({}, {"_id": 0}))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-entries] 读取条目失败: {e}")
        return []
