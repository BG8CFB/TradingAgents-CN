"""测试用最小 MCP streamable-http server（真实 uvicorn 进程，带请求头闸门）。

官方 mcp SDK MCPServer 起 http 传输；外层 ASGI 闸门校验 X-Test-Token 请求头，
缺失/错误一律 401——用于断言客户端的 headers 配置真的进入了 HTTP 请求。
端口经环境变量 MCP_HTTP_TEST_PORT 注入（默认 8931）。
"""

import os
import sys

MCP_HTTP_TEST_TOKEN = "l-group-secret"

if __name__ == "__main__":
    import uvicorn
    from starlette.responses import PlainTextResponse
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("calc-http")

    @mcp.tool()
    def double(x: float) -> float:
        """两倍"""
        return x * 2

    app = mcp.streamable_http_app()

    async def token_gate(scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            if headers.get("x-test-token") != MCP_HTTP_TEST_TOKEN:
                resp = PlainTextResponse("unauthorized", status_code=401)
                await resp(scope, receive, send)
                return
        await app(scope, receive, send)

    port = int(os.environ.get("MCP_HTTP_TEST_PORT", "8931"))
    print(f"mcp http test server on 127.0.0.1:{port}/mcp", file=sys.stderr, flush=True)
    uvicorn.run(token_gate, host="127.0.0.1", port=port, log_level="error")
