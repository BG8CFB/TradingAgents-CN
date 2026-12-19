"""本地结构化数据证据与引用核验（纯函数，无外部依赖）。

把公开、标准、非敏感的数值数据工具的真实成功 ToolResult 转为可引用的数据证据：
- ref 形如 D + 8 位小写十六进制，绑定工具、标的、基准日与内容摘要；
- excerpt 只保留标准化数据主体（列头 + 最近行），不含 URL、凭据与内部异常；
- 报告中的 [Dxxxxxxxx] 只能引用当前证据集合，未知编号会被移除，其余文本不动。
"""

import hashlib
import json
import re
from typing import Any, Optional

ALLOWED_TOOL_IDS = frozenset(
    {
        "daily_quotes",
        "daily_indicators",
        "money_flow",
        "margin_trade",
        "dragon_tiger",
        "block_trade",
    }
)

MAX_EXCERPT_CHARS = 1000

_CITATION_RE = re.compile(r"\[(D[0-9a-f]{8})\](?!\()")
_UNSAFE_TEXT_RE = re.compile(
    r"(?i)(?:https?://|ftp://|www\.|password\s*[:=]|passwd\s*[:=]|api[_-]?key\s*[:=]"
    r"|secret\s*[:=]|authorization\s*[:=]|bearer\s+\S+|traceback \(most recent call last\)"
    r'|(?:token|cookie|credential|password|secret|authorization|api[_-]?key)["\x27]?\s*[:=]'
    r'|file "|exception:|获取失败)'
)
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|authorization|cookie|credential)"
)


def _is_unsafe(text: str) -> bool:
    return bool(_UNSAFE_TEXT_RE.search(text))


