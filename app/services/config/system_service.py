"""
系统配置与导入导出管理服务
"""
# data-access-exempt: 系统配置导入导出（system_configs 应用层集合）

import asyncio
import logging
import weakref
from typing import List, Optional, Dict, Any


from app.core.database import get_mongo_db
from app.models.config import (
    SystemConfig, LLMConfig, DataSourceConfig, DatabaseConfig,
    ModelProvider, DataSourceType, DatabaseType
)
from app.constants.llm_defaults import (
    DEFAULT_TEMPERATURE,
    DEFAULT_LLM_FIELD_FALLBACKS,
)
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

EXPORT_VERSION = "2.0"


class ConfigVersionConflictError(RuntimeError):
    """system_configs 活跃版本已前进：调用方持有的快照过期，应刷新后重试。

    乐观锁信号：save_system_config(expected_version=...) 在「认领读取时的那一版
    活跃文档」一步比对版本，认领落空且库中确有活跃配置时抛出，本次不写入，
    防止并发保存互相回滚（例如后到的保存把先到刚存的新密钥覆盖回旧值）。
    """

# 系统配置保存的进程内串行锁，按事件循环各一把：asyncio.Lock 不能跨循环等待，
# 而测试里每个用例各开一个新循环
_save_locks: "weakref.WeakKeyDictionary[Any, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _save_lock() -> asyncio.Lock:
    """取当前事件循环的系统配置保存锁。

    单机版 MongoDB 没有事务，「插入新文档 → 停用旧文档」分几步完成；同一进程内
    并发的保存在这几步之间交错，会出现零份或两份活跃配置。保存流程在本锁上排队，
    跨进程的并发由版本认领、按版本封顶的收尾和「至少保留一份活跃配置」的后置
    条件兜底。
    """
    loop = asyncio.get_running_loop()
    lock = _save_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _save_locks[loop] = lock
    return lock

SENSITIVE_KEY_PATTERS = ("key", "secret", "password", "token", "client_secret")

# 需要导出的独立 MongoDB 配置集合
EXPORTABLE_COLLECTIONS = [
    "llm_providers",
    "model_catalog",
    "market_categories",
    "datasource_groupings",
    "platform_configs",
]

# Agent 配置阶段清单（值为旧 YAML 文件名，仅作历史标识；读写已切 agent_specs 集合）
AGENT_PHASE_FILES = {
    1: "phase1_agents_config.yaml",
    2: "phase2_agents_config.yaml",
    3: "phase3_agents_config.yaml",
}


