"""预测验证与复盘数据模型（方向四）。

`verification_tasks` 集合：历史时点隔离分析 → 对照真实走势 → 自动初步评分 →
人工审核的完整生命周期记录。channel 固定 `backtest`，并在 `decision_settlements`
同步一条 `channel="backtest"` 记录供结算记分卡复用（见
`docs/design/04-prediction-validation.md` §2）。
"""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

VerificationStatus = Literal["pending", "running", "analyzed", "scored", "reviewed", "failed"]
VerificationMarket = Literal["CN", "HK", "US"]
VerificationHorizon = Literal["short", "mid", "long"]
VerificationVerdict = Literal["accurate", "partial", "inaccurate"]
ReviewStatus = Literal["pending", "reviewed"]
RangeMode = Literal["target_based", "return_band"]
TradeSignal = Literal["Buy", "Sell", "Hold"]

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# 可控因素枚举（键为落库/API 口径，值为前端展示文案；中文标签同样可提交并归一为键）
CONTROLLABLE_FACTOR_LABELS: Dict[str, str] = {
    "data_missing": "数据缺失",
    "info_lag": "信息滞后",
    "reasoning_bias": "推理偏差",
    "rule_defect": "规则缺陷",
    "external_event": "外部事件",
    "model_limit": "模型局限",
    "other": "其他",
}
_FACTOR_LABEL_TO_KEY = {label: key for key, label in CONTROLLABLE_FACTOR_LABELS.items()}


def normalize_controllable_factor(value: str) -> str:
    """把可控因素（键或中文标签）归一为枚举键；非法值抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError(f"可控因素必须是字符串，收到 {type(value).__name__}")
    raw = value.strip()
    if raw in CONTROLLABLE_FACTOR_LABELS:
        return raw
    if raw in _FACTOR_LABEL_TO_KEY:
        return _FACTOR_LABEL_TO_KEY[raw]
    allowed = "/".join(CONTROLLABLE_FACTOR_LABELS.keys())
    raise ValueError(f"可控因素 {value!r} 非法，必须是以下之一：{allowed}")


def today_shanghai() -> date:
    """当前 Asia/Shanghai 日期（as_of_date 上界校验用）。"""
    return datetime.now(SHANGHAI_TZ).date()


def parse_as_of_date(value: Any) -> str:
    """校验并归一 as_of_date 为 YYYY-MM-DD；不得晚于今天（Asia/Shanghai）。"""
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    else:
        raw = str(value or "").strip()
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError as e:
            raise ValueError(f"as_of_date 格式须为 YYYY-MM-DD，收到 {value!r}") from e
    today = today_shanghai()
    if day > today:
        raise ValueError(f"as_of_date 不得晚于今天（Asia/Shanghai {today.isoformat()}），收到 {day.isoformat()}")
    return day.isoformat()


def normalize_strict_bool(value: Any) -> bool:
    """仅接受原生 bool；字符串、数字、None 等其他类型一律归为 False。"""
    return value if isinstance(value, bool) else False


def normalize_degraded_inputs(value: Any) -> List[str]:
    """清洗降级输入标签：仅保留非空字符串，去除首尾空白并按首次出现去重。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        label = item.strip()
        if label and label not in out:
            out.append(label)
    return out


