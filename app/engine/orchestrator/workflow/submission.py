"""submit_report 提交协议（P3，设计文档 §4.6b/§4.7）——替代「取最后一轮回复」。

现状报告 = result.final_text 隐式截取、机器可解析输出靠提示词约定 + 解析兜底；
改为显式工具提交：参数天然带 schema 校验，机器可解析链从提示词约定升级为
API 级强制。

- 每个节点装配唯一必然工具 submit_report：content（markdown 正文）+ 按节点
  type 的结构化字段（§4.7 表）；schema 校验失败 = 工具报错返回模型重试
  （bounded，计入 max_turns）
- SubmissionBox 捕获模式：工具 handler 闭包写 box → 节点装配层把工具传入
  run_conversation → 会话结束后 finalize_submission 取提交（模型未调用 →
  final_text 降级，标记 fallback_text）；提交工具标记 stop_on_success=True，
  成功提交后 Runner 立即结束会话（stop_reason=terminal_tool），不等待收尾回复
- 写入路径：commit_submission 统一「写黑板 reports + 发 report_ready（携带
  submission 来源标记）」——structured 在工具调用即时触发（报告 tab 精确
  锚点，不再依赖会话结束推断），fallback_text 在会话结束降级后触发；
  debater 例外不写黑板（提交内容落 rounds[side]，由辩论组管理，见 §4.2 类型表）
- judge 的 judge_decision 不收独立参数：现状三处落点（judge_decision /
  investment_plan / reports.research_team_decision）均为同一全文，schema 仅收
  content、落点映射在节点装配层——避免模型重复誊写全文导致三处漂移
"""

import json
import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.engine.orchestrator.block_trade_review import block_amount_issue
from app.engine.orchestrator.ma_review import ma_comparison_issue
from app.engine.orchestrator.price_review import index_cutoff_issue, price_move_issue
from app.engine.orchestrator.window_review import window_issue
from app.engine.prompts.horizon import HOLD_ACTION_HINT, HOLD_POSITION_HINT
from app.llm.core.types import ToolDef
from app.utils.tool_markup import has_tool_markup

from . import node_types as node_types_mod
from .node_types import SubmissionSchema

logger = logging.getLogger("orchestrator.workflow.submission")

SUBMISSION_STRUCTURED = "structured"
SUBMISSION_FALLBACK = "fallback_text"

TOOL_NAME = "submit_report"

# 未成功提交时公开固定原因，避免将工具请求原文或未核准的数字作为结果
BLOCK_AMOUNT_FAILURE = (
    "❌ 分析失败：报告中的大宗交易金额与分项合计或同源证据不一致，"
    "未通过提交校验，请核对原始逐笔数据后重试。"
)
MA_COMPARISON_FAILURE = (
    "❌ 分析失败：收盘价与均线的百分比比较与同源日线不一致，"
    "未通过提交校验，请核对方向与分母后重试。"
)
TOOL_MARKUP_FAILURE = "❌ 分析失败：该节点输出了未执行的工具请求，未形成有效报告。"
WINDOW_FAILURE = (
    "❌ 分析失败：指标区间或观察日序号与日线证据不符，"
    "请核对计算基日、变化次数和预测起算日后重试。"
)
PRICE_MOVE_FAILURE = "❌ 分析失败：报告中的价格变动与同源日线不符，请核对起止日、价格和涨跌幅。"
INDEX_CUTOFF_FAILURE = "❌ 分析失败：报告中的指数行情截止日与引用不符，请核对末个交易日。"
SUBMISSION_FAILURES = (
    BLOCK_AMOUNT_FAILURE, MA_COMPARISON_FAILURE, TOOL_MARKUP_FAILURE, WINDOW_FAILURE,
    PRICE_MOVE_FAILURE, INDEX_CUTOFF_FAILURE,
)

# trader/terminal 的 action 规范值（SignalProcessor 消费的中文枚举为 canonical）
_ACTION_CANONICAL = ("买入", "持有", "卖出")
_ACTION_ALIASES = {
    "buy": "买入",
    "sell": "卖出",
    "hold": "持有",
    "买入": "买入",
    "卖出": "卖出",
    "持有": "持有",
    "购买": "买入",
    "出售": "卖出",
    "观望": "持有",
    "维持": "持有",
    "清仓": "卖出",
    "加仓": "买入",
    "建仓": "买入",
}

