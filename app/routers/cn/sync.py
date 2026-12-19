"""A 股数据同步路由 — /api/cn/data。"""

import logging
from typing import Optional, List

from fastapi import APIRouter, Query, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.response import ok, fail
from app.data.core.interface import HISTORY_DAYS_MAX_DAYS, DataInterface
from app.routers.auth_db import get_current_user, require_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cn/data", tags=["CN Data Sync"])

_MARKET = "CN"



_CORPORATE_ACTIONS_DOMAINS = ["corporate_actions"]
_CORPORATE_ACTIONS_REFRESH_TIMEOUT = 90
_DEFAULT_REFRESH_TIMEOUT = 30


def _refresh_timeout(domains: Optional[List[str]]) -> int:
    """仅 domains 恰为 ['corporate_actions'] 时放宽到 90 秒（覆盖受控重试）。"""
    if domains == _CORPORATE_ACTIONS_DOMAINS:
        return _CORPORATE_ACTIONS_REFRESH_TIMEOUT
    return _DEFAULT_REFRESH_TIMEOUT


class RefreshRequest(BaseModel):
    domains: Optional[List[str]] = None
    force: bool = False
    # 期望历史深度（自然日）：库内已有 ≥ N 天历史则纯增量，不足才把起点拉到
    # N 天前补齐；None=纯增量。非法值（0 / 负数 / 超过上限）由 pydantic 返回 422。
    # 上限与刷新服务的夹取用的是同一个常量；分钟线、新闻另有更严的按域上限，
    # 超出时不报错，由刷新服务按上限执行
    history_days: Optional[int] = Field(
        None, ge=1, le=HISTORY_DAYS_MAX_DAYS,
        description=f"期望历史深度（自然日），1-{HISTORY_DAYS_MAX_DAYS}",
    )
    as_of: Optional[str] = Field(
        None,
        description="历史截止日（YYYY-MM-DD），仅采集该日及以前已公告且已除权的事件",
    )


class DailyGapsRequest(BaseModel):
    """检查指定历史区间，只有显式请求补采时才允许调用上游。"""

    start_date: str
    end_date: str
    repair: bool = Field(default=False, strict=True)


class SyncTriggerRequest(BaseModel):
    domain: str
    mode: str = "incremental"
    source: Optional[str] = None


# ---------------------------------------------------------------------------
# 按需刷新
# ---------------------------------------------------------------------------


