"""routers 层测试共享 fixtures。

real_mongo_db 与用于独立测试整域结果的 patrol_db 复用 tests/data/conftest.py 的实现（连接真实 MongoDB 容器 +
双向 reset_client 防 SimulatedMongoDB 泄漏），这里仅做包内导入注册。
"""

from tests.data.conftest import patrol_db, real_mongo_db  # noqa: F401
