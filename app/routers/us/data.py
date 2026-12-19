"""美股数据管理路由 — /api/us/data。"""

from fastapi import APIRouter

from app.routers.market_data import register_market_data_routes, register_quality_routes, register_stock_view_routes

router = APIRouter(prefix="/api/us/data", tags=["US Data Management"])
register_market_data_routes(router, "US")
register_stock_view_routes(router, "US")
register_quality_routes(router, "US")
