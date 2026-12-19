"""选股条件 DSL — 纯逻辑解析/校验/求值（无 I/O，可单测）。

节点契约（规范化后的内部形态，可直接 JSON 序列化）：
- 叶子: {"type": "leaf", "field": str, "operator": str, "value": Any}
        或 {"type": "leaf", "field": str, "operator": str, "target_field": str}
- 组合: {"type": "group", "logic": "AND"|"OR"|"NOT", "children": [node, ...]}

语义：
- AND 全部满足；OR 任一满足；NOT 子节点全不满足（等价 MongoDB $nor）。
- 字段缺失/None 视为该叶子不满足（布尔求值仍按 AND/OR/NOT 组合）。
- 输入兼容旧格式 {logic, children}、旧叶子 {field, op, value} 与
  {field, op, right_field}，以及 ScreeningCondition 列表。
- 校验限制：组合节点最大嵌套深度 5（根组合节点为第 1 层），最大叶子数 100。
"""

from __future__ import annotations

import json
from datetime import date
from functools import cmp_to_key
from typing import Any, Callable, Dict, Iterable, List, Optional

from app.models.screening import FIELD_SYNONYMS, ALL_DSL_FIELDS, OperatorType
from app.utils.timezone import now_tz


class ScreeningDSLError(ValueError):
    """条件 DSL 解析/校验错误（路由层映射为 422）。"""


MAX_DEPTH = 5
MAX_LEAVES = 100

_OPERATOR_ALIASES = {
    "gt": ">",
    "lt": "<",
    "gte": ">=",
    "lte": "<=",
    "eq": "==",
    "ne": "!=",
    "in": "in",
    "not_in": "not_in",
    "contains": "contains",
    "between": "between",
    "cross_up": "cross_up",
    "cross_down": "cross_down",
    ">": ">",
    "<": "<",
    ">=": ">=",
    "<=": "<=",
    "==": "==",
    "!=": "!=",
}

VALID_OPERATORS = {op.value for op in OperatorType}
_COMPARE_OPS = {">", ">=", "<", "<=", "==", "!="}
_CROSS_OPS = {"cross_up", "cross_down"}
_VALID_LOGIC = {"AND", "OR", "NOT"}


def resolve_field(field: Any) -> Any:
    """字段同义词归一（market_cap→total_mv 等）。"""
    if not isinstance(field, str):
        return field
    name = field.strip()
    return FIELD_SYNONYMS.get(name, name)


def normalize_operator(op: Any) -> Any:
    """操作符别名归一（gt→>、gte→>= 等）。未知值原样返回由校验报错。"""
    if not isinstance(op, str):
        return op
    key = op.strip()
    return _OPERATOR_ALIASES.get(key.lower(), _OPERATOR_ALIASES.get(key, key))


