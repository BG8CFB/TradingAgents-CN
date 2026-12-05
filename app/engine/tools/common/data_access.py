"""工具层数据访问公共函数。

「读取 → 库空自动补数 → 再读」的编排已下沉到数据层
（DataInterface.read(auto_refresh=True)，见 app/data/core/interface.py）；
本模块保留为同步上下文的薄封装，engine 工具统一经此取数，
符号归一化（000001.SZ/sz000001/1 → 000001）同样由数据层完成。
"""

import logging
from typing import Any, Dict, Optional

from app.core.async_utils import run_async

logger = logging.getLogger(__name__)


def empty_read_failure(refresh: Optional[Dict[str, Any]]) -> Optional[str]:
    """库空读取的失败归因：返回应上抛的原因文本，None 表示正常无记录。

    数据层补数自身不抛异常，结果落 envelope 的 ``refresh`` 摘要（status
    语义见 app/data/core/refresh_service.py::_refresh_domain）：

    - ``failed`` / ``timeout`` / ``skipped``：数据源故障、超时或未拿到
      刷新锁——取数失败信号，须上抛由调用方转 error 三态；
    - ``refreshed``：补数写入成功但按原查询条件重读仍为空——同样按
      失败上抛（请求窗口内确实取不到数据，交给调用方判断换窗口或报错）；
    - ``no_data`` / ``fresh``：所有数据源正常且上游确认无记录——正常
      无记录，返回 None（no_data 三态）；
    - ``refresh`` 为 None（无 symbol，未触发补数）：按无记录处理。
    """
    if not refresh:
        return None
    status = refresh.get("status")
    if status in ("no_data", "fresh"):
        return None
    reason = refresh.get("error")
    if status == "failed":
        return f"数据源补数失败: {reason or '所有数据源失败'}"
    if status == "timeout":
        return f"数据源补数超时: {reason or '刷新超时'}"
    if status == "skipped":
        return f"库为空且本次未完成补数: {reason or '另一刷新正在进行'}"
    if status == "refreshed":
        return f"补数后仍读不到数据（本次写入 {refresh.get('record_count')} 条，查询条件内无记录）"
    return None


def read_with_refresh(
    market: str,
    domain: str,
    symbol: Optional[str] = None,
    timeout: int = 30,
    **read_kwargs: Any,
) -> Optional[Dict[str, Any]]:
    """经 DataInterface 读取数据；库空时数据层自动补数后重读一次。

    Args:
        market: 市场类型（CN/HK/US）
        domain: 数据域（daily_quotes / financial_data / ...）
        symbol: 股票代码（容忍多种写法，数据层自动归一）；无 symbol 时不触发补数
        timeout: 数据层按需刷新超时秒数
        **read_kwargs: 透传给 di.read 的参数（start_date/end_date/filters 等）

    Returns:
        DataInterface.read 的完整 envelope（含 data/freshness/auto_refreshed 等）；
        库空且补数确认无记录（refresh.status 为 no_data/fresh，或未触发补数）返回 None。

    Raises:
        Exception: 读取失败，或库空且补数失败/超时/未拿到锁/补数后仍为空
        （empty_read_failure 的判定）——「取数失败」与「正常无记录」是两种
        不同的回传语义（error / no_data），调用方按三态转成 ToolResult。
    """
    from app.data.core.interface import DataInterface

    di = DataInterface.get_instance()

    try:
        result = run_async(
            di.read(
                market, domain, symbol=symbol,
                auto_refresh=True, refresh_timeout=timeout,
                **read_kwargs,
            )
        )
    except Exception as e:
        logger.warning(f"[data_access] 读取 {market}/{domain}/{symbol} 失败: {e}")
        raise

    if result.get("data"):
        return result

    failure = empty_read_failure(result.get("refresh"))
    if failure:
        logger.warning(f"[data_access] {market}/{domain}/{symbol} 库空且补数未取回数据: {failure}")
        raise RuntimeError(f"{market}/{domain}/{symbol} 取数失败: {failure}")
    return None
