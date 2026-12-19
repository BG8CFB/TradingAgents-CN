"""美股数据同步路由 — /api/us/data。"""

from fastapi import APIRouter

from app.routers.market_sync import register_refresh_routes, register_sync_routes

router = APIRouter(prefix="/api/us/data", tags=["US Data Sync"])
register_refresh_routes(router, "US")
register_sync_routes(router, "US")