# summarizer 的 final_signal 规范值（structured_summary 契约为英文枚举）
_SIGNAL_CANONICAL = ("Buy", "Hold", "Sell")
_SIGNAL_ALIASES = {
    "buy": "Buy",
    "hold": "Hold",
    "sell": "Sell",
    "买入": "Buy",
    "持有": "Hold",
    "卖出": "Sell",
}

class _SupportedNodeTypes(tuple):
    """派生自节点类型注册表的只读类型全集（保持 tuple 语义 + 注册后动态可见）。

    既有 import 绑定的常量在自定义类型 register_node_type 后同样能感知新增类型。
    """

    def _current(self):
        return node_types_mod.registered_node_types()

    def __contains__(self, item) -> bool:
        return item in self._current()

    def __iter__(self):
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())

    def __getitem__(self, index):
        return self._current()[index]


# 支持 schema 构建的节点类型（由节点类型注册表派生）
SUPPORTED_NODE_TYPES = _SupportedNodeTypes(node_types_mod.registered_node_types())


class SubmissionError(ValueError):
    """提交校验失败（工具层转错误字符串返回模型重试，计入 max_turns）"""


@dataclass
class Submission:
    """一次报告提交（content + 按 type 的结构化字段 + 提交来源标记）"""

    content: str
    fields: Dict[str, Any] = field(default_factory=dict)
    source: str = SUBMISSION_STRUCTURED


@dataclass
class SubmissionBox:
    """提交捕获盒（工具 handler 与节点装配层之间的传递载体；evidence 为本次核验可用的同源证据）"""

    value: Optional[Submission] = None
    evidence: Any = ()

    def set(self, submission: Submission) -> None:
        if self.value is not None:
            raise SubmissionError("报告已提交，请勿重复提交。")
        self.value = submission


# ── 枚举/数值规范化 ────────────────────────────────────────────────────────


def _normalize_enum(value: Any, aliases: Dict[str, str], canonical: tuple, label: str) -> str:
    """枚举字段规范化：别名映射 → canonical；缺失/未识别抛 SubmissionError"""
    if not isinstance(value, str) or value.strip().lower() not in aliases:
        raise SubmissionError(f"参数 {label} 必须是 {'/'.join(canonical)} 之一（收到: {value!r}），请修正后重新提交")
    return aliases[value.strip().lower()]


def _coerce_number(value: Any, label: str) -> float:
    """数值字段宽容转换（数字或数字字符串）；失败抛 SubmissionError"""
    if isinstance(value, bool) or value is None:
        raise SubmissionError(f"参数 {label} 必须是数字（收到: {value!r}）")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise SubmissionError(f"参数 {label} 必须是数字") from None
    if not math.isfinite(number):
        raise SubmissionError(f"参数 {label} 必须是有限数字")
    return number


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def normalize_analysis_reference(value: Any) -> List[Dict[str, str]]:
    """analysis_reference 归一为对象数组 [{title, url, summary}]。

    兼容历史字符串项：字符串 s → {title: s, url: "", summary: s}；
    对象项保留并补齐缺省键；其它类型抛 SubmissionError（错误信息指明项序号）。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise SubmissionError(
            "analysis_reference 必须是对象数组 [{title, url, summary}]（或旧版字符串数组），"
            f"收到: {type(value).__name__}"
        )
    refs: List[Dict[str, str]] = []
    for idx, item in enumerate(value):
        if isinstance(item, str):
            refs.append({"title": item, "url": "", "summary": item})
        elif isinstance(item, dict):
            title = item.get("title")
            url = item.get("url")
            summary = item.get("summary")
            title_s = "" if title is None else str(title)
            url_s = "" if url is None else str(url)
            summary_s = title_s if summary is None else str(summary)
            refs.append({"title": title_s, "url": url_s, "summary": summary_s or title_s})
        else:
            raise SubmissionError(
                f"analysis_reference 第 {idx + 1} 项必须是对象 {{title, url, summary}} 或字符串"
                f"（收到: {type(item).__name__}）"
            )
    return refs


def _normalize_object_list(value: Any, label: str, fields: tuple) -> List[Dict[str, str]]:
    """对象数组字段归一：缺失 → []；每项须为对象，缺省键补空字符串。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise SubmissionError(f"{label} 必须是对象数组（收到: {type(value).__name__}）")
    items: List[Dict[str, str]] = []
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise SubmissionError(
                f"{label} 第 {idx + 1} 项必须是对象（收到: {type(item).__name__}）"
            )
        items.append({f: "" if item.get(f) is None else str(item.get(f)) for f in fields})
    return items


