"""
股票详情相关API
- 统一响应包: {success, data, message, timestamp}
- 所有端点均需鉴权 (Bearer Token)
- 路径前缀在 main.py 中挂载为 /api，当前路由自身前缀为 /stocks
"""
# data-access-exempt: 聚合端点使用数据层 aggregation 工具（processor 公开能力，无直连库）
from typing import Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, status, Query
import logging
import re

from app.routers.auth_db import get_current_user
from app.core.response import fail, ok, safe_error_message
from app.services.unified_stock_service import UnifiedStockService
from app.utils.time_utils import now_config_tz, format_date_compact, format_date_short

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/stocks", tags=["Stocks"])


def _zfill_code(code: str) -> str:
    try:
        s = str(code).strip()
        if len(s) == 6 and s.isdigit():
            return s
        return s.zfill(6)
    except Exception as e:
        logger.debug(f"股票代码标准化失败: {e}")
        return str(code)


def _detect_market_and_code(code: str) -> Tuple[str, str]:
    """
    检测股票代码的市场类型并标准化代码

    Args:
        code: 股票代码

    Returns:
        (market, normalized_code): 市场类型和标准化后的代码
            - CN: A股（6位数字）
            - HK: 港股（4-5位数字或带.HK后缀）
            - US: 美股（字母代码）
    """
    code = code.strip().upper()

    # 港股：带.HK后缀
    if code.endswith('.HK'):
        return ('HK', code[:-3].zfill(5))  # 移除.HK，补齐到5位

    # 美股：纯字母
    if re.match(r'^[A-Z]+$', code):
        return ('US', code)

    # 港股：4-5位数字
    if re.match(r'^\d{4,5}$', code):
        return ('HK', code.zfill(5))  # 补齐到5位

    # A股：6位数字
    if re.match(r'^\d{6}$', code):
        return ('CN', code)

    # 默认当作A股处理
    return ('CN', _zfill_code(code))


@router.get("/{code}/quote", response_model=dict)
async def get_quote(
    code: str,
    force_refresh: bool = Query(False, description="是否强制刷新（跳过缓存）"),
    current_user: dict = Depends(get_current_user)
):
    """
    获取股票实时行情（支持A股/港股/美股）

    自动识别市场类型：
    - 6位数字 → A股
    - 4位数字或.HK → 港股
    - 纯字母 → 美股

    参数：
    - code: 股票代码
    - force_refresh: 是否强制刷新（跳过缓存）

    返回字段（data内，蛇形命名）:
      - code, name, market
      - price(close), change_percent(pct_chg), amount, prev_close(估算)
      - turnover_rate, amplitude（振幅，替代量比）
      - trade_date, updated_at
    """
    # 检测市场类型
    market, normalized_code = _detect_market_and_code(code)

    # 港股和美股：使用新架构 DataInterface
    if market in ['HK', 'US']:
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()

        try:
            result = await di.read(market, "market_quotes", symbol=normalized_code)
            quote = result.get("data")
            if not quote:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到行情数据")
            return ok(data=quote)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"获取{market}股票{code}行情失败: {e}", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=safe_error_message(e, "获取行情失败")
            )

    # A股：使用统一服务
    code6 = normalized_code
    service = UnifiedStockService()

    data = await service.get_cn_quote_with_basic_info(code6)
    if not data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到该股票的任何信息")

    return ok(data)


