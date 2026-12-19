"""A 股数据管理路由 — /api/cn/data。"""

from typing import List, Optional

from fastapi import APIRouter, Query, Depends

from app.core.response import ok, fail
from app.data.core.interface import DataInterface
from app.data.core.registry.capability import CapabilityRegistry
from app.routers.auth_db import get_current_user
from app.routers.market_data import register_market_data_routes, register_quality_routes

router = APIRouter(prefix="/api/cn/data", tags=["CN Data Management"])

_MARKET = "CN"


def _all_domains() -> List[str]:
    """从 CapabilityRegistry 动态获取当前市场的全部数据域。"""
    return CapabilityRegistry().get_domains(_MARKET)


register_market_data_routes(router, _MARKET)


# ---------------------------------------------------------------------------
# 数据查看
# ---------------------------------------------------------------------------


@router.get("/stock/{symbol}")
async def get_stock_data(
    symbol: str,
    domain: Optional[str] = Query(None, description="数据域，为空返回全部"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    as_of: Optional[str] = Query(
        None, description="历史截止日（YYYY-MM-DD），仅返回该日及以前已公告且已除权的事件"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """查看单股多域数据（抽样校验：每域按最新记录优先分页）。

    查询只读标准库（database_reads_only），不触发自动补数。as_of 为上海自然日
    上界，起止日筛选所属业务日期区间，超过 as_of 的止日自动收窄到 as_of；
    非法日期或反向区间返回 422。成功域在 total/items 外附带 as_of、data_cutoff
    与 freshness（fresh/stale/unknown）。
    """
    from fastapi import HTTPException

    from app.data.core.interface import database_reads_only
    from app.routers.cn.data_viewer import paginate_domain_items, parse_iso_date

    try:
        start = parse_iso_date(start_date, "start_date")
        end = parse_iso_date(end_date, "end_date")
        cutoff = parse_iso_date(as_of, "as_of")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="start_date 不得晚于 end_date")
    if cutoff and start and start > cutoff:
        raise HTTPException(status_code=422, detail="start_date 不得晚于 as_of")
    if cutoff and (end is None or end > cutoff):
        end = cutoff

    try:
        di = DataInterface.get_instance()
        domains = [domain] if domain else _all_domains()

        result = {}
        with database_reads_only():
            for d in domains:
                try:
                    read_result = await di.read(
                        _MARKET, d, symbol=symbol,
                        start_date=start, end_date=end, as_of=cutoff,
                    )
                    data = read_result.get("data", [])
                    item = paginate_domain_items(d, data, page, page_size)
                    freshness = getattr(
                        read_result.get("freshness"), "value",
                        read_result.get("freshness"),
                    )
                    item["as_of"] = read_result.get("as_of", cutoff)
                    item["data_cutoff"] = read_result.get("data_cutoff")
                    item["freshness"] = (
                        freshness if freshness in ("fresh", "stale", "unknown") else "unknown"
                    )
                    result[d] = item
                except Exception as exc:
                    result[d] = {"total": 0, "items": [], "error": str(exc)}

        return ok(data=result)
    except Exception as e:
        return fail(message=f"查询失败: {e}", code=500)


register_quality_routes(router, _MARKET)
