"""数据层复用应用当前的 Redis 连接，随生命周期切换，未初始化时允许降级。"""

from app.core.redis_client import get_optional_redis as get_redis

__all__ = ["get_redis", "reset_client"]


def reset_client() -> None:
    """兼容旧调用方的清理钩子。数据层不再持有客户端，真正的关闭由应用连接管理器负责。"""
