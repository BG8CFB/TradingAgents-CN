"""复盘记录与改进动作数据模型（方向五：学习进化机制）。

`review_records` 集合：验证任务人工审核/结算后生成的复盘草稿（可人工编辑 →
提交 → 审核通过），是知识条目的上游来源；
`improvement_actions` 集合：复盘衍生的改进动作，每项带可验证落点
（linked_commit / linked_file / verified_at）。

设计契约见 `docs/design/05-knowledge-learning.md` §3。
"""

from datetime import datetime
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

ReviewVerdict = Literal["accurate", "partial", "inaccurate"]
ReviewRecordStatus = Literal["draft", "submitted", "approved"]
ImprovementActionType = Literal[
    "data_gap", "prompt", "role", "rule", "flow", "screening", "other"
]
ImprovementActionStatus = Literal["open", "in_progress", "done", "rejected"]
ReviewControllableFactor = Literal["data", "prompt", "role", "rule", "flow", "screening", "other"]
ReviewUncontrollableFactor = Literal["external_event", "market_regime", "other"]

REVIEW_VERDICTS = ("accurate", "partial", "inaccurate")
REVIEW_RECORD_STATUSES = ("draft", "submitted", "approved")
IMPROVEMENT_ACTION_TYPES = (
    "data_gap",
    "prompt",
    "role",
    "rule",
    "flow",
    "screening",
    "other",
)
IMPROVEMENT_ACTION_STATUSES = ("open", "in_progress", "done", "rejected")


def _validate_date(value: Any, field_name: str) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError as e:
        raise ValueError(f"{field_name} 格式须为 YYYY-MM-DD，收到 {value!r}") from e


def _clean_list(values: Optional[List[str]], field_name: str, max_items: int = 20) -> List[str]:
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


class ReviewRecord(BaseModel):
    """复盘记录（`review_records` 集合文档形状）。"""

    record_id: str
    verification_id: Optional[str] = None
    source_review_version: Optional[str] = None
    source_reviewed_at: Optional[str] = None
    task_id: Optional[str] = None
    symbol: Optional[str] = None
    market: Optional[str] = None
    as_of_date: Optional[str] = None
    horizon: Optional[str] = None
    verdict: ReviewVerdict = "partial"
    why_right: str = ""
    why_wrong: str = ""
    controllable_factors: List[ReviewControllableFactor] = Field(default_factory=list)
    uncontrollable_factors: List[ReviewUncontrollableFactor] = Field(default_factory=list)
    summary: str = ""
    knowledge_entry_ids: List[str] = Field(default_factory=list)
    improvement_action_ids: List[str] = Field(default_factory=list)
    status: ReviewRecordStatus = "draft"
    created_by: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of(cls, v: Any) -> Optional[str]:
        return _validate_date(v, "as_of_date")

    @field_validator("knowledge_entry_ids", "improvement_action_ids")
    @classmethod
    def _clean_ids(cls, v: List[str]) -> List[str]:
        return _clean_list(v, "ids")


