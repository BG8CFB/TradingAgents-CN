"""跨源日线口径对拍：AKShare 与 BaoStock 同标的同区间逐日比较标准 schema。

用途：验证「所有源经 adapter 归一后字段口径一致」（方向一）。两路都先经各自
adapter 转成 DailyQuotesSchema，再按 trade_date 比对价格、成交量、成交额、
换手率与涨跌幅。

运行（容器内，只读外部数据源，不写数据库）：

    docker exec tradingagents-dev-backend sh -c \
        'cd /app && PYTHONPATH=/app python scripts/compare_cross_source_quotes.py \
         --symbol 000001 --start 2026-12-10 --end 2026-12-16'

退出码 0 表示两侧重叠交易日全部在对拍容差内；1 表示存在口径差异或无重叠数据。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Dict, List


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AKShare vs BaoStock 日线口径对拍")
    parser.add_argument("--symbol", default="000001", help="6 位 A 股代码")
    parser.add_argument("--start", default="2026-12-01", help="起始日 YYYY-MM-DD")
    parser.add_argument("--end", default="2026-12-16", help="结束日 YYYY-MM-DD")
    parser.add_argument("--price-tol", type=float, default=0.01, help="价格绝对容差")
    parser.add_argument("--ratio-tol", type=float, default=0.005, help="成交量/额/换手率相对容差")
    parser.add_argument("--pct-tol", type=float, default=0.02, help="涨跌幅绝对容差（百分点）")
    return parser.parse_args()


async def _load_rows(symbol: str, start: str, end: str) -> Dict[str, Dict[str, dict]]:
    from app.data.sources.cn.akshare.adapter import AKShareCNAdapter
    from app.data.sources.cn.akshare.api.daily_quotes import fetch_daily_quotes as ak_fetch
    from app.data.sources.cn.baostock.adapter import BaoStockCNAdapter
    from app.data.sources.cn.baostock.api.daily_quotes import fetch_daily_quotes as bs_fetch

    out: Dict[str, Dict[str, dict]] = {}
    for name, fetch, adapter_cls in (
        ("akshare", ak_fetch, AKShareCNAdapter),
        ("baostock", bs_fetch, BaoStockCNAdapter),
    ):
        try:
            raw = await asyncio.wait_for(fetch(symbol, start, end), timeout=60)
            rows = adapter_cls().adapt_daily_quotes(raw)
            out[name] = {getattr(r, "trade_date"): r.__dict__ for r in rows}
            print(f"[{name}] rows={len(rows)}")
        except Exception as exc:  # noqa: BLE001 - 对拍脚本逐源报告失败原因
            print(f"[{name}] 获取失败: {type(exc).__name__}: {exc}")
            out[name] = {}
    return out


def _close(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol


def _rel_close(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    fa, fb = float(a), float(b)
    return abs(fa - fb) <= max(abs(fa), abs(fb), 1.0) * tol


def _compare(ak: dict, bs: dict, args: argparse.Namespace) -> List[str]:
    diffs: List[str] = []
    checks = (
        ("close", lambda a, b: _close(a, b, args.price_tol)),
        ("pre_close", lambda a, b: _close(a, b, args.price_tol)),
        ("volume", lambda a, b: _rel_close(a, b, args.ratio_tol)),
        ("amount", lambda a, b: _rel_close(a, b, args.ratio_tol)),
        ("turnover_rate", lambda a, b: _rel_close(a, b, args.ratio_tol)),
        ("pct_chg", lambda a, b: _close(a, b, args.pct_tol)),
    )
    for field, fn in checks:
        if not fn(ak.get(field), bs.get(field)):
            diffs.append(f"{field}: ak={ak.get(field)!r} bs={bs.get(field)!r}")
    return diffs


async def _main(args: argparse.Namespace) -> int:
    by_source = await _load_rows(args.symbol, args.start, args.end)
    ak, bs = by_source["akshare"], by_source["baostock"]
    common = sorted(set(ak) & set(bs))
    print(f"common_days={len(common)} dates={common[:3]}...{common[-1:] if common else []}")
    if not common:
        print("FAIL: 两侧无重叠交易日，无法对拍")
        return 1
    bad_days = 0
    for day in common:
        diffs = _compare(ak[day], bs[day], args)
        if diffs:
            bad_days += 1
            print(f"[DIFF] {day} " + "; ".join(diffs))
        else:
            print(f"[OK] {day} close={ak[day].get('close')} turnover_rate={ak[day].get('turnover_rate')}")
    print(f"RESULT: {len(common) - bad_days}/{len(common)} days consistent")
    return 0 if bad_days == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(_parse_args())))
