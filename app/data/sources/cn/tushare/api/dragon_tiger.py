"""
Tushare 龙虎榜 API

接口: top_list (龙虎榜每日明细) + top_inst (龙虎榜机构明细)
要求: >= 120 积分
"""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from app.core.lru_cache import BoundedLRUCache
from app.data.sources.base.exceptions import (
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.mappers import (
    map_network_exception,
    map_tushare_code,
)
from app.data.sources.tushare_common.caller import call_tushare
from app.utils.time_utils import now_config_tz

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_DOMAIN = "dragon_tiger"

# 单股扫描时的逐日限流间隔（秒）。30 日循环每轮必须 sleep，避免触发 Tushare 反爬。
_SYMBOL_THROTTLE_SECONDS = 0.3

# 按 symbol 缓存龙虎榜结果，避免 engine tool 在 4 个分析师并发场景下
# 对同一 ts_code 发起 30 次 tushare.top_list 调用导致 N+1 问题
# maxsize=128：覆盖典型 watchlist（≤100 只）；TTL=1h：跨任务阶段可复用
_symbol_cache: BoundedLRUCache = BoundedLRUCache(
    maxsize=128,
    ttl=3600.0,
    name="dragon_tiger_by_symbol",
)
# 缓存未命中的哨兵（避免反复重试 30 天扫描后才知道无数据）
_NOT_FOUND_SENTINEL = "__not_found__"


async def fetch_dragon_tiger(
    conn: TushareConnection,
    trade_date: str = None,
    start_date: str = None,
    end_date: str = None,
    ts_code: str = None,
) -> Optional[pd.DataFrame]:
    """
    获取龙虎榜数据

    支持按日期或按股票代码查询。按股票代码查询时会扫描最近 30 个交易日，
    命中 ``_symbol_cache`` 时直接返回缓存（TTL=1h），避免 N+1。
    """
    if not conn.is_available():
        # 未配置 / 连接不可用属源故障：返回 None 会被路由当业务空结果豁免熔断
        raise DataSourceUnavailableError(
            "tushare", _DOMAIN, "Tushare 未配置或连接不可用"
        )

    if ts_code:
        cached = _symbol_cache.get(ts_code)
        if cached is _NOT_FOUND_SENTINEL:
            raise EmptyResultError(
                "tushare",
                _DOMAIN,
                f"ts_code={ts_code} 近 30 天无记录（缓存命中）",
            )
        if cached is not None:
            logger.debug(f"Tushare 龙虎榜({ts_code}): 缓存命中 {len(cached)} 条")
            return cached
        df = await _fetch_by_symbol(conn, ts_code)
        _symbol_cache.set(ts_code, df)
        return df

    return await _fetch_by_date(conn, trade_date, start_date, end_date)


# 区间窗口逐日展开上限：top_list 的 trade_date 为必选参数（doc_id=106），
# 区间查询必须拆成单日调用；checkpoint 正常时窗口约 1 天，上限仅防
# 库长期未同步时打爆调用配额
_RANGE_DAY_LIMIT = 31
# 逐日循环的限流间隔（秒），与 _SYMBOL_THROTTLE_SECONDS 同量级
_RANGE_THROTTLE_SECONDS = 0.2


def _expand_range_days(start_date: str, end_date: str, today: datetime) -> list:
    """把 [start, end] 区间展开为 YYYYMMDD 日期列表。

    end 收敛到今天（调用方可能传远未来默认值，未来日期必然无数据）；
    上限截取以 start 为锚——start 是 checkpoint（数据缺口起点），截
    「start 起最多 _RANGE_DAY_LIMIT 天」而非「end 往回」，否则远未来的
    end 会把窗口推到全是空调用的日期。end 早于 start 视为空区间。
    """
    start = datetime.strptime(str(start_date).replace("-", ""), "%Y%m%d")
    end = datetime.strptime(str(end_date or start_date).replace("-", ""), "%Y%m%d")
    if end > today:
        end = today
    if end < start:
        return []
    days = (end - start).days + 1
    if days > _RANGE_DAY_LIMIT:
        logger.warning(
            f"龙虎榜区间跨度过大({days}天)，截取自 start 起 {_RANGE_DAY_LIMIT} 天"
        )
        days = _RANGE_DAY_LIMIT
    return [(start + timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]


async def _fetch_by_date(
    conn: TushareConnection,
    trade_date: str = None,
    start_date: str = None,
    end_date: str = None,
) -> Optional[pd.DataFrame]:
    """按日期获取龙虎榜（全市场）。

    top_list 官方契约：trade_date 必选、单次上限 10000 行（doc_id=106），
    不支持 start/end 区间。传区间（调度全市场增量路径）时按日展开逐日
    取数合并；非交易日 / 当日无上榜由上游返回空（EmptyResultError），
    跳过继续；全部日期为空才视为业务性空结果。
    """
    if trade_date:
        return await call_tushare(
            conn, "top_list", "tushare", _DOMAIN,
            f"trade_date={trade_date}",
            trade_date=str(trade_date).replace("-", ""),
        )

    if not start_date:
        return None

    # naive 日期基准：_expand_range_days 内部与 strptime 解析的 naive start/end
    # 比较，now_config_tz() 带 tzinfo，直接传入会抛 TypeError
    today = now_config_tz().replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    dates = _expand_range_days(start_date, end_date or start_date, today)
    if not dates:
        raise EmptyResultError(
            "tushare", _DOMAIN, f"区间无有效日期: {start_date}~{end_date}"
        )

    frames = []
    for d in dates:
        try:
            df = await call_tushare(
                conn, "top_list", "tushare", _DOMAIN, f"trade_date={d}", trade_date=d,
            )
        except EmptyResultError:
            continue
        frames.append(df)
        await asyncio.sleep(_RANGE_THROTTLE_SECONDS)

    if not frames:
        raise EmptyResultError(
            "tushare", _DOMAIN,
            f"{start_date}~{end_date or start_date} 区间无龙虎榜数据",
        )
    return pd.concat(frames, ignore_index=True)


async def _fetch_by_symbol(
    conn: TushareConnection,
    ts_code: str,
) -> Optional[pd.DataFrame]:
    """按股票代码扫描最近龙虎榜记录

    每日的拉取可能因限流/单日无数据而失败，逐日重试。最终若 30 天内均无记录，
    抛 DataNotFoundError；若中途遇到鉴权/积分异常则直接透传。
    """
    symbol = ts_code.split(".")[0] if "." in ts_code else ts_code

    last_business_error: Optional[Exception] = None

    for days_back in range(0, 30):
        check_date = (now_config_tz() - timedelta(days=days_back)).strftime("%Y%m%d")
        try:
            df = await asyncio.to_thread(conn.api.top_list, trade_date=check_date)
        except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
            # 单日网络异常不影响后续日期，记录后继续；但仍需 sleep 以遵守限流
            last_business_error = map_network_exception(exc, "tushare", _DOMAIN)
            await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)
            continue
        except Exception as exc:
            error_code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
            mapped = map_tushare_code(error_code, "tushare", _DOMAIN, str(exc))
            if mapped is not None:
                # 鉴权/积分类异常：不可能通过重试解决，直接透传
                raise mapped
            # 其他未知异常：记录后继续尝试下一日
            last_business_error = DataSourceUnavailableError("tushare", _DOMAIN, f"{check_date}: {exc}")
            await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)
            continue

        # 每轮调用后限流 sleep（包括成功和空数据两种情况）
        if df is not None and not df.empty:
            # 精确匹配：ts_code 形如 "000001.SH"，按点号拆分后取前缀比较
            filtered = df[df["ts_code"].astype(str).str.split(".").str[0] == symbol]
            if not filtered.empty:
                logger.info(f"Tushare 龙虎榜({ts_code}): {len(filtered)} 条 ({check_date})")
                return filtered
        await asyncio.sleep(_SYMBOL_THROTTLE_SECONDS)

    logger.debug(f"Tushare 龙虎榜: {ts_code} 近 30 天无记录")
    # 若扫描过程中吞掉过真实故障（网络/未知异常），必须按故障上抛：
    # 此时「无记录」可能是故障造成的假象，抛空结果会让熔断器漏掉坏源
    if last_business_error is not None:
        raise DataSourceUnavailableError(
            "tushare",
            _DOMAIN,
            f"ts_code={ts_code} 近 30 天扫描未获记录且存在被吞掉的故障 "
            f"(last_err={last_business_error})",
        )
    # 干净的空扫描（30 天逐日请求全部成功、确实无上榜记录）
    # 缓存"未找到"哨兵（TTL 1h），避免短时间内重复触发 30 天扫描
    _symbol_cache.set(ts_code, _NOT_FOUND_SENTINEL)
    raise EmptyResultError("tushare", _DOMAIN, f"ts_code={ts_code} 近 30 天无记录")
