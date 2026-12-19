"""工作流 CRUD（workflow_specs 集合，设计文档 §7 API 表 + §5.4 管理页操作）。

- 内置工作流只读：PUT/DELETE 403（定制路径 = 复制出自定义副本后编辑）
- 自定义工作流删除 = 软删除（tombstone），历史任务 workflow_snapshot 回放不受影响
- validate：编辑器保存前校验（schema + 结构规则，错误定位字段路径，恒 200）
- validate-run：分析页裁剪的轻量编译校验（selected_nodes/stage_overrides 可行性）
- 设为默认：system_configs.system_settings.default_workflow_slug（任务创建缺省工作流）
- 版本历史/回滚、克隆、启停、试运行、按工作流运行记录（设计文档 06-workflow-engine §3.4/§3.5）
"""

import copy
import logging
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path as FastAPIPath, Query
from pydantic import BaseModel, Field, ValidationError

from app.core.response import safe_error_message
from app.engine.orchestrator.workflow import store
from app.engine.orchestrator.workflow.loader import (
    WorkflowLoadError,
    check_required_inputs,
    default_workflow_slug,
    load_analysis_workflow,
)
from app.engine.orchestrator.workflow.seeds import agent_spec_hash
from app.engine.orchestrator.workflow.spec import StageOverride, WorkflowSpec
from app.engine.orchestrator.workflow.validator import WorkflowValidationError, validate
from app.routers.auth_db import get_current_user, require_admin
from app.services.workflow_run_service import workflow_timestamp

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workflows", tags=["Workflows"])

# 工作流 slug 合法格式：小写字母/数字起头，仅含小写字母、数字、连字符、下划线
_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _actor(user: Optional[dict]) -> Optional[str]:
    """审计记录的操作者标识（用户名优先，回退用户 id）。"""
    if not isinstance(user, dict):
        return None
    return user.get("username") or user.get("id")


def _parse_spec(payload: Dict[str, Any]) -> WorkflowSpec:
    """payload dict → WorkflowSpec（自定义工作流恒 builtin=false）。失败抛 400。"""
    try:
        spec = WorkflowSpec.model_validate(payload)
    except ValidationError as e:
        errors = ["{}: {}".format(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in e.errors()]
        raise HTTPException(status_code=400, detail={"errors": errors}) from e
    if spec.builtin:
        spec = spec.model_copy(update={"builtin": False})
    return spec


def _validate_or_400(spec: WorkflowSpec) -> None:
    """结构校验（自定义工作流不做 registry 锚点校验，见 validator.validate_or_raise）。"""
    errors = validate(spec)
    if errors:
        raise HTTPException(status_code=400, detail={"errors": errors})


def _require_doc(slug: str) -> Dict[str, Any]:
    doc = store.get_workflow_doc(slug)
    if doc is None or doc.get("deleted"):
        raise HTTPException(status_code=404, detail=f"工作流不存在: {slug}")
    return doc


def _require_custom(slug: str) -> Dict[str, Any]:
    doc = _require_doc(slug)
    if doc.get("builtin"):
        raise HTTPException(
            status_code=403,
            detail=f"内置工作流不可修改/删除（复制为自定义副本后编辑）: {slug}",
        )
    return doc


class ValidateRunPayload(BaseModel):
    """分析页裁剪校验入参（CompileParams 的可序列化投影）"""

    workflow_slug: str = Field(..., min_length=1)
    selected_nodes: Optional[List[str]] = None
    stage_overrides: Dict[str, StageOverride] = Field(default_factory=dict)


class ClonePayload(BaseModel):
    """克隆工作流入参：目标新 slug 与名称。"""

    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)


class DryRunPayload(BaseModel):
    """试运行入参（全部可选）：编译裁剪参数，缺省用默认 CompileParams。"""

    selected_nodes: Optional[List[str]] = None
    stage_overrides: Dict[str, StageOverride] = Field(default_factory=dict)
    params: Optional[Dict[str, Any]] = None


class ServiceRunPayload(BaseModel):
    """service 节点工作流运行入参：节点处理函数参数与上下文标的。"""

    expected_spec_hash: Optional[str] = Field(None, min_length=1, max_length=128)
    service_params: Dict[str, Any] = Field(default_factory=dict)
    ticker: str = ""
    trade_date: str = ""


