"""routers 层测试共享 fixtures。

需要完整索引或巡检整域结果的用例复用数据层 fixture。
只要求空库的路由用例直接使用根目录的 isolated_mongo_db。
"""

from tests.data.conftest import patrol_db, real_mongo_db  # noqa: F401
