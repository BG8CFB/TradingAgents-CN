"""按统一时间和用户范围读取模型调用记录，在 MongoDB 内聚合用量。"""
# data-access-exempt: 应用层集合（用量统计）

import logging
from datetime import UTC, date, datetime, timedelta

from app.core.database import get_mongo_db
from app.models.config import UsageRecord, UsageStatistics
from app.utils.time_utils import now_utc

logger = logging.getLogger(__name__)

_METRICS = {
    "requests": 1,
    "input_tokens": "$input_tokens",
    "output_tokens": "$output_tokens",
    "cache_read_tokens": "$cache_read_input_tokens",
    "cache_creation_tokens": "$cache_creation_input_tokens",
    "cost": "$cost",  # 旧接口保留总额；对外展示按 cost_by_currency 取值。
}
_SHANGHAI_DAY = {"$dateToString": {"date": "$_at", "format": "%Y-%m-%d", "timezone": "Asia/Shanghai"}}
_PROVIDER = {"$ifNull": ["$provider", "unknown"]}


def usage_time_utc(value: datetime) -> datetime:
    """将账目时间换算成 UTC。旧 ISO 和 BSON 无时区值均以 UTC 解释。"""
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _record_stages(*, user_id, provider=None, model_name=None, task_id=None, start_date=None, end_date=None):
    """共用范围过滤。先走原字段索引缩小范围，再用精确 UTC 时刻匹配闭区间。"""
    query = {k: v for k, v in (("provider", provider), ("model_name", model_name), ("task_id", task_id)) if v}
    if user_id is not None:
        if not user_id.strip():
            raise PermissionError("缺少用量查询用户")
        query["user_id"] = user_id

    # BSON 可按 UTC 直接预筛。带偏移的 ISO 字符串可能跨日，预筛多取相邻两天。
    bounds = {op: usage_time_utc(value) for op, value in (("$gte", start_date), ("$lte", end_date)) if value}
    iso_days = {}
    if "$gte" in bounds and bounds["$gte"].date() > date.min:
        iso_days["$gte"] = (bounds["$gte"].date() - timedelta(days=1)).isoformat()
    if "$lte" in bounds and bounds["$lte"].date() < date.max - timedelta(days=1):
        iso_days["$lt"] = (bounds["$lte"].date() + timedelta(days=2)).isoformat()
    if iso_days:
        query["$or"] = [{"timestamp": bounds}, {"timestamp": iso_days}]

    # Mongo Date 精度为毫秒。ISO 记录器额外的三位必须保留，否则会跨入相邻窗口。
    tail = {"$regexFind": {"input": {"$toString": "$timestamp"}, "regex": r"\.\d{3}(\d{1,3})"}}
    micros = {"$ifNull": [{"$first": "$_tail.captures"}, ""]}
    normalized = {
        "$concat": [
            {"$dateToString": {"date": "$_at", "format": "%Y-%m-%dT%H:%M:%S.%L"}},
            {"$substrBytes": [{"$concat": [micros, "000"]}, 0, 3]},
            "+00:00",
        ]
    }
    stages = [
        {"$match": query},
        {"$set": {"_at": {"$toDate": "$timestamp"}, "_tail": tail}},
        {"$set": {"timestamp": normalized}},
    ]
    if bounds:
        exact = {op: value.isoformat(timespec="microseconds") for op, value in bounds.items()}
        stages.append({"$match": {"timestamp": exact}})
    return stages


def _window(days, user_id, end_date=None, **filters):
    end = usage_time_utc(end_date) if end_date else now_utc()
    start = end - min(timedelta(days=days), end - datetime.min.replace(tzinfo=UTC))
    return _record_stages(user_id=user_id, start_date=start, end_date=end, **filters)


