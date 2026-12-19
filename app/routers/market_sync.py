"""市场域同步管理与港美按股刷新。各市场模块保留自己的 URL 和标签。"""

import logging

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.core.response import fail, ok, safe_error_message
from app.data.core.interface import DataInterface, database_reads_only
from app.data.core.market import is_market_sync_enabled
from app.data.scheduler.jobs import registered_domains
from app.data.schema.base.enums import FreshnessState
from app.routers.auth_db import get_current_user, require_admin

logger = logging.getLogger(__name__)


class RefreshRequest(BaseModel):
    """港美按股刷新参数，force 不覆盖市场总开关。"""

    domains: list[str] | None = None
    force: bool = False


class SyncTriggerRequest(BaseModel):
    """手动同步参数，实际目标域由 URL 指定。"""

    domain: str
    mode: str = "incremental"
    source: str | None = None


def _market_disabled(market: str, **target: str):
    return fail(
        message=f"{market} 市场数据同步未启用",
        code=400,
        data={"market": market, **target, "status": "market_disabled", "reason": "market_disabled", "triggered": False},
    )


def register_refresh_routes(router: APIRouter, market: str) -> None:
    """为港美市场登记按股刷新和库存新鲜度查询。"""

    @router.post("/refresh/{symbol}", name=f"refresh_{market.lower()}_stock")
    async def refresh_stock(symbol: str, req: RefreshRequest, user: dict = Depends(require_admin)):
        """按需刷新指定股票的数据（需管理员权限）。"""
        if not is_market_sync_enabled(market):
            return _market_disabled(market, symbol=symbol)
        try:
            result = await DataInterface.get_instance().refresh(
                market, symbol, domains=req.domains, force=req.force, timeout=30
            )
            return ok(
                data={
                    "symbol": result.symbol,
                    "status": result.status,
                    "domains": {
                        domain: {
                            "status": item.status,
                            "data_source": item.source,
                            "fallback_from": item.fallback_from,
                            "records": item.record_count,
                            "error": item.error,
                            "latency_ms": item.latency_ms,
                        }
                        for domain, item in result.domains.items()
                    },
                    "duration_ms": result.total_latency_ms,
                    "data_source": result.source_used,
                    "fallback_from": result.fallback_from,
                    "error": result.error,
                }
            )
        except Exception as exc:
            return fail(message=safe_error_message(exc, "刷新失败"), code=500)

    @router.get("/refresh/{symbol}/status")
    async def get_refresh_status(symbol: str, user: dict = Depends(get_current_user)):
        """查询库存新鲜度，不将过期记录加入刷新队列。"""
        di = DataInterface.get_instance()
        domains = (
            "basic_info",
            "daily_quotes",
            "daily_indicators",
            "adj_factors",
            "financial_data",
            "corporate_actions",
            "news",
        )
        statuses = {}
        with database_reads_only():
            for domain in domains:
                try:
                    result = await di.read(market, domain, symbol=symbol)
                    statuses[domain] = FreshnessState(result["freshness"]).value
                except Exception as exc:
                    logger.debug("获取 %s/%s 新鲜度失败: %s", market, domain, exc)
                    statuses[domain] = "unknown"
        return ok(data={"symbol": symbol, "domains": statuses})


def register_sync_routes(router: APIRouter, market: str) -> None:
    """为一个市场登记域同步、检查点和事件路由，保留原操作名。"""

    @router.post("/sync/{domain}")
    async def trigger_sync_by_domain(domain: str, request: SyncTriggerRequest, user: dict = Depends(require_admin)):
        """手动提交域同步，仅在调度器已受理或任务正在执行时返回成功。"""
        if not is_market_sync_enabled(market):
            return _market_disabled(market, domain=domain)
        if domain not in registered_domains(market):
            return fail(message=f"不支持同步的域: {domain}（该域未注册调度任务，仅支持按股按需刷新）", code=400)
        if request.mode not in ("incremental", "full"):
            return fail(message=f"不支持的同步模式: {request.mode}", code=400)
        try:
            result = await DataInterface.get_instance().trigger_sync(
                market, domain, mode=request.mode, source=request.source, with_status=True
            )
        except Exception as exc:
            logger.error("触发同步失败 %s/%s", market, domain, exc_info=True)
            return fail(message=safe_error_message(exc, "同步失败"), code=500)

        if result["status"] not in ("triggered", "already_running"):
            message = "调度器不可用" if result["reason"] == "scheduler_unavailable" else "调度失败"
            return fail(
                code=503,
                message=f"{market} {domain} {message}，请稍后重试",
                data={"market": market, "domain": domain, **result, "triggered": False},
            )
        return ok(data={"market": market, "domain": domain, "mode": request.mode, **result, "triggered": True})

    @router.get("/sync/status", name=f"get_{market.lower()}_sync_status")
    async def get_sync_status(
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        domain: str | None = None,
        trigger: str | None = None,
        user: dict = Depends(get_current_user),
    ):
        """查询当前市场开关、同步检查点及运行中任务。"""
        try:
            di = DataInterface.get_instance()
            items = await di.get_sync_status(market, domain, trigger=trigger)
            start = (page - 1) * page_size
            return ok(
                data={
                    "market_sync_enabled": is_market_sync_enabled(market),
                    "items": items[start : start + page_size],
                    "running": await di.get_running_sync_tasks(market),
                    "total": len(items),
                    "page": page,
                    "page_size": page_size,
                }
            )
        except Exception as exc:
            return fail(message=safe_error_message(exc, "查询失败"), code=500)

    @router.get("/sync/events", name=f"get_{market.lower()}_sync_events")
    async def get_sync_events(
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        domain: str | None = None,
        event_type: str | None = None,
        user: dict = Depends(get_current_user),
    ):
        """获取同步事件流（服务端过滤、排序与分页）。"""
        try:
            result = await DataInterface.get_instance().get_sync_events_page(
                market, domain=domain, event_type=event_type, page=page, page_size=page_size
            )
            return ok(data=result)
        except Exception:
            logger.error("查询 %s 同步事件失败", market, exc_info=True)
            return fail(message="同步失败，请查看服务端日志", code=500)
