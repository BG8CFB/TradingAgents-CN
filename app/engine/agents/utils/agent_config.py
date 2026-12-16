"""
Agent 配置与工具函数

从 generic_agent.py 迁出的共享工具函数，供 Stage 2-4 智能体使用。
"""

import asyncio
import os
import re
import tempfile
from typing import Optional

import logging
from app.utils.stock_utils import StockUtils

logger = logging.getLogger("agents.config")


def _read_basic_info_sync(market: str, ticker: str) -> dict:
    """经主事件循环桥同步读取 basic_info（分析线程的 motor 跨循环会失败）。"""
    from app.core.async_utils import run_async
    from app.data.core.interface import DataInterface

    return run_async(DataInterface.get_instance().read(market, "basic_info", symbol=ticker))


async def resolve_company_name(ticker: str, market_info: dict) -> str:
    """统一解析公司名称，避免各阶段智能体复制脆弱逻辑。

    async 函数：调用方（Stage 2/3 async 节点）应使用 ``await resolve_company_name(...)``。
    """
    try:
        if market_info["is_china"]:
            try:
                data = (await asyncio.to_thread(_read_basic_info_sync, "CN", ticker)).get("data")
                if data and data.get("name"):
                    return data["name"]
            except Exception as e:
                logger.debug(f"获取A股公司名称失败: {e}")
            return f"股票代码{ticker}"

        if market_info["is_hk"]:
            try:
                result = await asyncio.to_thread(_read_basic_info_sync, "HK", ticker)
                data = result.get("data")
                if data and data.get("name"):
                    return data["name"]
            except Exception as e:
                logger.debug(f"获取港股公司名称失败: {e}")
            clean_ticker = ticker.replace(".HK", "").replace(".hk", "")
            return f"港股{clean_ticker}"

        if market_info["is_us"]:
            try:
                result = await asyncio.to_thread(_read_basic_info_sync, "US", ticker)
                data = result.get("data")
                if data and data.get("name"):
                    return data["name"]
            except Exception as e:
                logger.debug(f"获取美股公司名称失败: {e}")
            return StockUtils.US_STOCK_NAMES.get(ticker.upper(), f"美股{ticker}")

        return f"股票{ticker}"
    except Exception as exc:
        logger.error(f"❌ 获取公司名称失败: {exc}", exc_info=True)
        return f"股票{ticker}"


def build_stage3_report_path(task_id: Optional[str], ticker: str, report_slug: str) -> str:
    """为 Stage 3 报告生成隔离路径，避免并发任务相互覆盖。"""
    safe_task_id = re.sub(r"[^A-Za-z0-9_-]+", "_", re.sub(r"\.\.", "_", task_id or ticker or "unknown"))
    safe_ticker = re.sub(r"[^A-Za-z0-9_-]+", "_", re.sub(r"\.\.", "_", ticker or "unknown"))
    report_dir = os.path.join(tempfile.gettempdir(), "tradingagents_stage3_reports")
    os.makedirs(report_dir, exist_ok=True)
    return os.path.join(report_dir, f"{safe_task_id}_{safe_ticker}_{report_slug}.md")


def _find_agent_entry(slug: str) -> Optional[dict]:
    """在智能体库（agent_specs 集合，DB 权威 + 种子降级）中按 slug 查找，未找到返回 None。"""
    from app.engine.orchestrator.workflow import store

    return store.get_agent_spec(slug)


def load_agent_config(slug: str) -> str:
    """从 YAML 配置加载智能体角色定义"""
    try:
        entry = _find_agent_entry(slug)
        if entry is None:
            logger.warning(f"在配置中未找到智能体: {slug}")
            return ""
        return entry.get("roleDefinition", "")
    except Exception as e:
        logger.error(f"加载配置文件失败: {e}", exc_info=True)
        return ""


def load_agent_display_name(slug: str) -> str:
    """从 YAML 配置加载智能体中文显示名，未找到返回空串（调用方自行回退）。"""
    try:
        entry = _find_agent_entry(slug)
        if entry is None:
            return ""
        return str(entry.get("name", "") or "")
    except Exception as e:
        logger.error(f"加载智能体显示名失败: {e}", exc_info=True)
        return ""
