"""数据层 MCP 查询服务（薄适配层）。

把本项目标准数据查询能力以 MCP 工具暴露给外部 AI 客户端。所有工具只做参数
校验与协议转换，取数一律委托 ``DataInterface``（唯一数据入口）；不直接访问
数据源 SDK 或 MongoDB 仓储，也不重复实现多源回退/缓存/新鲜度逻辑。

运行（容器内或本机已安装依赖的环境）::

    python -m app.llm.mcp.data_server --transport stdio
    python -m app.llm.mcp.data_server --transport streamable-http --host 127.0.0.1 --port 8765

stdio 模式适合被本地 MCP 客户端拉起；streamable-http 模式默认挂在 ``/mcp``。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any, Dict, Optional

from mcp.server.mcpserver import MCPServer

from app.data.core.interface import DataInterface

logger = logging.getLogger(__name__)

MAX_RESULT_ROWS = 1000
DEFAULT_RESULT_ROWS = 200


async def list_data_domains(market: str = "CN") -> Dict[str, Any]:
    """列出指定市场支持查询的标准数据域（只读能力矩阵，不做取数）。"""
    from app.data.core.registry.capability import CapabilityRegistry

    market_code = (market or "CN").upper()
    return {
        "market": market_code,
        "domains": CapabilityRegistry().get_domains(market_code),
    }


async def query_data(
    market: str = "CN",
    domain: str = "daily_quotes",
    symbol: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    as_of: Optional[str] = None,
    limit: int = DEFAULT_RESULT_ROWS,
    auto_refresh: bool = False,
) -> Dict[str, Any]:
    """按标准数据层契约查询数据（参数透传 DataInterface.read）。

    Args:
        market: 市场（CN/HK/US）。
        domain: 标准数据域（如 daily_quotes / financial_data / basic_info）。
        symbol: 股票代码（可选；缺省为域级查询）。
        start_date / end_date: 业务日期范围（YYYY-MM-DD，可选）。
        as_of: 历史时点（YYYY-MM-DD 或 ISO 时间）；给定时只返回该时点已公开的数据。
        limit: 返回记录上限（列表域截断；1-1000）。
        auto_refresh: 库空时是否允许数据层按需刷新（默认关闭，只读查询）。

    Returns:
        DataInterface.read 的 envelope 原样字段，另加 ``returned`` 与 ``truncated``。
        domain/market/as_of 非法或存储不可用时的异常由 MCP 协议层转为工具错误。
    """
    row_limit = max(1, min(int(limit or DEFAULT_RESULT_ROWS), MAX_RESULT_ROWS))
    di = DataInterface.get_instance()
    envelope = await di.read(
        market,
        domain,
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        as_of=as_of,
        auto_refresh=auto_refresh,
    )

    data = envelope.get("data")
    truncated = False
    if isinstance(data, list):
        if len(data) > row_limit:
            data = data[:row_limit]
            truncated = True
        returned = len(data)
    else:
        returned = 1 if data else 0

    result = dict(envelope)
    result["data"] = data
    result["returned"] = returned
    result["truncated"] = truncated
    return result


def create_server() -> MCPServer:
    """构建注册好数据查询工具的 MCPServer 实例。"""
    server = MCPServer(
        name="tradingagents-data",
        description="TradingAgents-CN 标准数据层查询服务（只读）",
        instructions=(
            "所有数据来自项目标准数据库与 DataInterface；"
            "使用 as_of 可做历史时点查询，只返回该时点已公开的信息。"
        ),
    )
    server.add_tool(list_data_domains)
    server.add_tool(query_data)
    return server


def _parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TradingAgents-CN 数据层 MCP 服务")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="传输方式（stdio 或 streamable-http）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP 监听地址")
    parser.add_argument("--port", type=int, default=8765, help="HTTP 监听端口")
    return parser.parse_args(argv)


async def _serve(args: argparse.Namespace) -> None:
    from app.core.database import close_database, init_database

    await init_database()
    try:
        server = create_server()
        if args.transport == "stdio":
            await server.run_stdio_async()
        else:
            await server.run_streamable_http_async(host=args.host, port=args.port)
    finally:
        await close_database()


def main(argv: Optional[list] = None) -> None:
    args = _parse_args(argv)
    asyncio.run(_serve(args))


if __name__ == "__main__":  # pragma: no cover - 进程入口
    main()