@router.get("/{code}/fundamentals", response_model=dict)
async def get_fundamentals(
    code: str,
    source: Optional[str] = Query(None, description="数据源 (tushare/akshare/baostock/multi_source)"),
    force_refresh: bool = Query(False, description="是否强制刷新（跳过缓存）"),
    current_user: dict = Depends(get_current_user)
):
    """
    获取基础面快照（支持A股/港股/美股）

    数据来源优先级：
    1. stock_basic_info 集合（基础信息、估值指标）
    2. stock_financial_data 集合（财务指标：ROE、负债率等）

    参数：
    - code: 股票代码
    - source: 数据源（可选），默认按优先级：tushare > multi_source > akshare > baostock
    - force_refresh: 是否强制刷新（跳过缓存）
    """
    # 检测市场类型
    market, normalized_code = _detect_market_and_code(code)

    # 港股和美股：使用新架构 DataInterface
    if market in ['HK', 'US']:
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()

        try:
            result = await di.read(market, "basic_info", symbol=normalized_code)
            info = result.get("data")
            if isinstance(info, list):
                info = info[0] if info else None
            if not info:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到基础信息")
            return ok(data=info)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"获取{market}股票{code}基础信息失败: {e}", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=safe_error_message(e, "获取基础信息失败")
            )

    # A股：使用统一服务
    code6 = normalized_code
    service = UnifiedStockService()

    if source:
        # 指定数据源时，先检查是否存在
        info = await service.get_cn_fundamentals(code6, source=source)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"未找到该股票在数据源 {source} 中的基础信息"
            )
        return ok(data=info)

    data = await service.get_cn_fundamentals(code6)
    if not data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到该股票的基础信息"
        )

    return ok(data)


