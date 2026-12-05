"""MCP 测试：真实 stdio server 进程（官方 mcp SDK FastMCP），发现→包装→调用→错误回传（禁止 mock）"""

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.llm import create_client
from app.llm.config import load_config
from app.llm.mcp import MCPManager, MCPServerConfig, discover_mcp_tools, mcp_tool_name
from app.llm.mcp.client import _streamable_http_kwargs
from app.llm.mcp.config import expand_env
from app.llm.runner import run_conversation
from app.llm.tools.registry import ToolRegistry

SERVER_SCRIPT = Path(__file__).parent / "mcp_test_server.py"
HTTP_SERVER_SCRIPT = Path(__file__).parent / "mcp_http_test_server.py"
HTTP_SERVER_TOKEN = "l-group-secret"


@pytest.fixture
def server_cfg() -> MCPServerConfig:
    return MCPServerConfig(name="calc", type="stdio", command=sys.executable, args=[str(SERVER_SCRIPT)])


# ---------- 本地：配置与命名 ----------


def test_tool_name_normalization():
    assert mcp_tool_name("weird name!", "do.thing") == "mcp__weird_name___do_thing"


def test_expand_env(monkeypatch):
    monkeypatch.setenv("MCP_TEST_TOKEN", "abc123")
    assert expand_env("Bearer ${MCP_TEST_TOKEN}") == "Bearer abc123"
    assert expand_env("no placeholder") == "no placeholder"


# ---------- streamable-http：签名探测（headers 路由） ----------


@pytest.mark.asyncio
async def test_streamable_http_kwargs_route_on_installed_sdk():
    """对本机安装的 SDK：kwargs 键集合必须是其签名实参的子集，headers 场景二选一命中。

    优先加载新名入口（1.27.1 与 2.x 同为 http_client 形签名），headers 经
    SDK 工厂构造客户端；工厂产物类型随大版本变化（1.x=httpx.AsyncClient，
    2.x=httpx2.AsyncClient，两包异常体系互不继承），因此不锚定具体类，
    断言工厂契约本身：headers 烙入 + 异步生命周期 + MCP 推荐超时（30s/读 300s）。
    """
    import inspect

    from app.llm.mcp.client import _load_streamable_http_client

    fn = _load_streamable_http_client()
    params = set(inspect.signature(fn).parameters)
    kwargs = _streamable_http_kwargs({"Authorization": "Bearer t"}, fn=fn)
    assert set(kwargs) <= params, f"探测产物含签名外参数: {kwargs} vs {params}"
    assert ("headers" in kwargs) != ("http_client" in kwargs), kwargs
    client = kwargs.get("http_client")
    if client is not None:
        assert client.headers["Authorization"] == "Bearer t"
        assert client.timeout.connect == 30.0
        assert client.timeout.read == 300.0
        assert all(hasattr(client, attr) for attr in ("__aenter__", "__aexit__", "aclose"))
        await client.aclose()


@pytest.mark.asyncio
async def test_streamable_http_kwargs_2x_signature_routes_to_http_client():
    """2.x 形状的签名（http_client / max_sse_event_size，无 headers）→ 经 SDK 工厂构造客户端。"""

    def _sdk_2x_style(url, *, http_client=None, terminate_on_close=True, max_sse_event_size=1024 * 1024):
        raise NotImplementedError  # 只用于签名探测，不会被调用

    kwargs = _streamable_http_kwargs({"Authorization": "Bearer t"}, fn=_sdk_2x_style)
    assert "headers" not in kwargs
    assert kwargs.get("max_sse_event_size") == 16 * 1024 * 1024
    client = kwargs.get("http_client")
    assert client is not None
    assert client.headers["Authorization"] == "Bearer t"
    await client.aclose()


@pytest.mark.asyncio
async def test_streamable_http_no_headers_keeps_sdk_default_client():
    """无 headers 时不注入 http_client/headers——SDK 自建默认客户端。"""

    def _sdk_1x_style(url, headers=None, timeout=30, sse_read_timeout=300):
        raise NotImplementedError

    kwargs = _streamable_http_kwargs(None, fn=_sdk_1x_style)
    assert "headers" not in kwargs and "http_client" not in kwargs


