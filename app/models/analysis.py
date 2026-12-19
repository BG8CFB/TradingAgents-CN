"""
分析相关数据模型
"""

from datetime import datetime
from typing import Optional, List, Dict, Any
from zoneinfo import ZoneInfo
from pydantic import BaseModel, Field, ConfigDict, field_serializer, field_validator, model_validator
from enum import Enum
from bson import ObjectId
from .user import PyObjectId
from app.utils.timezone import now_tz


class AnalysisStatus(str, Enum):
    """分析状态枚举"""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class BatchStatus(str, Enum):
    """批次状态枚举"""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AnalysisParameters(BaseModel):
    """分析参数模型"""

    market_type: str = "A股"
    analysis_date: Optional[datetime] = None
    selected_analysts: List[str] = Field(default_factory=list)
    custom_prompt: Optional[str] = None
    include_sentiment: bool = True
    include_risk: bool = True
    language: str = "zh-CN"
    # 缺项在创建任务时按角色解析，旧快照中的显式模型名保持不变。
    analyst_model: Optional[str] = None
    debate_model: Optional[str] = None

    # 阶段配置
    phase2_enabled: bool = False
    phase2_debate_rounds: int = 2
    phase3_enabled: bool = False
    phase3_debate_rounds: int = 2
    phase4_enabled: bool = True  # 交易员始终执行
    phase4_debate_rounds: int = 1

    # 工作流通用化新参数（P5-c）：优先于上方 phaseN_* 旧字段，旧字段保留兼容映射
    selected_nodes: Optional[List[str]] = Field(
        default=None, description="选中节点（phase1 pool 子集，保序；优先于 selected_analysts）"
    )
    stage_overrides: Optional[Dict[str, Dict[str, Any]]] = Field(
        default=None,
        description="阶段覆盖 {stage_id: {enabled/rounds/concurrency}}，优先于 phaseN_* 旧字段",
    )

    # 投资期限（short=7/mid=20/long=60 交易日，映射见 app/core/horizons.py）
    horizon: Optional[str] = Field(
        default=None,
        description="投资期限档位 short/mid/long；None=未指定，结算按默认 7 交易日且不注入期限锚点（旧行为）",
    )

    @field_validator("horizon")
    @classmethod
    def _validate_horizon(cls, v: Optional[str]) -> Optional[str]:
        """非法档位直接 422；None 放行（旧客户端/队列旧任务兼容）。"""
        if v is None:
            return v
        allowed = {"short", "mid", "long"}
        if v not in allowed:
            raise ValueError(f"horizon 必须是 {'/'.join(sorted(allowed))} 之一，收到 {v!r}")
        return v

    @field_validator("analysis_date")
    @classmethod
    def _validate_analysis_date_not_future(cls, v: Optional[datetime]) -> Optional[datetime]:
        """分析日期不得晚于当前日期（按 Asia/Shanghai 本地日期比较，允许今天）。

        只靠前端 disabledDate 限制未来日期不够：直接调 API 传入未来日期会让
        分析上下文读到分析日之后的数据（前视泄漏）。
        """
        if v is None:
            return v
        tz = ZoneInfo("Asia/Shanghai")
        if v.tzinfo is not None:
            local_date = v.astimezone(tz).date()
        else:
            local_date = v.date()
        today = datetime.now(tz).date()
        if local_date > today:
            raise ValueError(
                f"analysis_date 不得晚于当前日期（Asia/Shanghai {today.isoformat()}），收到 {v}"
            )
        # analysis_date 表示自然日。带偏移值若原样入库，MongoDB 转成 UTC 时
        # 可能落在前一天，导致预取、模型和回看分别命中不同交易日。
        if v.tzinfo is not None:
            return datetime(local_date.year, local_date.month, local_date.day)
        return v

    # MCP工具
    mcp_enabled: bool = Field(default=False, description="是否启用 MCP 工具")
    mcp_tools: List[str] = Field(default_factory=list, description="兼容旧字段：MCP 工具ID列表")
    mcp_tool_ids: List[str] = Field(default_factory=list, description="MCP 工具ID列表（推荐字段）")

    historical_mode: bool = Field(
        default=False, description="显式时点验证。禁止未绑定基准日的外部工具，过去日期始终受限"
    )

    # 数据预拉取
    prefetch_data: bool = Field(
        default=True, description="分析前是否先从数据源拉取最新数据到标准库（关闭则直接使用库内已有数据）"
    )


class AnalysisResult(BaseModel):
    """分析结果模型"""

    analysis_id: Optional[str] = None
    summary: Optional[str] = None
    recommendation: Optional[str] = None
    confidence_score: Optional[float] = None
    risk_level: Optional[str] = None
    key_points: List[str] = Field(default_factory=list)
    detailed_analysis: Optional[Dict[str, Any]] = None
    charts: List[str] = Field(default_factory=list)
    tokens_used: int = 0
    execution_time: float = 0.0
    error_message: Optional[str] = None
    model_info: Optional[str] = None  # 🔥 添加模型信息字段