# ── type × schema（§4.7 表：结构化输出契约从提示词迁移为工具参数 schema）────


_CONTENT_PROP: Dict[str, Any] = {
    "type": "string",
    "description": "完整报告 markdown 正文（人类可读的最终交付内容，先写正文再提交）",
}

_DECISION_PROPS: Dict[str, Any] = {
    "action": {
        "type": "string",
        "enum": list(_ACTION_CANONICAL),
        "description": f"投资动作（买入/持有/卖出，必填）。{HOLD_ACTION_HINT}。{HOLD_POSITION_HINT}",
    },
    "target_price": {
        "type": "number",
        "description": "第一目标价（本币）。没有可靠依据时省略，不得填零。",
    },
    "entry_low": {
        "type": "number",
        "description": "可执行做多计划的入场下沿。和上沿、止损触发价、第一目标价同时给出。",
    },
    "entry_high": {
        "type": "number",
        "description": "同一计划的入场上沿。单一入场价时等于入场下沿。",
    },
    "stop_loss": {
        "type": "number",
        "description": "做多计划实际触发止损的价格。须满足 0 < stop_loss < entry_low <= entry_high < target_price。",
    },
    "confidence": {
        "type": "number",
        "description": "决策信心 0-1（未明确提及可省略）",
    },
    "risk_score": {
        "type": "number",
        "description": "风险评分 0-1（未明确提及可省略）",
    },
    "reasoning": {
        "type": "string",
        "description": "决策主要理由的一句话摘要",
    },
}

# summarizer：structured_summary 的结构化字段（+ content）
_SUMMARIZER_PROPS: Dict[str, Any] = {
    "key_indicators": {
        "type": "object",
        "description": "关键点位（entry_price/target_price/stop_loss/support_level/resistance_level，值为字符串）",
    },
    "model_confidence": {
        "type": "number",
        "description": "模型信心 0-100",
    },
    "risk_assessment": {
        "type": "object",
        "description": "风险评估（level/score/description）",
    },
    "analysis_summary": {
        "type": "string",
        "description": "分析摘要（纯文本）",
    },
    "investment_recommendation": {
        "type": "string",
        "description": "投资建议（纯文本）",
    },
    "analysis_reference": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "参考来源标题"},
                "url": {"type": "string", "description": "链接（无则留空）"},
                "summary": {"type": "string", "description": "关键信息摘要"},
            },
            "required": ["title", "summary"],
        },
        "description": "分析依据/参考来源列表 [{title, url, summary}]（旧版字符串项会被归一为对象）",
    },
    "final_signal": {
        "type": "string",
        "enum": list(_SIGNAL_CANONICAL),
        "description": "最终信号（Buy/Hold/Sell）",
    },
    "data_cutoff": {
        "type": "string",
        "description": "数据截止时间/分析基准日（ISO 日期或时间；使用分析基准日或报告中的数据截止时间）",
    },
    "freshness": {
        "type": "object",
        "description": "各数据域新鲜度汇总，键为数据域/状态，值为字符串或对象（如 fresh/stale/missing/timeout；缺失/失败域必须列出）",
    },
    "uncertainty": {
        "type": "string",
        "description": "不确定性说明（关键未知、假设与置信度理由）",
    },
    "non_investment_advice": {
        "type": "boolean",
        "description": "固定为 true（本报告不构成投资建议）",
    },
    "experience_refs": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "entry_id": {"type": "string", "description": "历史经验/规则条目 ID"},
                "summary": {"type": "string", "description": "引用要点摘要"},
            },
            "required": ["entry_id", "summary"],
        },
        "description": "引用的历史经验/规则条目 [{entry_id, summary}]（无则 []）",
    },
    "data_sources": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "数据域"},
                "source": {"type": "string", "description": "实际来源"},
                "as_of": {"type": "string", "description": "该来源数据截止时间"},
            },
            "required": ["domain"],
        },
        "description": "实际使用的数据域/来源清单 [{domain, source, as_of}]（无则 []）",
    },
}