@router.get("/{code}/kline", response_model=dict)
async def get_kline(
    code: str,
    period: str = "day",
    limit: int = 120,
    adj: str = "none",
    force_refresh: bool = Query(False, description="是否强制刷新（跳过缓存）"),
    current_user: dict = Depends(get_current_user)
):
    """
    获取K线数据（支持A股/港股/美股）

    period: day/week/month/5m/15m/30m/60m
    adj: none/qfq/hfq
    force_refresh: 是否强制刷新（跳过缓存）

    🔥 新增功能：当天实时K线数据
    - 交易时间内（09:30-15:00）：从 market_quotes 获取实时数据
    - 收盘后：检查历史数据是否有当天数据，没有则从 market_quotes 获取
    """
    from datetime import timedelta, time as dtime

    valid_periods = {"day","week","month","5m","15m","30m","60m"}
    if period not in valid_periods:
        raise HTTPException(status_code=400, detail=f"不支持的period: {period}")

    # 检测市场类型
    market, normalized_code = _detect_market_and_code(code)

    # 港股和美股：使用新架构 DataInterface，支持周K/月K聚合
    if market in ['HK', 'US']:
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()

        try:
            result = await di.read(market, "daily_quotes", symbol=normalized_code)
            kline_data = result.get("data", [])

            if kline_data and period in ("week", "month"):
                from app.data.processor.aggregation import aggregate_period
                agg_period = "weekly" if period == "week" else "monthly"
                agg_input = []
                for row in kline_data:
                    agg_input.append({
                        "trade_date": row.get("trade_date", row.get("date", "")),
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("close"),
                        "volume": row.get("volume", row.get("vol")),
                        "amount": row.get("amount"),
                    })
                aggregated = aggregate_period(agg_input, period=agg_period)
                if aggregated and isinstance(aggregated, list):
                    kline_data = aggregated

            freshness = result.get("freshness", "unknown")
            freshness_val = getattr(freshness, "value", freshness)
            return ok(data={
                'symbol': normalized_code,
                'code': normalized_code,  # 兼容键（已废弃，使用 symbol）
                'period': period,
                'items': kline_data,
                'freshness': freshness_val,
                # 兼容键：历史上 freshness 被错标为 source，前端迁移后移除
                'source': freshness_val,
            })
        except Exception as e:
            logger.error(f"获取{market}股票{code}K线数据失败: {e}", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=safe_error_message(e, "获取K线数据失败")
            )

    # A股：从 MongoDB 获取日线数据，按需聚合周K/月K
    code_padded = normalized_code
    items = []
    source = None

    # 获取当前时间（配置时区）
    now = now_config_tz()
    today_str_yyyymmdd = format_date_compact(now)
    today_str_formatted = format_date_short(now)

    # 查询日线数据（周K/月K 从日线聚合，需要更多数据）
    query_limit = limit * 5 if period in ("week", "month") else limit * 2

    try:
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()

        end_date = now.strftime("%Y-%m-%d")
        start_date = (now - timedelta(days=query_limit)).strftime("%Y-%m-%d")

        logger.info(f"获取 K 线数据: {code_padded}, period={period}, limit={limit}")
        result = await di.read("CN", "daily_quotes", symbol=code_padded, start_date=start_date, end_date=end_date)
        data = result.get("data")

        # 按需获取回退：当 MongoDB 无数据时，自动从在线数据源拉取并入库
        if not data or (isinstance(data, list) and len(data) == 0):
            logger.info(f"MongoDB 无 {code_padded} 日线数据，尝试按需刷新")
            try:
                refresh_result = await di.refresh("CN", code_padded, domains=["daily_quotes"], force=True, timeout=60)
                logger.info(f"按需刷新结果: {refresh_result}")
                # 刷新后重新读取
                result = await di.read("CN", "daily_quotes", symbol=code_padded, start_date=start_date, end_date=end_date)
                data = result.get("data")
            except Exception as refresh_err:
                logger.warning(f"按需刷新 {code_padded} 日线数据失败: {refresh_err}")

        if data and isinstance(data, list):
            # 构建日线记录（保留全部字段用于聚合）
            daily_records = data if period in ("week", "month") else data[-limit:]

            if period in ("week", "month"):
                # 周K/月K：先聚合再截取
                from app.data.processor.aggregation import aggregate_period
                agg_period = "weekly" if period == "week" else "monthly"

                # 准备聚合输入（使用 trade_date 字段）
                agg_input = []
                for row in daily_records:
                    agg_input.append({
                        "trade_date": row.get("trade_date", row.get("date", "")),
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("close"),
                        "volume": row.get("volume", row.get("vol")),
                        "amount": row.get("amount"),
                    })

                aggregated = aggregate_period(agg_input, period=agg_period)
                if aggregated and isinstance(aggregated, list):
                    for row in aggregated[-limit:]:
                        items.append({
                            "time": row.get("trade_date", ""),
                            "open": float(row.get("open", 0)) if row.get("open") else None,
                            "high": float(row.get("high", 0)) if row.get("high") else None,
                            "low": float(row.get("low", 0)) if row.get("low") else None,
                            "close": float(row.get("close", 0)) if row.get("close") else None,
                            "volume": float(row.get("volume", 0)) if row.get("volume") else None,
                            "amount": float(row.get("amount", 0)) if row.get("amount") else None,
                        })
                    source = "mongodb_aggregated"
                    logger.info(f"聚合 {agg_period} K线: {len(items)} 条")
            else:
                # 日K：直接转换
                for row in daily_records:
                    items.append({
                        "time": row.get("trade_date", row.get("date", "")),
                        "open": float(row.get("open", 0)) if row.get("open") else None,
                        "high": float(row.get("high", 0)) if row.get("high") else None,
                        "low": float(row.get("low", 0)) if row.get("low") else None,
                        "close": float(row.get("close", 0)) if row.get("close") else None,
                        "volume": float(row.get("volume", row.get("vol", 0))) if row.get("volume") or row.get("vol") else None,
                        "amount": float(row.get("amount", 0)) if row.get("amount") else None,
                    })
                source = "mongodb"
                logger.info(f"获取日线 K线: {len(items)} 条")
    except Exception as e:
        logger.warning(f"获取 K 线数据失败: {e}")

    # 添加当天实时数据（仅日线）
    if period == "day" and items:
        try:
            # 检查历史数据中是否已有当天的数据（支持两种日期格式）
            has_today_data = any(
                item.get("time") in [today_str_yyyymmdd, today_str_formatted]
                for item in items
            )

            # 判断是否在交易时间内或收盘后缓冲期
            current_time = now.time()
            is_weekday = now.weekday() < 5  # 周一到周五

            # 交易时间：9:30-11:30, 13:00-15:00
            # 收盘后缓冲期：15:00-15:30（确保获取到收盘价）
            is_trading_time = (
                is_weekday and (
                    (dtime(9, 30) <= current_time <= dtime(11, 30)) or
                    (dtime(13, 0) <= current_time <= dtime(15, 30))
                )
            )

            # 🔥 只在交易时间或收盘后缓冲期内才添加实时数据
            # 非交易日（周末、节假日）不添加实时数据
            should_fetch_realtime = is_trading_time

            if should_fetch_realtime:
                logger.info(f"🔥 尝试从 market_quotes 获取当天实时数据: {code_padded} (交易时间: {is_trading_time}, 已有当天数据: {has_today_data})")

                # 使用统一服务获取实时行情原始数据
                stock_service = UnifiedStockService()

                # 查询当天的实时行情
                realtime_quote = await stock_service.get_market_quotes_raw(code_padded)

                if realtime_quote:
                    # 🔥 构造当天的K线数据（使用统一的日期格式 YYYY-MM-DD）
                    today_kline = {
                        "time": today_str_formatted,  # 🔥 使用 YYYY-MM-DD 格式，与历史数据保持一致
                        "open": float(realtime_quote.get("open", 0)),
                        "high": float(realtime_quote.get("high", 0)),
                        "low": float(realtime_quote.get("low", 0)),
                        "close": float(realtime_quote.get("close", 0)),
                        "volume": float(realtime_quote.get("volume", 0)),
                        "amount": float(realtime_quote.get("amount", 0)),
                    }

                    # 如果历史数据中已有当天数据，替换；否则追加
                    if has_today_data:
                        # 替换最后一条数据（假设最后一条是当天的）
                        items[-1] = today_kline
                        logger.info(f"✅ 替换当天K线数据: {code_padded}")
                    else:
                        # 追加到末尾
                        items.append(today_kline)
                        logger.info(f"✅ 追加当天K线数据: {code_padded}")

                    source = f"{source}+market_quotes"
                else:
                    logger.warning(f"⚠️ market_quotes 中未找到当天数据: {code_padded}")
        except Exception as e:
            logger.warning(f"⚠️ 获取当天实时数据失败（忽略）: {e}")

    data = {
        "symbol": code_padded,
        "period": period,
        "limit": limit,
        "adj": adj if adj else "none",
        "source": source,
        "items": items or []
    }
    return ok(data)


