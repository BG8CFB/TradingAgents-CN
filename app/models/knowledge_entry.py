"""经验知识条目数据模型（方向五：学习进化机制与知识库）。

`knowledge_entries` 集合：可审核、可检索、可失效、有版本的历史经验条目；
`knowledge_entry_revisions` 集合：编辑时的历史版本快照（entry_id + version + snapshot）。

设计契约见 `docs/design/05-knowledge-learning.md` §2/§4。
"""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# ── 枚举 ────────────────────────────────────────────────────────────────────

ErrorCategory = Literal[
    "data_missing",
    "info_lag",
    "reasoning_bias",
    "rule_defect",
    "external_event",
    "model_limitation",
    "other",
]
SuccessCategory = Literal[
    "data_missing",
    "info_lag",
    "reasoning_bias",
    "rule_defect",
    "external_event",
    "model_limitation",
    "other",
]
AttributionCategory = Literal[
    "data_missing",
    "info_lag",
    "reasoning_bias",
    "rule_defect",
    "external_event",
    "model_limitation",
    "other",
]
ATTRIBUTION_CATEGORIES = (
    "data_missing",
    "info_lag",
    "reasoning_bias",
    "rule_defect",
    "external_event",
    "model_limitation",
    "other",
)

ControllableFactor = Literal["data", "prompt", "role", "rule", "flow", "screening", "other"]
UncontrollableFactor = Literal["external_event", "market_regime", "other"]
CONTROLLABLE_FACTORS = ("data", "prompt", "role", "rule", "flow", "screening", "other")
UNCONTROLLABLE_FACTORS = ("external_event", "market_regime", "other")

KnowledgeSourceType = Literal["analysis", "verification", "review"]
KnowledgeReviewStatus = Literal[
    "draft",
    "pending_review",
    "approved",
    "rejected",
    "expired",
    "merged",
]
KnowledgeOrigin = Literal["auto_draft", "human"]
KnowledgeReviewAction = Literal["submit", "approve", "reject", "reopen"]

REVIEW_STATUSES = (
    "draft",
    "pending_review",
    "approved",
    "rejected",
    "expired",
    "merged",
)