def _group(key, *, recent_tasks=False, rank=False):
    """先按币种分组，再按维度合并。任务数限制作用于完整任务，不能截掉其部分币种。"""
    first = {
        "_id": {"key": key, "currency": {"$ifNull": ["$currency", "CNY"]}},
        **{name: {"$sum": field} for name, field in _METRICS.items()},
    }
    merged = {
        "_id": "$_id.key",
        **{name: {"$sum": f"${name}"} for name in _METRICS},
        "cost_by_currency": {"$push": {"k": "$_id.currency", "v": "$cost"}},
    }
    if key is None:
        # 部分旧供应商只记未缓存输入。逐笔检查，避免被同组正常记录抵消，不倒推历史值。
        read = {"$ifNull": ["$cache_read_input_tokens", 0]}
        write = {"$ifNull": ["$cache_creation_input_tokens", 0]}
        invalid = {
            "$or": [
                {"$lt": [read, 0]},
                {"$lt": [write, 0]},
                {"$gt": [{"$add": [read, write]}, {"$ifNull": ["$input_tokens", 0]}]},
            ]
        }
        first["inconsistent"] = {"$sum": {"$cond": [invalid, 1, 0]}}
        merged["inconsistent"] = {"$sum": "$inconsistent"}
    stages = []
    if recent_tasks:
        stages.append({"$match": {"task_id": {"$nin": ["", None]}}})
        first["last_timestamp"] = {"$max": "$timestamp"}
        merged["last_timestamp"] = {"$max": "$last_timestamp"}
    stages.extend(
        [
            {"$group": first},
            {"$group": merged},
            {"$set": {"cost_by_currency": {"$arrayToObject": "$cost_by_currency"}}},
        ]
    )
    if recent_tasks:
        stages.extend([{"$sort": {"last_timestamp": -1, "_id": 1}}, {"$limit": 200}])
    elif rank:
        stages.append({"$sort": {"input_tokens": -1, "_id": 1}})
    return stages


async def _aggregate(collection, stages, groups):
    """各维度共用同一批匹配记录；查询异常由调用方报告。"""
    pipeline = [*stages, {"$facet": {"totals": _group(None), **groups}}]
    (facet,) = await collection.aggregate(pipeline).to_list(length=1)
    totals = (facet.pop("totals") or [{}])[0]
    totals.pop("_id", None)
    return totals, facet


