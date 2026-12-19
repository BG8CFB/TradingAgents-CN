"""
增强的股票筛选服务
结合数据库优化和传统筛选方式，提供高效的股票筛选功能
"""
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from app.data.query.screening_query import ScreeningQueryService
from app.models import screening_dsl as dsl
from app.models.screening import BASIC_FIELDS_INFO, FieldType
from app.services.database_screening_service import get_database_screening_service
from app.services.screening_service import TECH_FIELDS, ScreeningService, ScreeningParams
from app.services.screening.status_service import get_data_status

logger = logging.getLogger(__name__)


class EnhancedScreeningService:
    """增强的股票筛选服务"""

    def __init__(self):
        self.db_service = get_database_screening_service()
        self.traditional_service = ScreeningService()

    async def screen_stocks(
        self,
        conditions: Any = None,
        market: str = "CN",
        date: Optional[str] = None,
        adj: str = "qfq",
        limit: int = 50,
        offset: int = 0,
        order_by: Optional[List[Dict[str, str]]] = None,
        use_database_optimization: bool = True,
        exclude_st: bool = True,
        exclude_suspended: bool = True,
        exclude_new_days: int = 60,
        universe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """智能股票筛选（条件树 DSL，自动选择 DB 四阶段路径或传统 K 线路径）。"""
        start_time = time.time()
        try:
            dsl.validate_screening_date(date)
            node = dsl.parse_and_validate(conditions)
            order_norm = self._normalize_order_by(order_by)
            # 量比与换手率条件沿用合并路径。只有需要日线计算的排序字段才额外切换路径。
            needs_traditional = (
                any(item["field"] in TECH_FIELDS for item in order_norm or [])
                or any(leaf["operator"] in ("cross_up", "cross_down") for leaf in dsl.leaves(node))
                or any(
                    BASIC_FIELDS_INFO[field].field_type == FieldType.TECHNICAL
                    for field in dsl.collect_fields(node) if field in BASIC_FIELDS_INFO
                )
            )

            if use_database_optimization and not needs_traditional:
                stub = await self.db_service.query_stocks(
                    conditions=node,
                    limit=limit,
                    offset=offset,
                    order_by=order_norm,
                    market=market,
                    date=date,
                    exclude_st=exclude_st,
                    exclude_suspended=exclude_suspended,
                    exclude_new_days=exclude_new_days,
                    universe=universe,
                )
            else:
                params = ScreeningParams(
                    market=market, date=date, adj=adj,
                    limit=limit, offset=offset, order_by=order_norm,
                    exclude_st=exclude_st,
                    exclude_suspended=exclude_suspended,
                    exclude_new_days=exclude_new_days,
                    universe=universe,
                )
                stub = await asyncio.to_thread(
                    self.traditional_service.run, node, params
                )

            items = stub.get("items", [])
            total = stub.get("total", 0)
            exclusions = stub.get(
                "exclusions", {"st": 0, "suspended": 0, "new": 0, "missing": 0}
            )
            optimization_used = stub.get("optimization_used", "database")
            source = stub.get("source", "mongodb")

            # 历史筛选已经按截止日合并日线。最新批量接口无时点参数，缺失值必须保留。
            if date is None and source == "mongodb" and items:
                missing_quote = [
                    it for it in items
                    if it.get("pct_chg") is None or it.get("close") is None
                ]
                if missing_quote:
                    try:
                        from app.data.core.interface import DataInterface
                        di = DataInterface.get_instance()
                        missing_codes = [
                            str(it.get("symbol")).zfill(6)
                            for it in missing_quote if it.get("symbol")
                        ]
                        if missing_codes:
                            dq_map = await di.read_latest_batch(
                                "CN", "daily_quotes", missing_codes,
                                projection={"pct_chg": 1, "close": 1, "amount": 1},
                            )
                            for it in missing_quote:
                                key = str(it.get("symbol")).zfill(6)
                                dq = dq_map.get(key)
                                if not dq:
                                    continue
                                for f in ("pct_chg", "close", "amount"):
                                    if it.get(f) is None and dq.get(f) is not None:
                                        it[f] = dq[f]
                    except Exception as dq_err:
                        logger.warning(f"daily_quotes 回补失败（已忽略）: {dq_err}")

            took_ms = int((time.time() - start_time) * 1000)
            data_status = await get_data_status(market, as_of=date)
            return {
                "total": total,
                "items": items,
                "took_ms": took_ms,
                "optimization_used": optimization_used,
                "source": source,
                "exclusions": exclusions,
                "data_status": data_status,
                "analysis": {
                    "needs_technical_indicators": needs_traditional,
                    "can_use_database": not needs_traditional,
                },
            }

        except dsl.ScreeningDSLError:
            raise
        except Exception as e:
            # 不把故障伪装成「0 条结果」：异常上抛，由路由返回明确的错误响应
            logger.error(f"❌ 股票筛选失败: {e}", exc_info=True)
            raise

    @staticmethod
    def _normalize_order_by(
        order_by: Optional[List[Dict[str, str]]]
    ) -> Optional[List[Dict[str, str]]]:
        if not order_by:
            return None
        out: List[Dict[str, str]] = []
        for item in order_by:
            field = dsl.resolve_field(item.get("field"))
            if field not in dsl.ALL_DSL_FIELDS:
                raise dsl.ScreeningDSLError(f"不支持的排序字段: {item.get('field')}")
            direction = str(item.get("direction", "desc")).lower()
            if direction not in ("asc", "desc"):
                raise dsl.ScreeningDSLError(f"不支持的排序方向: {item.get('direction')}")
            out.append({"field": field, "direction": direction})
        return out

    async def get_industries(self) -> Dict[str, Any]:
        """获取可用行业列表（委托数据层按数据源优先级读取标准库）。"""
        result = await ScreeningQueryService().list_industries(market="CN")
        logger.info("获取行业列表 total=%s source=%s", result["total"], result["source"])
        return result


# 全局服务实例
_enhanced_screening_service: Optional[EnhancedScreeningService] = None


def get_enhanced_screening_service() -> EnhancedScreeningService:
    """获取增强筛选服务实例"""
    global _enhanced_screening_service
    if _enhanced_screening_service is None:
        _enhanced_screening_service = EnhancedScreeningService()
    return _enhanced_screening_service