class VerificationParameters(BaseModel):
    """分析参数（workflow_slug / selected_nodes / stage_overrides 等直通分析管线）。

    range_mode / return_band_pct 为区间命中口径参数；extra=allow 保留其他分析参数。
    """

    workflow_slug: Optional[str] = None
    selected_nodes: Optional[List[str]] = None
    stage_overrides: Optional[Dict[str, Dict[str, Any]]] = None
    horizon: Optional[VerificationHorizon] = None
    range_mode: RangeMode = "target_based"
    return_band_pct: float = Field(default=5.0, gt=0, le=100)

    model_config = {"extra": "allow"}

    @field_validator("selected_nodes")
    @classmethod
    def _clean_nodes(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        cleaned = [str(n).strip() for n in v if str(n).strip()]
        return cleaned or None


class CreateVerificationRequest(BaseModel):
    """创建验证任务请求。"""

    symbol: str = Field(min_length=1, max_length=32, description="标的代码")
    market: VerificationMarket = Field(default="CN", description="市场 CN/HK/US")
    as_of_date: str = Field(description="历史分析截止日 YYYY-MM-DD（不得晚于今天 Asia/Shanghai）")
    horizon: VerificationHorizon = Field(default="short", description="期限 short/mid/long")
    parameters: VerificationParameters = Field(default_factory=VerificationParameters)

    @field_validator("symbol")
    @classmethod
    def _clean_symbol(cls, v: str) -> str:
        s = str(v).strip()
        if not s:
            raise ValueError("symbol 不能为空")
        return s

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of_date(cls, v: Any) -> str:
        return parse_as_of_date(v)

    @model_validator(mode="after")
    def _validate_parameters_horizon(self) -> "CreateVerificationRequest":
        if self.parameters.horizon and self.parameters.horizon != self.horizon:
            raise ValueError(
                f"parameters.horizon({self.parameters.horizon}) 与顶层 horizon({self.horizon}) 不一致"
            )
        return self


class ReviewRequest(BaseModel):
    """提交人工审核请求（verdict/reason/factors/review_status）。"""

    verdict: VerificationVerdict
    reason: str = Field(min_length=1, max_length=4000)
    controllable_factors: List[str] = Field(default_factory=list)
    uncontrollable_factors: List[str] = Field(default_factory=list)
    review_status: ReviewStatus = "reviewed"

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, v: str) -> str:
        s = str(v).strip()
        if not s:
            raise ValueError("审核理由 reason 不能为空")
        return s

    @field_validator("controllable_factors")
    @classmethod
    def _validate_factors(cls, v: List[str]) -> List[str]:
        out: List[str] = []
        for item in v:
            key = normalize_controllable_factor(item)
            if key not in out:
                out.append(key)
        return out

    @field_validator("uncontrollable_factors")
    @classmethod
    def _clean_uncontrollable(cls, v: List[str]) -> List[str]:
        out: List[str] = []
        for item in v:
            s = str(item).strip()
            if not s:
                raise ValueError("不可控因素不能为空字符串")
            if len(s) > 100:
                raise ValueError(f"不可控因素过长（>100 字符）：{s[:20]}…")
            if s not in out:
                out.append(s)
        if len(out) > 20:
            raise ValueError("不可控因素最多 20 条")
        return out


class DecisionOut(BaseModel):
    """当时视角结论（从隔离分析结果提取）。"""

    signal: Optional[TradeSignal] = None
    confidence: Optional[float] = Field(default=None, description="0-100")
    target_price: Optional[float] = None
    stop_loss: Optional[float] = None
    summary: Optional[str] = None
    key_indicators: Dict[str, Any] = Field(default_factory=dict)
    signal_source: Optional[str] = None
    degraded: bool = Field(default=False, description="结构化汇总是否处于降级状态")
    degraded_inputs: List[str] = Field(
        default_factory=list, description="失败或降级的输入标签（清洗后的非空字符串）"
    )
    summary_fallback: bool = Field(
        default=False, description="汇总节点自身失败并返回占位摘要（占位信号/置信度/价格不作为真实结果）"
    )

    @field_validator("degraded", "summary_fallback", mode="before")
    @classmethod
    def _strict_bool(cls, v: Any) -> bool:
        return normalize_strict_bool(v)

    @field_validator("degraded_inputs", mode="before")
    @classmethod
    def _clean_degraded_inputs(cls, v: Any) -> List[str]:
        return normalize_degraded_inputs(v)

    model_config = {"extra": "allow"}


class PrelimScoreOut(BaseModel):
    """自动初步评分。"""

    direction_hit: Optional[bool] = None
    direction_hit_vs_benchmark: Optional[bool] = None
    range_hit: Optional[bool] = None
    confidence_calibrated: Optional[bool] = None
    confidence: Optional[float] = Field(default=None, description="归一后的 0-100 置信度")
    range_mode: Optional[str] = None
    range_band_pct: Optional[float] = None

    model_config = {"extra": "allow"}


class WindowQuoteOut(BaseModel):
    """持有期日线 K 线快照（不复权原价，按 trade_date 升序）。"""

    trade_date: str
    open: float
    high: float
    low: float
    close: float


class OutcomeOut(BaseModel):
    """真实结果对照（含区间事件摘要与持有期 K 线快照）。"""

    settlement_status: Optional[Literal["pending", "settled", "unfillable"]] = None
    entry_date: Optional[str] = None
    entry_price: Optional[float] = None
    exit_date: Optional[str] = None
    exit_price: Optional[float] = None
    return_pct: Optional[float] = None
    benchmark_symbol: Optional[str] = None
    bench_entry: Optional[float] = None
    bench_exit: Optional[float] = None
    benchmark_return_pct: Optional[float] = None
    alpha_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = Field(
        default=None, description="持有期最大回撤（%，峰值到谷值，≤0）"
    )
    actual_direction: Optional[str] = None
    failure_reason: Optional[str] = None
    events: List[Dict[str, Any]] = Field(default_factory=list)
    events_total: Optional[int] = Field(
        default=None, description="事件截取前的可见总条数（旧记录可能缺失，缺失不能视为已完整覆盖）"
    )
    event_errors: List[str] = Field(
        default_factory=list, description="事件读取失败的域名列表（corporate_actions/news）"
    )
    window_quotes: Optional[List[WindowQuoteOut]] = Field(
        default=None, description="持有期 K 线快照（不复权原价，按 trade_date 升序）"
    )

    model_config = {"extra": "allow"}