_SUMMARIZER_REQUIRED = (
    "key_indicators",
    "model_confidence",
    "risk_assessment",
    "analysis_summary",
    "investment_recommendation",
    "final_signal",
    "data_cutoff",
    "freshness",
    "uncertainty",
    "non_investment_advice",
)

# 各 type 的结构化附加参数（analyst/debater/judge 仅 content，见模块 docstring）
_TYPE_EXTRA_PROPS: Dict[str, Dict[str, Any]] = {
    "analyst": {},
    "debater": {},
    "judge": {},
    "trader": _DECISION_PROPS,
    "terminal": _DECISION_PROPS,
    "summarizer": _SUMMARIZER_PROPS,
}

# 各 type 的必填附加参数
_TYPE_EXTRA_REQUIRED: Dict[str, List[str]] = {
    "analyst": [],
    "debater": [],
    "judge": [],
    "trader": ["action"],
    "terminal": ["action"],
    "summarizer": list(_SUMMARIZER_REQUIRED),
}

# 内置类型的工具描述补充语（供 schema_builder 与 build_tool_description 共用）
_BUILTIN_DESCRIPTION_EXTRA: Dict[str, str] = {
    "trader": f"，并填写结构化决策参数（action 必填）。{HOLD_ACTION_HINT}",
    "terminal": f"，并填写最终决策参数（action 必填）。{HOLD_ACTION_HINT}",
    "summarizer": "，并填写全部结构化总结字段",
}


def _builtin_submission_schema(node_type: str) -> SubmissionSchema:
    """内置节点类型的 schema 描述（node_types 注册表 schema_builder 的构建源）。"""
    if node_type not in _TYPE_EXTRA_PROPS:
        raise SubmissionError(f"未知节点类型: {node_type!r}（支持: {SUPPORTED_NODE_TYPES}）")
    return SubmissionSchema(
        properties=dict(_TYPE_EXTRA_PROPS[node_type]),
        required=tuple(_TYPE_EXTRA_REQUIRED[node_type]),
        description_extra=_BUILTIN_DESCRIPTION_EXTRA.get(node_type, ""),
    )


def _custom_submission_schema(node_type: str) -> Optional[SubmissionSchema]:
    """已登记自定义类型的 schema 描述（未提供 schema_builder 返回 None）。"""
    type_spec = node_types_mod.get_node_type(node_type)
    if type_spec is None or type_spec.schema_builder is None:
        return None
    return type_spec.schema_builder()


def build_params_schema(node_type: str) -> Dict[str, Any]:
    """节点 type → submit_report 参数 JSON Schema（协议层强校验的一手来源）"""
    if not node_types_mod.is_registered_node_type(node_type):
        raise SubmissionError(f"未知节点类型: {node_type!r}（支持: {SUPPORTED_NODE_TYPES}）")
    props: Dict[str, Any] = {"content": _CONTENT_PROP}
    required: List[str] = ["content"]
    if node_type in _TYPE_EXTRA_PROPS:
        props.update(_TYPE_EXTRA_PROPS[node_type])
        required.extend(_TYPE_EXTRA_REQUIRED[node_type])
    else:
        schema = _custom_submission_schema(node_type)
        if schema is not None:
            props.update(schema.properties)
            required.extend(schema.required)
    return {
        "type": "object",
        "properties": props,
        "required": required,
    }


def build_tool_description(node_type: str) -> str:
    """节点 type → 工具描述（提交规范契约段：唯一提交入口 + 收尾约束）"""
    extra_hint = _BUILTIN_DESCRIPTION_EXTRA.get(node_type, "")
    if not extra_hint:
        schema = _custom_submission_schema(node_type)
        if schema is not None:
            extra_hint = schema.description_extra
    return (
        "提交你的最终产出（唯一提交入口；提交即定稿，不要再用其他方式输出结论）。"
        f"content 为完整报告 markdown 正文{extra_hint}。"
        "提交成功后会话即结束，不要重复提交报告内容。"
    )


# ── 提交校验（handler 内同步执行；失败 → SubmissionError → 模型有界重试）────