class ReviewRecordCreate(BaseModel):
    """手动创建复盘记录（或指定 verification_id 时走验证任务草稿）。"""

    verification_id: Optional[str] = None
    task_id: Optional[str] = None
    symbol: Optional[str] = None
    market: Optional[str] = None
    as_of_date: Optional[str] = None
    horizon: Optional[str] = None
    verdict: ReviewVerdict = "partial"
    why_right: str = Field(default="", max_length=8000)
    why_wrong: str = Field(default="", max_length=8000)
    controllable_factors: List[ReviewControllableFactor] = Field(default_factory=list)
    uncontrollable_factors: List[ReviewUncontrollableFactor] = Field(default_factory=list)
    summary: str = Field(default="", max_length=8000)

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of(cls, v: Any) -> Optional[str]:
        return _validate_date(v, "as_of_date")

    @field_validator("market")
    @classmethod
    def _validate_market(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return v
        m = str(v).strip().upper()
        if m not in ("CN", "HK", "US"):
            raise ValueError(f"market 必须是 CN/HK/US，收到 {v!r}")
        return m

    @field_validator("controllable_factors")
    @classmethod
    def _dedupe_ctrl(cls, v: List[str]) -> List[str]:
        return _clean_list(v, "controllable_factors")

    @field_validator("uncontrollable_factors")
    @classmethod
    def _dedupe_unctrl(cls, v: List[str]) -> List[str]:
        return _clean_list(v, "uncontrollable_factors")


class ReviewRecordUpdate(BaseModel):
    """编辑复盘记录（仅 draft/submitted 允许；approved 不可改）。"""

    verdict: Optional[ReviewVerdict] = None
    why_right: Optional[str] = Field(default=None, max_length=8000)
    why_wrong: Optional[str] = Field(default=None, max_length=8000)
    controllable_factors: Optional[List[ReviewControllableFactor]] = None
    uncontrollable_factors: Optional[List[ReviewUncontrollableFactor]] = None
    summary: Optional[str] = Field(default=None, max_length=8000)
    symbol: Optional[str] = None
    market: Optional[str] = None
    as_of_date: Optional[str] = None
    horizon: Optional[str] = None

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of(cls, v: Any) -> Optional[str]:
        return _validate_date(v, "as_of_date")

    @field_validator("controllable_factors", "uncontrollable_factors")
    @classmethod
    def _dedupe(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        return _clean_list(v, "factors")


class ImprovementAction(BaseModel):
    """改进动作（`improvement_actions` 集合文档形状）。"""

    action_id: str
    review_record_id: str
    type: ImprovementActionType = "other"
    target: Optional[str] = None
    description: str = ""
    acceptance: Optional[str] = None
    status: ImprovementActionStatus = "open"
    linked_commit: Optional[str] = None
    linked_file: Optional[str] = None
    verified_at: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""

    @field_validator("verified_at", mode="before")
    @classmethod
    def _validate_verified_at(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        raw = str(v).strip()
        if not raw:
            return None
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as e:
            raise ValueError(f"verified_at 须为 ISO 时间串，收到 {v!r}") from e
        return raw


class ImprovementActionCreate(BaseModel):
    """创建改进动作请求。"""

    type: ImprovementActionType = "other"
    target: Optional[str] = Field(default=None, max_length=300)
    description: str = Field(min_length=1, max_length=8000)
    acceptance: Optional[str] = Field(default=None, max_length=4000)
    status: ImprovementActionStatus = "open"
    linked_commit: Optional[str] = Field(default=None, max_length=100)
    linked_file: Optional[str] = Field(default=None, max_length=500)
    verified_at: Optional[str] = None

    @field_validator("description")
    @classmethod
    def _clean_desc(cls, v: str) -> str:
        s = str(v).strip()
        if not s:
            raise ValueError("description 不能为空")
        return s

    @field_validator("verified_at", mode="before")
    @classmethod
    def _validate_verified_at(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        raw = str(v).strip()
        if not raw:
            return None
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as e:
            raise ValueError(f"verified_at 须为 ISO 时间串，收到 {v!r}") from e
        return raw


class ImprovementActionUpdate(BaseModel):
    """更新改进动作请求（状态/关联 commit/file/验证时间等）。"""

    type: Optional[ImprovementActionType] = None
    target: Optional[str] = Field(default=None, max_length=300)
    description: Optional[str] = Field(default=None, min_length=1, max_length=8000)
    acceptance: Optional[str] = Field(default=None, max_length=4000)
    status: Optional[ImprovementActionStatus] = None
    linked_commit: Optional[str] = Field(default=None, max_length=100)
    linked_file: Optional[str] = Field(default=None, max_length=500)
    verified_at: Optional[str] = None

    @field_validator("verified_at", mode="before")
    @classmethod
    def _validate_verified_at(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        raw = str(v).strip()
        if not raw:
            return None
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as e:
            raise ValueError(f"verified_at 须为 ISO 时间串，收到 {v!r}") from e
        return raw


class PromoteRequest(BaseModel):
    """由复盘记录晋升为知识条目请求（字段缺省时由记录推导）。"""

    lesson: Optional[str] = Field(default=None, max_length=20000)
    category: Optional[str] = None
    sub_category: Optional[str] = Field(default=None, max_length=100)
    detail: Optional[str] = Field(default=None, max_length=4000)
    tags: Optional[List[str]] = None
    applicability: Optional[dict] = None
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    origin: Optional[Literal["auto_draft", "human"]] = None
    industry: Optional[str] = None
    market_regime: Optional[str] = None
    strategy: Optional[str] = None

    @field_validator("valid_from", "valid_until", mode="before")
    @classmethod
    def _validate_dates(cls, v: Any, info) -> Optional[str]:
        return _validate_date(v, info.field_name)


class ReviewRecordListOut(BaseModel):
    """复盘记录分页列表。"""

    items: List[dict] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20


class ReviewRecordCreateResponse(BaseModel):
    """创建/晋升等接口响应占位（保持 dict 输出兼容）。"""

    record: dict = Field(default_factory=dict)
    extra: dict[str, Any] = Field(default_factory=dict)
