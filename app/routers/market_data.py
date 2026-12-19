"""三市场数据源配置与质量检查，以及港美库存查看路由。"""

import logging

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.core.response import fail, ok, safe_error_message
from app.data.config import load_yaml
from app.data.core.domain_meta import get_domain_meta_map
from app.data.core.interface import DataInterface, database_reads_only
from app.data.core.registry.capability import CapabilityRegistry
from app.data.scheduler.jobs import registered_domains
from app.routers.auth_db import get_current_user, require_admin
from app.routers.cn.data_viewer import paginate_domain_items
from app.services.data_dashboard_service import get_dashboard_payload
from app.services.data_quality_service import check_domain_quality, get_quality_overview as quality_overview

logger = logging.getLogger(__name__)


class PriorityUpdateRequest(BaseModel):
    """按优先级排列的市场数据源。"""

    priority: list[str]


def register_market_data_routes(router: APIRouter, market: str) -> None:
    """登记看板、数据源健康和优先级路由，市场由服务端注册时确定。"""

    @router.get("/dashboard")
    async def get_dashboard(user: dict = Depends(get_current_user)):
        """获取市场数据总览与健康状态。"""
        return ok(data=await get_dashboard_payload(market))

    @router.get("/sources/health", name=f"get_{market.lower()}_sources_health")
    async def get_sources_health(user: dict = Depends(get_current_user)):
        """获取本市场的数据源健康信息。"""
        return await DataInterface.get_instance().get_source_health(market)

    @router.post("/sources/health/{data_source}/{domain}/reset")
    async def reset_circuit_breaker(data_source: str, domain: str, user: dict = Depends(require_admin)):
        """重置指定数据源的熔断器（需管理员权限）。"""
        try:
            await DataInterface.get_instance().reset_source_circuit(market, data_source, domain)
            return ok(message=f"熔断器 {data_source}/{domain} 已重置")
        except Exception as exc:
            return fail(message=safe_error_message(exc, "重置失败"), code=500)

    @router.put("/config/priority/{domain}", name=f"update_{market.lower()}_priority_config")
    async def update_priority_config(domain: str, request: PriorityUpdateRequest, user: dict = Depends(require_admin)):
        """持久化指定域的数据源优先级（需管理员权限）。"""
        try:
            registry = CapabilityRegistry()
            if not registry.get_available_sources(domain, market=market):
                return fail(message=f"不支持的数据域: {domain}")
            for source in request.priority:
                if not registry.is_supported(market, domain, source):
                    return fail(message=f"数据源 {source} 不支持域 {domain}")

            if not await DataInterface.get_instance().update_config(market, domain, request.priority):
                return fail(message=f"域 {domain} 优先级持久化失败，未生效，请重试", code=500)
            return ok(
                message=f"域 {domain} 数据源优先级已更新并持久化",
                data={"domain": domain, "priority": request.priority},
            )
        except Exception as exc:
            return fail(message=safe_error_message(exc, "更新失败"), code=500)

    @router.get("/source-config")
    async def get_source_config(user: dict = Depends(get_current_user)):
        """展示当前市场的能力矩阵、已保存优先级和支持同步的域。"""
        defaults = load_yaml("default_priorities.yaml").get(market, {})
        matrix = CapabilityRegistry().get_matrix_summary(market=market)
        di = DataInterface.get_instance()
        priorities = {}
        for domain in matrix:
            try:
                config = await di.get_config(market, domain) or {}
                # 仓储采用 value.sources，旧文档的 sources 直接位于顶层。
                value = config.get("value", config)
                saved = value.get("sources") if isinstance(value, dict) else None
            except Exception as exc:
                logger.debug("加载 %s/%s 优先级失败: %s", market, domain, exc)
                saved = None
            priorities[domain] = saved if isinstance(saved, list) and saved else defaults.get(domain, [])
        return ok(
            data={
                "capability_matrix": matrix,
                "priorities": priorities,
                "syncable_domains": registered_domains(market),
                "domain_meta": get_domain_meta_map(matrix.keys()),
            }
        )


def register_stock_view_routes(router: APIRouter, market: str) -> None:
    """登记港美库存查看路由，A 股保留带历史截止日的单独实现。"""

    @router.get("/stock/{symbol}")
    async def get_stock_data(
        symbol: str,
        domain: str | None = Query(None, description="数据域，为空返回全部"),
        start_date: str | None = Query(None),
        end_date: str | None = Query(None),
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        user: dict = Depends(get_current_user),
    ):
        """按域查看库存资料，单条基本信息和多条行情均按最新优先分页。"""
        try:
            di = DataInterface.get_instance()
            domains = [domain] if domain else CapabilityRegistry().get_domains(market)
        except Exception as exc:
            return fail(message=safe_error_message(exc, "查询失败"), code=500)
        result = {}
        with database_reads_only():
            for name in domains:
                try:
                    envelope = await di.read(market, name, symbol=symbol, start_date=start_date, end_date=end_date)
                    result[name] = paginate_domain_items(name, envelope["data"], page, page_size)
                except Exception as exc:
                    result[name] = {"total": 0, "items": [], "error": safe_error_message(exc, "查询失败")}
        return ok(data=result)


def register_quality_routes(router: APIRouter, market: str) -> None:
    """登记市场质量总览和按域检查。"""

    @router.get("/quality/overview")
    async def get_quality_overview(user: dict = Depends(get_current_user)):
        """获取各域的数据质量总览。"""
        try:
            return ok(data=await quality_overview(market, CapabilityRegistry().get_domains(market)))
        except Exception as exc:
            return fail(message=safe_error_message(exc, "查询失败"), code=500)

    @router.post("/quality/check")
    async def trigger_quality_check(
        domain: str | None = Query(None, description="指定域，为空检查全部"),
        user: dict = Depends(require_admin),
    ):
        """触发指定域或全部域的质量检查（需管理员权限）。"""
        try:
            domains = [domain] if domain else CapabilityRegistry().get_domains(market)
        except Exception as exc:
            return fail(message=safe_error_message(exc, "检查失败"), code=500)
        results = {}
        for name in domains:
            try:
                # 单域深查全部历史，全市场巡检对时序域使用近 30 天窗口。
                results[name] = await check_domain_quality(market, name, exact=bool(domain))
            except Exception as exc:
                results[name] = {"error": safe_error_message(exc, "检查失败")}
        return ok(data={"check_id": "inline", "results": results})
