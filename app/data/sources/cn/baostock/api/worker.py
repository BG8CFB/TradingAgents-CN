"""BaoStock 单次请求子进程入口：stdin 一条 JSON 请求，stdout 一条 JSON 结果。"""
import asyncio
import json
import os
import sys

# operation -> (参数个数, 错误协议中的 domain)
_OPS = {
    "daily_quotes": (3, "daily_quotes"),
    "adj_factors": (3, "adj_factors"),
    "basic_info": (0, "stock_basic"),
    "financial_data": (3, "financial"),
    "probe": (0, "probe"),
}

_MESSAGES = {
    "NetworkError": "baostock network error",
    "DataSourceUnavailableError": "baostock unavailable",
    "EmptyResultError": "baostock empty result",
    "DataFormatError": "baostock data format error",
    "DataNotFoundError": "baostock data not found",
}


def _json_safe(value):
    """转为严格 JSON 可编码值；数值与代码保持原类型和精度，缺失值转 null。"""
    import math

    import numpy as np
    import pandas as pd

    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return str(value)


def _serialize(result):
    import pandas as pd

    if isinstance(result, pd.DataFrame):
        rows = [[_json_safe(v) for v in row]
                for row in result.itertuples(index=False, name=None)]
        return {"kind": "frame", "columns": [str(c) for c in result.columns], "rows": rows}
    if isinstance(result, dict):
        return {"kind": "object", "data": _json_safe(result)}
    raise ValueError("unsupported result type")


def _error_name(exc):
    import app.data.sources.base.exceptions as ex

    classes = (ex.EmptyResultError, ex.NetworkError, ex.DataFormatError, ex.DataNotFoundError)
    for cls in classes:
        if isinstance(exc, cls):
            return cls.__name__
    return "DataSourceUnavailableError"


async def _probe():
    from .connection import baostock_session, bs

    def _query():
        rs = bs.query_trade_dates(start_date="2024-01-01", end_date="2024-01-01")
        return rs is not None and getattr(rs, "error_code", None) == "0"

    try:
        async with baostock_session():
            try:
                ok = await asyncio.to_thread(_query)
            except Exception:
                return {"ok": False, "stage": "query_exception", "msg": "query exception"}
            return {"ok": True} if ok else {"ok": False, "stage": "query", "msg": "query failed"}
    except Exception:
        return {"ok": False, "stage": "login", "msg": "login failed"}


async def _execute(op, args):
    from .daily_quotes import fetch_adj_factors, fetch_daily_quotes
    from .financial import fetch_financial_data
    from .stock_basic import fetch_stock_list

    if op == "daily_quotes":
        return await fetch_daily_quotes(*args)
    if op == "adj_factors":
        return await fetch_adj_factors(*args)
    if op == "basic_info":
        return await fetch_stock_list()
    return await fetch_financial_data(args[0], year=args[1], quarter=args[2])


def main() -> None:
    protocol_fd = os.dup(1)
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    domain = "worker"
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        op = request.get("operation") if isinstance(request, dict) else None
        spec = _OPS.get(op) if isinstance(op, str) else None
        if spec is None:
            raise ValueError("invalid request")
        arity, domain = spec
        args = request.get("args", [])
        if not isinstance(args, list) or len(args) != arity:
            raise ValueError("invalid request")
        result = asyncio.run(_probe() if op == "probe" else _execute(op, args))
        payload = _serialize(result)
    except Exception as exc:
        name = _error_name(exc)
        payload = {"kind": "error", "error": name, "domain": domain, "message": _MESSAGES[name]}

    line = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    with os.fdopen(protocol_fd, "wb") as out:
        out.write(line.encode("utf-8") + b"\n")


if __name__ == "__main__":
    main()
