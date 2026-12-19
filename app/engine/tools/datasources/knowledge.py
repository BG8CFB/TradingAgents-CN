"""知识库预注入数据源 — stock_news 向量检索 + 分析报告引用校验。

预注入：分析师启动时按 (symbol, analysis_date) 检索 top-K 语料，
以 <tool_data> 注入（走 DATASOURCE_REGISTRY，分析师 data_tools 引用
knowledge_base 即启用）。as_of = 分析日期，防前视是硬约束。

引用校验：注入的引用集合登记在进程内台账（task_id::agent_key 定位），
分析师报告落板后由 orchestrator/agents.pop 校验——报告中 [序号] 必须
命中当次注入集合，无效引用剔除并计数（kb_citation_stats，记分卡数据源）。
"""

import json
import logging
import re
import threading
from typing import Dict, List, Optional, Tuple

from app.engine.tools.common.tool_result import (
    ErrorCodes,
    error_result,
    format_tool_result,
    no_data_result,
    success_result,
)

logger = logging.getLogger(__name__)


# ── 注入台账（进程内；分析异常中断的残留项由容量上限兜底清理） ──────────────

_ledger_lock = threading.Lock()
_injection_ledger: Dict[str, List[Dict]] = {}
_LEDGER_MAX_ENTRIES = 256


def make_injection_key(task_id: str, agent_key: str) -> str:
    return f"{task_id}::{agent_key}"