def _iter_text_leaves(value: Any) -> Iterator[str]:
    """只遍历提交中的文本值，忽略重复或自引用的容器，避免递归和大列表副本。"""
    stack = [iter((value,))]
    seen: set[int] = set()
    while stack:
        try:
            current = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(current, str):
            yield current
        elif isinstance(current, (dict, list, tuple)) and id(current) not in seen:
            seen.add(id(current))
            stack.append(iter(current.values() if isinstance(current, dict) else current))


def parse_submission_object(text: str) -> Optional[dict]:
    """从直接回复或 JSON 代码块读取单个对象，语法错误或其他类型返回 None。"""
    payload = text.strip()
    if payload.startswith("```") and payload.endswith("```"):
        payload = payload[3:-3].strip()
        if payload[:4].lower() == "json":
            payload = payload[4:].strip()
    if not (payload.startswith("{") and payload.endswith("}")):
        return None
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _state_evidence(state: Optional[Dict[str, Any]]) -> tuple:
    """收集能用于逐笔金额、均线比较和日期核验的证据，各自按业务规则判断能否唯一匹配。"""
    raw = state.get("_data_evidence") if isinstance(state, dict) else None
    entries: List[Any] = []
    if isinstance(raw, dict):
        for group in raw.values():
            if isinstance(group, (list, tuple)):
                entries.extend(group)
    elif isinstance(raw, (list, tuple)):
        entries.extend(raw)
    return tuple(
        entry
        for entry in entries
        if isinstance(entry, dict)
        and (
            entry.get("tool_id") == "block_trade"
            or (entry.get("tool_id") == "market_quotes" and entry.get("index_stats"))
            or (
                entry.get("tool_id") == "daily_quotes"
                and (entry.get("daily_stats") or entry.get("rsi14") or entry.get("_daily_bars"))
            )
        )
    )


def _submission_conflict(
    content: str, fields: Dict[str, Any], evidence: Any
) -> Optional[tuple[str, str]]:
    """逐个文本值核对，不跨字段拼数字。返回模型可用的纠错提示及降级时公开的占位。"""
    tool_error = ("报告中含未执行的工具请求，请核对实际结果并提交正式正文", TOOL_MARKUP_FAILURE)
    if has_tool_markup(content):
        return tool_error
    obj = parse_submission_object(content)
    for text in _iter_text_leaves((content if obj is None else obj, fields)):
        # 嵌套字段与 JSON 转义后的值在解码后才能判断。
        if text is not content and has_tool_markup(text):
            return tool_error
        if issue := block_amount_issue(text, evidence):
            return issue, BLOCK_AMOUNT_FAILURE
        if issue := ma_comparison_issue(text, evidence):
            return issue, MA_COMPARISON_FAILURE
        if issue := window_issue(text, evidence):
            return issue, WINDOW_FAILURE
        if issue := price_move_issue(text, evidence):
            return issue, PRICE_MOVE_FAILURE
        if issue := index_cutoff_issue(text, evidence):
            return issue, INDEX_CUTOFF_FAILURE
    return None