def _stage_summary(spec: WorkflowSpec) -> List[Dict[str, Any]]:
    return [{"id": s.id, "mode": s.mode, "optional": bool(s.optional)} for s in spec.stages]


def _plan_stage_entry(s) -> Dict[str, Any]:
    """单个编译阶段 → 摘要条目（nodes = 实际会执行的节点 slug）。"""
    kind = type(s).__name__.replace("Planned", "").lower()
    if kind == "batch":
        nodes = list(s.slugs)
    elif kind == "debate":
        nodes = [n.slug for n in s.sides] + [s.judge.slug]
    else:
        nodes = [s.node.slug]
    return {"stage_id": s.stage_id, "kind": kind, "nodes": nodes}


def _plan_summary(plan) -> Dict[str, Any]:
    """编译计划摘要（validate-run 返回；保持既有响应形状不变）"""
    return {"stages": [_plan_stage_entry(s) for s in plan.stages], "total_units": plan.total_units()}


def _dry_run_plan_summary(plan, spec: WorkflowSpec, spec_hash: str) -> Dict[str, Any]:
    """dry-run 计划摘要：阶段条目补充并发/轮数 + 工作流标识与修订号。"""
    stages = []
    for s in plan.stages:
        entry = _plan_stage_entry(s)
        kind = entry["kind"]
        if kind == "batch":
            entry["concurrency"] = s.concurrency
        elif kind == "debate":
            entry["rounds"] = s.rounds
        stages.append(entry)
    return {
        "stages": stages,
        "total_units": plan.total_units(),
        "workflow_slug": plan.workflow_slug,
        "spec_hash": spec_hash,
        "revision": spec.revision,
    }


@router.get("")
async def list_workflows(user: dict = Depends(get_current_user)):
    """工作流列表（内置 + 自定义，带校验状态与默认标记）。"""
    try:
        docs = store.list_workflow_docs()
        # 未显式设置时回落内置默认（与任务创建的缺省解析同口径）
        default_slug = default_workflow_slug()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "读取工作流列表失败"))

    items: List[Dict[str, Any]] = []
    for doc in docs:
        spec_raw = doc.get("spec") or {}
        errors: List[str] = []
        spec = None
        try:
            spec = WorkflowSpec.model_validate(spec_raw)
            errors = validate(spec)
        except ValidationError as e:  # noqa: PERF203 - 单条损坏不阻断列表
            errors = [f"schema: {e.errors()[0].get('msg', '校验失败')}"]
        except Exception:  # noqa: BLE001
            errors = ["校验执行失败"]
        items.append(
            {
                "slug": doc.get("_id"),
                "name": spec_raw.get("name") or doc.get("_id"),
                "description": spec_raw.get("description", ""),
                "enabled": spec_raw.get("enabled", True),
                "builtin": bool(doc.get("builtin")),
                "updated_at": workflow_timestamp(doc.get("updated_at")),
                "stages": _stage_summary(spec) if spec is not None else [],
                "valid": not errors,
                "validation_errors": errors,
                "service_only": bool(spec and spec.service_only),
                "is_default": doc.get("_id") == default_slug,
            }
        )
    return {"success": True, "data": {"workflows": items, "default_slug": default_slug}}


@router.post("")
async def create_workflow(payload: Dict[str, Any], user: dict = Depends(require_admin)):
    """新建自定义工作流（slug 冲突 409；同名 tombstone 覆盖复活）。"""
    spec = _parse_spec(payload)
    _validate_or_400(spec)

    existing = store.get_workflow_doc(spec.slug)
    if existing is not None and not existing.get("deleted"):
        raise HTTPException(status_code=409, detail=f"工作流 slug 已存在: {spec.slug}")

    try:
        saved = store.save_workflow_spec(
            spec.model_dump(mode="json"), actor=_actor(user), note="create"
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "写入工作流失败"))
    logger.info(f"✅ [workflows] 新建自定义工作流: {spec.slug} (revision={saved.get('revision')})")
    return {"success": True, "data": {"workflow": saved}, "message": "created"}


@router.get("/{slug}")
async def get_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(get_current_user),
):
    """工作流详情（完整 spec + 元数据）。"""
    doc = _require_doc(slug)
    return {
        "success": True,
        "data": {
            "workflow": doc.get("spec") or {},
            "spec_hash": agent_spec_hash(doc.get("spec") or {}),
            "builtin": bool(doc.get("builtin")),
            "updated_at": workflow_timestamp(doc.get("updated_at")),
            "created_at": workflow_timestamp(doc.get("created_at")),
        },
    }