class ReviewOut(BaseModel):
    """人工审核记录。"""

    verdict: Optional[VerificationVerdict] = None
    reason: str = ""
    controllable_factors: List[str] = Field(default_factory=list)
    uncontrollable_factors: List[str] = Field(default_factory=list)
    review_status: ReviewStatus = "pending"
    reviewer: Optional[str] = None
    reviewed_at: Optional[str] = None

    model_config = {"extra": "allow"}


def _default_review() -> ReviewOut:
    return ReviewOut()


class VerificationTaskOut(BaseModel):
    """验证任务 API 输出形状（与 verification_tasks 文档对齐）。"""

    task_id: str
    user_id: str
    symbol: str
    market: VerificationMarket
    as_of_date: str
    horizon: VerificationHorizon
    horizon_days: int
    parameters: Dict[str, Any] = Field(default_factory=dict)
    status: VerificationStatus = "pending"
    analysis_task_id: Optional[str] = None
    report_id: Optional[str] = None
    decision: Optional[DecisionOut] = None
    data_cutoff: Optional[str] = None
    outcome: Optional[OutcomeOut] = None
    prelim_score: Optional[PrelimScoreOut] = None
    review: ReviewOut = Field(default_factory=_default_review)
    channel: str = "backtest"
    error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_serializer("created_at", "updated_at")
    def _serialize_dt(self, dt: Optional[datetime], _info) -> Optional[str]:
        return dt.isoformat() if dt else None

    model_config = {"extra": "ignore"}


class VerificationTaskListOut(BaseModel):
    """验证任务分页列表。"""

    items: List[VerificationTaskOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20


class CalibrationBucketOut(BaseModel):
    """置信度分桶校准点（与 settlement 记分卡同一口径：0-100 置信度）。"""

    bucket: str
    count: int = 0
    avg_confidence: Optional[float] = None
    hit_rate: Optional[float] = None
    avg_probability: Optional[float] = None


class HorizonVerificationStatOut(BaseModel):
    """按期限分组统计。"""

    horizon: str
    total: int = 0
    settled: int = 0
    hit_n: int = 0
    hit_rate: Optional[float] = None
    hit_ci: Optional[Dict[str, float]] = None
    range_n: int = 0
    range_hit_rate: Optional[float] = None
    avg_return_pct: Optional[float] = None


class MarketVerificationStatOut(BaseModel):
    """按市场分组统计。"""

    market: str
    total: int = 0
    settled: int = 0
    hit_n: int = 0
    hit_rate: Optional[float] = None
    range_n: int = 0
    range_hit_rate: Optional[float] = None


class VerdictStatOut(BaseModel):
    """按人工审核判定分组统计。"""

    verdict: str
    count: int = 0
    ratio: Optional[float] = None
    hit_n: int = 0
    hit_rate: Optional[float] = None


class VerificationStatisticsOut(BaseModel):
    """验证统计看板输出。"""

    filters: Dict[str, Any] = Field(default_factory=dict)
    total: int = 0
    settled_count: int = Field(default=0, description="已结算样本（status scored/reviewed 且 settlement_status=settled）")
    not_due_count: int = Field(default=0, description="分析完成、有有效方向但尚未评分的样本")
    no_signal_count: int = Field(default=0, description="分析完成、无有效交易方向且不参与评分的样本")
    pending_count: int = Field(default=0, description="排队/执行中样本")
    unfillable_count: int = Field(default=0, description="不可成交样本")
    failed_count: int = 0
    hold_count: int = Field(default=0, description="已结算 Hold 样本（不计入方向命中率）")
    reviewed_count: int = 0
    hit_n: int = 0
    hit_rate: Optional[float] = None
    hit_ci: Optional[Dict[str, float]] = Field(default=None, description="Wilson 95% 置信区间")
    benchmark_hit_n: int = 0
    benchmark_hit_rate: Optional[float] = None
    range_n: int = 0
    range_hit_rate: Optional[float] = None
    avg_return_pct: Optional[float] = None
    median_return_pct: Optional[float] = None
    avg_alpha_pct: Optional[float] = None
    alpha_n: int = 0
    calibration: List[CalibrationBucketOut] = Field(default_factory=list)
    brier_score: Optional[float] = None
    ece: Optional[float] = None
    calibration_n: int = 0
    by_horizon: List[HorizonVerificationStatOut] = Field(default_factory=list)
    by_market: List[MarketVerificationStatOut] = Field(default_factory=list)
    by_verdict: List[VerdictStatOut] = Field(default_factory=list)
