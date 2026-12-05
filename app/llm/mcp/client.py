"""
MCP 连接管理（参考 claude-code mcp-client 生命周期策略，官方 mcp SDK）

- 连接按 (name, config) 缓存；配置变化则重建
- 连接超时 30s；stdio 优雅关闭
- 会话失效（进程退出等）时清缓存，下次调用懒重连
- 本地 server 并发连接数 3
"""

import asyncio
import inspect
from contextlib import AsyncExitStack
from typing import Any, Dict, Optional, Tuple

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import logging

from .config import MCPServerConfig
from .management.config_store import resolve_command

logger = logging.getLogger("app.llm.mcp")

CONNECT_TIMEOUT = 30.0  # 秒，参考 claude-code
LOCAL_CONNECT_CONCURRENCY = 3

# SSE 单事件上限：SDK 默认 1MB。tushare 的「全市场当日」类接口（如
# moneyflow_dc / moneyflow_ths）响应会超限，整次调用被掐断并报
# "Server-sent event exceeded the 1048576 byte limit"（实测 2 次）。
# 放宽到 16MB；SDK 版本无该参数时维持默认并告警（mcp 1.x / 2.2.0 均无此参数，
# 2.3.0 起提供）。
_MAX_SSE_EVENT_SIZE = 16 * 1024 * 1024


def _load_streamable_http_client():
    """加载当前 SDK 的 streamable http 客户端入口（1.x/2.x 更名兼容）。

    优先新名 ``streamable_http_client``：1.27.1 上它的签名已是
    ``(url, http_client, terminate_on_close)``（与 2.x 同形），旧名
    ``streamablehttp_client`` 是额外收 headers 的友好包装。走新名让
    headers 场景在两个大版本上都经 ``create_mcp_http_client`` 工厂构造
    客户端——同一分支，行为一致，1.x 环境也能覆盖 2.x 形状的路径。
    """
    try:
        from mcp.client.streamable_http import streamable_http_client as fn
    except ImportError:  # pragma: no cover - 取决于安装的 mcp SDK 版本
        from mcp.client.streamable_http import streamablehttp_client as fn
    return fn


def _streamable_http_kwargs(headers: Optional[Dict[str, str]], fn=None) -> Dict[str, Any]:
    """按已安装 mcp SDK 的实际签名组装 streamable_http 连接参数。

    - headers：1.x 直接收 headers 关键字；2.x 移除该参数改收 http_client
      （其依赖的 httpx2 与 httpx 是不同包、异常体系互不继承——裸建
      httpx.AsyncClient 传入会使 SDK 的异常处理失效且超时退化为 httpx
      默认 5s）。跨版本统一经 SDK 自带工厂 create_mcp_http_client 构造，
      返回当前 SDK 期望的客户端类型并带推荐超时（30s / 读 300s）。
    - max_sse_event_size：签名不含该参数的版本打 WARNING（放宽是静默空操作）。

    返回的 kwargs 若含 http_client，其生命周期归调用方（2.x 源码约定：
    传入的 client 不由 SDK 管理）。
    """
    if fn is None:
        fn = _load_streamable_http_client()
    params = inspect.signature(fn).parameters

    kwargs: Dict[str, Any] = {}
    if "max_sse_event_size" in params:
        kwargs["max_sse_event_size"] = _MAX_SSE_EVENT_SIZE
    else:
        logger.warning(
            f"[mcp] 当前 mcp SDK 不支持 max_sse_event_size（{getattr(fn, '__name__', fn)}），"
            f"SSE 单事件上限维持 SDK 默认（约 1MB），超大响应可能被掐断"
        )
    if headers:
        if "headers" in params:
            kwargs["headers"] = headers
        elif "http_client" in params:
            from mcp.shared._httpx_utils import create_mcp_http_client

            kwargs["http_client"] = create_mcp_http_client(headers=headers)
    return kwargs


async def _adopt_after_handshake(stack: AsyncExitStack, builder) -> ClientSession:
    """在局部栈里完成握手，全部成功后整体移交共享栈；失败立即回滚局部栈。

    传输上下文（client / transport / session）必须先经 ``initialize()`` 确认可用
    才能常驻：直接压入共享栈时，握手失败（server 不可达、鉴权拒绝）会残留
    半初始化上下文——共享栈只在 close_all 释放，健康检查每 30 秒重连一次的
    话单个坏 server 会持续累加未关闭的连接。移交后释放顺序不变（LIFO：
    后进先出，transport 先关、client 后关）。
    """
    local = AsyncExitStack()
    try:
        session = await builder(local)
    except BaseException:
        try:
            await local.aclose()
        except Exception as cleanup_err:  # noqa: BLE001 - 回滚失败不掩盖原始异常
            logger.warning(f"⚠️ [mcp] 握手失败后回滚传输上下文出错: {cleanup_err}", exc_info=True)
        raise
    await stack.enter_async_context(local)
    return session


