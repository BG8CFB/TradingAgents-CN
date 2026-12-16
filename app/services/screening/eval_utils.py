"""
Utility functions for screening evaluation and DSL parsing.
Extracted from ScreeningService to separate concerns while keeping API unchanged.

支持条件树嵌套 AND/OR/NOT（NOT = 子节点全不满足，与 MongoDB $nor 等价）、
字段-字段比较（right_field/target_field）、缺失字段标注与命中解释。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from app.models import screening_dsl as dsl

logger = logging.getLogger(__name__)

# DataFrame 列名与统一字段名差异
_DF_FIELD_ALIASES = {"volume": "vol"}


def collect_fields_from_conditions(node: Dict[str, Any], allowed_fields: Iterable[str]) -> List[str]:
    if not node:
        return []
    try:
        canonical = dsl.normalize_tree(node)
    except Exception:
        return []
    allowed = set(allowed_fields)
    return [f for f in dsl.collect_fields(canonical) if f in allowed]


def evaluate_fund_conditions(snap: Dict[str, Any], node: Dict[str, Any], fund_fields: Iterable[str]) -> bool:
    if not node:
        return True
    try:
        canonical = dsl.normalize_tree(node)
    except Exception:
        return False
    if not canonical:
        return True
    fund = set(fund_fields)

    def evaluate(n: Dict[str, Any]) -> bool:
        if dsl.is_group(n):
            logic = n.get("logic", "AND")
            flags = [evaluate(c) for c in n.get("children", [])]
            if logic == "OR":
                return any(flags)
            if logic == "NOT":
                return not any(flags)
            return all(flags)
        field = n.get("field")
        if field not in fund:
            return True  # 非基本面字段在纯基本面路径中跳过
        actual = snap.get(field)
        if n.get("target_field") is not None:
            return dsl.compare_values(actual, n["operator"], snap.get(n["target_field"]),
                                      is_field_compare=True)
        return dsl.compare_values(actual, n["operator"], n.get("value"))

    return evaluate(canonical)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return False


def evaluate_conditions_detail(
    df: Optional[pd.DataFrame],
    node: Dict[str, Any],
    allowed_fields: Iterable[str],
    allowed_ops: Iterable[str],
    extra_values: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对单只股票求值条件树并生成解释 {matched, hits, missing_fields}。

    extra_values 存放非 K 线字段（basic_info/指标/财务/因子）的合并值；
    K 线字段取 df 最后一行，cross_up/cross_down 使用最后两行。
    """
    if not node:
        return {"matched": True, "hits": [], "missing_fields": []}
    try:
        canonical = dsl.normalize_tree(node)
    except Exception as e:
        logger.debug("条件树规范化失败: %s", e)
        return {"matched": False, "hits": [], "missing_fields": []}
    if not canonical:
        return {"matched": True, "hits": [], "missing_fields": []}

    allowed = set(allowed_fields)
    ops = set(allowed_ops)
    extra = extra_values or {}
    df_cols = set(df.columns) if df is not None and not df.empty else set()

    def last_value(field: str) -> Any:
        if field in extra:
            return extra.get(field)
        col = _DF_FIELD_ALIASES.get(field, field)
        if field in df_cols:
            col = field
        if col in df_cols:
            v = df.iloc[-1].get(col)
            return None if _is_missing(v) else v
        return None

    def prev_value(field: str) -> Any:
        col = _DF_FIELD_ALIASES.get(field, field)
        if field in df_cols:
            col = field
        if col not in df_cols or len(df) < 2:
            return None
        v = df.iloc[-2].get(col)
        return None if _is_missing(v) else v

    def has_field(field: str) -> bool:
        if field in extra:
            return True
        col = field if field in df_cols else _DF_FIELD_ALIASES.get(field, field)
        return col in df_cols

    def evaluate(n: Dict[str, Any]) -> Dict[str, Any]:
        if dsl.is_group(n):
            child_results = [evaluate(c) for c in n.get("children", [])]
            logic = n.get("logic", "AND")
            flags = [r["matched"] for r in child_results]
            if logic == "AND":
                matched = all(flags)
                hits = [h for r in child_results if r["matched"] for h in r["hits"]] if matched else []
            elif logic == "OR":
                matched = any(flags)
                hits = [h for r in child_results if r["matched"] for h in r["hits"]]
            else:
                matched = not any(flags)
                hits = []
            missing: List[str] = []
            for r in child_results:
                for f in r["missing_fields"]:
                    if f not in missing:
                        missing.append(f)
            return {"matched": matched, "hits": hits, "missing_fields": missing}

        field = n.get("field")
        operator = n.get("operator")
        target = n.get("target_field")
        missing: List[str] = []
        if field not in allowed and field not in extra:
            return {"matched": False, "hits": [], "missing_fields": [field]}
        if operator not in ops:
            return {"matched": False, "hits": [], "missing_fields": []}

        if operator in ("cross_up", "cross_down"):
            if target is None or (target not in allowed and target not in extra):
                return {"matched": False, "hits": [], "missing_fields": [f for f in (field, target) if f]}
            a0, a1 = last_value(field), prev_value(field)
            b0, b1 = last_value(target), prev_value(target)
            if a0 is None or a1 is None or (isinstance(a1, float) and np.isnan(a1)):
                missing.append(field)
            if b0 is None or b1 is None:
                missing.append(target)
            if missing:
                return {"matched": False, "hits": [], "missing_fields": missing}
            try:
                if operator == "cross_up":
                    matched = float(a1) <= float(b1) and float(a0) > float(b0)
                else:
                    matched = float(a1) >= float(b1) and float(a0) < float(b0)
            except (TypeError, ValueError):
                matched = False
            hit = ({"field": field, "operator": operator, "value": target,
                    "actual": a0, "target_field": target, "actual_target": b0}
                   if matched else None)
            return {"matched": matched,
                    "hits": [hit] if hit else [],
                    "missing_fields": missing}

        actual = last_value(field)
        if actual is None:
            missing.append(field)
            if target is not None and target not in missing:
                if last_value(target) is None:
                    missing.append(target)
            return {"matched": False, "hits": [], "missing_fields": missing}

        if target is not None:
            right = last_value(target)
            if right is None:
                missing.append(target)
            matched = dsl.compare_values(actual, operator, right, is_field_compare=True)
            hit = ({"field": field, "operator": operator, "value": target,
                    "actual": actual, "target_field": target, "actual_target": right}
                   if matched else None)
        else:
            value = n.get("value")
            matched = dsl.compare_values(actual, operator, value)
            hit = ({"field": field, "operator": operator, "value": value, "actual": actual}
                   if matched else None)
        return {"matched": bool(matched),
                "hits": [hit] if hit else [],
                "missing_fields": missing}

    return evaluate(canonical)


def evaluate_conditions(
    df: pd.DataFrame,
    node: Dict[str, Any],
    allowed_fields: Iterable[str],
    allowed_ops: Iterable[str],
    extra_values: Optional[Dict[str, Any]] = None,
) -> bool:
    return bool(evaluate_conditions_detail(
        df, node, allowed_fields, allowed_ops, extra_values
    )["matched"])


def safe_float(v: Any) -> Optional[float]:
    try:
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return None
        return float(v)
    except Exception:
        return None