@router.put("/{slug}")
async def update_workflow(
    payload: Dict[str, Any],
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """更新自定义工作流（内置 403；body.slug 必须与路径一致）。"""
    _require_custom(slug)
    spec = _parse_spec(payload)
    if spec.slug != slug:
        raise HTTPException(status_code=400, detail=f"body.slug ({spec.slug}) 与路径 slug ({slug}) 不一致")
    _validate_or_400(spec)

    try:
        saved = store.save_workflow_spec(
            spec.model_dump(mode="json"), actor=_actor(user), note="update"
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "写入工作流失败"))
    logger.info(f"✅ [workflows] 更新自定义工作流: {slug} (revision={saved.get('revision')})")
    return {"success": True, "data": {"workflow": saved}, "message": "updated"}


@router.delete("/{slug}")
async def delete_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """软删除自定义工作流（内置 403；删除当前默认时清默认设置回落内置）。"""
    _require_custom(slug)
    try:
        store.delete_workflow_spec(slug)
        if (store.get_default_workflow_slug() or "") == slug:
            store.clear_default_workflow_slug()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "删除工作流失败"))
    logger.info(f"🗑️ [workflows] 软删除自定义工作流: {slug}")
    return {"success": True, "data": {"slug": slug}, "message": "deleted"}


@router.post("/{slug}/default")
async def set_default_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """设为默认工作流（workflow_slug 缺省的任务创建使用）。"""
    doc = _require_doc(slug)
    if not (doc.get("spec") or {}).get("enabled", True):
        raise HTTPException(status_code=400, detail=f"已停用的工作流不可设为默认: {slug}")
    try:
        load_analysis_workflow(slug)
    except WorkflowLoadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        store.set_default_workflow_slug(slug)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "写入默认工作流失败"))
    return {"success": True, "data": {"default_slug": slug}, "message": "ok"}


@router.post("/validate")
async def validate_workflow(payload: Dict[str, Any], user: dict = Depends(require_admin)):
    """编辑器保存前校验：恒 200，错误列表定位字段/连线（不满足时前端禁用保存）。"""
    errors: List[str] = []
    try:
        spec = WorkflowSpec.model_validate(payload)
    except ValidationError as e:
        errors = ["{}: {}".format(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in e.errors()]
    else:
        errors = validate(spec)
    return {"success": True, "data": {"valid": not errors, "errors": errors}}


@router.post("/validate-run")
async def validate_run(payload: ValidateRunPayload, user: dict = Depends(get_current_user)):
    """分析页裁剪可行性校验：compile + required 槽检查，恒 200 由前端按 valid 判定。"""
    from app.engine.orchestrator.workflow.compiler import CompileError, compile_workflow
    from app.engine.orchestrator.workflow.spec import CompileParams

    errors: List[str] = []
    warnings: List[str] = []
    plan = None
    try:
        spec, _ = load_analysis_workflow(payload.workflow_slug)
        params = CompileParams(
            selected_nodes=tuple(payload.selected_nodes or ()),
            stage_overrides=dict(payload.stage_overrides),
        )
        plan = compile_workflow(spec, params)
        # 输入契约缺失仅作提示：用户可自由选择分析师与阶段，缺失由下游占位降级
        warnings.extend(check_required_inputs(spec, plan))
    except (WorkflowLoadError, CompileError, WorkflowValidationError) as e:
        errors.append(str(e))

    data: Dict[str, Any] = {"valid": not errors, "errors": errors, "warnings": warnings}
    if plan is not None:
        data["plan"] = _plan_summary(plan)
    return {"success": True, "data": data}

# ── 版本历史 / 回滚 ──────────────────────────────────────────────────────────


@router.get("/{slug}/revisions")
async def list_workflow_revisions(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(get_current_user),
):
    """工作流修订历史（revision 倒序，含完整 spec 快照）。"""
    _require_doc(slug)
    try:
        revisions = [
            {**item, "created_at": workflow_timestamp(item.get("created_at"))}
            for item in store.list_workflow_revisions(slug)
        ]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "读取修订历史失败"))
    return {"success": True, "data": {"slug": slug, "revisions": revisions}}