def is_group(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    if node.get("type") == "group":
        return True
    return "children" in node or ("logic" in node and "field" not in node)


def normalize_leaf(raw: Any) -> Dict[str, Any]:
    """把单个条件（dict / pydantic 模型）规范化为叶子节点。"""
    if not isinstance(raw, dict):
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        else:
            raise ScreeningDSLError(f"条件节点格式非法: {raw!r}")

    field = resolve_field(raw.get("field"))
    operator = normalize_operator(raw.get("operator", raw.get("op")))
    if not isinstance(field, str) or not field:
        raise ScreeningDSLError("条件叶子缺少 field")
    if not isinstance(operator, str) or not operator:
        raise ScreeningDSLError(f"条件 {field} 缺少操作符 operator/op")

    target = raw.get("target_field", raw.get("right_field"))
    if target is not None:
        target = resolve_field(target)
        if not isinstance(target, str) or not target:
            raise ScreeningDSLError(f"条件 {field} 的 target_field 非法: {target!r}")
        return {"type": "leaf", "field": field, "operator": operator,
                "target_field": target}

    if "value" not in raw or raw.get("value") is None:
        raise ScreeningDSLError(f"条件 {field} 缺少 value 或 target_field")
    value = raw.get("value")
    if isinstance(value, tuple):
        value = list(value)
    return {"type": "leaf", "field": field, "operator": operator, "value": value}


def normalize_tree(raw: Any) -> Optional[Dict[str, Any]]:
    """把任意兼容格式的条件输入规范化为统一节点树；空输入返回 None。"""
    if raw is None:
        return None
    if hasattr(raw, "model_dump") and not isinstance(raw, dict):
        raw = raw.model_dump()
    if isinstance(raw, (list, tuple)):
        children = [normalize_tree(item) for item in raw if item not in (None, {}, [])]
        children = [c for c in children if c is not None]
        if not children:
            return None
        if len(children) == 1:
            return children[0]
        return {"type": "group", "logic": "AND", "children": children}
    if not isinstance(raw, dict):
        raise ScreeningDSLError(f"条件格式非法: {type(raw).__name__}")

    if is_group(raw):
        logic_raw = raw.get("logic", "AND")
        logic = str(logic_raw).strip().upper() if logic_raw is not None else "AND"
        children_raw = raw.get("children") or []
        if not isinstance(children_raw, (list, tuple)):
            raise ScreeningDSLError("组合节点的 children 必须为数组")
        children = []
        for child in children_raw:
            node = normalize_tree(child)
            if node is not None:
                children.append(node)
        if not children:
            return None
        return {"type": "group", "logic": logic, "children": children}
    return normalize_leaf(raw)


def leaves(node: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按顺序展开全部叶子节点。"""
    if not node:
        return []
    if is_group(node):
        out: List[Dict[str, Any]] = []
        for child in node.get("children", []):
            out.extend(leaves(child))
        return out
    return [node]


def collect_fields(node: Optional[Dict[str, Any]], include_target: bool = True) -> List[str]:
    """收集条件引用的字段（保序去重）。"""
    fields: List[str] = []
    for leaf in leaves(node):
        f = leaf.get("field")
        if isinstance(f, str) and f not in fields:
            fields.append(f)
        target = leaf.get("target_field")
        if include_target and isinstance(target, str) and target not in fields:
            fields.append(target)
    return fields


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_leaf(leaf: Dict[str, Any], known_fields: Iterable[str]) -> None:
    known = set(known_fields)
    field = leaf.get("field")
    operator = leaf.get("operator")
    if field not in known:
        raise ScreeningDSLError(f"不支持的字段: {field}")
    if operator not in VALID_OPERATORS:
        raise ScreeningDSLError(f"不支持的操作符: {operator}")

    target = leaf.get("target_field")
    if target is not None:
        if target not in known:
            raise ScreeningDSLError(f"不支持的目标字段: {target}")
        if operator not in _COMPARE_OPS and operator not in _CROSS_OPS:
            raise ScreeningDSLError(f"字段比较不支持操作符: {operator}")
        return

    if operator in _CROSS_OPS:
        raise ScreeningDSLError(f"操作符 {operator} 需要提供 target_field")
    value = leaf.get("value")
    if operator == "between":
        if (not isinstance(value, (list, tuple)) or len(value) != 2
                or not all(_is_number(v) for v in value)):
            raise ScreeningDSLError("between 的 value 必须为 [下限, 上限] 两个数值")
        if value[0] > value[1]:
            raise ScreeningDSLError("between 的下限不能大于上限")
    elif operator in ("in", "not_in"):
        if not isinstance(value, (list, tuple)) or len(value) == 0:
            raise ScreeningDSLError(f"{operator} 的 value 必须为非空数组")
    elif operator == "contains":
        if isinstance(value, (list, tuple, dict, bool)) or value is None:
            raise ScreeningDSLError("contains 的 value 必须为标量")
    else:
        if isinstance(value, (list, tuple, dict, bool)) or value is None:
            raise ScreeningDSLError(f"{operator} 的 value 必须为标量")


def validate_tree(node: Optional[Dict[str, Any]],
                  known_fields: Optional[Iterable[str]] = None) -> None:
    """校验节点树：字段/操作符/值形状/深度/叶子数；非法抛 ScreeningDSLError。"""
    if node is None:
        return
    known = known_fields if known_fields is not None else ALL_DSL_FIELDS
    leaf_count = 0

    def walk(n: Dict[str, Any], group_depth: int) -> None:
        nonlocal leaf_count
        if is_group(n):
            if group_depth > MAX_DEPTH:
                raise ScreeningDSLError(f"条件嵌套深度超过上限 {MAX_DEPTH}")
            logic = n.get("logic")
            if logic not in _VALID_LOGIC:
                raise ScreeningDSLError(f"不支持的逻辑运算符: {logic}")
            children = n.get("children")
            if not isinstance(children, list) or not children:
                raise ScreeningDSLError("组合节点的 children 不能为空")
            for child in children:
                walk(child, group_depth + 1)
            return
        leaf_count += 1
        if leaf_count > MAX_LEAVES:
            raise ScreeningDSLError(f"条件叶子数超过上限 {MAX_LEAVES}")
        _validate_leaf(n, known)

    walk(node, 1)


def parse_and_validate(raw: Any, known_fields: Optional[Iterable[str]] = None) -> Optional[Dict[str, Any]]:
    """规范化 + 校验，返回规范节点树或 None。"""
    node = normalize_tree(raw)
    validate_tree(node, known_fields)
    return node


def prune_tree(node: Optional[Dict[str, Any]],
               allowed_fields: Iterable[str]) -> Optional[Dict[str, Any]]:
    """裁剪掉字段不在白名单的叶子；裁剪后为空的组合节点一并移除。"""
    if not node:
        return None
    allowed = set(allowed_fields)
    if is_group(node):
        children = [c for c in (prune_tree(ch, allowed) for ch in node.get("children", [])) if c]
        if not children:
            return None
        return {"type": "group", "logic": node.get("logic", "AND"), "children": children}
    field = node.get("field")
    target = node.get("target_field")
    if field not in allowed:
        return None
    if target is not None and target not in allowed:
        return None
    return node


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compare_values(actual: Any, operator: str, right: Any,
                   is_field_compare: bool = False) -> bool:
    """单个叶子比较；缺失（None/NaN）或类型不可比返回 False。"""
    if actual is None:
        return False
    if isinstance(actual, float) and actual != actual:
        return False
    if is_field_compare and (right is None or (isinstance(right, float) and right != right)):
        return False

    if operator in (">", ">=", "<", "<="):
        left_f, right_f = _to_float(actual), _to_float(right)
        if left_f is None or right_f is None:
            return False
        if operator == ">":
            return left_f > right_f
        if operator == ">=":
            return left_f >= right_f
        if operator == "<":
            return left_f < right_f
        return left_f <= right_f
    if operator == "between":
        left_f = _to_float(actual)
        if left_f is None or not isinstance(right, (list, tuple)) or len(right) != 2:
            return False
        lo, hi = _to_float(right[0]), _to_float(right[1])
        if lo is None or hi is None:
            return False
        return lo <= left_f <= hi
    if operator == "==":
        if isinstance(actual, (int, float)) and not isinstance(actual, bool):
            lf, rf = _to_float(actual), _to_float(right)
            if rf is not None and not isinstance(right, str):
                return lf == rf
        return actual == right
    if operator == "!=":
        if isinstance(actual, (int, float)) and not isinstance(actual, bool):
            lf, rf = _to_float(actual), _to_float(right)
            if rf is not None and not isinstance(right, str):
                return lf != rf
        return actual != right
    if operator in ("in", "not_in"):
        if not isinstance(right, (list, tuple)):
            return False
        contained = actual in right
        if not contained and isinstance(actual, (int, float)) and not isinstance(actual, bool):
            af = _to_float(actual)
            contained = any(_to_float(v) == af for v in right
                            if not isinstance(v, str))
        return contained if operator == "in" else not contained
    if operator == "contains":
        if right is None:
            return False
        return str(right).lower() in str(actual).lower()
    return False


def evaluate_detail(
    node: Optional[Dict[str, Any]],
    get_value: Callable[[str], Any],
    *,
    get_previous: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """求值并返回匹配、命中解释及缺失字段。技术筛选可提供前一交易日的取值函数。

    未提供前值函数的单日查询沿用原比较规则，不判定穿越。提供时前一日允许相等，
    本日须严格越过目标。任何一侧缺少任一日的值都不构成穿越。
    """
    if not node:
        return {"matched": True, "hits": [], "missing_fields": []}

    if is_group(node):
        child_results = [
            evaluate_detail(c, get_value, get_previous=get_previous) for c in node.get("children", [])
        ]
        logic = node.get("logic", "AND")
        flags = [r["matched"] for r in child_results]
        if logic == "AND":
            matched = all(flags)
            hits = [h for r in child_results if r["matched"] for h in r["hits"]] if matched else []
        elif logic == "OR":
            matched = any(flags)
            hits = [h for r in child_results if r["matched"] for h in r["hits"]]
        else:  # NOT：子节点全不满足（与 MongoDB $nor 等价）
            matched = not any(flags)
            hits = []
        missing: List[str] = []
        for r in child_results:
            for f in r["missing_fields"]:
                if f not in missing:
                    missing.append(f)
        return {"matched": matched, "hits": hits, "missing_fields": missing}

    field = node["field"]
    operator = node["operator"]
    target = node.get("target_field")
    actual = get_value(field)
    missing: List[str] = []
    if actual is None or (isinstance(actual, float) and actual != actual):
        missing.append(field)
    if target is not None:
        target_actual = get_value(target)
        if target_actual is None or (isinstance(target_actual, float) and target_actual != target_actual):
            missing.append(target)
        if operator in _CROSS_OPS and get_previous is not None:
            previous, previous_target = get_previous(field), get_previous(target)
            for key, value in ((field, previous), (target, previous_target)):
                if (value is None or (isinstance(value, float) and value != value)) and key not in missing:
                    missing.append(key)
            before, after = ("<=", ">") if operator == "cross_up" else (">=", "<")
            matched = (
                not missing
                and compare_values(previous, before, previous_target, is_field_compare=True)
                and compare_values(actual, after, target_actual, is_field_compare=True)
            )
        else:
            matched = compare_values(actual, operator, target_actual, is_field_compare=True)
        hit: Dict[str, Any] = {
            "field": field, "operator": operator, "value": target,
            "actual": actual, "target_field": target, "actual_target": target_actual,
        }
    else:
        value = node.get("value")
        matched = compare_values(actual, operator, value)
        hit = {"field": field, "operator": operator, "value": value, "actual": actual}
    if not matched:
        hit = None  # type: ignore[assignment]
    return {
        "matched": bool(matched),
        "hits": [hit] if hit else [],
        "missing_fields": missing,
    }


def evaluate_tree(node: Optional[Dict[str, Any]],
                  get_value: Callable[[str], Any]) -> bool:
    """只取是否满足。"""
    return bool(evaluate_detail(node, get_value)["matched"])


def _format_value(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_format_value(v) for v in value) + "]"
    if isinstance(value, str):
        return value
    return str(value)


def format_summary(node: Optional[Dict[str, Any]]) -> str:
    """条件摘要文本（导出与审计用）。"""
    if not node:
        return "无筛选条件（全部股票）"
    if is_group(node):
        logic = node.get("logic", "AND")
        parts = [format_summary(c) for c in node.get("children", [])]
        if len(parts) == 1 and logic != "NOT":
            return parts[0]
        if logic == "NOT":
            return "NOT (" + " OR ".join(parts) + ")"
        joiner = " AND " if logic == "AND" else " OR "
        inner = joiner.join(parts)
        return f"({inner})" if len(parts) > 1 else inner
    if node.get("target_field") is not None:
        return f"{node['field']} {node['operator']} {node['target_field']}"
    return f"{node['field']} {node['operator']} {_format_value(node.get('value'))}"


def _cmp_values(a: Any, b: Any) -> int:
    if a is None and b is None:
        return 0
    if a is None:
        return 1
    if b is None:
        return -1
    try:
        if a < b:
            return -1
        if a > b:
            return 1
        return 0
    except TypeError:
        sa, sb = str(a), str(b)
        return -1 if sa < sb else (1 if sa > sb else 0)


def sort_records(records: List[Dict[str, Any]],
                 order_by: Optional[List[Dict[str, str]]]) -> List[Dict[str, Any]]:
    """多字段稳定排序：None 始终排最后，支持 asc/desc 与数字/字符串字段。"""
    if not order_by:
        return records
    result = list(records)
    for order in reversed(order_by):
        field = resolve_field(order.get("field", ""))
        direction = str(order.get("direction", "desc")).lower()
        if direction not in ("asc", "desc"):
            direction = "desc"

        def _cmp(x: Dict[str, Any], y: Dict[str, Any]) -> int:
            c = _cmp_values(x.get(field), y.get(field))
            return c if direction == "asc" else -c

        # None 始终排最后：先按 is_none 单独分组，再按方向比较非空值
        with_values = [r for r in result if r.get(field) is not None]
        without_values = [r for r in result if r.get(field) is None]
        with_values.sort(key=cmp_to_key(_cmp))
        result = with_values + without_values
    return result


def conditions_digest(node: Optional[Dict[str, Any]]) -> str:
    """稳定 JSON 摘要（存储/审计用）。"""
    if not node:
        return ""
    return json.dumps(node, ensure_ascii=False, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# 排除规则纯函数（DB 路径 / 传统路径 / 策略路径共用）
# ---------------------------------------------------------------------------

def is_st_name(name: Any, *, symbol: Optional[str] = None) -> bool:
    """只检查可用的证券简称，历史投影用代码占位时不会据此排除标的。"""
    return isinstance(name, str) and name != symbol and "ST" in name.upper()


def is_suspended_quote(quote: Any) -> bool:
    if not quote:
        return False
    if quote.get("suspended") is True:
        return True
    status = str(quote.get("status") or "").lower()
    if status in ("suspended", "halt", "停牌"):
        return True
    volume = quote.get("volume")
    if volume is None:
        volume = quote.get("last_volume")
    if isinstance(volume, (int, float)) and volume <= 0:
        return True
    return False


_CN_BOARDS = ("主板", "中小板", "创业板", "科创板", "北交所")


def resolve_screening_board(
    doc: Dict[str, Any], *, as_of: Optional[str] = None,
) -> Optional[str]:
    """识别已投影的 A 股基础资料或单日因子记录的板块。未知时不推定为主板。

    基础资料传投影截止日，因子记录按自身 trade_date 识别。代码段只能分类，
    不据此推定证券已上市。旧北交所代码与新三板重叠，须有可见的板块证据。
    """
    board = doc.get("board")
    if board in _CN_BOARDS:
        return board
    market = doc.get("market")
    if market in _CN_BOARDS:
        # 时点投影会保留市场标识，但混在该字段中的旧板块须有可见更新时间。
        if not as_of or doc.get("updated_at"):
            return market
    elif market not in (None, "", "CN", "A股"):
        return None

    code = doc.get("symbol")
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    day = as_of or doc.get("trade_date")
    # 上交所证券代码段分配指南第 6 类。689 为存托凭证。
    if code.startswith(("600", "601", "603", "605")):
        return "主板"
    if code.startswith("688") and (not day or day >= "2019-07-22"):
        return "科创板"
    # 深交所证券代码区间表及深证上〔2021〕339号。001 号段普通股从 001200 起。
    if "000001" <= code <= "000999" or "001200" <= code <= "004999":
        if day and code >= "002001" and day < "2021-04-06":
            # 深证会〔2019〕21号公布扩展号段，003816 的上市早于 003000。
            first = "2004-06-25" if code <= "002999" else "2019-01-11"
            return "中小板" if day >= first else None
        return "主板"
    if "300000" <= code <= "309799" and (not day or day >= "2009-10-30"):
        return "创业板"
    if code.startswith("920") and (not day or day >= "2024-04-22"):
        return "北交所"
    return None


def _universe_values(value: Any) -> Iterable[str]:
    return [value] if isinstance(value, str) else value or ()


def universe_symbols(universe: Optional[Dict[str, Any]], market: str = "CN") -> set[str]:
    """将请求中的证券代码归一为集合，供查询下推及因子截面筛选。"""
    from app.data.core.symbols import normalize_symbol

    return {normalize_symbol(s, market) for s in _universe_values((universe or {}).get("symbols"))}


def matches_universe_metadata(
    doc: Dict[str, Any], universe: Optional[Dict[str, Any]], *, as_of: Optional[str] = None,
) -> bool:
    """行业和板块分别取并集，再求交集。基础资料须先按截止日投影并解析板块。"""
    if not universe:
        return True
    industries = _universe_values(universe.get("industries"))
    if industries and doc.get("industry") not in industries:
        return False
    boards = [v for v in _universe_values(universe.get("market"))
              if v and v.upper() not in ("CN", "A股", "ALL")]
    return not boards or resolve_screening_board(doc, as_of=as_of) in boards


def validate_screening_date(value: Optional[str]) -> Optional[str]:
    """显式筛选日须为已到达的公历日期，空字符串等无效输入不能回退到最新数据。"""
    if value is None:
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ScreeningDSLError("筛选截止日须为有效的 YYYY-MM-DD 日期") from exc
    if parsed.isoformat() != value:
        raise ScreeningDSLError("筛选截止日须使用 YYYY-MM-DD 格式")
    if parsed > now_tz().date():
        raise ScreeningDSLError("筛选截止日不能晚于今天")
    return value


def normalize_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s.replace("/", "-")[:10]


def is_new_stock(list_date: Any, trade_dates: List[str],
                 as_of: Optional[str], exclude_new_days: int) -> bool:
    """上市不足 exclude_new_days 个交易日（按 list_date 起算的交易日数）。"""
    if exclude_new_days <= 0:
        return False
    ld = normalize_date(list_date)
    if not ld:
        return False
    end = normalize_date(as_of) if as_of else None
    count = 0
    for d in trade_dates:
        if d >= ld and (end is None or d <= end):
            count += 1
    return count < exclude_new_days
