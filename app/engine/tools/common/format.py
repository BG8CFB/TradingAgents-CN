"""
工具通用格式化函数
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)

# 全表同值时从表体提出的元数据列（每行重复同一值对模型是纯噪声；
# 提出为标题下的一行说明，列数据不丢失）
_METADATA_COLUMNS = ("symbol", "data_source", "market", "updated_at")


def _cell(value: Any) -> str:
    """单元格值规范化：None / NaN / NaT / NA 等缺失值输出空串。

    字面量 "None" / "nan" / "NaT" 混进表格会被模型当作真实取值参与推理。
    """
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN 是唯一不等于自身的值
        return ""
    if _is_missing_scalar(value):
        return ""
    return str(value)


def _is_missing_scalar(value: Any) -> bool:
    """pandas / numpy 系缺失标量判定（pd.NaT / pd.NA / numpy NaT）。

    datetime64 列经 DataFrame.to_dict("records") 后缺失值是 pd.NaT（不是
    float NaN），不上这条判定会在单元格里输出字面量 "NaT"。pandas 未安装
    时恒为 False。判定器进程内缓存，避免逐单元格重复导入。
    """
    global _MISSING_CHECK
    if _MISSING_CHECK is None:
        try:
            import numpy as np
            import pandas as pd

            _MISSING_CHECK = (
                (pd.NaT, pd.NA),
                lambda v: isinstance(v, np.datetime64) and bool(np.isnat(v)),
            )
        except ImportError:  # pragma: no cover - 运行环境恒装有 pandas
            _MISSING_CHECK = ((), lambda v: False)
    singletons, isnat = _MISSING_CHECK
    return any(value is m for m in singletons) or isnat(value)


_MISSING_CHECK = None


def format_result(data: Any, title: str, max_rows: int = 2000) -> str:
    """Format data to Markdown"""
    if data is None:
        return f"# {title}\n\nNo data found."

    if isinstance(data, list) and not data:
        return f"# {title}\n\nNo data found."

    if isinstance(data, str):
        # 字符串原样返回，不做行数/字符截断：截断会让 LLM 看不到完整数据，
        # 基于残缺数据得出结论（max_rows 参数保留仅为兼容调用签名，不再生效）
        return data

    # pandas DataFrame → 先转成 list[dict]，走下面的 Markdown 表格分支。
    # 否则会落到末尾的 str(data)：pandas 的 repr 会把中间列折叠成 "..."，
    # 模型只看到 datetime/freq/.../volume，OHLC 列被隐藏（实测 stk_mins 分钟线即如此：
    # 分析师因此只能写「部分列被截断，仅量能可用」）。
    _candidate: Any = data  # 重新声明为 Any，避开上方 isinstance(data, list) 的类型收窄
    try:
        import pandas as pd  # noqa: PLC0415

        if isinstance(_candidate, pd.DataFrame):
            data = _candidate.to_dict("records")
    except ImportError:
        pass

    # Assuming data is a list of dicts or a pandas DataFrame (converted to list of dicts)
    if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
        # 列表全量输出，不按行数截断：隐藏的行对 LLM 不可见，会丢失数据

        # Create markdown table
        headers = list(data[0].keys())

        # 全表同值的元数据列提出表体（提出后无剩余列则保持原表格）
        meta_pairs = []
        body_cols = []
        for h in headers:
            if h in _METADATA_COLUMNS and all(_cell(item.get(h)) == _cell(data[0].get(h)) for item in data):
                val = _cell(data[0].get(h))
                meta_pairs.append((h, val))
            else:
                body_cols.append(h)
        if meta_pairs and body_cols:
            header_row = "| " + " | ".join(body_cols) + " |"
            separator_row = "| " + " | ".join(["---"] * len(body_cols)) + " |"
            rows = []
            for item in data:
                row = "| " + " | ".join([_cell(item.get(h)) for h in body_cols]) + " |"
                rows.append(row)
            meta_line = " | ".join(f"**{k}**: {v}" for k, v in meta_pairs)
            result = f"# {title}\n\n{meta_line}\n\n{header_row}\n{separator_row}\n" + "\n".join(rows)
            return result

        header_row = "| " + " | ".join(headers) + " |"
        separator_row = "| " + " | ".join(["---"] * len(headers)) + " |"

        rows = []
        for item in data:
            row = "| " + " | ".join([_cell(item.get(h)) for h in headers]) + " |"
            rows.append(row)

        result = f"# {title}\n\n{header_row}\n{separator_row}\n" + "\n".join(rows)

        return result

    return f"# {title}\n\n{str(data)}"