@router.post("/{slug}/rollback/{revision}")
async def rollback_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    revision: int = FastAPIPath(..., ge=1),
    user: dict = Depends(require_admin),
):
    """回滚自定义工作流到指定修订（生成新修订，历史不可变；内置 403）。"""
    _require_custom(slug)
    target = store.get_workflow_revision(slug, revision)
    if target is None:
        raise HTTPException(status_code=404, detail=f"修订不存在: {slug}@{revision}")
    try:
        spec = WorkflowSpec.model_validate(target.get("spec") or {})
    except ValidationError as e:
        errors = ["{}: {}".format(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in e.errors()]
        raise HTTPException(status_code=400, detail={"errors": errors}) from e
    _validate_or_400(spec)
    try:
        saved = store.rollback_workflow(slug, revision, actor=_actor(user))
    except store.WorkflowBuiltinError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except store.WorkflowNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"工作流不存在: {slug}") from e
    except store.WorkflowRevisionNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"修订不存在: {slug}@{revision}") from e
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "回滚工作流失败"))
    logger.info(f"↩️ [workflows] 回滚工作流 {slug} → revision {revision} (新 revision={saved.get('revision')})")
    return {
        "success": True,
        "data": {"workflow": saved, "revision": saved.get("revision")},
        "message": "rolled_back",
    }


# ── 克隆 / 启停 ───────────────────────────────────────────────────────────────


@router.post("/{slug}/clone")
async def clone_workflow(
    payload: ClonePayload,
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """克隆工作流为新 slug（复制源 spec，builtin=false，revision 重置 1）。"""
    source_doc = _require_doc(slug)
    new_slug = payload.slug.strip()
    new_name = payload.name.strip()
    if not _SLUG_PATTERN.fullmatch(new_slug):
        raise HTTPException(
            status_code=400,
            detail="非法 slug：须以小写字母/数字开头，仅含小写字母、数字、连字符或下划线，最长 64 字符",
        )
    if not new_name:
        raise HTTPException(status_code=400, detail="name 不能为空")
    if store.get_workflow_spec(new_slug) is not None:
        raise HTTPException(status_code=409, detail=f"工作流 slug 已存在: {new_slug}")
    existing = store.get_workflow_doc(new_slug)
    if existing is not None and not existing.get("deleted"):
        raise HTTPException(status_code=409, detail=f"工作流 slug 已存在: {new_slug}")

    cloned = copy.deepcopy(source_doc.get("spec") or {})
    cloned["slug"] = new_slug
    cloned["name"] = new_name
    cloned["builtin"] = False
    cloned["revision"] = 1
    try:
        spec = WorkflowSpec.model_validate(cloned)
    except ValidationError as e:
        errors = ["{}: {}".format(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in e.errors()]
        raise HTTPException(status_code=400, detail={"errors": errors}) from e
    _validate_or_400(spec)
    try:
        saved = store.save_workflow_spec(
            spec.model_dump(mode="json"), actor=_actor(user), note=f"clone from {slug}"
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "克隆工作流失败"))
    logger.info(f"🧬 [workflows] 克隆工作流: {slug} → {new_slug}")
    return {"success": True, "data": {"workflow": saved}, "message": "cloned"}


def _set_workflow_enabled(slug: str, enabled: bool, user: Optional[dict]) -> Dict[str, Any]:
    """启停自定义工作流（修改 enabled 并生成新修订）。"""
    doc = _require_custom(slug)
    raw = copy.deepcopy(doc.get("spec") or {})
    raw["enabled"] = enabled
    try:
        spec = WorkflowSpec.model_validate(raw)
    except ValidationError as e:
        errors = ["{}: {}".format(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in e.errors()]
        raise HTTPException(status_code=400, detail={"errors": errors}) from e
    _validate_or_400(spec)
    try:
        return store.save_workflow_spec(
            spec.model_dump(mode="json"),
            actor=_actor(user),
            note="enable" if enabled else "disable",
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "更新工作流状态失败"))


@router.post("/{slug}/enable")
async def enable_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """启用自定义工作流（内置 403）。"""
    saved = _set_workflow_enabled(slug, True, user)
    logger.info(f"✅ [workflows] 启用工作流: {slug}")
    return {"success": True, "data": {"workflow": saved}, "message": "enabled"}


@router.post("/{slug}/disable")
async def disable_workflow(
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(require_admin),
):
    """停用自定义工作流（内置 403；停用后不可设为默认；当前默认为它时清默认回落内置）。"""
    saved = _set_workflow_enabled(slug, False, user)
    try:
        if (store.get_default_workflow_slug() or "") == slug:
            store.clear_default_workflow_slug()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "清理默认工作流失败"))
    logger.info(f"⏸️ [workflows] 停用工作流: {slug}")
    return {"success": True, "data": {"workflow": saved}, "message": "disabled"}