class MCPManager:
    """管理全部 MCP server 连接的生命周期"""

    def __init__(self):
        self._stack: Optional[AsyncExitStack] = None
        self._sessions: Dict[str, Tuple[MCPServerConfig, ClientSession]] = {}
        self._connecting: Dict[str, asyncio.Lock] = {}
        self._local_semaphore = asyncio.Semaphore(LOCAL_CONNECT_CONCURRENCY)
        self._closed = False

    async def _ensure_stack(self) -> AsyncExitStack:
        if self._stack is None:
            self._stack = AsyncExitStack()
        return self._stack

    async def connect(self, cfg: MCPServerConfig) -> ClientSession:
        """建立（或复用）到指定 server 的会话；缓存命中直接返回"""
        if self._closed:
            raise RuntimeError("MCPManager 已关闭")
        cached = self._sessions.get(cfg.name)
        if cached and cached[0].cache_key == cfg.cache_key:
            return cached[1]

        lock = self._connecting.setdefault(cfg.name, asyncio.Lock())
        async with lock:
            cached = self._sessions.get(cfg.name)
            if cached and cached[0].cache_key == cfg.cache_key:
                return cached[1]
            session = await self._connect_one(cfg)
            self._sessions[cfg.name] = (cfg, session)
            return session

    async def _connect_one(self, cfg: MCPServerConfig) -> ClientSession:
        """单 server 连接（带并发闸与超时）"""
        stack = await self._ensure_stack()
        async with self._local_semaphore:
            try:
                async with asyncio.timeout(CONNECT_TIMEOUT):
                    if cfg.type in ("http", "streamable-http"):
                        session = await self._connect_http(stack, cfg)
                    elif cfg.type == "sse":
                        session = await self._connect_sse(stack, cfg)
                    else:
                        session = await self._connect_stdio(stack, cfg)
            except asyncio.TimeoutError:
                raise TimeoutError(f"MCP server '{cfg.name}' 连接超时({CONNECT_TIMEOUT}s)")
            except asyncio.CancelledError:
                # mcp 1.x 的传输层（anyio task group）在连接被拒 / 401 等
                # 握手失败时以 CancelledError 上抛——不是任务真被取消。
                # 不转换的话它会穿透所有 except Exception：startup 在首个
                # 失败 server 处中断、健康检查循环静默退出。真取消
                # （task.cancelling() > 0）必须原样放行。
                task = asyncio.current_task()
                if task is not None and task.cancelling() > 0:
                    raise
                raise RuntimeError(
                    f"MCP server '{cfg.name}' 握手失败（连接被拒或传输层错误）"
                ) from None
        logger.info(f"🔗 [mcp] 已连接 {cfg.name} ({cfg.type})")
        return session

    async def _connect_stdio(self, stack: AsyncExitStack, cfg: MCPServerConfig) -> ClientSession:
        # 连接前解析命令（Windows 下 uvx/npx 包装器需 which 解析/回退），
        # 不可用时给出安装引导而不是让 subprocess 抛模糊错误
        resolved, cmd_err = resolve_command(cfg.command or "")
        if cmd_err:
            raise RuntimeError(f"MCP server '{cfg.name}' 命令不可用: {cmd_err}")
        params = StdioServerParameters(command=resolved, args=cfg.args, env=cfg.env or None)

        async def _build(local: AsyncExitStack) -> ClientSession:
            read_stream, write_stream = await local.enter_async_context(stdio_client(params))
            session = await local.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            return session

        return await _adopt_after_handshake(stack, _build)

    async def _connect_http(self, stack: AsyncExitStack, cfg: MCPServerConfig) -> ClientSession:
        # 按签名探测参数（不用 except TypeError 兜底：握手过程任意 TypeError
        # 都会被误判成「SDK 不收 headers」而走错分支）
        _http_client = _load_streamable_http_client()
        kwargs = _streamable_http_kwargs(getattr(cfg, "headers", None), fn=_http_client)

        async def _build(local: AsyncExitStack) -> ClientSession:
            # 2.x 路径传入的 http_client 由调用方管理生命周期（LIFO：transport
            # 先关、client 后关）；1.x 的 headers 直传路径 SDK 自管客户端
            owned_client = kwargs.get("http_client")
            if owned_client is not None:
                await local.enter_async_context(owned_client)
            transport = await local.enter_async_context(_http_client(cfg.url, **kwargs))
            read_stream, write_stream = transport[0], transport[1]
            session = await local.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            return session

        return await _adopt_after_handshake(stack, _build)

    async def _connect_sse(self, stack: AsyncExitStack, cfg: MCPServerConfig) -> ClientSession:
        from mcp.client.sse import sse_client

        async def _build(local: AsyncExitStack) -> ClientSession:
            read_stream, write_stream = await local.enter_async_context(
                sse_client(cfg.url, headers=cfg.headers or None)
            )
            session = await local.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            return session

        try:
            return await _adopt_after_handshake(stack, _build)
        except RuntimeError:
            raise
        except Exception as e:
            raise RuntimeError(
                f"MCP server '{cfg.name}' SSE 连接失败: {e}（旧版 SSE 传输，建议升级为 streamable-http）"
            ) from e

    async def get_session(self, cfg: MCPServerConfig) -> ClientSession:
        """获取会话；会话已死时清缓存并重连一次（懒重连，参考 claude-code）"""
        session = await self.connect(cfg)
        try:
            # 廉价探活：list_tools 空参数由 server 自行处理，此处用 ping
            await asyncio.wait_for(session.send_ping(), timeout=10.0)
        except Exception as e:
            logger.warning(f"⚠️ [mcp] server '{cfg.name}' 会话失效({e})，尝试重连")
            self._sessions.pop(cfg.name, None)
            session = await self.connect(cfg)
        return session

    async def close_all(self) -> None:
        """关闭全部连接（进程退出前调用）。

        单个上下文的清理异常不阻断整体关闭：握手失败的连接会在栈里残留
        半初始化的传输上下文，回滚时可能再抛（如 GET 流同报 401），把它
        吞掉记 WARNING——关闭路径的异常不该炸掉进程退出流程。
        """
        self._closed = True
        self._sessions.clear()
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception as e:  # noqa: BLE001 - 清理失败不外抛
                logger.warning(f"⚠️ [mcp] 关闭连接时部分上下文清理失败: {e}", exc_info=True)
            self._stack = None
        logger.info("[mcp] 全部连接已关闭")
