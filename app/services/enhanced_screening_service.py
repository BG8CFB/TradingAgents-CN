"""
增强的股票筛选服务
结合数据库优化和传统筛选方式，提供高效的股票筛选功能
"""
# data-access-exempt: get_industries 的 industry $group 聚合保留数据层直查（待 Reader 提供 get_field_values 后收敛）

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from app.models.screening import ScreeningCondition, BASIC_FIELDS_INFO, FieldType
from app.models import screening_dsl as dsl
from app.services.database_screening_service import get_database_screening_service
from app.services.screening_service import ScreeningService, ScreeningParams
from app.services.screening.status_service import get_data_status

logger = logging.getLogger(__name__)

from app.services.enhanced_screening.utils import (  # noqa: E402 (intentional late import)
    analyze_conditions as _analyze_conditions_util,
    convert_conditions_to_traditional_format as _convert_to_traditional_util,
)


class EnhancedScreeningService:
    """增强的股票筛选服务"""

    def __init__(self):
        self.db_service = get_database_screening_service()
        self.traditional_service = ScreeningService()

        # 支持数据库优化的字段
        self.db_supported_fields = set(BASIC_FIELDS_INFO.keys())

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
            needs_traditional = self._needs_traditional(node)

            if use_database_optimization and not needs_traditional:
                result = await self.db_service.query_stocks(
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
                stub = result
            else:
                params = ScreeningParams(
                    market=market, date=date, adj=adj,
                    limit=limit, offset=offset, order_by=order_norm,
                    exclude_st=exclude_st,
                    exclude_suspended=exclude_suspended,
                    exclude_new_days=exclude_new_days,
                    universe=universe,
                )
                eval_cond = dsl.to_eval_dict(node) if node else {}
                stub = await asyncio.to_thread(
                    self.traditional_service.run, eval_cond, params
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

    @staticmethod
    def _needs_traditional(node: Optional[Dict[str, Any]]) -> bool:
        """含 cross_up/cross_down 或技术指标字段（ma20/rsi14/kdj/dif/dea/macd_hist）时走传统路径。"""
        if not node:
            return False
        for leaf in dsl.leaves(node):
            if leaf.get("operator") in ("cross_up", "cross_down"):
                return True
            for f in (leaf.get("field"), leaf.get("target_field")):
                info = BASIC_FIELDS_INFO.get(f) if f else None
                if info is not None and info.field_type == FieldType.TECHNICAL:
                    return True
        return False

    def _analyze_conditions(self, conditions: List[ScreeningCondition]) -> Dict[str, Any]:
        """Delegate condition analysis to utils（兼容旧入口）。"""
        analysis = _analyze_conditions_util(conditions)
        logger.info(f"📊 筛选条件分析: {analysis}")
        return analysis

    async def _screen_with_database(
        self,
        conditions: Any,
        limit: int,
        offset: int,
        order_by: Optional[List[Dict[str, str]]],
        **kwargs,
    ) -> Dict[str, Any]:
        """使用数据库优化筛选"""
        logger.info("🚀 使用数据库优化筛选")
        return await self.db_service.query_stocks(
            conditions=conditions,
            limit=limit,
            offset=offset,
            order_by=order_by,
            **kwargs,
        )

    async def _screen_with_traditional_method(
        self,
        conditions: Any,
        market: str,
        date: Optional[str],
        adj: str,
        limit: int,
        offset: int,
        order_by: Optional[List[Dict[str, str]]],
        **kwargs,
    ) -> Dict[str, Any]:
        """使用传统筛选方法"""
        logger.info("🔄 使用传统筛选方法")
        node = dsl.normalize_tree(conditions)
        traditional_conditions = dsl.to_eval_dict(node) if node else {}
        params = ScreeningParams(
            market=market, date=date, adj=adj,
            limit=limit, offset=offset, order_by=order_by,
            **kwargs,
        )
        return await asyncio.to_thread(
            self.traditional_service.run, traditional_conditions, params
        )

    def _convert_conditions_to_traditional_format(
        self,
        conditions: List[ScreeningCondition]
    ) -> Dict[str, Any]:
        """Delegate condition conversion to utils."""
        return _convert_to_traditional_util(conditions)

    async def get_industries(self) -> Dict[str, Any]:
        """
        获取数据库中所有可用的行业列表

        按数据源优先级逐一尝试：从优先级最高的源聚合行业数据，
        若该源无有效行业（全空或结果为空），自动回退到下一个源。
        过滤掉 None / 空字符串 / NaN 等无效行业值。
        """
        try:
            from app.data.core.registry.priority import PriorityConfig
            from app.data.storage.mongo.client import get_motor_db
            from app.data.storage.mongo.collections import get_collection_name

            db = get_motor_db()
            collection = db[get_collection_name("basic_info", "CN")]

            pc = PriorityConfig()
            enabled_sources = await pc.get_priority("CN", "basic_info")
            logger.info(f"[get_industries] 数据源优先级: {enabled_sources}")

            # 通用聚合管道：按源查询，过滤无效行业值
            def _build_pipeline(source: str) -> list:
                return [
                    {"$match": {
                        "data_source": source,
                        "industry": {"$nin": [None, "", float("nan")]},
                    }},
                    {"$group": {"_id": "$industry", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$project": {"industry": "$_id", "count": 1, "_id": 0}},
                ]

            def _safe_str(raw) -> str:
                if raw is None:
                    return ""
                if isinstance(raw, float):
                    if raw != raw or raw in (float("inf"), float("-inf")):
                        return ""
                return str(raw).strip()

            def _safe_int(raw) -> int:
                try:
                    if isinstance(raw, float):
                        if raw != raw or raw in (float("inf"), float("-inf")):
                            return 0
                    return int(raw)
                except Exception as e:
                    logger.debug(f"转换筛选值失败: {e}")
                    return 0

            # 按优先级逐一尝试各数据源
            used_source = None
            for src in enabled_sources:
                pipeline = _build_pipeline(src)
                industries = []
                async for doc in collection.aggregate(pipeline):
                    name = _safe_str(doc.get("industry"))
                    if not name:
                        continue
                    industries.append({
                        "value": name,
                        "label": name,
                        "count": _safe_int(doc.get("count", 0)),
                    })
                if industries:
                    used_source = src
                    logger.info(f"[get_industries] 从数据源 {src} 返回 {len(industries)} 个行业")
                    return {
                        "industries": industries,
                        "total": len(industries),
                        "source": used_source,
                    }
                logger.info(f"[get_industries] 数据源 {src} 无有效行业数据，尝试下一个")

            # 所有数据源均无行业数据
            logger.warning("[get_industries] 所有数据源均无有效行业数据")
            return {"industries": [], "total": 0, "source": "none"}

        except Exception as e:
            logger.error(f"[get_industries] 获取行业列表失败: {e}", exc_info=True)
            raise


# 全局服务实例
_enhanced_screening_service: Optional[EnhancedScreeningService] = None


def get_enhanced_screening_service() -> EnhancedScreeningService:
    """获取增强筛选服务实例"""
    global _enhanced_screening_service
    if _enhanced_screening_service is None:
        _enhanced_screening_service = EnhancedScreeningService()
    return _enhanced_screening_service