@router.get("/{code}/news", response_model=dict)
async def get_news(
    code: str, days: int = Query(30, ge=1, le=3650), limit: int = Query(50, ge=1, le=200),
    include_announcements: bool = True, current_user: dict = Depends(get_current_user),
):
    """按时窗读取股票详情新闻和公告。境外仅保留既有只读入口。"""
    from datetime import timedelta

    from app.data.core.interface import DataInterface
    from app.data.core.symbols import normalize_symbol
    from app.services.news_data_service import NewsQueryParams, news_data_service
    from app.utils.time_utils import now_utc

    market, symbol = _detect_market_and_code(code)
    if market == "HK":
        return ok({"symbol": symbol, "items": [], "supported": False}, "暂不支持港股新闻")
    if market == "US":
        result = await DataInterface.get_instance().read("US", "news", symbol=symbol, auto_refresh=False)
        return ok({"symbol": symbol, "items": result.get("data") or [], "supported": True})

    symbol = normalize_symbol(code, market)
    if not re.fullmatch(r"[0-9]{6}", symbol) or symbol == "000000":
        raise HTTPException(status_code=422, detail="请提供有效的 A 股股票代码")
    end = now_utc()
    data = {"symbol": symbol, "days": days, "limit": limit, "include_announcements": include_announcements}
    try:
        feed = await news_data_service.stock_feed(NewsQueryParams(
            symbol=symbol, start_time=end - timedelta(days=days), end_time=end,
            limit=limit, include_announcements=include_announcements,
        ))
    except Exception:
        logger.exception("读取股票新闻和公告失败，股票代码 %s", symbol)
        return fail("新闻与公告暂不可用，请稍后重试", code=503)
    message, response_code = feed.pop("message"), feed.pop("code")
    data.update(feed)
    if response_code != 200:
        return fail(message, code=response_code, data=data)
    return ok(data, message)


@router.get("/search", response_model=dict)
async def search_stocks(
    q: str = Query(..., min_length=1, description="搜索关键词（代码或名称）"),
    market: str = Query("CN", description="市场类型 (CN/HK/US)"),
    limit: int = Query(20, ge=1, le=100, description="返回结果数量"),
    current_user: dict = Depends(get_current_user)
):
    """搜索股票（支持多市场）"""
    market = market.upper()
    if market not in ["CN", "HK", "US"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的市场类型: {market}"
        )

    service = UnifiedStockService()

    try:
        results = await service.search_stocks(market, q, limit)
        return ok(data={
            "stocks": results,
            "total": len(results)
        })
    except Exception as e:
        logger.error(f"搜索股票失败: market={market}, q={q}, error={e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_message(e, "搜索失败")
        )