def _escape_cell(text: str) -> str:
    cleaned = " ".join(text.replace("|", r"\|").split())
    return cleaned


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _from_records(records: list) -> Optional[tuple[list[str], list[str]]]:
    """标准化记录列表为 Markdown 表头与大表体（未截断）；无可用行返回 None。"""
    rows = [row for row in records if isinstance(row, dict)]
    if not rows:
        return None

    # 数值域只需原始标量。工具的嵌套元信息不属于行情，不展开、不参与指纹。
    ordered = dict.fromkeys(key for row in rows for key in row)
    columns = [
        key for key in ordered
        if not _SENSITIVE_KEY_RE.search(key) and not _is_unsafe(key)
        and not any(isinstance(row.get(key), (dict, list)) for row in rows)
    ]
    if not columns:
        return None

    header = [
        "| " + " | ".join(_escape_cell(col) for col in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    body: list[str] = []
    for row in rows:
        cells: list[str] = []
        unsafe = False
        for col in columns:
            text = _cell_text(row.get(col))
            if _is_unsafe(text):
                unsafe = True
                break
            cells.append(_escape_cell(text))
        if unsafe:
            continue
        body.append("| " + " | ".join(cells) + " |")
    if not body:
        return None
    return header, body


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and "-" in stripped and set(stripped) <= set("|-: ")


def _from_text(raw: str) -> Optional[tuple[list[str], list[str]]]:
    """标准化文本/表格数据主体：保留表头（含标题）与数据行，跳过不安全行。"""
    lines = [line.rstrip() for line in raw.splitlines() if line.strip() and not _is_unsafe(line)]
    if not lines:
        return None
    for idx in range(len(lines) - 1):
        if "|" in lines[idx] and _is_table_separator(lines[idx + 1]):
            return lines[: idx + 2], lines[idx + 2 :]
    return [lines[0]], lines[1:]


def _standardize_data(data: Any) -> Optional[tuple[list[str], list[str]]]:
    if isinstance(data, (dict, list)):
        records = [data] if isinstance(data, dict) else data
        if not records:
            return None
        return _from_records(records)

    if not isinstance(data, str):
        return None
    raw = data.strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return _from_text(raw)

    if isinstance(parsed, (dict, list)):
        records = [parsed] if isinstance(parsed, dict) else parsed
        if not records:
            return None
        return _from_records(records)
    if parsed is None:
        return None
    return _from_text(raw)


def _truncate_line(line: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(line) <= limit:
        return line
    if limit == 1:
        return "…"
    return line[: limit - 1] + "…"


def _fit_excerpt(header: list[str], body: list[str], limit: int = MAX_EXCERPT_CHARS) -> str:
    """在字数上限内保留表头与最近的数据行（从尾部向前装入，不编造内容）。"""
    header_text = "\n".join(header)
    if not body:
        return _truncate_line(header_text, limit)
    if len(header_text) >= limit:
        return _truncate_line(header_text, limit)

    available = limit - len(header_text) - 1
    if available <= 1:
        return _truncate_line(header_text, limit)

    selected: list[str] = []
    used = 0
    for line in reversed(body):
        cost = len(line) + (1 if selected else 0)
        if used + cost <= available:
            selected.append(line)
            used += cost
        elif not selected:
            selected.append(_truncate_line(line, available))
            break
        else:
            break
    selected.reverse()
    return header_text + "\n" + "\n".join(selected)


def build_data_evidence(
    *,
    tool_id: str,
    display_name: str,
    symbol: str,
    as_of: str,
    payload: str,
) -> Optional[dict]:
    """从真实成功的数值数据工具载荷构建一条结构化证据；不合格载荷返回 None。

    只接受白名单工具且 payload 为 status=success 的 ToolResult JSON。ref 与
    sha256 均绑定标准化后的完整数据内容，ref 额外绑定 tool_id/symbol/as_of。
    excerpt 最多 MAX_EXCERPT_CHARS 字，保留列头与最近行，跳过含凭据、外部
    URL 或内部异常的行。
    """
    if tool_id not in ALLOWED_TOOL_IDS or not isinstance(payload, str):
        return None
    try:
        envelope = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(envelope, dict) or envelope.get("status") != "success":
        return None

    standardized = _standardize_data(envelope.get("data"))
    if standardized is None:
        return None
    header, body = standardized
    full_content = "\n".join([*header, *body])
    excerpt = _fit_excerpt(header, body)
    if not full_content or not excerpt:
        return None

    digest = hashlib.sha256(full_content.encode("utf-8")).hexdigest()
    sym = str(symbol).strip()
    day = str(as_of).strip()
    binding = "\x00".join((tool_id, sym, day, digest)).encode("utf-8")
    ref = "D" + hashlib.sha256(binding).hexdigest()[:8]

    label = " ".join(str(display_name or "").split())
    if not label or _is_unsafe(label):
        label = tool_id

    return {
        "ref": ref,
        "tool_id": tool_id,
        "label": label,
        "symbol": sym,
        "as_of": day,
        "sha256": digest,
        "excerpt": excerpt,
    }


def validate_data_citations(text: str, evidence: list[dict]) -> tuple[str, list[str]]:
    """校验报告中的数据证据引用。

    合法 [Dxxxxxxxx] 须命中 evidence 中的 ref；未知同格式编号从文本移除，
    [n] 与 Markdown 链接 [..](..) 不受影响。返回 (清理后文本, 按出现序去重的
    合法 ref 列表，不含方括号)；不会新增引用。
    """
    known = {
        entry.get("ref")
        for entry in evidence
        if isinstance(entry, dict) and isinstance(entry.get("ref"), str)
    }
    cited: list[str] = []
    seen: set[str] = set()

    def _replace(match: "re.Match[str]") -> str:
        ref = match.group(1)
        if ref in known:
            if ref not in seen:
                seen.add(ref)
                cited.append(ref)
            return match.group(0)
        return ""

    cleaned = _CITATION_RE.sub(_replace, text)
    return cleaned, cited


def finalize_data_evidence(state: dict) -> None:
    """将本次预加载的证据附在报告上，不接受模型自报的快照或引用状态。

    各分析师仅能引用自己收到的记录。编号由工具、标的、截止日和内容共同决定，
    同一行情可在多个报告中分别出现。没有汇总节点的工作流也保留原始来源。
    """
    grouped = state.pop("_data_evidence", {})
    summary = state.get("structured_summary")
    if not isinstance(summary, dict):
        if not grouped:
            return
        summary = {}
    else:
        summary = dict(summary)
    summary.pop("data_evidence", None)
    evidence = [item for entries in grouped.values() for item in entries]
    if evidence:
        summary["data_evidence"] = evidence
    for field in ("analysis_summary", "investment_recommendation", "uncertainty"):
        if isinstance(summary.get(field), str):
            summary[field], _ = validate_data_citations(summary[field], evidence)
    if summary or isinstance(state.get("structured_summary"), dict):
        state["structured_summary"] = summary