def _validate_iso_date(value: Any, field_name: str) -> Optional[str]:
    """校验 YYYY-MM-DD（或可转换为日期的 ISO 串），返回 YYYY-MM-DD。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError as e:
        raise ValueError(f"{field_name} 格式须为 YYYY-MM-DD，收到 {value!r}") from e


def _clean_str_list(values: Optional[List[str]], field_name: str, max_items: int = 50) -> List[str]:
    out: List[str] = []
    for item in values or []:
        s = str(item).strip()
        if not s:
            raise ValueError(f"{field_name} 不能包含空字符串")
        if s not in out:
            out.append(s)
    if len(out) > max_items:
        raise ValueError(f"{field_name} 最多 {max_items} 条")
    return out


# ── 子结构 ──────────────────────────────────────────────────────────────────


class KnowledgeSource(BaseModel):
    """条目来源（分析/验证/复盘）。"""

    type: KnowledgeSourceType = "analysis"
    task_id: Optional[str] = None
    verification_id: Optional[str] = None
    review_record_id: Optional[str] = None
    symbol: Optional[str] = None
    market: Optional[str] = None
    as_of_date: Optional[str] = None

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of(cls, v: Any) -> Optional[str]:
        return _validate_iso_date(v, "source.as_of_date")

    @field_validator("market")
    @classmethod
    def _validate_market(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return v
        m = str(v).strip().upper()
        if m not in ("CN", "HK", "US"):
            raise ValueError(f"source.market 必须是 CN/HK/US，收到 {v!r}")
        return m

    @field_validator("task_id", "verification_id", "review_record_id", "symbol")
    @classmethod
    def _strip_optional(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s or None


class KnowledgeScene(BaseModel):
    """场景描述：市场状态、行业、期限、策略与标签。"""

    market_regime: Optional[str] = Field(default=None, max_length=100)
    industry: Optional[str] = Field(default=None, max_length=100)
    horizon: Optional[str] = Field(default=None, max_length=32)
    strategy: Optional[str] = Field(default=None, max_length=100)
    tags: List[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: List[str]) -> List[str]:
        return _clean_str_list(v, "scene.tags")


class KnowledgeAttribution(BaseModel):
    """归因分类。"""

    category: AttributionCategory = "other"
    sub_category: Optional[str] = Field(default=None, max_length=100)
    detail: Optional[str] = Field(default=None, max_length=4000)


class KnowledgeApplicability(BaseModel):
    """适用范围。"""

    markets: List[str] = Field(default_factory=list)
    industries: List[str] = Field(default_factory=list)
    horizons: List[str] = Field(default_factory=list)
    strategies: List[str] = Field(default_factory=list)

    @field_validator("markets", "industries", "horizons", "strategies")
    @classmethod
    def _clean(cls, v: List[str]) -> List[str]:
        return _clean_str_list(v, "applicability")


# ── 知识条目 ────────────────────────────────────────────────────────────────


class KnowledgeEntry(BaseModel):
    """知识条目（`knowledge_entries` 集合文档形状 / API 输出）。"""

    entry_id: str
    source: KnowledgeSource = Field(default_factory=KnowledgeSource)
    scene: KnowledgeScene = Field(default_factory=KnowledgeScene)
    attribution: KnowledgeAttribution = Field(default_factory=KnowledgeAttribution)
    lesson: str = ""
    applicability: KnowledgeApplicability = Field(default_factory=KnowledgeApplicability)
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    tags: List[str] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)
    review_status: KnowledgeReviewStatus = "draft"
    superseded_by: Optional[str] = None
    conflict_with: List[str] = Field(default_factory=list)
    origin: KnowledgeOrigin = "human"
    citation_count: int = Field(default=0, ge=0)
    created_at: str = ""
    updated_at: str = ""
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None

    @field_validator("valid_from", "valid_until", mode="before")
    @classmethod
    def _validate_dates(cls, v: Any, info) -> Optional[str]:
        return _validate_iso_date(v, info.field_name)

    @field_validator("lesson")
    @classmethod
    def _clean_lesson(cls, v: str) -> str:
        return str(v).strip()

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: List[str]) -> List[str]:
        return _clean_str_list(v, "tags")

    @field_validator("conflict_with")
    @classmethod
    def _clean_conflict(cls, v: List[str]) -> List[str]:
        return _clean_str_list(v, "conflict_with")

    @model_validator(mode="after")
    def _validate_validity_window(self) -> "KnowledgeEntry":
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            raise ValueError(
                f"valid_from({self.valid_from}) 不得晚于 valid_until({self.valid_until})"
            )
        return self


class KnowledgeEntryCreate(BaseModel):
    """创建 / 生成知识条目请求。"""

    source: KnowledgeSource = Field(default_factory=KnowledgeSource)
    scene: KnowledgeScene = Field(default_factory=KnowledgeScene)
    attribution: KnowledgeAttribution = Field(default_factory=KnowledgeAttribution)
    lesson: str = Field(min_length=1, max_length=20000)
    applicability: KnowledgeApplicability = Field(default_factory=KnowledgeApplicability)
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    tags: List[str] = Field(default_factory=list)
    origin: KnowledgeOrigin = "human"
    review_status: KnowledgeReviewStatus = "draft"

    @field_validator("lesson")
    @classmethod
    def _clean_lesson(cls, v: str) -> str:
        s = str(v).strip()
        if not s:
            raise ValueError("lesson 不能为空")
        return s

    @field_validator("valid_from", "valid_until", mode="before")
    @classmethod
    def _validate_dates(cls, v: Any, info) -> Optional[str]:
        return _validate_iso_date(v, info.field_name)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: List[str]) -> List[str]:
        return _clean_str_list(v, "tags")

    @model_validator(mode="after")
    def _validate_window(self) -> "KnowledgeEntryCreate":
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            raise ValueError(
                f"valid_from({self.valid_from}) 不得晚于 valid_until({self.valid_until})"
            )
        return self


class KnowledgeEntryUpdate(BaseModel):
    """编辑知识条目（未提交字段不变；编辑成功递增 version 并写修订快照）。"""

    source: Optional[KnowledgeSource] = None
    scene: Optional[KnowledgeScene] = None
    attribution: Optional[KnowledgeAttribution] = None
    lesson: Optional[str] = Field(default=None, min_length=1, max_length=20000)
    applicability: Optional[KnowledgeApplicability] = None
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    tags: Optional[List[str]] = None
    origin: Optional[KnowledgeOrigin] = None

    @field_validator("lesson")
    @classmethod
    def _clean_lesson(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            raise ValueError("lesson 不能为空")
        return s

    @field_validator("valid_from", "valid_until", mode="before")
    @classmethod
    def _validate_dates(cls, v: Any, info) -> Optional[str]:
        return _validate_iso_date(v, info.field_name)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        return _clean_str_list(v, "tags")


class KnowledgeEntryRevision(BaseModel):
    """条目修订历史快照。"""

    entry_id: str
    version: int = Field(ge=1)
    snapshot: Dict[str, Any] = Field(default_factory=dict)
    actor: Optional[str] = None
    created_at: str = ""


class KnowledgeEntryListOut(BaseModel):
    """条目分页列表。"""

    items: List[Dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20


# ── 审核 / 生命周期请求 ─────────────────────────────────────────────────────

class KnowledgeReviewRequest(BaseModel):
    """审核动作请求（submit / approve / reject / reopen）。"""

    action: KnowledgeReviewAction
    comment: Optional[str] = Field(default=None, max_length=2000)


class ExpireRequest(BaseModel):
    """手动失效请求（body 可空）。"""

    reason: Optional[str] = Field(default=None, max_length=500)


class MergeRequest(BaseModel):
    """合并请求：当前条目被 target_entry_id 替代。"""

    target_entry_id: str = Field(min_length=1)


class ConflictRequest(BaseModel):
    """冲突标记请求：与 other_entry_id 建立双向 conflict_with。"""

    other_entry_id: str = Field(min_length=1)


# ── 检索与注入 ──────────────────────────────────────────────────────────────


class SearchEntriesRequest(BaseModel):
    """知识条目检索请求（语义/过滤 + as-of 防前视 + 注入控制）。"""

    query: str = Field(default="", max_length=2000)
    as_of: Optional[str] = None
    symbol: Optional[str] = None
    market: Optional[str] = None
    industry: Optional[str] = None
    horizon: Optional[str] = None
    attribution_category: Optional[AttributionCategory] = None
    tag: Optional[str] = None
    source_type: Optional[KnowledgeSourceType] = None
    top_k: int = Field(default=3, ge=1, le=20)
    max_chars: int = Field(default=1500, ge=50, le=20000)
    min_score: float = Field(default=0.35, ge=0.0, le=1.0)

    @field_validator("as_of")
    @classmethod
    def _validate_as_of(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        raw = str(v).strip()
        if not raw:
            return None
        # 允许 YYYY-MM-DD 或完整 ISO 时间串
        candidate = raw.replace("Z", "+00:00")
        try:
            datetime.fromisoformat(candidate)
        except ValueError:
            _validate_iso_date(raw, "as_of")
        return raw

    @field_validator("market")
    @classmethod
    def _validate_market(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        m = str(v).strip().upper()
        if m not in ("CN", "HK", "US"):
            raise ValueError(f"market 必须是 CN/HK/US，收到 {v!r}")
        return m


class InjectionLog(BaseModel):
    """知识注入台账记录（`knowledge_injection_logs` 集合）。"""

    task_id: Optional[str] = None
    agent_key: Optional[str] = None
    symbol: Optional[str] = None
    as_of: Optional[str] = None
    entry_ids: List[str] = Field(default_factory=list)
    scores: List[float] = Field(default_factory=list)
    injected_chars: int = Field(default=0, ge=0)
    created_at: str = ""
    created_ts: float = 0.0
