"""隔离配置持久化测试的环境与文件，不使用应用运行目录。"""

import pytest

from tests.utils.environment import env_vars


@pytest.fixture
def isolated_service_files(tmp_path):
    """临时文件仅在当前用例有效，恢复进程环境和持久化路径。"""
    from app.services import secret_service

    original = secret_service._FALLBACK_FILE
    temporary = tmp_path / "fallback.json"
    with env_vars(dict.fromkeys(secret_service._ENV_MAP.values())):
        secret_service._FALLBACK_FILE = temporary
        try:
            yield temporary
        finally:
            secret_service._FALLBACK_FILE = original
            temporary.unlink(missing_ok=True)
