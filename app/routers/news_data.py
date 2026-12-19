"""
新闻数据API路由
提供新闻数据查询、同步和管理接口
"""
import logging
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.response import fail, ok
from app.data.core.interface import DataInterface
from app.data.core.symbols import normalize_symbol
from app.routers.auth_db import get_current_user, require_admin
from app.services.news_data_service import NewsQueryParams, news_data_service
from app.utils.time_utils import now_utc

router = APIRouter(prefix="/api/news", tags=["News"])
logger = logging.getLogger(__name__)


class NewsSyncRequest(BaseModel):
    """仅接收股票代码。来源、回看窗口和抓取上限由数据层管理。"""

    model_config = ConfigDict(extra="forbid")
    symbol: str | None = Field(None, description="A 股代码，省略或 null 时同步市场新闻")

    @field_validator("symbol")
    @classmethod
    def normalize_stock(cls, value: str | None) -> str | None:
        """保留 A 股前后缀与补零写法，防止把其他市场的代码或空输入用于同步。"""
        if value is None:
            return None
        symbol = normalize_symbol(value, "CN")
        if (
            value.strip().upper().endswith((".HK", ".N", ".O", ".P"))
            or not (symbol.isascii() and symbol.isdigit() and len(symbol) == 6)
            or symbol == "000000"
        ):
            raise ValueError("请提供有效的 A 股股票代码")
        return symbol


def _news_window(symbol: str | None, hours_back: int, limit: int, **filters) -> NewsQueryParams:
    """查询时使用同一 UTC 截止时刻，避免误收未来新闻。"""
    end = now_utc()
    try:
        symbol = NewsSyncRequest.normalize_stock(symbol)
        start = end - timedelta(hours=hours_back)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(status_code=422, detail="回溯小时数超出可用范围") from exc
    return NewsQueryParams(symbol=symbol, start_time=start, end_time=end, limit=limit, **filters)


def _news_response(code: int, message: str, data: dict) -> dict:
    if code == 200:
        return ok(data=data, message=message)
    return fail(code=code, message=message, data=data)


@router.get("/query/{symbol}", response_model=dict)
async def query_stock_news(
    symbol: str,
    hours_back: int = Query(24, ge=1, description="回溯小时数"),
    limit: int = Query(20, ge=1, description="返回数量限制"),
    category: Optional[str] = Query(None, description="新闻类别"),
    sentiment: Optional[str] = Query(None, description="情绪分析"),
    current_user: dict = Depends(get_current_user)
):
    """查询个股新闻。库存无匹配时尝试刷新，报告真实状态和当前窗口命中总数。"""
    params = _news_window(symbol, hours_back, limit, category=category, sentiment=sentiment)
    try:
        page = await news_data_service.query_stock_news(params)
    except Exception:
        logger.error("查询股票新闻失败", exc_info=True)
        return fail(code=500, message="查询股票新闻失败，请稍后重试")
    return _news_response(page["code"], page["message"], {
        "symbol": params.symbol, "hours_back": hours_back, "total_count": page["total"],
        "news": page["items"], "status": page["status"], "data_source": page["data_source"],
    })


@router.get("/latest", response_model=dict)
async def get_latest_news(
    symbol: Optional[str] = Query(None, description="股票代码，为空则获取所有新闻"),
    limit: int = Query(10, ge=1, description="返回数量限制"),
    hours_back: int = Query(24, ge=1, description="回溯小时数"),
    current_user: dict = Depends(get_current_user)
):
    """读取截至当前时刻的本地新闻，total_count 为应用数量上限前的匹配数。"""
    params = _news_window(symbol or None, hours_back, limit)
    try:
        page = await news_data_service.query_news(params, include_total=True)
    except Exception:
        logger.error("获取最新新闻失败", exc_info=True)
        return fail(code=500, message="获取最新新闻失败，请稍后重试")
    return ok(data={
        "symbol": params.symbol, "limit": limit, "hours_back": hours_back,
        "total_count": page["total"], "news": page["items"],
    }, message=f"获取最新新闻成功，返回 {len(page['items'])} 条")


@router.post("/sync/start", response_model=dict)
async def start_news_sync(
    request: NewsSyncRequest, http_request: Request, current_user: dict = Depends(require_admin)
):
    """市场同步返回调度回执，个股同步等待本次刷新结果。"""
    if http_request.query_params:
        raise HTTPException(status_code=422, detail="新闻同步只支持 JSON 请求体中的 symbol 参数")
    try:
        if request.symbol is not None:
            return _news_response(**await news_data_service.refresh_stock_news(request.symbol))

        receipt = await DataInterface.get_instance().trigger_sync("CN", "news", with_status=True)
        data = {"market": "CN", "domain": "news", "sync_type": "market", "symbol": None, **receipt}
        if receipt["status"] in ("triggered", "already_running"):
            message = "正在执行，本次未重复提交" if receipt["status"] == "already_running" else "已提交"
            return ok(data={**data, "triggered": True}, message=f"市场新闻同步任务{message}")
        reason = "调度器不可用" if receipt["reason"] == "scheduler_unavailable" else "调度失败"
        return fail(code=503, data={**data, "triggered": False}, message=f"市场新闻同步{reason}，请稍后重试")
    except Exception:
        logger.error("新闻同步请求处理失败", exc_info=True)
        return fail(code=500, message="新闻同步请求处理失败，请稍后重试")
