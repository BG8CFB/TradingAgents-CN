"""报告抽取与持久化（自 analysis_service.py 拆分）。

职责：state → reports 五层提取、分模块报告落盘 data 目录（Web 目录结构）、
analysis_reports 写入与 analysis_tasks.result 瘦身引用拷贝（Web Style）、
token 用量回填、analysis_reports 集合按 task_id 读取。
"""
# data-access-exempt: 应用层集合（analysis_reports/analysis_tasks/token_usage）直查属架构豁免（与原 analysis_service 同口径）

import asyncio
import json
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.core.database import get_mongo_db
from app.services.reports_service import resolve_report_analysts
from app.utils.report_scores import decision_percentage
from app.utils.runtime_paths import get_analysis_results_dir
from app.utils.timezone import format_date_short, format_iso, now_config_tz, now_utc

logger = logging.getLogger(__name__)


def _without_unverified_injected_experiences(summary: Dict[str, Any]) -> Dict[str, Any]:
    """移除模型输出自带的 injected_experiences：该字段只能由服务端注入台账写入。"""
    if "injected_experiences" not in summary:
        return summary
    cleaned = dict(summary)
    cleaned.pop("injected_experiences", None)
    return cleaned


class ReportsMixin:
    """报告抽取与持久化 mixin。"""

    # -------------------------------------------------------------------------
    # Report Extraction Helper
    # -------------------------------------------------------------------------
    def _extract_reports_from_state(self, state: dict) -> dict:
        """从 LangGraph 状态中提取所有报告（5 层提取策略）。"""
        reports = {}
        if not isinstance(state, dict):
            return reports

        # 1. 动态发现所有 *_report 字段和已知非 _report 后缀的报告字段
        known_non_report_keys = [
            "trader_investment_plan",
            "investment_plan",
            "final_trade_decision",
        ]

        report_keys_found = [k for k in state.keys() if k.endswith("_report") or k in known_non_report_keys]
        logger.info(f"[报告提取] state中发现的报告键: {report_keys_found}")

        for key in state.keys():
            if key.endswith("_report") or key in known_non_report_keys:
                content = state[key]
                if content:
                    if isinstance(content, str):
                        reports[key] = content
                    elif hasattr(content, "content") and isinstance(content.content, str):
                        reports[key] = content.content
                    else:
                        try:
                            reports[key] = str(content)
                        except Exception as e:
                            logger.warning(f"[报告提取] 无法提取报告 {key}: 类型={type(content)}, 错误: {e}")

        logger.info(f"[报告提取] 根级报告: {list(reports.keys())}")

        # 2. 提取 investment_debate_state (多空博弈)
        if "investment_debate_state" in state and isinstance(state["investment_debate_state"], dict):
            inv_state = state["investment_debate_state"]
            for state_key, report_key in {
                "bull_history": "bull_researcher",
                "bear_history": "bear_researcher",
                "judge_decision": "research_team_decision",
            }.items():
                if state_key in inv_state and inv_state[state_key]:
                    reports[report_key] = inv_state[state_key]

        # 3. 提取 risk_debate_state (风险管理)
        if "risk_debate_state" in state and isinstance(state["risk_debate_state"], dict):
            risk_state = state["risk_debate_state"]
            for state_key, report_key in {
                "risky_history": "risky_analyst",
                "safe_history": "safe_analyst",
                "neutral_history": "neutral_analyst",
                "judge_decision": "risk_management_decision",
            }.items():
                if state_key in risk_state and risk_state[state_key]:
                    reports[report_key] = risk_state[state_key]

        # 4. 从 reports 字典中提取 (动态添加的智能体)
        if "reports" in state and isinstance(state["reports"], dict):
            dynamic_reports = state["reports"]
            logger.info(f"[报告提取] 从 reports 字典发现 {len(dynamic_reports)} 个: {list(dynamic_reports.keys())}")
            for key, content in dynamic_reports.items():
                if key not in reports and content:
                    reports[key] = content if isinstance(content, str) else str(content)

        # 5. 从 messages 列表中提取 (最终兜底)
        if "messages" in state and isinstance(state["messages"], list):
            from app.llm.core.types import Message, Role

            messages_reports_count = 0
            for msg in reversed(state["messages"]):
                # 新层 Message 无 name 字段；命名报告消息（若上游附加）作兜底提取
                msg_name = getattr(msg, "name", "")
                if (
                    isinstance(msg, Message)
                    and msg.role == Role.ASSISTANT
                    and msg_name
                    and msg_name.endswith("_report")
                ):
                    report_key = msg.name
                    if report_key not in reports:
                        content = msg.content
                        if content and isinstance(content, str):
                            reports[report_key] = content
                            messages_reports_count += 1
            if messages_reports_count > 0:
                logger.info(f"[报告提取] 从消息历史中恢复了 {messages_reports_count} 个报告")

        return reports

    async def _save_analysis_results_complete(
        self,
        task_id: str,
        user_id: Optional[str],
        result: Dict[str, Any],
        *,
        run_id: str,
    ) -> None:
        """保存已取得保存权的报告，数据库失败向执行器传播，附加的本地导出可降级。"""
        await self._save_analysis_result_web_style(task_id, user_id, result, run_id=run_id)
        stock_symbol = result.get("stock_symbol") or result.get("stock_code", "UNKNOWN")
        await self._save_modular_reports_to_data_dir(result, stock_symbol)

    async def _save_modular_reports_to_data_dir(self, result: Dict[str, Any], stock_symbol: str) -> Dict[str, str]:
        """保存分模块报告到data目录 - 完全采用web目录的文件结构"""
        try:
            # 使用统一的路径获取方式
            runtime_base = settings.RUNTIME_BASE_DIR
            results_dir = get_analysis_results_dir(runtime_base)

            analysis_date_raw = result.get("analysis_date", now_config_tz())

            # 确保 analysis_date 是字符串格式
            if isinstance(analysis_date_raw, datetime):
                analysis_date_str = analysis_date_raw.strftime("%Y-%m-%d")
            elif isinstance(analysis_date_raw, str):
                # 如果已经是字符串，检查格式
                try:
                    # 尝试解析日期字符串，确保格式正确
                    datetime.strptime(analysis_date_raw, "%Y-%m-%d")
                    analysis_date_str = analysis_date_raw
                except ValueError:
                    # 如果格式不正确，使用当前日期
                    analysis_date_str = format_date_short(now_config_tz())
            else:
                # 其他类型，使用当前日期
                analysis_date_str = format_date_short(now_config_tz())

            stock_dir = results_dir / stock_symbol / analysis_date_str
            reports_dir = stock_dir / "reports"
            await asyncio.to_thread(reports_dir.mkdir, parents=True, exist_ok=True)

            # 创建message_tool.log文件 - 与web目录保持一致（线程池中执行避免阻塞事件循环）
            log_file = stock_dir / "message_tool.log"
            await asyncio.to_thread(log_file.touch, exist_ok=True)

            # 获取已提取的报告
            reports = result.get("reports", {})
            saved_files = {}

            # 🔥 报告标题映射（registry 单一权威表）：分析师段 + 非分析师固定报告键。
            # 非分析师标题从硬编码中文统一切 YAML 配置名（与 router 层 report_titles 一致）
            from app.engine.orchestrator.registry import (
                analyst_report_display_names,
                names_by_slug,
                slug_for_report_key,
            )

            known_report_titles = analyst_report_display_names()
            try:
                slug_names = names_by_slug()
                for fixed_key in (
                    "investment_plan",
                    "trader_investment_plan",
                    "bull_researcher",
                    "bear_researcher",
                    "research_team_decision",
                    "risky_analyst",
                    "safe_analyst",
                    "neutral_analyst",
                    "risk_management_decision",
                    "risk_manager_decision",
                ):
                    slug = slug_for_report_key(fixed_key)
                    name = slug_names.get(slug) if slug else None
                    if name:
                        known_report_titles[fixed_key] = f"{name}报告"
            except Exception as e:  # noqa: BLE001 - 标题解析失败走 key 兜底，不阻断落盘
                logger.warning(f"⚠️ 无法加载报告标题: {e}")

            # 🔥 动态保存所有报告（包括新添加的智能体报告）
            for report_key, report_content in reports.items():
                try:
                    if report_content:
                        # 生成文件名：使用 report_key 作为文件名
                        filename = f"{report_key}.md"
                        # 获取友好标题，如果没有则使用 key 的格式化版本
                        title = known_report_titles.get(report_key, report_key.replace("_", " ").title() + "报告")

                        file_path = reports_dir / filename
                        await asyncio.to_thread(file_path.write_text, report_content, encoding="utf-8")

                        saved_files[report_key] = str(file_path)
                        logger.info(f"✅ 保存模块报告: {file_path} ({title})")
                except Exception as e:
                    logger.warning(f"⚠️ 保存模块 {report_key} 失败: {e}")

            # 保存最终决策报告 - 完全按照web目录的方式
            decision = result.get("decision", {})
            if decision:
                decision_content = f"# {stock_symbol} 最终投资决策\n\n"
                if isinstance(decision, dict) and decision.get("decision_fallback") is True:
                    decision_content += "本次未生成交易决策，请查看各分析师原文。\n"
                elif isinstance(decision, dict):
                    decision_content += "## 投资建议\n\n"
                    decision_content += f"**行动**: {decision.get('action', 'N/A')}\n\n"
                    decision_content += f"**置信度**: {decision_percentage(decision.get('confidence'))}\n\n"
                    decision_content += f"**风险评分**: {decision_percentage(decision.get('risk_score'))}\n\n"
                    decision_content += f"**目标价位**: {decision.get('target_price') if decision.get('target_price') is not None else '暂无'}\n\n"
                    decision_content += f"## 分析推理\n\n{decision.get('reasoning', '暂无分析推理')}\n\n"
                else:
                    decision_content += f"{str(decision)}\n\n"

                decision_file = reports_dir / "final_trade_decision.md"
                await asyncio.to_thread(decision_file.write_text, decision_content, encoding="utf-8")
                saved_files["final_trade_decision"] = str(decision_file)

            # 保存分析元数据文件 - 完全按照web目录的方式
            report_analysts, basis = resolve_report_analysts(result)
            metadata = {
                "stock_symbol": stock_symbol,
                "analysis_date": analysis_date_str,
                "timestamp": format_iso(now_config_tz()),
                "analysts": report_analysts,
                "analysts_basis": basis,
                "status": "completed",
                "reports_count": len(saved_files),
                "report_types": list(saved_files.keys()),
            }

            metadata_file = reports_dir.parent / "analysis_metadata.json"
            await asyncio.to_thread(
                metadata_file.write_text,
                json.dumps(metadata, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            return saved_files
        except Exception as e:
            logger.error(f"❌ 保存分模块报告失败: {e}", exc_info=True)
            return {}

    async def _backfill_experience_refs(self, task_id: str, structured_summary: Any) -> Any:
        """回填历史经验引用，并把注入台账快照写入独立字段。

        - `experience_refs`：保持模型自填原语义与顺序，按 entry_id 去重后追加台账中
          缺失的条目（形状 {entry_id, summary}，不带 version）。
        - `injected_experiences`：以 knowledge_injection_logs 为准的注入事实快照，
          形状 [{entry_id, summary, version}]，不因模型同 ID 自填而省略；摘要为空
          表示当时注入内容无历史证据（仅保留 entry_id 与 version 占位）。
        注入台账无记录或回填失败时原值原样返回，并剥离模型自带的同名字段以免冒充台账事实。
        """
        if not task_id or not isinstance(structured_summary, dict):
            return structured_summary
        try:
            from app.data.knowledge import entries as kb_entries

            injected = await asyncio.to_thread(kb_entries.build_experience_refs, task_id)
        except Exception as e:  # noqa: BLE001 - 回填是增强路径，失败不阻断保存
            logger.warning(f"⚠️ 历史经验引用回填失败 task={task_id}: {e}")
            return _without_unverified_injected_experiences(structured_summary)
        if not injected:
            return _without_unverified_injected_experiences(structured_summary)
        existing = structured_summary.get("experience_refs")
        refs = list(existing) if isinstance(existing, list) else []
        seen = {
            str(item.get("entry_id") or "")
            for item in refs
            if isinstance(item, dict)
        }
        appended = False
        injected_snapshot: list[dict[str, Any]] = []
        for item in injected:
            eid = str(item.get("entry_id") or "")
            if not eid:
                continue
            raw_version = item.get("version")
            version = (
                int(raw_version)
                if isinstance(raw_version, int) and not isinstance(raw_version, bool) and raw_version >= 1
                else None
            )
            injected_snapshot.append(
                {
                    "entry_id": eid,
                    "summary": str(item.get("summary") or ""),
                    "version": version,
                }
            )
            if eid not in seen:
                refs.append({"entry_id": eid, "summary": str(item.get("summary") or "")})
                seen.add(eid)
                appended = True
        if not injected_snapshot:
            return _without_unverified_injected_experiences(structured_summary)
        enriched = dict(structured_summary)
        if appended:
            enriched["experience_refs"] = refs
        enriched["injected_experiences"] = injected_snapshot
        return enriched

    async def _save_analysis_result_web_style(
        self,
        task_id: str,
        user_id: Optional[str],
        result: Dict[str, Any],
        *,
        run_id: Optional[str] = None,
    ) -> None:
        """写入报告和任务引用。后台执行时以 run_id 约束保存者，任一写入失败均抛出。"""
        try:
            db = get_mongo_db()
            stock_symbol = result.get("stock_symbol") or result.get("stock_code", "UNKNOWN")
            timestamp = now_utc()
            analysis_id = result.get("analysis_id") or f"{stock_symbol}_{timestamp.strftime('%Y%m%d_%H%M%S')}"

            # 处理 reports，确保为字符串内容，避免空值；逐篇补合规免责声明（已有则不重复）
            raw_reports = result.get("reports") or {}
            cleaned_reports: Dict[str, str] = {}
            if isinstance(raw_reports, dict):
                for key, value in raw_reports.items():
                    if value is None:
                        continue
                    if isinstance(value, str):
                        content = value.strip()
                    else:
                        # 对非字符串内容进行 JSON 序列化，保持可读
                        content = json.dumps(value, ensure_ascii=False, indent=2)
                    if content:
                        if "不构成投资建议" not in content and "非投资建议" not in content:
                            content = f"{content}\n\n---\n> 免责声明：本报告由 AI 生成，仅供研究参考，不构成任何投资建议。"
                        cleaned_reports[key] = content

            # 关键字段兜底
            analysis_date = result.get("analysis_date") or timestamp.strftime("%Y-%m-%d")
            summary = result.get("summary", "")
            recommendation = result.get("recommendation", "")
            risk_level = result.get("risk_level")
            confidence_score = result.get("confidence_score")
            key_points = result.get("key_points") or []
            analysts = result.get("analysts") or result.get("selected_analysts") or []
            model_info = result.get("model_info") or result.get("llm_model") or "Unknown"
            tokens_used = result.get("tokens_used") or result.get("token_usage", {}).get("total_tokens", 0)
            # token 用量回填：从 token_usage 集合按任务聚合（per-call 记录的权威汇总）
            token_usage_detail = {}
            try:
                usage_rows = await db.token_usage.aggregate(
                    [
                        {"$match": {"task_id": task_id}},
                        {
                            "$group": {
                                "_id": None,
                                "input_tokens": {"$sum": {"$ifNull": ["$input_tokens", 0]}},
                                "output_tokens": {"$sum": {"$ifNull": ["$output_tokens", 0]}},
                                "cache_read_tokens": {"$sum": {"$ifNull": ["$cache_read_input_tokens", 0]}},
                                "cache_creation_tokens": {"$sum": {"$ifNull": ["$cache_creation_input_tokens", 0]}},
                                "cost": {"$sum": {"$ifNull": ["$cost", 0.0]}},
                            }
                        },
                    ]
                ).to_list(length=1)
                if usage_rows:
                    row = usage_rows[0]
                    token_usage_detail = {
                        "input_tokens": row.get("input_tokens", 0),
                        "output_tokens": row.get("output_tokens", 0),
                        "cache_read_tokens": row.get("cache_read_tokens", 0),
                        "cache_creation_tokens": row.get("cache_creation_tokens", 0),
                        "cost": row.get("cost", 0.0),
                    }
                    tokens_used = token_usage_detail["input_tokens"] + token_usage_detail["output_tokens"]
            except Exception as usage_err:  # noqa: BLE001 - 统计回填失败不阻断保存
                logger.warning(f"⚠️ token 用量回填失败 task={task_id}: {usage_err}")
            execution_time = result.get("execution_time", 0)
            structured_summary = result.get("structured_summary") or {}
            structured_summary = await self._backfill_experience_refs(task_id, structured_summary)
            market_type = result.get("market_type") or result.get("parameters", {}).get("market_type") or "A股"

            # 执行计划快照提取：任务文档存 workflow_snapshot（冻结的 spec 版本 + 编译参数，
            # 供回放/审计「这个任务当时跑的是什么拓扑」）；同时从对外 state 剥离（内部执行元数据）
            workflow_snapshot = None
            state_obj = result.get("state")
            if isinstance(state_obj, dict):
                snap = state_obj.pop("_plan_snapshot", None)
                if isinstance(snap, dict) and snap:
                    workflow_snapshot = snap

            # 报告归属：列表/详情/删除/下载接口都按 user_id 过滤（管理员直通，
            # 归属缺失对普通用户默认拒绝），缺该字段会让报告在页面上「存了但看不到」。
            # 归属以调用方透传的 user_id 为准（executor 持有任务发起者）；
            # 仅当未提供时按 task_id 回查任务文档兜底，回查不到落无主报告。
            report_user_id = user_id
            if report_user_id is None:
                try:
                    task_doc = await db.analysis_tasks.find_one({"task_id": task_id}, {"user_id": 1})
                    report_user_id = (task_doc or {}).get("user_id")
                except Exception as owner_err:  # noqa: BLE001 - 归属兜底查询失败不阻断保存
                    logger.warning(f"⚠️ 报告归属 user_id 兜底查询失败 task={task_id}: {owner_err}")

            resolved_analysts, analysts_basis = resolve_report_analysts(
                {"analysts": analysts, "workflow_snapshot": workflow_snapshot}
            )

            document = {
                "analysis_id": analysis_id,
                "user_id": report_user_id,
                "stock_symbol": stock_symbol,
                "stock_name": await self._resolve_stock_name(stock_symbol),
                "analysis_date": analysis_date,
                "market_type": market_type,
                "status": result.get("status", "completed"),
                "decision": result.get("decision", {}),
                "structured_summary": structured_summary,  # 🔥 显式保存结构化总结到DB
                "task_id": task_id,
                "created_at": timestamp,
                "updated_at": timestamp,
                "summary": summary,
                "recommendation": recommendation,
                "reports": cleaned_reports,
                "confidence_score": confidence_score,
                "risk_level": risk_level,
                "key_points": key_points,
                "analysts": resolved_analysts,
                "analysts_basis": analysts_basis,
                "model_info": model_info,
                "tokens_used": tokens_used,
                "token_usage_detail": token_usage_detail,
                "execution_time": execution_time,
                "source": result.get("source", "analysis_service"),
            }

            if workflow_snapshot is not None:
                document["workflow_snapshot"] = workflow_snapshot
            if isinstance(result.get("prefetch_status"), dict):
                document["prefetch_status"] = result.get("prefetch_status")

            task_query = {"task_id": task_id}
            if run_id:
                task_query.update(run_id=run_id, status="processing", current_step="saving")
                if not await db.analysis_tasks.find_one(task_query, {"_id": 1}):
                    raise RuntimeError("当前执行者不持有报告保存权")

            # 同一股票的并发任务可能在同一秒完成。保留旧编号格式，仅在自动生成的
            # analysis_id 碰撞时补后缀。外部显式编号冲突须传回，不能静默改写关联。
            try:
                insert_result = await db.analysis_reports.insert_one(document)
            except DuplicateKeyError as exc:
                if result.get("analysis_id") or (exc.details or {}).get("keyPattern") != {"analysis_id": 1}:
                    raise
                document["analysis_id"] = f"{analysis_id}_{uuid.uuid4().hex[:12]}"
                insert_result = await db.analysis_reports.insert_one(document)

            # 任务集合只存瘦身引用拷贝（排除 reports 等大对象，全量以
            # analysis_reports 为准）：result 保留 analysis_id 等索引键，供
            # _find_report_by_task_id / reports_service 反查关联报告；
            # 携带 report_id 便于前端关联
            document_for_task = {
                k: v for k, v in document.items() if k not in ("reports", "state")
            }
            document_for_task["_id"] = insert_result.inserted_id
            linked = await db.analysis_tasks.update_one(task_query, {"$set": {"result": document_for_task}})
            if run_id and not linked.matched_count:
                raise RuntimeError("分析报告未能关联当前任务")
            result["analysis_id"] = document["analysis_id"]
        except Exception:
            logger.error("任务 %s 保存分析报告失败", task_id, exc_info=True)
            raise

    async def _find_report_by_task_id(
        self,
        task_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        从 analysis_reports 中根据 task_id 查找报告。
        兼容旧数据：如果直接查不到，通过 analysis_tasks.result.analysis_id 兜底。

        Args:
            task_id: 任务 ID
            user_id: 可选用户 ID，用于所有权过滤。非 None 时仅返回该用户的报告，
                无主 / 归属缺失的报告默认拒绝（与报告接口口径一致，老数据用
                scripts/backfill_report_ownership.py 补归属）；None 为管理员直通。
        """
        try:
            db = get_mongo_db()
            filter_doc: Dict[str, Any] = {"task_id": task_id}
            if user_id is not None:
                filter_doc["user_id"] = user_id
            report = await db.analysis_reports.find_one(filter_doc)
            if report:
                return report

            # 兼容旧数据：回退到 analysis_tasks 查 analysis_id（同样带归属过滤）
            tasks_filter: Dict[str, Any] = {"task_id": task_id}
            if user_id is not None:
                tasks_filter["user_id"] = user_id
            tasks_doc = await db.analysis_tasks.find_one(tasks_filter, {"result.analysis_id": 1})
            if tasks_doc:
                analysis_id = tasks_doc.get("result", {}).get("analysis_id")
                if analysis_id:
                    report_query: Dict[str, Any] = {"analysis_id": analysis_id}
                    if user_id is not None:
                        report_query["user_id"] = user_id
                    return await db.analysis_reports.find_one(report_query)
        except Exception as e:
            logger.warning(f"⚠️ _find_report_by_task_id 失败: {e}")
        return None
