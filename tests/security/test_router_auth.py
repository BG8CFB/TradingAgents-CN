"""三市场路由的依赖声明和实际应用下的访问范围验证。"""

import pytest


# 路由模块导入路径 → (模块前缀, 市场前缀)
_ROUTER_SPECS = [
    ("app.routers.cn.data", "/api/cn/data"),
    ("app.routers.cn.sync", "/api/cn/data"),
    ("app.routers.hk.data", "/api/hk/data"),
    ("app.routers.hk.sync", "/api/hk/data"),
    ("app.routers.us.data", "/api/us/data"),
    ("app.routers.us.sync", "/api/us/data"),
]


# ---------------------------------------------------------------------------
# 静态结构验证（不依赖运行时）
# ---------------------------------------------------------------------------


def _endpoint_matches(route_path: str, subpath: str) -> bool:
    """路径模板匹配：route_path 末尾若干段必须按模板匹配 subpath。

    例如 route_path="/api/cn/data/config/priority/{domain}" 可匹配
    subpath="/config/priority/daily_quotes"，最后一段 {domain} 接受任意值。
    """
    route_parts = route_path.strip("/").split("/")
    sub_parts = subpath.strip("/").split("/")
    if len(sub_parts) > len(route_parts):
        return False
    # 对齐 route_parts 末尾
    route_tail = route_parts[-len(sub_parts):]
    for rp, sp in zip(route_tail, sub_parts):
        if rp == sp:
            continue
        if rp.startswith("{") and rp.endswith("}"):
            continue
        return False
    return True


class TestRouterAuthSignature:
    """静态校验所有端点都声明了正确的依赖。"""

    @pytest.mark.parametrize("module_path,prefix", _ROUTER_SPECS)
    def test_all_endpoints_have_user_dependency(self, module_path, prefix):
        """每个端点都必须声明 user 参数（Depends(get_current_user) 或 Depends(require_admin)）。"""
        import importlib
        from fastapi.routing import APIRoute

        module = importlib.import_module(module_path)
        assert hasattr(module, "router"), f"{module_path} 缺少 router 属性"

        missing = []
        for route in module.router.routes:
            if not isinstance(route, APIRoute):
                continue
            # 收集端点函数的依赖
            deps = route.dependant.dependencies
            dep_names = set()
            for d in deps:
                if d.call.__name__ in ("get_current_user", "require_admin"):
                    dep_names.add(d.call.__name__)
            if not dep_names:
                missing.append(route.path)
        assert not missing, (
            f"{module_path} 以下端点缺少鉴权依赖: {missing}"
        )

    @pytest.mark.parametrize(
        "module_path,method,subpath",
        [
            # 写操作端点必须是 require_admin
            ("app.routers.cn.data", "POST", "/sources/health/tushare/daily_quotes/reset"),
            ("app.routers.cn.data", "PUT", "/config/priority/daily_quotes"),
            ("app.routers.cn.data", "POST", "/quality/check"),
            ("app.routers.cn.sync", "POST", "/refresh/000001"),
            ("app.routers.cn.sync", "POST", "/sync/daily_quotes"),
            ("app.routers.hk.data", "POST", "/sources/health/tushare/daily_quotes/reset"),
            ("app.routers.hk.data", "PUT", "/config/priority/daily_quotes"),
            ("app.routers.hk.data", "POST", "/quality/check"),
            ("app.routers.hk.sync", "POST", "/refresh/00700"),
            ("app.routers.hk.sync", "POST", "/sync/daily_quotes"),
            ("app.routers.us.data", "POST", "/sources/health/yfinance/daily_quotes/reset"),
            ("app.routers.us.data", "PUT", "/config/priority/daily_quotes"),
            ("app.routers.us.data", "POST", "/quality/check"),
            ("app.routers.us.sync", "POST", "/refresh/AAPL"),
            ("app.routers.us.sync", "POST", "/sync/daily_quotes"),
            # R11 M-03/04/05: system.py 配置写操作/测试端点必须是 require_admin
            ("app.routers.config.system", "POST", "/reload"),
            ("app.routers.config.system", "POST", "/migrate-legacy"),
            ("app.routers.config.system", "POST", "/test"),
            # R10 M2 恢复: PUT /settings 必须是 require_admin
            ("app.routers.config.system", "PUT", "/settings"),
        ],
    )
    def test_write_endpoints_require_admin(self, module_path, method, subpath):
        """写操作端点必须使用 require_admin（不允许 get_current_user）。"""
        import importlib
        from fastapi.routing import APIRoute

        module = importlib.import_module(module_path)
        found = False
        for route in module.router.routes:
            if not isinstance(route, APIRoute):
                continue
            if method not in route.methods:
                continue
            if not _endpoint_matches(route.path, subpath):
                continue
            # 匹配此端点
            deps_admin = [
                d for d in route.dependant.dependencies
                if d.call.__name__ == "require_admin"
            ]
            assert deps_admin, (
                f"{module_path} {method} {route.path} 必须使用 require_admin"
            )
            found = True
            break
        assert found, f"{module_path} 未找到匹配 {method} {subpath} 的端点"


class TestUnauthenticatedBlocked:
    """未携带 token 访问所有端点应返回 401。"""

    @pytest.mark.parametrize("module_path,prefix", _ROUTER_SPECS)
    @pytest.mark.asyncio
    async def test_get_returns_401_without_token(self, module_path, prefix, anon_client, isolated_mongo_db):
        # 选择一个 GET 端点
        if "data" in module_path and "sync" not in module_path:
            path = f"{prefix}/dashboard"
        else:  # sync 模块
            path = f"{prefix}/sync/status"

        resp = await anon_client.get(path)
        assert resp.status_code == 401, (
            f"{module_path} GET {path} 未认证应返回 401，实际 {resp.status_code}"
        )


class TestNormalUserForbidden:
    """普通用户访问写操作应返回 403（真实 require_admin 拒绝）。"""

    @pytest.mark.parametrize(
        "module_path,sub_path",
        [
            ("app.routers.cn.data", "/api/cn/data/quality/check"),
            ("app.routers.hk.data", "/api/hk/data/quality/check"),
            ("app.routers.us.data", "/api/us/data/quality/check"),
        ],
    )
    @pytest.mark.asyncio
    async def test_quality_check_returns_403_for_normal_user(
        self, module_path, sub_path, user_client
    ):
        resp = await user_client.post(sub_path)
        assert resp.status_code == 403, (
            f"{module_path} POST /quality/check 普通用户应返回 403，实际 {resp.status_code}"
        )

    @pytest.mark.parametrize(
        "module_path,reset_path",
        [
            ("app.routers.cn.data", "/api/cn/data/sources/health/tushare/daily_quotes/reset"),
            ("app.routers.hk.data", "/api/hk/data/sources/health/tushare/daily_quotes/reset"),
            ("app.routers.us.data", "/api/us/data/sources/health/yfinance/daily_quotes/reset"),
        ],
    )
    @pytest.mark.asyncio
    async def test_circuit_breaker_reset_returns_403_for_normal_user(
        self, module_path, reset_path, user_client
    ):
        resp = await user_client.post(reset_path)
        assert resp.status_code == 403, (
            f"{module_path} POST {reset_path} 普通用户应返回 403，实际 {resp.status_code}"
        )