# ── 试运行 ────────────────────────────────────────────────────────────────────


def _default_selected_nodes() -> List[str]:
    """试运行留空分析师时的默认集合：phase1 中 default_selected=true；无声明则取全部 phase1。"""
    try:
        specs = store.list_agent_specs(phase=1)
    except Exception:  # noqa: BLE001 - 库不可用时回落空集合（编译期报缺）
        return []
    defaults = [str(s["slug"]) for s in specs if s.get("slug") and s.get("default_selected") is True]
    if defaults:
        return defaults
    return [str(s["slug"]) for s in specs if s.get("slug")]


def _dry_run_params(payload: Optional[DryRunPayload], spec: WorkflowSpec):
    """试运行请求体 → CompileParams；未指定分析师时按规格生成默认名单（池为 phase1 默认集合）。"""
    from app.engine.orchestrator.workflow.compiler import (
        default_batch_selection,
        params_from_legacy_config,
    )
    from app.engine.orchestrator.workflow.spec import CompileParams

    config = dict(payload.params) if payload is not None and payload.params else None
    if payload is not None and payload.selected_nodes is not None:
        explicit = list(payload.selected_nodes)
    elif config is not None:
        explicit = list(config.get("selected_analysts") or config.get("selected_nodes") or ())
    else:
        explicit = []
    selected = (
        tuple(explicit)
        if explicit
        else default_batch_selection(spec, _default_selected_nodes())
    )
    if config is not None and payload is not None:
        params = params_from_legacy_config(config, selected)
        if payload.stage_overrides:
            overrides = dict(params.stage_overrides)
            for stage_id, override in payload.stage_overrides.items():
                base = overrides[stage_id].model_dump() if stage_id in overrides else {}
                base.update(override.model_dump(exclude_none=True))
                overrides[stage_id] = StageOverride.model_validate(base)
            params = params.model_copy(update={"stage_overrides": overrides})
        return params
    return CompileParams(
        selected_nodes=selected,
        stage_overrides=dict(payload.stage_overrides) if payload is not None else {},
    )


@router.post("/{slug}/dry-run")
async def dry_run_workflow(
    payload: Optional[DryRunPayload] = None,
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(get_current_user),
):
    """试运行：加载 + 校验 + 编译 + required 检查，返回计划摘要（不执行 LLM、不落任务）。"""
    from app.engine.orchestrator.workflow.compiler import CompileError, compile_workflow
    from app.engine.orchestrator.workflow.loader import load_workflow_by_slug
    from app.services.workflow_runner_service import ServiceWorkflowError, planned_service_slugs

    _require_doc(slug)
    errors: List[str] = []
    plan = None
    spec = None
    spec_hash = ""
    try:
        spec, spec_hash = load_workflow_by_slug(slug)
        params = _dry_run_params(payload, spec)
        plan = compile_workflow(spec, params, spec_hash=spec_hash)
        if spec.service_only:
            planned_service_slugs(plan)
        errors.extend(check_required_inputs(spec, plan))
    except (WorkflowLoadError, CompileError, WorkflowValidationError, ServiceWorkflowError) as e:
        errors.append(str(e))

    data: Dict[str, Any] = {"valid": not errors, "errors": errors}
    if plan is not None and spec is not None:
        data["plan"] = _dry_run_plan_summary(plan, spec, spec_hash)
    return {"success": True, "data": data}


def _viewer_identity(user: Optional[dict]) -> Dict[str, str]:
    """从登录上下文派生运行归属与审计身份（不采用客户端提交的身份字段）。"""
    data = user if isinstance(user, dict) else {}
    raw_id = data.get("id") or data.get("user_id")
    username = data.get("username")
    user_id = str(raw_id) if raw_id not in (None, "") else str(username or "")
    actor = str(username) if username not in (None, "") else user_id
    return {
        "user_id": user_id,
        "actor": actor,
        "owner_id": user_id,
        "reviewer": actor,
    }