class SystemService:
    """系统配置管理与导入导出"""

    def __init__(self, db_manager=None):
        # db 字段保留仅为属性兼容；连接获取见 _get_db（不再缓存）
        self.db = None
        self.db_manager = db_manager

    async def _get_db(self):
        """获取数据库连接。

        不缓存 self.db：进程内 motor client 会被重置（测试 fixture 的
        real_mongo_db/sim_db 切换、事件循环更替），缓存旧引用会拿到
        "Event loop is closed" 的死连接并让 get_system_config 永远回落
        默认值。每次现取 get_mongo_db()（其内部本身有单例）。
        """
        if self.db_manager and self.db_manager.mongo_db is not None:
            return self.db_manager.mongo_db
        return get_mongo_db()

    # ==================== 系统配置管理 ====================

    async def get_system_config(self) -> Optional[SystemConfig]:
        """获取系统配置 - 优先从数据库获取最新数据"""
        try:
            # 直接从数据库获取最新配置，避免缓存问题
            db = await self._get_db()
            config_collection = db.system_configs

            config_data = await config_collection.find_one(
                {"is_active": True},
                sort=[("version", -1)]
            )

            if config_data:
                logger.info(f"📊 从数据库获取配置，版本: {config_data.get('version', 0)}, LLM配置数量: {len(config_data.get('llm_configs', []))}")
                # 补充必填字段默认值，防止旧版本文档缺失导致 ValidationError
                config_data.setdefault('config_name', config_data.get('config_name', 'bridged'))
                config_data.setdefault('config_type', config_data.get('config_type', 'system'))
                return SystemConfig(**config_data)

            # 如果没有配置，创建默认配置
            logger.warning("⚠️ 数据库中没有配置，创建默认配置")
            return await self._create_default_config()

        except Exception as e:
            logger.error(f"❌ 从数据库获取配置失败: {e}", exc_info=True)
            return None

    async def _create_default_config(self) -> SystemConfig:
        """创建默认系统配置"""
        default_config = SystemConfig(
            config_name="默认配置",
            config_type="system",
            llm_configs=[
                LLMConfig(
                    provider=ModelProvider.OPENAI,
                    model_name="gpt-3.5-turbo",
                    api_key="your-openai-api-key",
                    api_base="https://api.openai.com/v1",
                    enabled=False,
                    description="OpenAI GPT-3.5 Turbo模型"
                ),
                LLMConfig(
                    provider=ModelProvider.ZHIPU,
                    model_name="glm-4",
                    api_key="your-zhipu-api-key",
                    api_base="https://open.bigmodel.cn/api/paas/v4",
                    enabled=True,
                    description="智谱AI GLM-4模型（推荐）"
                ),
                LLMConfig(
                    provider=ModelProvider.QWEN,
                    model_name="qwen-turbo",
                    api_key="your-qwen-api-key",
                    api_base="https://dashscope.aliyuncs.com/compatible-mode/v1",
                    enabled=False,
                    description="阿里云通义千问模型"
                )
            ],
            default_llm="glm-4",
            data_source_configs=[
                DataSourceConfig(
                    name="AKShare",
                    type=DataSourceType.AKSHARE,
                    endpoint="https://akshare.akfamily.xyz",
                    timeout=30,
                    rate_limit=100,
                    enabled=True,
                    priority=1,
                    description="AKShare开源金融数据接口"
                ),
                DataSourceConfig(
                    name="Tushare",
                    type=DataSourceType.TUSHARE,
                    api_key="your-tushare-token",
                    endpoint="http://api.tushare.pro",
                    timeout=30,
                    rate_limit=200,
                    enabled=False,
                    priority=2,
                    description="Tushare专业金融数据接口"
                )
            ],
            default_data_source="AKShare",
            database_configs=[
                DatabaseConfig(
                    name="MongoDB主库",
                    type=DatabaseType.MONGODB,
                    host="localhost",
                    port=27017,
                    database="tradingagents",
                    enabled=True,
                    description="MongoDB主数据库"
                ),
                DatabaseConfig(
                    name="Redis缓存",
                    type=DatabaseType.REDIS,
                    host="localhost",
                    port=6379,
                    database="0",
                    enabled=True,
                    description="Redis缓存数据库"
                )
            ],
            system_settings={
                "max_concurrent_tasks": 3,
                "default_analysis_timeout": 300,
                "enable_cache": True,
                "cache_ttl": 3600,
                "log_level": "INFO",
                "enable_monitoring": True,
                # Worker/Queue intervals
                "worker_heartbeat_interval_seconds": 30,
                "queue_poll_interval_seconds": 1.0,
                "queue_cleanup_interval_seconds": 60.0,
                # TradingAgents runtime intervals (optional; DB-managed)
                "ta_hk_min_request_interval_seconds": 2.0,
                "ta_hk_timeout_seconds": 60,
                "ta_hk_max_retries": 3,
                "ta_hk_rate_limit_wait_seconds": 60,
                "ta_hk_cache_ttl_seconds": 86400,
                # 新增：TradingAgents 数据来源策略
                # 是否优先从 app 缓存(Mongo 集合 stock_basic_info / market_quotes) 读取
                "ta_use_app_cache": False,
                "ta_china_min_api_interval_seconds": 0.5,
                "ta_us_min_api_interval_seconds": 1.0,
                "ta_google_news_sleep_min_seconds": 2.0,
                "ta_google_news_sleep_max_seconds": 6.0,
                "app_timezone": "Asia/Shanghai"  # 默认时区，可通过运行时配置覆盖
            }
        )

        # 保存到数据库
        await self.save_system_config(default_config)
        return default_config

    async def save_system_config(
        self,
        config: SystemConfig,
        expected_version: Optional[int] = None,
    ) -> bool:
        """保存系统配置：写入 version+1 的新文档，并停用被它取代的旧文档。

        expected_version 提供时启用乐观锁：只认领「读取时的那一版」活跃文档；
        该版本已被别的保存顶掉时抛 ConfigVersionConflictError，调用方应刷新后重试，
        本次不写入。不提供时保持最后写入胜出。

        同一进程内的保存在此排队执行；跨进程的并发由版本认领、按版本封顶的收尾
        和「至少保留一份活跃配置」的后置条件兜底。除版本冲突外的失败返回 False。
        """
        async with _save_lock():
            return await self._save_system_config_serialized(config, expected_version)

    async def _save_system_config_serialized(
        self,
        config: SystemConfig,
        expected_version: Optional[int],
    ) -> bool:
        """save_system_config 的实现，调用方须已持有 _save_lock()。

        活跃文档的切换有两条路径：副本集上在一个事务里「认领旧文档 + 插入新文档」；
        单机版 MongoDB 没有事务，走「先插入新文档 → 认领 → 收尾」的回退路径，
        任何时刻库里至少有一份活跃文档——读者找不到活跃文档时会新建默认配置，
        所以不能先停用再插入。
        """
        try:
            logger.info(f"保存配置，LLM配置数量: {len(config.llm_configs)}")

            db = await self._get_db()
            config_collection = db.system_configs

            config.updated_at = now_tz()
            config.version += 1

            config_dict = config.model_dump(by_alias=True)
            if '_id' in config_dict:
                del config_dict['_id']
            config_dict['is_active'] = True

            async def _deactivate_with_guard(session=None, exclude_id=None) -> bool:
                """停用活跃文档；返回读取时的那一版是否已被别的保存顶掉。

                exclude_id 用来把某份文档排除在外（无事务路径先插入新文档再调本函数）。
                更新落空后，只有「库里既没有这个版本的文档、也没有别的活跃文档」
                才放行（首次保存）。判定一律不带 session：事务快照看不到并发事务
                刚提交的停用，只有读最新已提交状态才判得准。
                """
                guard: Dict[str, Any] = {"is_active": True}
                if expected_version is not None:
                    guard["version"] = expected_version
                if exclude_id is not None:
                    guard["_id"] = {"$ne": exclude_id}
                result = await config_collection.update_many(
                    guard, {"$set": {"is_active": False}}, session=session
                )
                if result.matched_count > 0 or expected_version is None:
                    return False
                version_doc = await config_collection.find_one(
                    {"version": expected_version}, {"_id": 1}
                )
                if version_doc is not None:
                    return True
                others: Dict[str, Any] = {"is_active": True}
                if exclude_id is not None:
                    others["_id"] = {"$ne": exclude_id}
                other_active = await config_collection.find_one(others, {"_id": 1})
                return other_active is not None

            def _version_conflict() -> ConfigVersionConflictError:
                return ConfigVersionConflictError(
                    f"配置版本冲突：读取时版本 {expected_version} 已被其他修改取代"
                )

            # 副本集：在一个事务里「认领旧文档 + 插入新文档」
            try:
                async with await db.client.start_session() as session:
                    async with session.start_transaction():
                        if await _deactivate_with_guard(session):
                            raise _version_conflict()
                        insert_result = await config_collection.insert_one(
                            config_dict, session=session
                        )
                logger.info(f"配置保存成功（事务模式），ID: {insert_result.inserted_id}")
                return True
            except ConfigVersionConflictError:
                raise
            except Exception as txn_err:
                # 无事务可用：先插入新文档（保证始终有一份活跃配置），再认领读取时的
                # 那一版（把它停用）；认领落空说明已被别的保存顶掉，撤回刚插入的文档
                logger.debug(f"事务不可用，使用 fallback: {txn_err}")
                new_id = (await config_collection.insert_one(config_dict)).inserted_id
                if await _deactivate_with_guard(exclude_id=new_id):
                    await config_collection.delete_one({"_id": new_id})
                    raise _version_conflict()
                # 收尾只停用不晚于读取版本的文档：更晚版本的文档来自基于本次保存结果
                # 的后续保存，由它们自己的认领步骤负责停用本次写入的文档
                stale: Dict[str, Any] = {"is_active": True, "_id": {"$ne": new_id}}
                if expected_version is not None:
                    stale["version"] = {"$lte": expected_version}
                await config_collection.update_many(stale, {"$set": {"is_active": False}})
                # 后置条件：库里始终至少一份活跃配置（读者找不到活跃文档会新建默认配置）
                if await config_collection.count_documents({"is_active": True}) == 0:
                    logger.warning(
                        "系统配置保存后库内无活跃文档，重新激活本次写入的文档（version=%s）",
                        config_dict.get("version"),
                    )
                    await config_collection.update_one(
                        {"_id": new_id}, {"$set": {"is_active": True}}
                    )
                logger.info(f"配置保存成功（fallback模式），ID: {new_id}")
                return True

        except ConfigVersionConflictError:
            logger.warning("保存被乐观锁拒绝：读取版本 %s 已过期", expected_version)
            raise
        except Exception as e:
            logger.error("保存系统配置失败: %s", e, exc_info=True)
            return False

    async def set_default_data_source(self, data_source_name: str) -> bool:
        """设置默认数据源"""
        try:
            config = await self.get_system_config()
            if not config:
                return False

            # 检查指定的数据源是否存在
            source_exists = any(
                ds.name == data_source_name for ds in config.data_source_configs
            )

            if not source_exists:
                return False

            config.default_data_source = data_source_name
            return await self.save_system_config(config)

        except Exception as e:
            logger.error(f"设置默认数据源失败: {e}", exc_info=True)
            return False

    async def update_system_settings(self, settings: Dict[str, Any]) -> bool:
        """更新系统设置"""
        try:
            config = await self.get_system_config()
            if not config:
                return False

            # 打印更新前的系统设置
            logger.debug(f"📝 更新前 system_settings 包含 {len(config.system_settings)} 项")
            if 'analyst_model' in config.system_settings:
                logger.debug(f"  ✓ 更新前包含 analyst_model: {config.system_settings['analyst_model']}")
            else:
                logger.debug("  ⚠️  更新前不包含 analyst_model")

            # 更新系统设置
            config.system_settings.update(settings)

            # 打印更新后的系统设置
            logger.debug(f"📝 更新后 system_settings 包含 {len(config.system_settings)} 项")
            if 'analyst_model' in config.system_settings:
                logger.debug(f"  ✓ 更新后包含 analyst_model: {config.system_settings['analyst_model']}")
            else:
                logger.debug("  ⚠️  更新后不包含 analyst_model")
            if 'debate_model' in config.system_settings:
                logger.debug(f"  ✓ 更新后包含 debate_model: {config.system_settings['debate_model']}")
            else:
                logger.debug("  ⚠️  更新后不包含 debate_model")

            result = await self.save_system_config(config)

            return result

        except Exception as e:
            logger.error(f"更新系统设置失败: {e}", exc_info=True)
            return False

    async def get_system_settings(self) -> Dict[str, Any]:
        """获取系统设置"""
        try:
            config = await self.get_system_config()
            if not config:
                return {}
            return config.system_settings
        except Exception as e:
            logger.error(f"获取系统设置失败: {e}", exc_info=True)
            return {}

    # ==================== 配置导入导出 ====================

    # ---------- 辅助方法 ----------

    @staticmethod
    def _sanitize_dict(d: Dict[str, Any], sensitive_keys: List[str]) -> Dict[str, Any]:
        """将指定敏感键的值清空"""
        out = dict(d)
        for key in sensitive_keys:
            if key in out:
                out[key] = ""
        return out

    @staticmethod
    def _sanitize_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
        """脱敏 system_settings 中的敏感键"""
        return {
            k: (None if any(p in k.lower() for p in SENSITIVE_KEY_PATTERS) else v)
            for k, v in settings.items()
        }

    def _read_agent_yaml(self, phase: int) -> Optional[Dict[str, Any]]:
        """读取指定阶段的智能体库（agent_specs 集合；返回值保持导出格式兼容）"""
        if phase not in AGENT_PHASE_FILES:
            return None
        try:
            from app.engine.orchestrator.workflow import store

            specs = store.list_agent_specs(phase)
            if not specs:
                return None
            return {"customModes": specs}
        except Exception as e:
            logger.error(f"读取智能体库失败 [phase={phase}]: {e}", exc_info=True)
            return None

    def _write_agent_yaml(self, phase: int, data: Dict[str, Any]) -> bool:
        """写入指定阶段的智能体库（全量覆盖语义见 store.replace_phase_agent_specs）"""
        if phase not in AGENT_PHASE_FILES:
            return False
        try:
            from app.engine.orchestrator.workflow import store

            modes = data.get("customModes") if isinstance(data, dict) else None
            if not isinstance(modes, list):
                logger.warning(f"导入 Agent 配置 phase={phase} 缺少 customModes 列表，跳过")
                return False
            store.replace_phase_agent_specs(phase, modes)
            logger.info(f"Agent 配置已写入 agent_specs (phase={phase})")
            return True
        except Exception as e:
            logger.error(f"写入智能体库失败 [phase={phase}]: {e}", exc_info=True)
            return False

    # ---------- 导出 ----------

    async def export_config(self) -> Dict[str, Any]:
        """导出全部配置（v2.0 格式，覆盖所有集合 + Agent YAML）"""
        try:
            db = await self._get_db()

            # 1. 导出 system_configs（核心配置）
            config = await self.get_system_config()
            system_configs_data = {}
            if config:
                def _llm_sanitize(x: LLMConfig):
                    d = self._sanitize_dict(x.model_dump(), ["api_key"])
                    for fld in ("max_tokens", "timeout", "retry_times"):
                        if not d.get(fld) or d.get(fld) == "":
                            d[fld] = DEFAULT_LLM_FIELD_FALLBACKS[fld]
                    if not d.get("temperature") and d.get("temperature") != 0:
                        d["temperature"] = DEFAULT_TEMPERATURE
                    return d

                system_configs_data = {
                    "config_name": config.config_name,
                    "config_type": config.config_type,
                    "llm_configs": [_llm_sanitize(llm) for llm in config.llm_configs],
                    "default_llm": config.default_llm,
                    "data_source_configs": [
                        self._sanitize_dict(ds.model_dump(), ["api_key", "api_secret"])
                        for ds in config.data_source_configs
                    ],
                    "default_data_source": config.default_data_source,
                    "database_configs": [
                        self._sanitize_dict(db_item.model_dump(), ["password"])
                        for db_item in config.database_configs
                    ],
                    "system_settings": self._sanitize_settings(config.system_settings or {}),
                    "version": config.version,
                }

            # 2. 导出独立集合
            extra_collections: Dict[str, Any] = {}
            for col_name in EXPORTABLE_COLLECTIONS:
                try:
                    docs = await db[col_name].find().to_list(1000)
                    # 脱敏：遍历文档中的敏感键
                    sanitized_docs = []
                    for doc in docs:
                        doc.pop("_id", None)
                        clean = {}
                        for k, v in doc.items():
                            if any(p in k.lower() for p in SENSITIVE_KEY_PATTERS):
                                clean[k] = None
                            else:
                                clean[k] = v
                        sanitized_docs.append(clean)
                    extra_collections[col_name] = sanitized_docs
                except Exception as e:
                    logger.warning(f"导出集合 {col_name} 失败: {e}")
                    extra_collections[col_name] = []

            # 3. 导出 Agent YAML 配置
            agent_configs: Dict[str, Any] = {}
            for phase in AGENT_PHASE_FILES:
                data = self._read_agent_yaml(phase)
                if data:
                    agent_configs[f"phase{phase}"] = data

            # 4. 组装导出数据
            export_data: Dict[str, Any] = {
                "export_version": EXPORT_VERSION,
                "exported_at": now_tz().isoformat(),
                "system_configs": system_configs_data,
                **extra_collections,
                "agent_configs": agent_configs,
            }

            logger.info(
                f"配置导出完成: system_configs={bool(system_configs_data)}, "
                f"额外集合=[{', '.join(f'{k}={len(v)}' for k, v in extra_collections.items() if isinstance(v, list))}], "
                f"agent_configs 阶段=[{', '.join(agent_configs.keys())}]"
            )
            return export_data

        except Exception as e:
            logger.error(f"导出配置失败: {e}", exc_info=True)
            return {}

    # ---------- 导入 ----------

    async def import_config(self, config_data: Dict[str, Any]) -> bool:
        """导入全部配置（兼容 v1.0 旧格式和 v2.0 新格式）"""
        try:
            if not self._validate_config_data(config_data):
                return False

            db = await self._get_db()
            is_v2 = config_data.get("export_version") == EXPORT_VERSION

            # ---- 1. 导入 system_configs ----
            sc_data = config_data.get("system_configs", config_data) if is_v2 else config_data
            system_ok = await self._import_system_configs(db, sc_data)

            # ---- 2. 导入独立集合（仅 v2.0） ----
            collections_ok = True
            if is_v2:
                for col_name in EXPORTABLE_COLLECTIONS:
                    docs = config_data.get(col_name, [])
                    if docs:
                        try:
                            await db[col_name].delete_many({})
                            await db[col_name].insert_many(docs)
                            logger.info(f"导入集合 {col_name}: {len(docs)} 条")
                        except Exception as e:
                            logger.warning(f"导入集合 {col_name} 失败: {e}")
                            collections_ok = False

            # ---- 3. 导入 Agent YAML 配置（仅 v2.0） ----
            agent_ok = True
            if is_v2:
                agent_data = config_data.get("agent_configs", {})
                for phase_str, phase_data in agent_data.items():
                    try:
                        phase_num = int(phase_str.replace("phase", ""))
                        if not self._write_agent_yaml(phase_num, phase_data):
                            agent_ok = False
                    except (ValueError, KeyError) as e:
                        logger.warning(f"导入 Agent 配置 phase={phase_str} 失败: {e}")

            # ---- 4. 刷新缓存与桥接 ----
            await self._post_import_reload()

            overall = system_ok and collections_ok and agent_ok
            logger.info(f"配置导入完成: system={system_ok}, collections={collections_ok}, agent={agent_ok}")
            return overall

        except Exception as e:
            logger.error(f"导入配置失败: {e}", exc_info=True)
            return False

    async def _import_system_configs(self, db, sc_data: Dict[str, Any]) -> bool:
        """将 system_configs 部分写入数据库"""
        def _llm_sanitize_in(llm: Dict[str, Any]):
            d = dict(llm or {})
            d["api_key"] = ""
            for fld in (
                "max_tokens", "temperature", "timeout", "retry_times",
                "context_window", "thinking_budget", "thinking_effort",
            ):
                if d.get(fld) == "" or d.get(fld) is None:
                    d.pop(fld, None)
            return LLMConfig(**d)

        def _ds_sanitize_in(ds: Dict[str, Any]):
            d = dict(ds or {})
            d["api_key"] = ""
            d["api_secret"] = ""
            return DataSourceConfig(**d)

        def _db_sanitize_in(db_cfg: Dict[str, Any]):
            d = dict(db_cfg or {})
            d["password"] = ""
            return DatabaseConfig(**d)

        new_config = SystemConfig(
            config_name=sc_data.get("config_name", "导入的配置"),
            config_type="imported",
            llm_configs=[_llm_sanitize_in(llm) for llm in sc_data.get("llm_configs", [])],
            default_llm=sc_data.get("default_llm"),
            data_source_configs=[_ds_sanitize_in(ds) for ds in sc_data.get("data_source_configs", [])],
            default_data_source=sc_data.get("default_data_source"),
            database_configs=[_db_sanitize_in(db_cfg) for db_cfg in sc_data.get("database_configs", [])],
            system_settings=sc_data.get("system_settings", {}),
        )
        return await self.save_system_config(new_config)

    async def _post_import_reload(self):
        """导入后刷新缓存、桥接环境变量、清除智能体缓存"""
        # 1. 刷新 ConfigProvider 缓存
        try:
            from app.services.config_provider import provider as config_provider
            config_provider.invalidate()
            logger.info("已刷新 ConfigProvider 缓存")
        except Exception as e:
            logger.warning(f"刷新 ConfigProvider 缓存失败: {e}")

        # 2. 重新桥接环境变量
        try:
            from app.core.config_bridge import reload_bridged_config
            await reload_bridged_config()
            logger.info("已重新桥接环境变量")
        except Exception as e:
            logger.warning(f"重新桥接环境变量失败: {e}")

        # 3. 清除智能体配置缓存
        try:
            from app.engine.agents.analysts.dynamic_analyst import DynamicAnalystFactory
            DynamicAnalystFactory.clear_cache()
            logger.info("已清除 DynamicAnalystFactory 缓存")
        except ImportError:
            pass
        except Exception as e:
            logger.warning(f"清除智能体缓存失败: {e}")

    # ---------- 校验 ----------

    def _validate_config_data(self, config_data: Dict[str, Any]) -> bool:
        """验证配置数据格式（兼容 v1.0 和 v2.0）"""
        try:
            version = config_data.get("export_version")

            if version == EXPORT_VERSION:
                # v2.0 格式：system_configs 为必填
                sc = config_data.get("system_configs", {})
                if not sc and not config_data.get("llm_configs"):
                    logger.warning("配置数据缺少 system_configs 或 llm_configs")
                    return False
                return True

            # v1.0 格式（向后兼容）：检查原始 4 个必需字段
            required_fields = ["llm_configs", "data_source_configs", "database_configs", "system_settings"]
            for field in required_fields:
                if field not in config_data:
                    logger.warning(f"配置数据缺少必需字段: {field}")
                    return False
            return True

        except Exception as e:
            logger.error(f"验证配置数据失败: {e}", exc_info=True)
            return False

    # ---------- 传统配置迁移 ----------

    async def migrate_legacy_config(self) -> bool:
        """同步内置智能体种子到数据库（幂等；历史 YAML/JSON 迁移源已退役）。"""
        try:
            migrated_items: List[str] = []

            # 1. 智能体库：seed-to-DB 后由 seeder 负责（启动时幂等同步，
            #    首次迁移保留旧 YAML 用户修改），此处仅确认集合注入状态
            try:
                from app.engine.orchestrator.workflow import seeder

                seeder.sync_all()
                migrated_items.append("agent_specs 种子已同步")
            except Exception as e:
                logger.warning(f"智能体库种子同步检查失败: {e}")

            # 2. 刷新
            await self._post_import_reload()

            if migrated_items:
                logger.info(f"传统配置迁移完成: {', '.join(migrated_items)}")
            else:
                logger.info("未发现可迁移的传统配置文件")
            return True

        except Exception as e:
            logger.error(f"迁移传统配置失败: {e}", exc_info=True)
            return False
