"""system_configs 保存的后置条件（真实 MongoDB）。

保存有两条路径：副本集上走事务，单机 MongoDB 走无事务的回退路径（本机开发
环境与 CI 即此路径）。两条路径都必须满足：

- 不带版本号的保存：保存后恰好有一份该配置的活跃文档（回读拿得到）；
- 带版本号的保存：读取后已被别的保存顶掉时拒绝，且失败方插入的文档被撤回，
  库里不留第二份活跃文档；
- 并发保存（带版本号 / 不带版本号）结束后，库里恰好一份活跃文档。
"""
import asyncio

import pytest

from app.models.config import SystemConfig
from app.services.config.system_service import ConfigVersionConflictError, SystemService

pytestmark = pytest.mark.requires_db

NAME = "cfg-save-postcondition"


def _config() -> SystemConfig:
    return SystemConfig(config_name=NAME, config_type="system")


@pytest.fixture
async def svc(real_mongo_db):
    await real_mongo_db.system_configs.delete_many({"config_name": NAME})
    yield SystemService()
    await real_mongo_db.system_configs.delete_many({"config_name": NAME})


async def test_plain_save_keeps_exactly_one_active_document(real_mongo_db, svc):
    """连续两次不带版本号的保存：每次之后活跃文档都恰好一份，旧的那份被停用。"""
    coll = real_mongo_db.system_configs

    assert await svc.save_system_config(_config())
    assert await coll.count_documents({"config_name": NAME, "is_active": True}) == 1

    assert await svc.save_system_config(_config())
    assert await coll.count_documents({"config_name": NAME, "is_active": True}) == 1
    assert await coll.count_documents({"config_name": NAME}) == 2


async def test_stale_version_save_is_rejected_and_loser_withdrawn(real_mongo_db, svc):
    """两个保存基于同一版本：后到的被拒，它插入的文档被撤回，只剩先到的那份活跃。"""
    coll = real_mongo_db.system_configs

    assert await svc.save_system_config(_config())
    read_version = (await coll.find_one({"config_name": NAME, "is_active": True}))["version"]

    # 路由层的做法：保存的就是读取到的那份配置对象（版本号 = 读取时的版本）
    winner_cfg = _config()
    winner_cfg.version = read_version
    loser_cfg = _config()
    loser_cfg.version = read_version

    assert await svc.save_system_config(winner_cfg, expected_version=read_version)
    winner = await coll.find_one({"config_name": NAME, "is_active": True})
    assert winner is not None and winner["version"] == read_version + 1

    with pytest.raises(ConfigVersionConflictError):
        await svc.save_system_config(loser_cfg, expected_version=read_version)

    assert await coll.count_documents({"config_name": NAME, "is_active": True}) == 1
    assert await coll.count_documents({"config_name": NAME}) == 2


async def test_save_based_on_newest_version_supersedes_it(real_mongo_db, svc):
    """读到另一保存刚写入的新版本、基于它再保存：正常生效，库里只有这一份活跃。"""
    coll = real_mongo_db.system_configs

    assert await svc.save_system_config(_config())
    # 路由层的做法：保存的就是读取到的那份配置对象（版本号 = 读取时的版本）
    read_version = (await coll.find_one({"config_name": NAME, "is_active": True}))["version"]
    second_cfg = _config()
    second_cfg.version = read_version
    assert await svc.save_system_config(second_cfg, expected_version=read_version)

    active = await coll.find({"config_name": NAME, "is_active": True}).to_list(None)
    assert [d["version"] for d in active] == [read_version + 1]


async def test_concurrent_versioned_saves_leave_exactly_one_active(real_mongo_db, svc):
    """8 个保存基于同一版本并发提交：恰好一个成功，其余被拒，库里恰好一份活跃文档。"""
    coll = real_mongo_db.system_configs

    assert await svc.save_system_config(_config())
    base_version = (await coll.find_one({"config_name": NAME, "is_active": True}))["version"]

    async def attempt():
        cfg = _config()
        cfg.version = base_version
        try:
            await svc.save_system_config(cfg, expected_version=base_version)
            return True
        except ConfigVersionConflictError:
            return False

    outcomes = await asyncio.gather(*(attempt() for _ in range(8)))

    assert outcomes.count(True) == 1
    assert await coll.count_documents({"config_name": NAME, "is_active": True}) == 1


async def test_concurrent_plain_saves_keep_exactly_one_active(real_mongo_db, svc):
    """8 个不带版本号的保存并发提交（最后写入胜出）：全部成功，库里恰好一份活跃文档。

    单机版 MongoDB 没有事务，保存分「插入新文档 → 停用旧文档」几步；并发保存
    在这几步之间交错时，最坏结果是零份活跃配置（读者随后会新建默认配置，把
    数据源密钥等真实配置顶掉）。
    """
    coll = real_mongo_db.system_configs

    assert await svc.save_system_config(_config())
    outcomes = await asyncio.gather(*(svc.save_system_config(_config()) for _ in range(8)))

    assert all(outcomes)
    assert await coll.count_documents({"config_name": NAME, "is_active": True}) == 1

async def test_first_settings_read_does_not_register_sample_models(threaded_mongo_db):
    """读取设置首次建立默认值，不应改变本机分析角色的路由。"""
    from app.llm.providers import _load_all_sync, resolve_provider
    from app.utils.api_key_utils import is_placeholder_api_key

    service = SystemService()
    assert await threaded_mongo_db.system_configs.count_documents({}) == 0
    settings = await service.get_system_settings()
    assert settings["app_timezone"] == "Asia/Shanghai"
    assert not any(k.startswith("ta_") for k in settings)
    assert {"enable_cache", "cache_ttl"}.isdisjoint(settings)
    config = await service.get_system_config()
    assert config.default_llm is None
    assert not config.llm_configs
    assert config.default_data_source == "AKShare"
    assert all(not is_placeholder_api_key(item.api_key) for item in config.data_source_configs)
    configs, defaults, _ = _load_all_sync()
    assert not configs
    for role in ("analyst", "debate"):
        assert resolve_provider(configs, role, defaults) is None