@router.post("/{slug}/run")
async def run_service_workflow_endpoint(
    payload: Optional[ServiceRunPayload] = None,
    slug: str = FastAPIPath(..., min_length=1),
    user: dict = Depends(get_current_user),
):
    """执行纯 service 节点工作流（筛选/验证评分审核/复盘沉淀），返回报告与结构化结果。"""
    from app.engine.orchestrator.workflow.compiler import CompileError
    from app.models.screening_dsl import ScreeningDSLError
    from app.services.review_service import ReviewNotFoundError, ReviewStateError, ReviewValidationError
    from app.services.screening.strategy_service import StrategyNotFoundError
    from app.services.workflow_service_nodes import ServiceNodeInputError, ServiceNodeNoSignalError
    from app.services.workflow_runner_service import (
        ServiceWorkflowError,
        VerificationOrderError,
        WorkflowRevisionConflict,
        run_service_workflow,
    )
    from app.services.verification_service import (
        VerificationNotFoundError,
        VerificationPermissionError,
        VerificationStateError,
        VerificationValidationError,
    )

    _require_doc(slug)
    identity = _viewer_identity(user)
    try:
        data = await run_service_workflow(
            slug,
            payload.service_params if payload else {},
            ticker=payload.ticker if payload else "",
            trade_date=payload.trade_date if payload else "",
            expected_spec_hash=payload.expected_spec_hash if payload else None,
            is_admin=bool(user.get("is_admin")),
            **identity,
        )
    except WorkflowRevisionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except VerificationStateError as exc:
        raise HTTPException(status_code=409, detail="验证任务状态已变化，请重新查询") from exc
    except VerificationPermissionError as exc:
        raise HTTPException(status_code=403, detail="无权访问此验证任务") from exc
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=404, detail="未找到验证任务") from exc
    except VerificationValidationError as exc:
        raise HTTPException(status_code=422, detail="验证参数无效，请核对后重试") from exc
    except ReviewStateError as exc:
        raise HTTPException(status_code=409, detail="复盘记录状态已变化，请重新查询") from exc
    except (ReviewNotFoundError, StrategyNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="所选记录或策略不存在，请重新查询") from exc
    except ServiceNodeNoSignalError as exc:
        raise HTTPException(status_code=422, detail="缺少有效方向信号，请选择已给出交易方向的验证任务") from exc
    except VerificationOrderError as exc:
        raise HTTPException(status_code=422, detail="请将评分放在复核之前，并且只保留一次复核") from exc
    except (ServiceNodeInputError, ScreeningDSLError, ValidationError, ReviewValidationError) as exc:
        raise HTTPException(status_code=422, detail="业务参数不符合要求，请核对输入后重试") from exc
    except WorkflowLoadError as exc:
        # 入口已区分缺失规格。历史版本不符合当前规则时，引导用户检查，避免回显原始规格。
        if exc.__cause__ is not None:
            raise HTTPException(status_code=422, detail="工作流定义无效，请先试运行并修正配置") from exc
        raise HTTPException(status_code=404, detail="工作流不存在") from exc
    except (ServiceWorkflowError, WorkflowValidationError, CompileError) as exc:
        raise HTTPException(status_code=422, detail=safe_error_message(exc, "工作流执行参数非法"))
    except Exception:  # noqa: BLE001
        logger.exception("❌ [workflows] 业务工作流执行失败: %s", slug)
        raise HTTPException(status_code=500, detail="工作流执行失败")
    return {"success": True, "data": data}


# ── 按工作流运行记录 ──────────────────────────────────────────────────────────


@router.get("/{slug}/runs")
async def list_workflow_runs(
    slug: str = FastAPIPath(..., min_length=1),
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """某工作流的分析任务 + 服务运行记录（分页 + 状态过滤 + 汇总计数；普通用户仅本人）。"""
    from app.services.workflow_run_service import list_workflow_runs as _list_runs

    _require_doc(slug)
    viewer = _viewer_identity(user)
    is_admin = bool(isinstance(user, dict) and user.get("is_admin"))
    try:
        data = await _list_runs(
            slug,
            status=status,
            page=page,
            page_size=page_size,
            user_id=viewer["user_id"],
            is_admin=is_admin,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=safe_error_message(exc, "读取工作流运行记录失败"))
    return {"success": True, "data": data}
