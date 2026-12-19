"""服务节点（service）：把确定性业务流程登记为工作流节点。

服务节点不走 LLM，而是调用服务层已存在的确定性逻辑（筛选引擎、验证评分、
复盘沉淀等），使这些流程也能以声明式 WorkflowSpec 编排，不在核心编排器里
硬编码具体流程。处理函数按节点 slug 在 ``_HANDLERS`` 注册，缺省从
``app.services.workflow_service_nodes`` 懒加载内置处理函数。

物化契约与通用节点一致：``node_fn(state) -> update``，update 写
``reports[report_key]`` 与主报告键顶层值；额外结果放入 ``service_results``。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from .node_types import register_node_type
from .spec import Execution

logger = logging.getLogger("orchestrator.service_node")

ServiceHandler = Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]

_HANDLERS: Dict[str, ServiceHandler] = {}
_BUILTINS_LOADED = False


def register_service_handler(slug: str, handler: ServiceHandler) -> None:
    """登记服务节点处理函数（slug 对应 NodeSpec.slug）。"""
    key = str(slug or "").strip()
    if not key:
        raise ValueError("服务节点 slug 不能为空")
    if not callable(handler):
        raise TypeError("服务节点处理函数必须可调用")
    _HANDLERS[key] = handler


def unregister_service_handler(slug: str) -> None:
    _HANDLERS.pop(str(slug or "").strip(), None)


def _load_builtin_handlers() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    try:
        from app.services.workflow_service_nodes import BUILTIN_SERVICE_HANDLERS

        for slug, handler in BUILTIN_SERVICE_HANDLERS.items():
            if slug not in _HANDLERS:
                _HANDLERS[slug] = handler
    except Exception as e:  # noqa: BLE001 - 服务层加载失败不阻断其它节点类型
        logger.warning(f"服务节点内置处理函数加载失败: {e}")


def get_service_handler(slug: str) -> Optional[ServiceHandler]:
    key = str(slug or "").strip()
    if key not in _HANDLERS:
        _load_builtin_handlers()
    return _HANDLERS.get(key)


def _materialize_service(node, deps, context):
    """服务节点物化：返回 async node_fn(state)，不依赖 LLM 客户端。"""

    async def service_node(state: Dict[str, Any]) -> Dict[str, Any]:
        handler = get_service_handler(node.slug)
        if handler is None:
            raise RuntimeError(f"服务节点 '{node.slug}' 未登记处理函数（register_service_handler）")
        params = dict((deps.config or {}).get("service_params") or {})
        payload = {
            "params": params,
            "ticker": state.get("company_of_interest") or state.get("ticker") or "",
            "trade_date": state.get("trade_date") or "",
            "state": state,
            "service_results": state.get("service_results") or {},
        }
        result = await handler(payload)
        if not isinstance(result, dict):
            result = {"report": str(result), "data": result}
        content = result.get("report")
        if content is None:
            content = json.dumps(result.get("data", result), ensure_ascii=False, default=str)
        report_keys = tuple(node.report_keys or ((node.report_key,) if node.report_key else ()))
        prior_results = dict(state.get("service_results") or {})
        prior_results[node.slug] = result.get("data", result)
        update: Dict[str, Any] = {
            "service_results": prior_results,
        }
        if report_keys:
            update["reports"] = {rk: content for rk in report_keys}
            update[report_keys[0]] = content
            if node.report_key and node.report_key != report_keys[0]:
                update[node.report_key] = content
        if node.terminal and context.terminal_field:
            update[context.terminal_field] = content
        return update

    return service_node


register_node_type(
    "service",
    execution=Execution.SINGLE_TURN,
    materializer=_materialize_service,
    allow_no_terminal=True,
    agent_free=False,
    retry_on_failure=False,
)