@router.get("/{code}/basic-info", response_model=dict)
async def get_basic_info(
    code: str,
    current_user: dict = Depends(get_current_user)
):
    """获取股票基础信息（替代原 /api/stock-data/basic-info/{symbol}）"""
    try:
        from app.data.core.interface import DataInterface
        di = DataInterface.get_instance()
        result = await di.read("CN", "basic_info", symbol=str(code).zfill(6))
        stock_info = result.get("data")

        if not stock_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"未找到股票代码 {code} 的基础信息"
            )
        # 返回第一条记录（如果数据是列表）
        if isinstance(stock_info, list):
            stock_info = stock_info[0] if stock_info else None
        return ok(data=stock_info)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_error_message(e, "获取股票基础信息失败")
        )


def _quotes_interval_seconds() -> float | None:
    """只报告本进程实际运行的盘中间隔，收盘 cron 和已暂停任务没有采集间隔。"""
    from apscheduler.schedulers.base import STATE_RUNNING
    from apscheduler.triggers.interval import IntervalTrigger

    from app.data.scheduler.engine import SchedulerEngine

    engine = SchedulerEngine.get_instance()
    scheduler = engine.get_scheduler() if engine else None
    if scheduler is None or scheduler.state != STATE_RUNNING:
        return None
    job = scheduler.get_job("cn_market_quotes_intraday")
    if job and job.next_run_time and isinstance(job.trigger, IntervalTrigger):
        return job.trigger.interval.total_seconds()
    return None


@router.get("/sync-status/quotes", response_model=dict)
async def get_quotes_sync_status(current_user: dict = Depends(get_current_user)):
    """获取 A 股全市场行情任务的状态，来源和写入量只描述该任务，不代表单股行情。"""
    from datetime import datetime

    from app.data.core.interface import DataInterface
    from app.utils.time_utils import format_datetime, format_iso, to_config_tz

    try:
        di = DataInterface.get_instance()
        tasks = await di.get_running_sync_tasks("CN")
        running = any(task["domain"] == "market_quotes" for task in tasks)
        event = {}
        if running:
            state = "running"
        else:
            # 事件投影统一兼容旧来源名、BSON/ISO 时间，仅返回分类后的失败原因。
            page = await di.get_sync_events_page("CN", "market_quotes", page_size=1)
            event = page["items"][0] if page["items"] else {}
            state = {
                "SYNC_SUCCESS": "success",
                "SYNC_FAILED": "failed",
                "SYNC_PARTIAL": "partial",
                "SYNC_SKIPPED": "skipped",
            }.get(event.get("event_type"), "unknown" if event else "never")

        # 孤立的开始或重试事件不能证明仍在执行，单股检查点也不能证明全市场已完成。
        completed = state in {"success", "failed", "partial"}
        timestamp = event.get("created_at") if completed else None
        local_time = to_config_tz(datetime.fromisoformat(timestamp)) if timestamp else None
        source = event.get("data_source") if completed else None
        interval = _quotes_interval_seconds()
        return ok({
            "market": "CN",
            "domain": "market_quotes",
            "scope": "market",
            "status": state,
            "running": running,
            "success": {"success": True, "failed": False}.get(state),
            "last_sync_time": format_datetime(local_time),
            "last_sync_time_iso": format_iso(local_time),
            "interval_seconds": interval,
            "interval_minutes": interval / 60 if interval is not None else None,
            "data_source": None if source in {"scheduled", "manual"} else source,
            "records_count": event.get("record_count") if completed else None,
            "error_message": {
                "never": "暂无全市场行情同步记录",
                "unknown": "暂未收到行情同步结果",
                "failed": event.get("error_message") or "行情同步失败",
                "skipped": event.get("reason") or "已跳过行情同步",
                "partial": event.get("error_message") or "行情仅部分同步",
            }.get(state),
        })
    except Exception as exc:
        logger.error("获取 A 股行情同步状态失败", exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="获取同步状态失败") from exc