def validate_submission(
    node_type: str,
    content: str,
    fields: Dict[str, Any],
    *,
    evidence: Any = (),
) -> Dict[str, Any]:
    """按 type 校验并规范化结构化字段，返回规范化结果（不修改 content）。

    required 缺失 / 枚举非法 / 数值不可解析 → SubmissionError（错误信息面向模型，
    指明修正方向）；数值越界做宽容裁剪（与 SignalProcessor/summary 现状一致）。
    对正文与结构化字段的文本值统一检查工具残片、大宗金额、均线比较和日期窗口，确定冲突先抛出 SubmissionError。
    """
    if not isinstance(content, str) or not content.strip():
        raise SubmissionError("缺少必填参数 content（完整报告 markdown 正文）")
    if not node_types_mod.is_registered_node_type(node_type):
        raise SubmissionError(f"未知节点类型: {node_type!r}（支持: {SUPPORTED_NODE_TYPES}）")
    if conflict := _submission_conflict(content, fields, evidence):
        raise SubmissionError(conflict[0])
    if node_type in ("analyst", "debater", "judge"):
        return {}
    if node_type in ("trader", "terminal"):
        normalized: Dict[str, Any] = {
            "action": _normalize_enum(fields.get("action"), _ACTION_ALIASES, _ACTION_CANONICAL, "action")
        }
        if fields.get("target_price") is not None:
            normalized["target_price"] = _coerce_number(fields["target_price"], "target_price")
            if normalized["target_price"] <= 0:
                raise SubmissionError("target_price 须为正数，没有依据时请省略")
        # 兼容仅含 action 或单一目标价的旧提交。新点位不可拆分，以免核验时错用不同计划的价格。
        entry_keys = ("stop_loss", "entry_low", "entry_high")
        if any(fields.get(key) is not None for key in entry_keys):
            if normalized["action"] != "买入":
                raise SubmissionError("只有买入计划可提交做多入场区间，观望时请省略入场与止损字段")
            if "target_price" not in normalized or any(fields.get(key) is None for key in entry_keys):
                raise SubmissionError("同一做多计划须同时给出 stop_loss、entry_low、entry_high 和 target_price")
            stop, low, high = (_coerce_number(fields[key], key) for key in entry_keys)
            if not 0 < stop < low <= high < normalized["target_price"]:
                raise SubmissionError(
                    "价格顺序无效，须满足 0 < stop_loss < entry_low <= entry_high < target_price，"
                    "请核对正文与实际触发价后重新提交，禁止为通过校验虚构点位"
                )
            normalized.update(stop_loss=stop, entry_low=low, entry_high=high)
        if fields.get("confidence") is not None:
            normalized["confidence"] = _clamp(_coerce_number(fields["confidence"], "confidence"), 0.0, 1.0)
        if fields.get("risk_score") is not None:
            normalized["risk_score"] = _clamp(_coerce_number(fields["risk_score"], "risk_score"), 0.0, 1.0)
        if fields.get("reasoning") is not None:
            normalized["reasoning"] = str(fields["reasoning"])
        return normalized
    if node_type == "summarizer":
        missing = [k for k in _SUMMARIZER_REQUIRED if fields.get(k) is None]
        if missing:
            raise SubmissionError(f"结构化总结缺少必填字段: {', '.join(missing)}，请补齐后重新提交")
        if not isinstance(fields["key_indicators"], dict):
            raise SubmissionError("key_indicators 必须是对象（点位键值）")
        if not isinstance(fields["risk_assessment"], dict):
            raise SubmissionError("risk_assessment 必须是对象（level/score/description）")
        if not isinstance(fields["data_cutoff"], str):
            raise SubmissionError("data_cutoff 必须是字符串（数据截止时间/分析基准日）")
        if not isinstance(fields["freshness"], dict):
            raise SubmissionError("freshness 必须是对象（键为数据域/状态，值为字符串或对象）")
        if not isinstance(fields["uncertainty"], str):
            raise SubmissionError("uncertainty 必须是字符串（不确定性说明）")
        if fields["non_investment_advice"] is not True:
            raise SubmissionError("non_investment_advice 必须为 true（本报告不构成投资建议）")
        normalized = {
            "key_indicators": fields["key_indicators"],
            "model_confidence": _clamp(_coerce_number(fields["model_confidence"], "model_confidence"), 0, 100),
            "risk_assessment": fields["risk_assessment"],
            "analysis_summary": str(fields["analysis_summary"]),
            "investment_recommendation": str(fields["investment_recommendation"]),
            "final_signal": _normalize_enum(fields["final_signal"], _SIGNAL_ALIASES, _SIGNAL_CANONICAL, "final_signal"),
            "analysis_reference": normalize_analysis_reference(fields.get("analysis_reference")),
            "data_cutoff": fields["data_cutoff"],
            "freshness": fields["freshness"],
            "uncertainty": fields["uncertainty"],
            "non_investment_advice": True,
            "experience_refs": _normalize_object_list(fields.get("experience_refs"), "experience_refs", ("entry_id", "summary")),
            "data_sources": _normalize_object_list(fields.get("data_sources"), "data_sources", ("domain", "source", "as_of")),
        }
        return normalized
    schema = _custom_submission_schema(node_type)
    if schema is not None:
        if schema.validator is not None:
            return schema.validator(fields)
        if schema.properties:
            return dict(fields)
    return {}


# ── 写入路径（structured 即时 / fallback 会话结束，共用单条路径）───────────