def record_injection(key: str, references: List[Dict]) -> None:
    with _ledger_lock:
        if len(_injection_ledger) >= _LEDGER_MAX_ENTRIES:
            for stale in list(_injection_ledger)[: len(_injection_ledger) // 2]:
                _injection_ledger.pop(stale, None)
        _injection_ledger[key] = references


def pop_injection(key: str) -> Optional[List[Dict]]:
    with _ledger_lock:
        return _injection_ledger.pop(key, None)


def _resolve_market(symbol: str) -> str:
    from app.utils.stock_utils import StockUtils

    try:
        market_info = StockUtils.get_market_info(symbol)
        if market_info.get("is_hk"):
            return "HK"
        if market_info.get("is_us"):
            return "US"
    except Exception as e:  # noqa: BLE001 - 检测失败按 CN 兜底
        logger.debug(f"[知识库工具] 市场类型检测失败，默认CN: {e}")
    return "CN"


def _injection_query(symbol: str, current_date: str) -> str:
    return (
        f"{symbol} {current_date or ''} 重要新闻 公告 业绩 重大事件 利好 风险 变化"
    )


def _experience_query(symbol: str, current_date: str) -> str:
    return (
        f"{symbol} {current_date or ''} 复盘 经验 教训 归因 预测 偏差 规则 数据 风险"
    )


def _search_experiences(
    symbol: str, current_date: Optional[str], injection_key: Optional[str]
) -> Dict:
    """检索历史经验条目（仅 approved + 未过期 + as_of 防前视），并记录注入台账。

    失败只记日志返回空结果，不影响新闻语料注入主链路。
    """
    empty = {
        "entries": [],
        "injected_text": "",
        "injected_chars": 0,
        "semantic": False,
    }
    try:
        from app.data.knowledge import entries as kb_entries

        result = kb_entries.search_entries(
            _experience_query(symbol, current_date or ""),
            as_of=current_date,
            top_k=kb_entries.DEFAULT_TOP_K,
            max_chars=kb_entries.DEFAULT_MAX_CHARS,
            min_score=kb_entries.DEFAULT_MIN_SCORE,
            prioritize_source=(_resolve_market(symbol), symbol),
        )
    except Exception as e:  # noqa: BLE001 - 经验注入是增强路径
        logger.warning(f"[知识库工具] 历史经验检索失败 {symbol}: {e}")
        return empty

    entries = result.get("entries") or []
    if not entries:
        return {**result, "entries": [], "injected_chars": result.get("injected_chars", 0)}

    task_id = None
    agent_key = None
    if injection_key:
        if "::" in injection_key:
            task_id, agent_key = injection_key.split("::", 1)
        else:
            task_id = injection_key
    rows = [e for e in entries if e.get("entry_id")]
    try:
        kb_entries.record_injection(
            task_id=task_id or None,
            entry_ids=[str(e.get("entry_id")) for e in rows],
            scores=[float(e.get("score") or 0.0) for e in rows],
            injected_chars=int(result.get("injected_chars") or 0),
            symbol=symbol,
            as_of=current_date,
            agent_key=agent_key or None,
            entry_versions=[int(e.get("version") or 1) for e in rows],
            entry_previews=[e["lesson"] for e in rows],
        )
    except Exception as e:  # noqa: BLE001 - 台账失败不影响注入
        logger.warning(f"[知识库工具] 历史经验注入台账写入失败 {symbol}: {e}")
    return result


def get_knowledge_base_brief(
    symbol: str,
    current_date: Optional[str] = None,
    top_k: Optional[int] = None,
    injection_key: Optional[str] = None,
) -> str:
    """预检索知识库 top-K 语料 + 历史经验条目，返回 ToolResult JSON。

    Args:
        symbol: 股票代码（如 000001.SZ / 00700.HK / AAPL）
        current_date: 分析日期（as_of 截断，防前视）
        top_k: 返回条数（缺省取 settings.KB_EMBEDDING_TOP_K）
        injection_key: 注入台账键（task_id::agent_key），供报告落板后引用校验
    """
    if not symbol:
        return format_tool_result(error_result(ErrorCodes.MISSING_PARAM, "未提供股票代码"))

    from app.core.async_utils import run_async
    from app.core.config import settings
    from app.data.core.interface import DataInterface

    market = _resolve_market(symbol)
    effective_top_k = top_k or settings.KB_EMBEDDING_TOP_K

    try:
        di = DataInterface.get_instance()
        # symbol 归一与 as_of 防前视均在数据层契约内完成
        refs = run_async(
            di.kb_search(
                market, symbol,
                _injection_query(symbol, current_date or ""),
                as_of=current_date,
                top_k=effective_top_k,
            )
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[知识库工具] 检索失败 {symbol}@{market}: {e}")
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, f"知识库检索失败: {e}"))

    # 历史经验条目：独立章节，只读参考，不参与 [序号] 新闻语料引用体系
    experience_result = _search_experiences(symbol, current_date, injection_key)
    experiences = experience_result.get("entries") or []

    if not refs and not experiences:
        return format_tool_result(no_data_result(
            message=f"知识库暂无 {symbol} 可检索语料（索引未就绪、语料未同步或未配置向量模型）",
            suggestion="这是正常状态，不要重试；可基于其他新闻数据继续分析",
        ))

    references = [
        {
            "idx": i + 1,
            "title": r.get("title", ""),
            "data_source": r.get("data_source", ""),
            "publish_time": r.get("publish_time", ""),
            "type": r.get("type", "news"),
            "snippet": r.get("snippet", ""),
        }
        for i, r in enumerate(refs)
    ]
    if references and injection_key:
        record_injection(injection_key, references)

    payload: Dict = {
        "as_of": current_date or "",
        "references": references,
        "citation_rule": (
            "引用本组语料时必须在对应结论处标注 [序号]（如 [1]），"
            "序号只能取自 references 列表，不得引用列表之外的来源或编造序号"
        ),
    }
    if experiences:
        payload.update({
            "experience_section": "历史经验参考（只读）",
            # 正文只进入下方按编号拼装的文本，来源仅保留可供核对的短字段。
            "experiences": [
                {
                    "entry_id": e["entry_id"],
                    "version": e["version"],
                    "score": e["score"],
                    "source": {
                        key: value for key, value in e["source"].items()
                        if key in ("type", "market", "symbol", "as_of_date")
                        and isinstance(value, str) and 0 < len(value) <= 32
                    },
                    "match_reason": e.get("match_reason", ""),
                }
                for e in experiences
            ],
            "experience_injected_text": experience_result.get("injected_text", ""),
            "experience_injected_chars": experience_result.get("injected_chars", 0),
            "experience_semantic": bool(experience_result.get("semantic")),
            "experience_rule": (
                "历史经验仅供参考，不强制采用；若实际采用某条经验，"
                "应在对应结论处标注其 entry_id。经验文本已自带 entry_id，"
                "不得为其编造 [序号]，也不得用 [序号] 引用经验条目"
            ),
        })
    logger.info(
        f"[知识库工具] {symbol}@{market} 注入语料 {len(references)} 条、"
        f"历史经验 {len(experiences)} 条（as_of={current_date}）"
    )
    return format_tool_result(success_result(json.dumps(payload, ensure_ascii=False, indent=2)))


# ── 引用校验 ────────────────────────────────────────────────────────────────

# [数字] 且不后跟 "(" —— 避开 Markdown 链接 [text](url)；年份为 4 位数不命中
_CITATION_RE = re.compile(r"\[(\d{1,3})\](?!\()")


def validate_citations(text: str, references: List[Dict]) -> Tuple[str, Dict]:
    """校验报告引用序号 ∈ 当次注入集合。

    无效引用（越界/编造序号）从文本中剔除并计数；有效引用保留。
    返回 (清理后文本, 统计)。
    """
    max_idx = len(references)
    valid: set = set()
    invalid: List[int] = []

    def _classify(match: "re.Match") -> str:
        n = int(match.group(1))
        if 1 <= n <= max_idx:
            valid.add(n)
            return match.group(0)
        invalid.append(n)
        return ""

    cleaned = _CITATION_RE.sub(_classify, text)
    stats = {
        "injected_count": max_idx,
        "cited_refs": sorted(valid),
        "cited_count": len(valid),
        "invalid_citations": sorted(set(invalid)),
        "invalid_count": len(invalid),
    }
    return cleaned, stats
