"""配置类测试临时设置当前进程环境，退出时只还原指定键。"""

import os
from contextlib import contextmanager


@contextmanager
def env_vars(mapping: dict[str, str | None]):
    """给定值只在当前作用域内生效，None 表示临时取消设置。"""
    original = {key: os.environ.get(key) for key in mapping}

    def apply(values):
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    try:
        apply(mapping)
        yield
    finally:
        apply(original)
