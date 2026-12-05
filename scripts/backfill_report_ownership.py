"""一次性回填：为缺失 user_id 的存量分析报告补归属。

背景：报告接口（列表/详情/删除/下载）按 user_id 做归属过滤后，历史遗留的
无主报告对普通用户默认拒绝（管理员仍可见）。本脚本按 task_id 从
analysis_tasks 复制 user_id，让报告回到发起者名下。

不改动的情况（打印清单，需维护者人工决定）：
- 报告没有 task_id（无法定位任务）
- 对应任务缺失，或任务本身无 user_id

用法（宿主机 conda 环境，需 MongoDB 可达）：
    conda activate tradingagents
    python scripts/backfill_report_ownership.py            # 演练：只统计与打印，不写库
    python scripts/backfill_report_ownership.py --execute  # 实际回填
"""
import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# 宿主机维护脚本按开发语义运行：否则 .env 的 DEBUG=false 会触发生产环境
# ALLOWED_HOSTS 通配符校验直接拒绝导入（该校验针对 Web 服务，与回填无关）
os.environ.setdefault("DEBUG", "true")

logger = logging.getLogger("scripts.backfill_report_ownership")

# 演练模式下打印的样本条数上限（避免刷屏）
_SAMPLE_LIMIT = 20


async def collect_targets(db) -> Dict[str, List[Dict[str, Any]]]:
    """扫描无主报告并按 task_id 关联任务归属。

    Returns:
        {"updatable": [{"report_id", "doc_id", "task_id", "user_id"}...],
         "no_task": [{"report_id", "task_id"}...],
         "no_owner": [{"report_id", "task_id"}...]}

        report_id 是 ``_id`` 的字符串形态，只用于打印；doc_id 是 ``_id`` 原值，
        回填按它定位文档，不做字符串解析——``_id`` 不是 ObjectId 的存量报告也能
        回填，也不会因为某一条解析失败中断整批。
    """
    updatable: List[Dict[str, Any]] = []
    no_task: List[Dict[str, Any]] = []
    no_owner: List[Dict[str, Any]] = []

    # 无主：没有 user_id 字段、为空、或为空串
    cursor = db.analysis_reports.find(
        {"$or": [{"user_id": {"$exists": False}}, {"user_id": None}, {"user_id": ""}]},
        {"task_id": 1},
    )
    async for doc in cursor:
        report_id = str(doc["_id"])
        task_id = doc.get("task_id")
        if not task_id:
            no_task.append({"report_id": report_id, "task_id": None})
            continue
        task_doc = await db.analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
        if not task_doc:
            no_task.append({"report_id": report_id, "task_id": task_id})
            continue
        owner = task_doc.get("user_id")
        if not owner:
            no_owner.append({"report_id": report_id, "task_id": task_id})
            continue
        # 任务的 user_id 可能是 ObjectId（旧队列路径落库的形态）；报告接口按
        # str(user["id"]) 等值匹配，这里统一写成字符串，回填后报告才回到发起者名下
        updatable.append({
            "report_id": report_id, "doc_id": doc["_id"],
            "task_id": task_id, "user_id": str(owner),
        })

    return {"updatable": updatable, "no_task": no_task, "no_owner": no_owner}


async def apply_backfill(db, targets: List[Dict[str, Any]]) -> int:
    """按收集结果写入归属；返回实际更新条数。

    单条写入失败只记 ERROR 并继续处理其余条目，不留「改了一半、也没有失败清单」
    的局面；失败条目在日志里，修正原因后重跑即可（已回填的不会再进清单）。
    """
    updated = 0
    for item in targets:
        try:
            result = await db.analysis_reports.update_one(
                {"_id": item["doc_id"]},
                {"$set": {"user_id": item["user_id"]}},
            )
        except Exception as e:
            logger.error(
                "回填写入失败，跳过该条: report=%s task=%s: %s",
                item["report_id"], item.get("task_id"), e, exc_info=True,
            )
            continue
        if result.modified_count:
            updated += 1
        else:
            logger.warning("回填未生效（报告已不存在或归属已是该值）: report=%s", item["report_id"])
    return updated


async def run_backfill(db, execute: bool = False) -> int:
    """回填主流程（不含连接管理）：扫描 → 打印 → （execute 时）写库。"""
    targets = await collect_targets(db)

    updatable = targets["updatable"]
    logger.info(
        "回填扫描完成：可回填 %d 条；无法定位任务 %d 条；任务无归属 %d 条",
        len(updatable), len(targets["no_task"]), len(targets["no_owner"]),
    )
    for item in updatable[:_SAMPLE_LIMIT]:
        logger.info("  可回填: report=%s task=%s -> user=%s", item["report_id"], item["task_id"], item["user_id"])
    for item in targets["no_task"][:_SAMPLE_LIMIT]:
        logger.info("  无法定位任务: report=%s task=%s", item["report_id"], item["task_id"])
    for item in targets["no_owner"][:_SAMPLE_LIMIT]:
        logger.info("  任务无归属: report=%s task=%s", item["report_id"], item["task_id"])

    if not execute:
        logger.info("演练模式：未写库。确认无误后加 --execute 执行回填。")
        return 0

    updated = await apply_backfill(db, updatable)
    logger.info("回填执行完成：更新 %d / %d 条", updated, len(updatable))
    return 0 if updated == len(updatable) else 1


async def main(execute: bool = False) -> int:
    from app.core.logging_config import setup_logging

    setup_logging("INFO")

    from app.core.database import close_database, get_mongo_db, init_database

    await init_database()
    try:
        return await run_backfill(get_mongo_db(), execute=execute)
    finally:
        await close_database()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="实际写库（默认演练模式，只统计）")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(execute=args.execute)))