# ---------- 真实 streamable-http server：带请求头连接（integration） ----------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server():
    """起真实 streamable-http server（uvicorn 子进程，X-Test-Token 闸门 401 拒未授权）。

    子进程清理放 finally：用例失败（yield 处抛异常）时也保证 terminate，
    否则 uvicorn 子进程残留占用端口。
    """
    port = _free_port()
    env = {**os.environ, "MCP_HTTP_TEST_PORT": str(port)}
    proc = subprocess.Popen(
        [sys.executable, str(HTTP_SERVER_SCRIPT)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    yield port
                    return
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("http test server 提前退出")
                time.sleep(0.2)
        raise RuntimeError("http test server 30s 未就绪")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_headers_reach_server_and_tools_work(http_server):
    """带 headers 的 streamable-http 连接：头到达闸门（否则 401）、会话可用、工具可调。"""
    cfg = MCPServerConfig(
        name="calc-http",
        type="streamable-http",
        url=f"http://127.0.0.1:{http_server}/mcp",
        headers={"X-Test-Token": HTTP_SERVER_TOKEN},
    )
    mgr = MCPManager()
    try:
        defs = await discover_mcp_tools(mgr, {"calc-http": cfg})
        names = {d.name for d in defs}
        assert any("double" in n for n in names), names
        tool = next(d for d in defs if "double" in d.name)
        assert await tool.handler({"x": 21}) == "42.0"
    finally:
        await mgr.close_all()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_without_headers_rejected_by_gate(http_server):
    """无 headers 时被闸门 401 拒绝：证明上面的成功用例里 headers 真的上了网络。"""
    cfg = MCPServerConfig(
        name="calc-http-noauth",
        type="streamable-http",
        url=f"http://127.0.0.1:{http_server}/mcp",
    )
    mgr = MCPManager()
    try:
        # 传输层失败的异常形态不稳定（anyio 可能上抛 ExceptionGroup，也可能
        # 以 cancel scope 取消上抛 CancelledError——BaseException 子类）；
        # 断言收敛为「连接不成功」
        with pytest.raises((Exception, asyncio.CancelledError)):
            await mgr.connect(cfg)
    finally:
        await mgr.close_all()


# ---------- 握手失败：上下文不残留 / 取消转换 / startup 续连 ----------


def _stack_callback_count(mgr: MCPManager) -> int:
    """共享栈上已登记的上下文回调数（半初始化连接会残留在其中）。"""
    stack = mgr._stack
    return 0 if stack is None else len(stack._exit_callbacks)


@pytest.mark.asyncio
async def test_failed_http_handshake_leaves_no_shared_stack_residue():
    """握手失败（连接被拒）不在共享栈残留上下文。

    修复前传输上下文先压入共享栈再握手，失败即残留；健康检查周期性重连
    会让单个坏 server 持续累加未关闭的连接（每天数千个）。
    """
    mgr = MCPManager()
    try:
        cfg = MCPServerConfig(name="dead-http", type="streamable-http", url="http://127.0.0.1:1/mcp")
        for _ in range(3):
            # 1.x 传输层握手失败可能以 CancelledError 上抛（BaseException），
            # 连接管理已把它转换为 RuntimeError——此处只应见到普通异常
            with pytest.raises(Exception):
                await mgr.connect(cfg)
        assert _stack_callback_count(mgr) == 0
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_failed_handshake_after_success_does_not_grow_stack(server_cfg):
    """成功连接后再遇握手失败，共享栈回调数不增加（残留只增不减的回归锚）。"""
    mgr = MCPManager()
    try:
        await mgr.connect(server_cfg)
        baseline = _stack_callback_count(mgr)
        assert baseline > 0
        bad = MCPServerConfig(name="dead-http", type="streamable-http", url="http://127.0.0.1:1/mcp")
        with pytest.raises(Exception):
            await mgr.connect(bad)
        assert _stack_callback_count(mgr) == baseline
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_startup_continues_after_single_server_failure():
    """startup 循环：单个 server 失败后继续尝试其余 server（1.x 的握手失败
    曾以 CancelledError 穿透 except Exception，令循环在首个失败处中断）。"""
    from app.llm.mcp import service

    bad = MCPServerConfig(name="dead-http", type="streamable-http", url="http://127.0.0.1:1/mcp")
    good = MCPServerConfig(name="calc", type="stdio", command=sys.executable, args=[str(SERVER_SCRIPT)])
    try:
        connected = await service.startup({"dead-http": bad, "calc": good})
        assert connected == 1
        assert service.get_server_status("calc") == "connected"
        assert service.get_server_status("dead-http") == "disconnected"
    finally:
        await service.shutdown()


# ---------- 真实 stdio server：发现与调用 ----------


@pytest.mark.asyncio
async def test_discover_and_call(server_cfg):
    mgr = MCPManager()
    try:
        defs = await discover_mcp_tools(mgr, {"calc": server_cfg})
        by_name = {d.name: d for d in defs}
        assert set(by_name) == {"mcp__calc__add", "mcp__calc__multiply", "mcp__calc__fail"}
        # inputSchema 透传（FastMCP 生成的 JSON Schema）
        assert by_name["mcp__calc__add"].params_schema["required"] == ["a", "b"]
        # 调用（registry 风格：dict 入参）
        assert await by_name["mcp__calc__add"].handler({"a": 2, "b": 3}) == "5.0"
        assert await by_name["mcp__calc__multiply"].handler({"a": 4, "b": 5}) == "20.0"
        # isError → 错误文本回传（不抛异常）
        err = await by_name["mcp__calc__fail"].handler({"message": "boom"})
        assert "MCP 工具执行错误" in err and "预期失败: boom" in err
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_session_reuse(server_cfg):
    mgr = MCPManager()
    try:
        s1 = await mgr.get_session(server_cfg)
        s2 = await mgr.get_session(server_cfg)
        assert s1 is s2
    finally:
        await mgr.close_all()


# ---------- 真实 API：模型调用 MCP 工具 ----------


@pytest.mark.ai
@pytest.mark.asyncio
@pytest.mark.skipif(not load_config().api_key, reason="ARK_API_KEY 未配置")
async def test_model_calls_mcp_tool(server_cfg):
    client = create_client("anthropic")
    mgr = MCPManager()
    try:
        defs = await discover_mcp_tools(mgr, {"calc": server_cfg})
        reg = ToolRegistry()
        result = await run_conversation(
            client,
            "请用工具计算 17 乘以 23，直接给出结果。",
            system="你是计算助手，必须调用工具计算。",
            registry=reg,
            tools=defs,
            max_turns=6,
        )
        assert result.tool_calls_executed >= 1
        assert "391" in result.final_text
    finally:
        await mgr.close_all()
