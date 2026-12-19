"""港股数据管理路由 — /api/hk/data。"""

from fastapi import APIRouter

from app.routers.market_data import register_market_data_routes, register_quality_routes, register_stock_view_routes

router = APIRouter(prefix="/api/hk/data", tags=["HK Data Management"])
register_market_data_routes(router, "HK")
register_stock_view_routes(router, "HK")
register_quality_routes(router, "HK")
