"""港股数据同步路由 — /api/hk/data。"""

from fastapi import APIRouter

from app.routers.market_sync import register_refresh_routes, register_sync_routes

router = APIRouter(prefix="/api/hk/data", tags=["HK Data Sync"])
register_refresh_routes(router, "HK")
register_sync_routes(router, "HK")
