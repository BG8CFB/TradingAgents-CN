"""分析服务公共入口。模型配置与进度文案的内部规则由所属模块维护。

- providers   LLM 模型配置与 provider 解析 + create_analysis_config
- tasks       任务 CRUD/查询/统计搜索（TasksMixin）
- reports     报告抽取与持久化（ReportsMixin）
- prefetch    数据预取（PrefetchMixin）
- executor    后台执行编排（ExecutorMixin）
- service     AnalysisService 核心类与全局单例
"""

from app.services.analysis.providers import (
    create_analysis_config,
    get_provider_and_url_by_model_sync,
    get_provider_by_model_name,
    get_provider_by_model_name_sync,
)
from app.services.analysis.service import (
    AnalysisService,
    analysis_service,
    get_analysis_service,
)

__all__ = [
    "AnalysisService",
    "analysis_service",
    "create_analysis_config",
    "get_analysis_service",
    "get_provider_and_url_by_model_sync",
    "get_provider_by_model_name",
    "get_provider_by_model_name_sync",
]