async def commit_submission(
    submission: Submission,
    *,
    state: Optional[Dict[str, Any]],
    report_key: str,
    event_sink: Optional[Any],
    agent_key: str = "",
    phase: str = "",
    display_name: str = "",
) -> None:
    """提交落黑板 + 按统一完整性规则发报告事件（携带 submission 来源标记）。

    report_key 为空（debater 例外）时不写黑板不发事件——提交内容由辩论组
    rounds[side] 管理。有效稿发 report_ready；空内容/占位失败/工具控制标签
    仅发 report_failed（不含原文，不携带 submission 标记）。与黑板已有内容
    相同的未变化稿件不产生新事件。事件发射失败不阻断节点（与 pipeline
    _emit_report_ready 同语义）；merge 侧 diff 发射因黑板已有同值内容而自然跳过。
    """
    if not report_key:
        return
    unchanged = False
    if state is not None:
        reports = state.setdefault("reports", {})
        unchanged = report_key in reports and reports.get(report_key) == submission.content
        reports[report_key] = submission.content
    if event_sink is None or unchanged:
        return
    try:
        from app.engine.orchestrator import registry
        from app.engine.report_integrity import emit_report_event

        await emit_report_event(
            event_sink,
            agent_key=agent_key,
            phase=phase,
            report_key=report_key,
            title=registry.report_title(report_key, display_name),
            content=submission.content,
            submission=submission.source,
        )
    except Exception as e:  # noqa: BLE001 - 事件失败不阻断提交
        logger.warning(f"⚠️ [submission] report_ready 发射失败: {e}")


def make_submit_report_tool(
    box: SubmissionBox,
    *,
    node_type: str,
    report_key: str = "",
    state: Optional[Dict[str, Any]] = None,
    event_sink: Optional[Any] = None,
    agent_key: str = "",
    phase: str = "",
    display_name: str = "",
) -> ToolDef:
    """构造节点的 submit_report 工具（SubmissionBox 模式：handler 闭包捕获上下文）。

    Args:
        box: 提交捕获盒（节点装配层创建，会话结束后 finalize 取值）
        node_type: 决定参数 schema 与校验规则（SUPPORTED_NODE_TYPES 之一）
        report_key: 主输出报告键；空 = 不写黑板（debater 例外模式）
        state / event_sink / agent_key / phase / display_name: 黑板与事件上下文
    """
    if not node_types_mod.is_registered_node_type(node_type):
        raise SubmissionError(f"未知节点类型: {node_type!r}（支持: {SUPPORTED_NODE_TYPES}）")
    # 证据只在创建工具时装配一次：分析师显式空列表不回落 state，其他节点收集可核验证据
    # 分析师仅引用本节点的预加载结果，其他节点继承启动时已有的汇总证据。
    if node_type != "analyst" and not box.evidence:
        box.evidence = _state_evidence(state)

    async def handler(**input: Any) -> str:
        fields = {k: v for k, v in input.items() if k != "content"}
        normalized = validate_submission(
            node_type, input.get("content"), fields, evidence=box.evidence
        )
        box.set(Submission(content=input["content"].strip(), fields=normalized, source=SUBMISSION_STRUCTURED))
        await commit_submission(
            box.value,
            state=state,
            report_key=report_key,
            event_sink=event_sink,
            agent_key=agent_key,
            phase=phase,
            display_name=display_name,
        )
        return "✅ 已收到报告提交。"

    return ToolDef(
        name=TOOL_NAME,
        description=build_tool_description(node_type),
        params_schema=build_params_schema(node_type),
        handler=handler,
        is_concurrency_safe=False,
        stop_on_success=True,
    )


def finalize_submission(
    box: SubmissionBox,
    *,
    final_text: str = "",
    fallback_fields: Optional[Dict[str, Any]] = None,
) -> Submission:
    """会话结束后取提交：模型已提交 → 原样返回；未调用 → final_text 降级。

    降级路径（可靠性保证，§4.6b）：content = final_text，结构化字段回退
    调用方传入的文本解析结果（SignalProcessor / summary JSON 提取），
    标记 fallback_text。降级文本含未执行工具请求或可证实的数值冲突时，改为固定失败占位
    并清空结构化字段，交由 report_failed 机制处理。
    """
    if box.value is not None:
        return box.value
    text = (final_text or "").strip()
    fields = dict(fallback_fields or {})
    if conflict := _submission_conflict(text, fields, box.evidence):
        return Submission(
            content=conflict[1],
            fields={},
            source=SUBMISSION_FALLBACK,
        )
    return Submission(
        content=text,
        fields=fields,
        source=SUBMISSION_FALLBACK,
    )