class AnalysisTask(BaseModel):
    """分析任务模型"""

    id: Optional[PyObjectId] = Field(default_factory=ObjectId, alias="_id")
    task_id: str = Field(..., description="任务唯一标识")
    batch_id: Optional[str] = None
    user_id: PyObjectId
    symbol: str = Field(..., description="6位股票代码")
    stock_code: Optional[str] = Field(None, description="股票代码(已废弃,使用symbol)")
    stock_name: Optional[str] = None
    status: AnalysisStatus = AnalysisStatus.PENDING

    progress: int = Field(default=0, ge=0, le=100, description="任务进度 0-100")

    # 时间戳
    created_at: datetime = Field(default_factory=now_tz)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    # 执行信息
    worker_id: Optional[str] = None
    parameters: AnalysisParameters = Field(default_factory=AnalysisParameters)
    result: Optional[AnalysisResult] = None

    # 重试机制
    retry_count: int = 0
    max_retries: int = 3
    last_error: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class AnalysisBatch(BaseModel):
    """分析批次模型"""

    id: Optional[PyObjectId] = Field(default_factory=ObjectId, alias="_id")
    batch_id: str = Field(..., description="批次唯一标识")
    user_id: PyObjectId
    title: str = Field(..., description="批次标题")
    description: Optional[str] = None
    status: BatchStatus = BatchStatus.PENDING

    # 任务统计
    total_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    cancelled_tasks: int = 0
    progress: int = Field(default=0, ge=0, le=100, description="整体进度 0-100")

    # 时间戳
    created_at: datetime = Field(default_factory=now_tz)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    # 配置参数
    parameters: AnalysisParameters = Field(default_factory=AnalysisParameters)

    # 结果摘要
    results_summary: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class StockInfo(BaseModel):
    """股票信息模型"""

    symbol: str = Field(..., description="6位股票代码")
    code: Optional[str] = Field(None, description="股票代码(已废弃,使用symbol)")
    name: str = Field(..., description="股票名称")
    market: str = Field(..., description="市场类型")
    industry: Optional[str] = None
    sector: Optional[str] = None
    market_cap: Optional[float] = None
    price: Optional[float] = None
    change_percent: Optional[float] = None


# API请求/响应模型


class SingleAnalysisRequest(BaseModel):
    """单股分析请求"""

    symbol: Optional[str] = Field(None, description="6位股票代码")
    stock_code: Optional[str] = Field(None, description="股票代码(已废弃,使用symbol)")
    workflow_slug: Optional[str] = Field(None, description="工作流 slug（缺省=默认工作流，由工作流管理页设置）")
    parameters: Optional[AnalysisParameters] = None

    @model_validator(mode="after")
    def _validate_symbol_present(self) -> "SingleAnalysisRequest":
        """确保 symbol 和 stock_code 至少一个非空。

        对比 AddFavoriteRequest 的 model_validator 做法：不允许两个符号字段
        同时为空，避免创建无意义空符号分析任务浪费后台资源。
        """
        if not (self.symbol and self.symbol.strip()) and not (self.stock_code and self.stock_code.strip()):
            raise ValueError("symbol 和 stock_code 不能同时为空，至少提供一个")
        return self

    def get_symbol(self) -> str:
        """获取股票代码(兼容旧字段)"""
        return self.symbol or self.stock_code or ""


class BatchAnalysisRequest(BaseModel):
    """批量分析请求"""

    title: str = Field(..., description="批次标题")
    description: Optional[str] = None
    symbols: Optional[List[str]] = Field(None, min_length=1, max_length=10, description="股票代码列表（最多10个）")
    stock_codes: Optional[List[str]] = Field(
        None, min_length=1, max_length=10, description="股票代码列表(已废弃,使用symbols，最多10个)"
    )
    workflow_slug: Optional[str] = Field(None, description="工作流 slug（缺省=默认工作流，由工作流管理页设置）")
    parameters: Optional[AnalysisParameters] = None

    def get_symbols(self) -> List[str]:
        """获取股票代码列表(兼容旧字段)"""
        return self.symbols or self.stock_codes or []

    def single_requests(self) -> List[SingleAnalysisRequest]:
        """按原顺序拆分批次，保留选定的工作流并隔离各股票的运行参数。"""
        return [
            SingleAnalysisRequest(
                symbol=symbol, stock_code=symbol, workflow_slug=self.workflow_slug,
                parameters=self.parameters.model_copy(deep=True) if self.parameters is not None else None,
            )
            for symbol in self.get_symbols()
        ]


class AnalysisTaskResponse(BaseModel):
    """分析任务响应"""

    task_id: str
    batch_id: Optional[str]
    symbol: str
    stock_code: Optional[str] = None  # 兼容字段
    stock_name: Optional[str]
    status: AnalysisStatus
    progress: int
    created_at: datetime
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    result: Optional[AnalysisResult]

    @field_serializer("created_at", "started_at", "completed_at")
    def serialize_datetime(self, dt: Optional[datetime], _info) -> Optional[str]:
        """序列化 datetime 为 ISO 8601 格式，保留时区信息"""
        if dt:
            return dt.isoformat()
        return None


class AnalysisBatchResponse(BaseModel):
    """分析批次响应"""

    batch_id: str
    title: str
    description: Optional[str]
    status: BatchStatus
    total_tasks: int
    completed_tasks: int
    failed_tasks: int
    progress: int
    created_at: datetime
    completed_at: Optional[datetime]

    @field_serializer("created_at", "completed_at")
    def serialize_datetime(self, dt: Optional[datetime], _info) -> Optional[str]:
        if dt:
            return dt.isoformat()
        return None


class AnalysisHistoryQuery(BaseModel):
    """分析历史查询参数"""

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1, le=100)
    symbol: Optional[str] = None
    status: Optional[str] = None
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None