class UsageStatisticsService:
    """使用统计服务"""

    def __init__(self):
        # 使用 tradingagents 的集合名称
        self.collection_name = "token_usage"

    async def add_usage_record(self, record: UsageRecord) -> bool:
        """添加使用记录"""
        try:
            db = get_mongo_db()
            collection = db[self.collection_name]

            record_dict = record.model_dump(exclude={"id"})
            await collection.insert_one(record_dict)

            logger.info(f"✅ 添加使用记录成功: {record.provider}/{record.model_name}")
            return True
        except Exception as e:
            logger.error(f"❌ 添加使用记录失败: {e}", exc_info=True)
            return False

    async def get_usage_records(
        self,
        provider: str | None = None,
        model_name: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        limit: int = 100,
        user_id: str | None = None,
        task_id: str | None = None,
    ) -> list[UsageRecord]:
        """返回范围内最近的调用，user_id=None 仅供管理员或内部统计使用。"""
        stages = _record_stages(
            user_id=user_id,
            provider=provider,
            model_name=model_name,
            start_date=start_date,
            end_date=end_date,
            task_id=task_id,
        )
        stages.extend([{"$sort": {"timestamp": -1, "_id": -1}}, {"$limit": limit}])
        cursor = get_mongo_db()[self.collection_name].aggregate(stages)
        records = []
        async for doc in cursor:
            doc["id"] = str(doc.pop("_id"))
            # 旧档把可选属性显式存为 null 时沿用 UsageRecord 的字段缺省值。
            records.append(UsageRecord(**{key: value for key, value in doc.items() if value is not None}))
        return records

    async def get_usage_statistics(
        self,
        days: int = 7,
        provider: str | None = None,
        model_name: str | None = None,
        *,
        user_id: str | None = None,
        end_date: datetime | None = None,
    ) -> UsageStatistics:
        """统计结束时刻前 days 个完整 24 小时，按上海自然日展示跨日结果。"""
        stages = _window(days, user_id, end_date, provider=provider, model_name=model_name)
        model_key = {"$concat": [_PROVIDER, "/", {"$ifNull": ["$model_name", "unknown"]}]}
        agent = {"$ifNull": ["$agent_key", ""]}
        totals, groups = await _aggregate(
            get_mongo_db()[self.collection_name],
            stages,
            {
                "by_provider": _group(_PROVIDER),
                "by_model": _group(model_key),
                "by_date": _group(_SHANGHAI_DAY),
                "by_task": _group("$task_id", recent_tasks=True),
                "by_agent": _group({"$cond": [{"$eq": [agent, ""]}, "(unattributed)", agent]}),
            },
        )
        return UsageStatistics(
            **{f"total_{name}": totals.get(name, 0) for name in _METRICS},
            cost_by_currency=totals.get("cost_by_currency", {}),
            total_cache_inconsistent_requests=totals.get("inconsistent", 0),
            **{name: {row.pop("_id"): row for row in rows} for name, rows in groups.items()},
        )

    async def get_task_usage(self, task_id: str, *, user_id: str | None = None) -> dict:
        """普通用户须拥有任务。保留该任务未记用户的旧账，排除明确属于其他参与者的记录。"""
        db = get_mongo_db()
        task = await db.analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
        owner = str((task or {}).get("user_id") or "")
        query = {"task_id": task_id}
        if user_id is not None:
            if not user_id.strip() or owner != user_id:
                raise PermissionError("无权访问该任务的用量数据")
            query["user_id"] = {"$in": [user_id, "", None]}
        totals, groups = await _aggregate(
            db[self.collection_name],
            [{"$match": query}],
            {
                "by_agent": _group("$agent_key", rank=True),
                "by_phase": _group("$phase", rank=True),
            },
        )
        totals.pop("inconsistent", None)
        for group, field in (("by_agent", "agent_key"), ("by_phase", "phase")):
            for row in groups[group]:
                row[field] = row.pop("_id", "")
        return {"task_id": task_id, "owner_user_id": owner, "totals": totals, **groups}

    async def _cost_by(self, key, days, user_id):
        """兼容旧费用接口的扁平数值结构，仅计算请求的单个维度。"""
        stages = _window(days, user_id)
        stages.append({"$group": {"_id": key, "cost": {"$sum": "$cost"}}})
        cursor = get_mongo_db()[self.collection_name].aggregate(stages)
        return {row["_id"]: row["cost"] async for row in cursor}

    async def get_cost_by_provider(self, days: int = 7, *, user_id: str | None = None) -> dict[str, float]:
        """按供应商返回兼容旧接口的成本总额。"""
        return await self._cost_by(_PROVIDER, days, user_id)

    async def get_daily_cost(self, days: int = 7, *, user_id: str | None = None) -> dict[str, float]:
        """按上海自然日返回兼容旧接口的成本总额。"""
        return await self._cost_by(_SHANGHAI_DAY, days, user_id)

    async def delete_old_records(self, days: int = 90) -> int:
        """按 UTC 截止时刻清理已过保留期的用量，未知时间保留，写入异常交给调用方。"""
        if not 30 <= days <= 365:
            raise ValueError("用量保留天数须在 30 至 365 之间")
        cutoff = now_utc() - timedelta(days=days)
        # 只识别记录器的完整时间戳。MongoDB 日期精确到毫秒，边界同毫秒的记录下次再清。
        iso = r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?$"
        timestamp = {"$convert": {"input": "$timestamp", "to": "date", "onError": cutoff, "onNull": cutoff}}
        result = await get_mongo_db()[self.collection_name].delete_many(
            {
                "$or": [{"timestamp": {"$type": "date"}}, {"timestamp": {"$regex": iso}}],
                "$expr": {"$lt": [timestamp, cutoff]},
            }
        )
        logger.info("清理过期用量记录 %d 条", result.deleted_count)
        return result.deleted_count


# 创建全局实例
usage_statistics_service = UsageStatisticsService()
