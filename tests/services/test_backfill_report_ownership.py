"""回填脚本 scripts/backfill_report_ownership.py 的行为（真实 Mongo I/O）。

契约：默认演练（只统计不写库）；execute 才写；只补「任务有归属」的无主报告；
任务缺失 / 任务无主 / 已有归属的报告不动。
"""
import importlib.util
import sys
import uuid
from pathlib import Path

import pytest
from bson import ObjectId

pytestmark = pytest.mark.requires_db


def _load_backfill_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "backfill_report_ownership.py"
    spec = importlib.util.spec_from_file_location("backfill_report_ownership", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("backfill_report_ownership", module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def backfill_env(real_mongo_db):
    db = real_mongo_db
    suffix = uuid.uuid4().hex[:8]

    # 任务有归属 → 可回填
    await db.analysis_tasks.insert_one({"task_id": f"t-bf-ok-{suffix}", "user_id": "u-bf-1"})
    r_ok = await db.analysis_reports.insert_one({
        "task_id": f"t-bf-ok-{suffix}", "analysis_id": f"aid-ok-{suffix}",
        "reports": {}, "stock_symbol": "000001",
    })
    # 任务缺失 → 不动
    r_no_task = await db.analysis_reports.insert_one({
        "task_id": f"t-bf-missing-{suffix}", "analysis_id": f"aid-missing-{suffix}",
        "reports": {}, "stock_symbol": "000002",
    })
    # 任务本身无主 → 不动
    await db.analysis_tasks.insert_one({"task_id": f"t-bf-noowner-{suffix}", "user_id": None})
    r_no_owner = await db.analysis_reports.insert_one({
        "task_id": f"t-bf-noowner-{suffix}", "analysis_id": f"aid-noowner-{suffix}",
        "reports": {}, "stock_symbol": "000003",
    })
    # 已有归属 → 不动
    r_owned = await db.analysis_reports.insert_one({
        "task_id": f"t-bf-owned-{suffix}", "analysis_id": f"aid-owned-{suffix}",
        "user_id": "u-existing", "reports": {}, "stock_symbol": "000004",
    })
    # 任务的 user_id 是 ObjectId（旧队列路径落库形态）、报告 user_id 为空串：
    # 按无主回填，且写成字符串（报告接口按 str(user["id"]) 等值匹配）
    oid_owner = ObjectId()
    await db.analysis_tasks.insert_one({"task_id": f"t-bf-oid-{suffix}", "user_id": oid_owner})
    r_oid = await db.analysis_reports.insert_one({
        "task_id": f"t-bf-oid-{suffix}", "analysis_id": f"aid-oid-{suffix}",
        "user_id": "", "reports": {}, "stock_symbol": "000005",
    })
    # _id 是字符串（不是 ObjectId）的存量报告，任务有归属 → 照样可回填
    await db.analysis_tasks.insert_one({"task_id": f"t-bf-strid-{suffix}", "user_id": "u-bf-strid"})
    await db.analysis_reports.insert_one({
        "_id": f"legacy-report-{suffix}",
        "task_id": f"t-bf-strid-{suffix}", "analysis_id": f"aid-strid-{suffix}",
        "reports": {}, "stock_symbol": "000006",
    })

    yield {
        "db": db,
        "suffix": suffix,
        "r_ok": str(r_ok.inserted_id),
        "r_no_task": str(r_no_task.inserted_id),
        "r_no_owner": str(r_no_owner.inserted_id),
        "r_owned": str(r_owned.inserted_id),
        "r_oid": str(r_oid.inserted_id),
        "oid_owner": str(oid_owner),
        "legacy_id": f"legacy-report-{suffix}",
    }

    await db.analysis_reports.delete_many({"analysis_id": {"$regex": f"-{suffix}$"}})
    await db.analysis_tasks.delete_many({"task_id": {"$regex": f"-{suffix}$"}})


async def _get_doc(db, report_id: str) -> dict:
    return await db.analysis_reports.find_one({"_id": ObjectId(report_id)})


async def test_collect_targets_classifies(backfill_env):
    module = _load_backfill_module()
    targets = await module.collect_targets(backfill_env["db"])

    updatable_ids = {item["report_id"] for item in targets["updatable"]}
    assert backfill_env["r_ok"] in updatable_ids
    assert backfill_env["r_oid"] in updatable_ids, "user_id 为空串的报告按无主处理"
    oid_item = next(i for i in targets["updatable"] if i["report_id"] == backfill_env["r_oid"])
    assert oid_item["user_id"] == backfill_env["oid_owner"]
    assert isinstance(oid_item["user_id"], str)
    assert backfill_env["r_owned"] not in updatable_ids, "已有归属的报告不能进回填清单"
    assert backfill_env["r_no_owner"] not in updatable_ids

    no_task_ids = {item["report_id"] for item in targets["no_task"]}
    assert backfill_env["r_no_task"] in no_task_ids

    no_owner_ids = {item["report_id"] for item in targets["no_owner"]}
    assert backfill_env["r_no_owner"] in no_owner_ids


async def test_apply_backfill_fills_owner_only_for_targets(backfill_env):
    db = backfill_env["db"]
    module = _load_backfill_module()
    targets = await module.collect_targets(db)

    updated = await module.apply_backfill(
        db, [t for t in targets["updatable"] if t["report_id"] == backfill_env["r_ok"]]
    )
    assert updated == 1

    ok_doc = await _get_doc(db, backfill_env["r_ok"])
    assert ok_doc["user_id"] == "u-bf-1"

    # 其余报告不受影响
    assert "user_id" not in await _get_doc(db, backfill_env["r_no_task"])
    assert (await _get_doc(db, backfill_env["r_owned"]))["user_id"] == "u-existing"


async def test_run_backfill_dry_run_does_not_write(backfill_env, caplog):
    """演练模式：只统计打印，不写库。"""
    db = backfill_env["db"]
    module = _load_backfill_module()

    with caplog.at_level("INFO", logger="scripts.backfill_report_ownership"):
        rc = await module.run_backfill(db, execute=False)
    assert rc == 0
    assert "演练模式" in caplog.text
    assert "回填扫描完成" in caplog.text

    assert "user_id" not in await _get_doc(db, backfill_env["r_ok"]), "演练模式不得写库"


async def test_run_backfill_execute_writes(backfill_env, caplog):
    db = backfill_env["db"]
    module = _load_backfill_module()

    with caplog.at_level("INFO", logger="scripts.backfill_report_ownership"):
        rc = await module.run_backfill(db, execute=True)
    assert rc == 0
    assert "回填执行完成" in caplog.text

    assert (await _get_doc(db, backfill_env["r_ok"]))["user_id"] == "u-bf-1"
    # 任务的 user_id 是 ObjectId：回填写成字符串
    oid_doc = await _get_doc(db, backfill_env["r_oid"])
    assert oid_doc["user_id"] == backfill_env["oid_owner"]
    assert isinstance(oid_doc["user_id"], str)
    assert "user_id" not in await _get_doc(db, backfill_env["r_no_owner"]), "任务无主的报告不被回填"
    assert (await _get_doc(db, backfill_env["r_owned"]))["user_id"] == "u-existing"


async def test_run_backfill_handles_report_whose_id_is_not_an_object_id(backfill_env, caplog):
    """_id 是字符串的存量报告：照样回填，整批不因这一条中断。

    回填按 _id 原值定位文档。按字符串解析成 ObjectId 的写法会在这一条上抛
    InvalidId，中断整批且没有失败清单。
    """
    db = backfill_env["db"]
    module = _load_backfill_module()

    with caplog.at_level("INFO", logger="scripts.backfill_report_ownership"):
        rc = await module.run_backfill(db, execute=True)
    assert rc == 0

    legacy = await db.analysis_reports.find_one({"_id": backfill_env["legacy_id"]})
    assert legacy["user_id"] == "u-bf-strid"
    assert (await _get_doc(db, backfill_env["r_ok"]))["user_id"] == "u-bf-1"


async def test_apply_backfill_continues_after_a_failing_target(backfill_env, caplog):
    """单条写入失败：记 ERROR 并继续，其余条目照常回填，返回值只数成功的。"""
    db = backfill_env["db"]
    module = _load_backfill_module()
    targets = await module.collect_targets(db)
    good = [t for t in targets["updatable"] if t["report_id"] == backfill_env["r_ok"]]
    assert len(good) == 1
    # BSON 编码不了的 _id：写入在客户端就失败，是真实的失败路径
    bad = [{"report_id": "unencodable", "doc_id": object(), "task_id": "t-x", "user_id": "u-x"}]

    with caplog.at_level("ERROR", logger="scripts.backfill_report_ownership"):
        updated = await module.apply_backfill(db, bad + good)

    assert updated == 1
    assert (await _get_doc(db, backfill_env["r_ok"]))["user_id"] == "u-bf-1"
    assert "回填写入失败" in caplog.text and "unencodable" in caplog.text