@router.post("/daily-gaps/{symbol}")
async def daily_gaps(symbol: str, req: DailyGapsRequest, user: dict = Depends(require_admin)):
    """管理员检查 A 股日线缺失候选，补采后返回数据库内仍缺失的日期。"""
    try:
        result = await DataInterface.get_instance().daily_gaps(
            symbol, req.start_date, req.end_date, repair=req.repair
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(data=result)


@router.post("/refresh/{symbol}")
async def refresh_cn_stock(
    symbol: str,
    req: RefreshRequest,
    user: dict = Depends(require_admin),
):
    """按需刷新指定股票的数据（需管理员权限，会触发外部数据源调用）。

    仅 domains 恰为 ['corporate_actions'] 时超时放宽到 90 秒以覆盖受控重试。
    as_of 使用请求体字段，非法日期在调用数据层前返回 422。
    """
    from app.routers.cn.data_viewer import parse_iso_date

    try:
        cutoff = parse_iso_date(req.as_of, "as_of")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        di = DataInterface.get_instance()
        result = await di.refresh(
            _MARKET, symbol, domains=req.domains, force=req.force,
            timeout=_refresh_timeout(req.domains), history_days=req.history_days,
            as_of=cutoff,
        )

        domain_dict = {}
        for d, dr in result.domains.items():
            domain_dict[d] = {
                "status": dr.status,
                "data_source": dr.source,
                "fallback_from": dr.fallback_from,
                "records": dr.record_count,
                **({"trade_count": dr.trade_count} if dr.trade_count is not None else {}),
                "error": dr.error,
                "latency_ms": dr.latency_ms,
            }
        return ok(data={
            "symbol": result.symbol,
            "status": result.status,
            "domains": domain_dict,
            "duration_ms": result.total_latency_ms,
            "data_source": result.source_used,
            "fallback_from": result.fallback_from,
            "error": result.error,
            "as_of": cutoff,
        })
    except Exception as e:
        return fail(message=f"刷新失败: {e}", code=500)


@router.get("/refresh/{symbol}/status")
async def get_refresh_status(symbol: str, user: dict = Depends(get_current_user)):
    """获取指定股票各域的新鲜度状态（含公司行动域）"""
    from app.data.core.interface import database_reads_only

    di = DataInterface.get_instance()
    domains = [
        "basic_info", "daily_quotes", "daily_indicators", "adj_factors",
        "financial_data", "corporate_actions", "news",
    ]
    statuses = {}
    with database_reads_only():
        for domain in domains:
            try:
                result = await di.read(_MARKET, domain, symbol=symbol)
                freshness = getattr(
                    result.get("freshness"), "value", result.get("freshness")
                )
                statuses[domain] = (
                    freshness if freshness in ("fresh", "stale", "unknown") else "unknown"
                )
            except Exception as e:
                logger.debug(f"获取CN数据域 {domain} 新鲜度失败: {e}")
                statuses[domain] = "unknown"
    return ok(data={"symbol": symbol, "domains": statuses})


# ---------------------------------------------------------------------------
# 同步管理
# ---------------------------------------------------------------------------


@router.post("/sync/{domain}")
async def trigger_sync_by_domain(
    domain: str,
    request: SyncTriggerRequest,
    user: dict = Depends(require_admin),
):
    """手动触发指定域的同步（需管理员权限，后台执行立即返回）"""
    from app.data.scheduler.jobs import registered_domains

    if domain not in registered_domains(_MARKET):
        return fail(message=f"不支持同步的域: {domain}（该域未注册调度任务，仅支持按股按需刷新）", code=400)
    if request.mode not in ("incremental", "full"):
        return fail(message=f"不支持的同步模式: {request.mode}", code=400)

    try:
        from app.worker.scheduler_setup import get_scheduler_engine
        engine = get_scheduler_engine()
        if engine:
            # 后台执行立即返回：分钟~小时级的同步不能占用请求生命周期（axios 60s 必超时）
            result = engine.run_job_now(
                _MARKET, domain, mode=request.mode, source=request.source
            )
            return ok(data={
                "market": _MARKET,
                "domain": domain,
                "task_id": result["task_id"],
                "job_id": result["job_id"],
                "mode": request.mode,
                "status": result["status"],
                "triggered": result["status"] != "failed",
            })

        di = DataInterface.get_instance()
        task_id = await di.trigger_sync(
            _MARKET, domain, mode=request.mode, source=request.source
        )
        return ok(data={
            "market": _MARKET,
            "domain": domain,
            "task_id": task_id,
            "mode": request.mode,
            "status": "triggered",
            "triggered": True,
        })
    except Exception as e:
        logger.error(f"触发同步失败 {domain}: {e}", exc_info=True)
        return fail(message=f"同步失败: {e}", code=500)


@router.get("/sync/status")
async def get_cn_sync_status(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    domain: Optional[str] = None,
    trigger: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    """获取同步任务状态（含调度监控的运行中任务快照）"""
    try:
        di = DataInterface.get_instance()
        status = await di.get_sync_status(_MARKET, domain, trigger=trigger)
        running = await di.get_running_sync_tasks(_MARKET)

        items = status if isinstance(status, list) else [status] if status else []
        total = len(items)
        start = (page - 1) * page_size
        paginated = items[start:start + page_size]

        return ok(data={
            "items": paginated,
            "running": running,
            "total": total,
            "page": page,
            "page_size": page_size,
        })
    except Exception as e:
        return fail(message=f"查询失败: {e}", code=500)


@router.get("/sync/events")
async def get_cn_sync_events(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    domain: Optional[str] = None,
    event_type: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    """获取同步事件流（服务端过滤、排序与分页）"""
    try:
        di = DataInterface.get_instance()
        result = await di.get_sync_events_page(
            _MARKET,
            domain=domain,
            event_type=event_type,
            page=page,
            page_size=page_size,
        )
        return ok(data=result)
    except Exception:
        logger.error(f"查询 {_MARKET} 同步事件失败", exc_info=True)
        return fail(message="同步失败，请查看服务端日志", code=500)
