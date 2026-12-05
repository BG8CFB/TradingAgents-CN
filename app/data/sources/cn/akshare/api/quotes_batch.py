"""
AKShare 批量行情 API（三级回退：EM 直接 → 腾讯批量 → ak API）
"""
import asyncio
import logging
from typing import Dict, List, Optional, Any

from app.data.sources.base.exceptions import DataSourceUnavailableError

logger = logging.getLogger(__name__)

_DOMAIN = "quotes_batch"


async def fetch_batch_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """批量获取实时行情（三级回退）

    Raises:
        DataSourceUnavailableError: 所有策略链均失败（策略异常已被吞掉，
            无法区分「无数据」与「故障」，按故障上抛让熔断器感知）
    """
    last_error: Optional[Exception] = None
    for strategy_name, strategy_fn in [
        ("em_direct", _fetch_em_spot_direct),
        ("tencent_batch", _fetch_tencent_batch),
        ("ak_api", _fetch_ak_spot),
        ("sina_spot", _fetch_sina_spot),
    ]:
        try:
            result = await strategy_fn(codes)
            if result:
                logger.debug(f"AKShare 批量行情: {strategy_name} 返回 {len(result)} 只")
                return result
        except Exception as e:
            last_error = e
            # 逐策略失败属过程细节（全策略失败时整体抛不可用并打 WARNING）：DEBUG
            logger.debug(f"AKShare 批量行情 {strategy_name} 失败: {e}")
            continue

    # 所有策略链均失败：真实错误被逐层吞掉，必须按故障上抛（带最后错误），
    # 否则上游故障会被误判成「该批无数据」而绕过熔断
    logger.warning(f"AKShare 批量行情: 所有策略失败 codes_count={len(codes)}")
    raise DataSourceUnavailableError(
        "akshare",
        _DOMAIN,
        f"所有策略链均失败 (codes={len(codes)}, last_err={last_error})",
    )


async def _fetch_em_spot_direct(codes: List[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """策略 1: 东方财富直接 HTTP"""
    try:
        from app.data.sources.cn.eastmoney.direct import fetch_em_spot_direct
        data = await asyncio.to_thread(fetch_em_spot_direct)
        if not data:
            return None
        result = {}
        for code in codes:
            code6 = str(code).zfill(6)
            if code6 in data:
                result[code6] = data[code6]
        return result if result else None
    except ImportError:
        return None


async def _fetch_tencent_batch(codes: List[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """策略 2: 腾讯批量接口"""
    try:
        from app.data.sources.cn.eastmoney.direct import fetch_tencent_spot_batch
        data = await asyncio.to_thread(fetch_tencent_spot_batch, codes)
        return data
    except (ImportError, Exception):
        return None


async def _fetch_ak_spot(codes: List[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """策略 3: AKShare API"""
    try:
        import akshare as ak

        def _fetch():
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
            wait_rate_limit()
            return ak.stock_zh_a_spot_em()

        df = await asyncio.to_thread(_fetch)
        if df is None or df.empty:
            return None

        result = {}
        code_set = {str(c).zfill(6) for c in codes}
        for _, row in df.iterrows():
            code = str(row.get("代码", "")).zfill(6)
            if code in code_set:
                result[code] = row.to_dict()
        return result if result else None
    except Exception as e:
        logger.debug(f"AKShare批量获取行情失败: {e}")
        return None


async def _fetch_sina_spot(codes: List[str]) -> Optional[Dict[str, Dict[str, Any]]]:
    """策略 4: 新浪全市场快照（stock_zh_a_spot，分页较慢 ~25s，但不受东财封禁影响）"""
    try:
        import akshare as ak

        def _fetch():
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
            wait_rate_limit()
            return ak.stock_zh_a_spot()

        df = await asyncio.to_thread(_fetch)
        if df is None or df.empty:
            return None

        result = {}
        # codes 为空 = 全市场快照（provider 的 market_quotes 域语义）
        code_set = {str(c).zfill(6) for c in codes} or None
        for _, row in df.iterrows():
            code = str(row.get("代码", "")).zfill(6)
            if code_set is None or code in code_set:
                result[code] = row.to_dict()
        return result if result else None
    except Exception as e:
        logger.debug(f"AKShare新浪快照失败: {e}")
        return None
