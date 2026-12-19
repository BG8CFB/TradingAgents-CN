# data-access-exempt: 应用层集合（verification_tasks）直查属架构豁免，行情/新闻/公司行为经 DataInterface
"""预测验证与复盘服务（方向四）。

职责：
- 创建验证任务并复用分析任务链路发起**时点隔离分析**（analysis_date=as_of_date、
  prefetch_data=False 防预拉取写入未来数据、horizon/selected_nodes/stage_overrides 直通）；
- 到期后对照真实结果并做初步评分（复用 SettlementService 的结算规则/基准/复权收益）；
- 人工审核与复核状态流转；
- 统计聚合（方向命中/Wilson CI/超额方向/区间命中/置信度校准/Brier/ECE/分组）；
- 导出 md / csv / json。

分析执行可通过构造参数 `analysis_runner(request, analysis_task_id, user_id) -> dict`
注入确定性驱动（测试用真实子类客户端/固定回复），默认走现有 AnalysisService
执行链路。详见 `docs/design/04-prediction-validation.md`。
"""

from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import logging
import math
import re
import statistics
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError

from app.core.database import get_mongo_db
from app.core.horizons import HORIZON_DEFAULT_POOL, horizon_days_of
from app.data.core.adjusted import read_daily_quotes_adjusted
from app.data.core.interface import DataInterface
from app.engine.orchestrator.workflow.compiler import default_batch_selection
from app.engine.orchestrator.workflow.loader import WorkflowLoadError, load_analysis_workflow
from app.engine.orchestrator.workflow.spec import WorkflowSpec
from app.engine.report_integrity import has_analysis_output
from app.models.analysis import AnalysisParameters, SingleAnalysisRequest
from app.models.verification import (
    CONTROLLABLE_FACTOR_LABELS,
    CalibrationBucketOut,
    CreateVerificationRequest,
    DecisionOut,
    HorizonVerificationStatOut,
    MarketVerificationStatOut,
    OutcomeOut,
    PrelimScoreOut,
    ReviewOut,
    ReviewRequest,
    VerificationStatisticsOut,
    VerificationTaskListOut,
    VerificationTaskOut,
    VerdictStatOut,
    normalize_degraded_inputs,
    normalize_strict_bool,
    parse_as_of_date,
)
from app.services.analysis import lifecycle
from app.services.settlement_service import (
    DEFAULT_HORIZON_DAYS,
    SIGNAL_ALIASES,
    get_settlement_service,
    infer_board,
    normalize_signal,
    select_signal_confidence,
    to_confidence,
    wilson_ci,
)
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

_MARKET_TO_TYPE = {"CN": "A股", "HK": "港股", "US": "美股"}
_VALID_STATUS = ("pending", "running", "analyzed", "scored", "reviewed", "failed")
_VALID_HORIZONS = ("short", "mid", "long")
_VALID_MARKETS = ("CN", "HK", "US")
_VALID_VERDICTS = ("accurate", "partial", "inaccurate")
# 与 settlement_service._CALIBRATION_BUCKETS 同口径（0-100 置信度）
_CALIBRATION_BUCKETS = ("<60", "60-70", "70-80", "80+")
_HORIZON_ORDER = {"short": 0, "mid": 1, "long": 2}
_MARKET_ORDER = {"CN": 0, "HK": 1, "US": 2}

_TARGET_PRICE_ALIASES = ("target_price", "target", "目标价", "目标价位")
_STOP_LOSS_ALIASES = ("stop_loss", "stop_loss_price", "止损价", "止损")
# 完整金额串：可选人民币符号、规范千分位/小数、可选末尾「元」
_AMOUNT_RE = re.compile(
    r"[¥￥]?\s*((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)\s*元?"
)
_PRICE_FIELD_ALIASES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("target_price", _TARGET_PRICE_ALIASES),
    ("stop_loss", _STOP_LOSS_ALIASES),
)
_EVENT_LIMIT = 50
_SUMMARY_MAX_CHARS = 600
_AUTO_SCORE_ORDER = [("auto_score_queue_at", 1), ("created_at", 1), ("task_id", 1)]

_EXPORT_MEDIA_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json; charset=utf-8",
}


class VerificationError(Exception):
    """验证服务异常基类。"""


class VerificationNotFoundError(VerificationError, LookupError):
    """验证任务不存在。"""


class VerificationPermissionError(VerificationError, PermissionError):
    """当前用户无权访问该验证任务。"""


class VerificationValidationError(VerificationError, ValueError):
    """请求参数/字段校验失败。"""


class VerificationStateError(VerificationError, RuntimeError):
    """任务状态不允许当前操作。"""


def _parse_price(value: Any) -> Optional[float]:
    """严格提取价格：仅接受正有限数值或完整金额串，其余返回 None。"""
    if isinstance(value, str):
        match = _AMOUNT_RE.fullmatch(value.strip())
        if not match:
            return None
        value = match.group(1).replace(",", "")
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except (OverflowError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0 else None


def _suspicious_price_fields(decision: Dict[str, Any]) -> List[str]:
    """旧版存有数值、但 key_indicators 对应别名为非空叙述的价格字段。

    仅用于主动重评前定位需要按原始报告复核的字段；非空叙述按原样保留。
    """
    key_indicators = decision.get("key_indicators")
    if not isinstance(key_indicators, dict):
        return []
    fields: List[str] = []
    for field, aliases in _PRICE_FIELD_ALIASES:
        stored = decision.get(field)
        if isinstance(stored, bool) or not isinstance(stored, (int, float)):
            continue
        for alias in aliases:
            if alias not in key_indicators:
                continue
            raw = key_indicators.get(alias)
            if _parse_price(raw) is not None:
                break
            if isinstance(raw, str) and raw.strip():
                fields.append(field)
                break
    return fields


def _find_price(container: Any, aliases: Tuple[str, ...]) -> Optional[float]:
    if not isinstance(container, dict):
        return None
    for key in aliases:
        if key in container:
            price = _parse_price(container.get(key))
            if price is not None:
                return price
    return None


def extract_decision(result: Dict[str, Any]) -> Dict[str, Any]:
    """从隔离分析结果提取当时视角结论（与结算登记同源：summary 优先，回退 decision）。

    同步持久化输入完整性字段：degraded / degraded_inputs / summary_fallback。
    汇总节点自身失败（summary_fallback=true）时忽略 summary 中的占位信号、置信度与
    自动价格，仅保留真实 decision 的方向与信心；均不存在时信号为 None。
    """
    result = result if isinstance(result, dict) else {}
    summary = result.get("structured_summary") if isinstance(result.get("structured_summary"), dict) else {}
    decision_raw = result.get("decision") if isinstance(result.get("decision"), dict) else {}
    if decision_raw.get("decision_fallback") is True:
        decision_raw = {}

    degraded = normalize_strict_bool(summary.get("degraded"))
    degraded_inputs = normalize_degraded_inputs(summary.get("degraded_inputs"))
    signal, confidence, source, summary_fallback = select_signal_confidence(summary, decision_raw)

    if summary_fallback:
        key_indicators: Dict[str, Any] = {}
        target_price = None
        stop_loss = None
        summary_text = decision_raw.get("summary") or decision_raw.get("reasoning") or ""
    else:
        key_indicators = {}
        if isinstance(summary.get("key_indicators"), dict):
            key_indicators = dict(summary["key_indicators"])
        elif isinstance(decision_raw.get("key_indicators"), dict):
            key_indicators = dict(decision_raw["key_indicators"])

        target_price = _find_price(key_indicators, _TARGET_PRICE_ALIASES)
        if target_price is None:
            target_price = _find_price(decision_raw, _TARGET_PRICE_ALIASES)
        if target_price is None:
            target_price = _find_price(summary, _TARGET_PRICE_ALIASES)
        stop_loss = _find_price(key_indicators, _STOP_LOSS_ALIASES)
        if stop_loss is None:
            stop_loss = _find_price(decision_raw, _STOP_LOSS_ALIASES)
        if stop_loss is None:
            stop_loss = _find_price(summary, _STOP_LOSS_ALIASES)

        summary_text = (
            summary.get("analysis_summary")
            or decision_raw.get("summary")
            or decision_raw.get("reasoning")
            or ""
        )
    return {
        "signal": signal,
        "confidence": confidence,
        "target_price": target_price,
        "stop_loss": stop_loss,
        "summary": str(summary_text)[:_SUMMARY_MAX_CHARS],
        "key_indicators": key_indicators,
        "signal_source": source,
        "degraded": degraded,
        "degraded_inputs": degraded_inputs,
        "summary_fallback": summary_fallback,
    }


def _scoreable_signal(decision: Dict[str, Any]) -> Optional[str]:
    """已入库的占位摘要只有独立交易员决策能替代，评分、统计与输出共用这一判断。"""
    if decision.get("summary_fallback") is True and decision.get("signal_source") != "decision":
        return None
    return normalize_signal(decision.get("signal"))


# MongoDB 的 \s 不含全角空格等 Unicode 分隔符。按 str.strip 的边界匹配，
# 再以小写别名精确比对，避免正则忽略大小写时把长 s（ſ）也视作 s。
_SIGNAL_PADDING = r"[\s\p{Z}\x1c-\x1f\x85]*"
_SIGNAL_PATTERN = f"^{_SIGNAL_PADDING}(?:{'|'.join(map(re.escape, SIGNAL_ALIASES))}){_SIGNAL_PADDING}$"
# 用表达式比较原值，避免查询语法把 [true] 也认作 true。只转换字符串，
# 单条旧档的异常方向类型不能使整批查询报错。
_SCOREABLE_SIGNAL_EXPR = {
    "$cond": [
        {"$and": [
            {"$eq": [{"$type": "$decision.signal"}, "string"]},
            {"$or": [
                {"$ne": ["$decision.summary_fallback", True]},
                {"$eq": ["$decision.signal_source", "decision"]},
            ]},
        ]},
        {"$regexMatch": {"input": {"$toLower": "$decision.signal"}, "regex": _SIGNAL_PATTERN}},
        False,
    ],
}

# 在 MongoDB 限量前按 _scoreable_signal 的口径过滤旧档。缺少评分必需字段
# 的损坏行仍交由调度器报告失败，不能当成合法的无信号报告悄悄跳过。
_AUTO_SCORE_FILTER = {
    "status": "analyzed",
    "$or": [
        {"task_id": {"$in": [None, ""]}},
        {"market": {"$exists": False}},
        {"symbol": {"$exists": False}},
        {"as_of_date": {"$exists": False}},
        {"$expr": _SCOREABLE_SIGNAL_EXPR},
    ],
}


def _valid_quote_price(value: Any) -> Optional[float]:
    """提取有效行情价：非 bool 数值、有限且为正；否则返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def _build_window_quotes(
    rows: List[Dict[str, Any]], entry_date: str, exit_date: str
) -> List[Dict[str, Any]]:
    """把持有期日线裁剪为 K 线快照（不复权原价，按 trade_date 升序）。

    仅保留 trade_date 为严格 YYYY-MM-DD（合法日期）且在 [entry_date, exit_date]
    内、OHLC 齐全有限为正且满足 low <= open/close <= high 的行；重复日期保留
    首行。非法行逐条跳过，不抛异常阻塞评分。
    """
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows or []:
        try:
            if not isinstance(row, dict):
                continue
            raw_date = row.get("trade_date")
            if not isinstance(raw_date, str):
                continue
            day = raw_date.strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
                continue
            if datetime.strptime(day, "%Y-%m-%d").strftime("%Y-%m-%d") != day:
                continue
            if day < entry_date or day > exit_date or day in seen:
                continue
            open_p = _valid_quote_price(row.get("open"))
            high_p = _valid_quote_price(row.get("high"))
            low_p = _valid_quote_price(row.get("low"))
            close_p = _valid_quote_price(row.get("close"))
            if None in (open_p, high_p, low_p, close_p):
                continue
            if low_p > high_p or open_p < low_p or open_p > high_p or close_p < low_p or close_p > high_p:
                continue
            seen.add(day)
            out.append(
                {
                    "trade_date": day,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close_p,
                }
            )
        except (ValueError, OverflowError):
            continue
    out.sort(key=lambda item: item["trade_date"])
    return out


def _compute_max_drawdown_pct(rows: List[Dict[str, Any]], entry_date: str) -> Optional[float]:
    """持有期最大回撤（%，峰值到谷值，≤0）；基于复权收盘价序列。无数据返回 None。"""
    if not rows:
        return None
    peak: Optional[float] = None
    for r in rows:
        if str(r.get("trade_date") or "")[:10] == entry_date:
            v = r.get("open_adj") if r.get("open_adj") is not None else r.get("open")
            if v is not None:
                peak = float(v)
            break
    min_dd = 0.0
    saw_close = False
    for r in rows:
        v = r.get("close_adj") if r.get("close_adj") is not None else r.get("close")
        if v is None:
            continue
        v = float(v)
        saw_close = True
        if peak is None or v > peak:
            peak = v
        if peak:
            dd = (v - peak) / peak * 100
            if dd < min_dd:
                min_dd = dd
    return round(min_dd, 2) if saw_close else None


def _compute_range_hit(
    signal: Optional[str],
    decision: Dict[str, Any],
    range_mode: str,
    band_pct: float,
    return_pct: Optional[float],
    rows: List[Dict[str, Any]],
) -> Optional[bool]:
    """区间命中：Hold / 缺目标价 / 无行情 → None（不参与分母）。"""
    if signal not in ("Buy", "Sell"):
        return None
    if range_mode == "return_band":
        if return_pct is None:
            return None
        return abs(float(return_pct)) <= float(band_pct)
    if signal == "Buy":
        target = _parse_price(decision.get("target_price"))
        if target is None:
            return None
        highs = [float(r["high"]) for r in rows if r.get("high") is not None]
        if not highs:
            return None
        return any(h >= target for h in highs)
    stop = _parse_price(decision.get("stop_loss"))
    if stop is None:
        return None
    lows = [float(r["low"]) for r in rows if r.get("low") is not None]
    if not lows:
        return None
    return any(low <= stop for low in lows)


def _validate_date_str(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    try:
        return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as e:
        raise VerificationValidationError(f"{field_name} 格式须为 YYYY-MM-DD，收到 {value!r}") from e


def _bucket_of(confidence: float) -> str:
    if confidence < 60:
        return "<60"
    if confidence < 70:
        return "60-70"
    if confidence < 80:
        return "70-80"
    return "80+"


class VerificationService:
    """预测验证与复盘服务（应用层集合 verification_tasks）。"""

    def __init__(
        self,
        *,
        analysis_runner: Optional[Callable[..., Any]] = None,
        analysis_service: Optional[Any] = None,
        settlement_service: Optional[Any] = None,
    ):
        self.collection = "verification_tasks"
        self._analysis_runner = analysis_runner
        self._analysis_service = analysis_service
        self._settlement_service = settlement_service

    # ── 基础设施 ──────────────────────────────────────────────────────

    def _coll(self):
        return get_mongo_db()[self.collection]

    @property
    def settlement(self):
        return self._settlement_service or get_settlement_service()

    def _get_analysis_service(self):
        if self._analysis_service is not None:
            return self._analysis_service
        from app.services.analysis import get_analysis_service

        return get_analysis_service()

    def _resolve_runner(self, run_id: str = ""):
        """解析分析执行器；外部注入保持三参约定，默认执行器绑定当前 run_id。"""
        if self._analysis_runner is not None:
            return self._analysis_runner
        service = self._get_analysis_service()

        async def _default(req: SingleAnalysisRequest, analysis_task_id: str, user_id: str) -> Dict[str, Any]:
            return await service._execute_analysis_sync(
                analysis_task_id, user_id, req, None, [], run_id=run_id
            )

        return _default

    async def _ensure_indexes(self) -> None:
        try:
            coll = self._coll()
            await coll.create_index([("task_id", 1)], unique=True, name="idx_vtask_task_id")
            await coll.create_index([("user_id", 1), ("created_at", -1)], name="idx_vtask_user_created")
            await coll.create_index([("status", 1), ("as_of_date", 1)], name="idx_vtask_status_asof")
            await coll.create_index([("status", 1), *_AUTO_SCORE_ORDER], name="idx_vtask_auto_score_queue")
            await coll.create_index([("symbol", 1), ("as_of_date", -1)], name="idx_vtask_symbol_asof")
        except Exception as e:
            logger.warning(f"verification_tasks 索引创建失败(忽略): {e}")

    def _to_out(self, doc: Dict[str, Any]) -> VerificationTaskOut:
        # 旧快照可能带有占位方向和分数。只清理输出副本，保留原始记录、审核和客观行情。
        decision = self._decision_of(doc)
        prelim = self._prelim_of(doc)
        signal = _scoreable_signal(decision)
        if decision:
            confidence = to_confidence(decision.get("confidence"), unit="percent") if signal else None
            doc = {**doc, "decision": {**decision, "signal": signal, "confidence": confidence}}
        if prelim:
            confidence = to_confidence(prelim.get("confidence"), unit="percent") if signal else None
            cleaned = {**prelim, "confidence": confidence}
            if confidence is None or signal == "Hold":
                cleaned["confidence_calibrated"] = None
            doc = {**doc, "prelim_score": cleaned}
        return VerificationTaskOut.model_validate(doc)

    @staticmethod
    def _check_owner(doc: Dict[str, Any], owner_id: Optional[str]) -> None:
        if owner_id is None:
            return
        if str(doc.get("user_id")) != str(owner_id):
            raise VerificationPermissionError(f"无权访问验证任务 {doc.get('task_id')}（归属不符）")

    async def _load_task(self, task_id: str, owner_id: Optional[str] = None) -> Dict[str, Any]:
        doc = await self._coll().find_one({"task_id": task_id})
        if not doc:
            raise VerificationNotFoundError(f"验证任务不存在: task_id={task_id}")
        self._check_owner(doc, owner_id)
        return doc

    # ── 参数构建 ──────────────────────────────────────────────────────

    @staticmethod
    def _build_parameters_snapshot(
        req: CreateVerificationRequest, spec: WorkflowSpec
    ) -> Dict[str, Any]:
        params = req.parameters.model_dump(exclude_none=True)
        pool = HORIZON_DEFAULT_POOL.get(req.horizon, ())
        # 无并行阶段也要保留执行器要求的非空参数，编译器不会据此新增阶段。
        nodes = req.parameters.selected_nodes or default_batch_selection(spec, pool) or pool
        params["horizon"] = req.horizon
        params["selected_nodes"] = list(nodes)
        params["range_mode"] = req.parameters.range_mode
        params["return_band_pct"] = req.parameters.return_band_pct
        # 验证任务为历史时点隔离分析：禁止预拉取写入标准库（防未来数据混入）
        params["prefetch_data"] = False
        params["historical_mode"] = True
        return params

    @staticmethod
    async def _resolve_default_models() -> tuple[str, str]:
        """解析验证分析使用的默认模型（与引擎同一套配置解析，避免落到未配置的默认模型）。

        优先取分析引擎客户端实际解析出的 analyst/debate 模型；引擎解析失败或无配置时
        回退 ModelCapabilityService 的启用模型推荐；都没有返回空串。
        """
        try:
            from app.llm.providers import get_engine_clients

            clients = await get_engine_clients()
            analyst_model = getattr(getattr(clients.get("analyst"), "primary", None), "model", "") or ""
            debate_model = getattr(getattr(clients.get("debate"), "primary", None), "model", "") or ""
            if analyst_model and debate_model:
                return analyst_model, debate_model
        except Exception as e:  # noqa: BLE001 - 解析失败走推荐模型兜底
            logger.warning(f"验证任务引擎默认模型解析失败: {e}")
        try:
            from app.services.model_capability_service import get_model_capability_service

            rec_analyst, rec_debate = get_model_capability_service().recommend_models()
            return rec_analyst or "", rec_debate or ""
        except Exception as e:  # noqa: BLE001
            logger.warning(f"验证任务默认模型推荐失败: {e}")
            return "", ""

    def _build_analysis_request(self, doc: Dict[str, Any]) -> SingleAnalysisRequest:
        params = doc.get("parameters") or {}
        horizon = doc.get("horizon")
        nodes = params.get("selected_nodes") or list(HORIZON_DEFAULT_POOL.get(horizon, ()))
        if not nodes:
            raise VerificationStateError(
                f"验证任务 {doc.get('task_id')} 无可用分析师池（horizon={horizon}）"
            )
        kwargs: Dict[str, Any] = {
            "market_type": _MARKET_TO_TYPE.get(doc.get("market"), "A股"),
            "analysis_date": datetime.strptime(doc["as_of_date"], "%Y-%m-%d"),
            "selected_nodes": list(nodes),
            "stage_overrides": params.get("stage_overrides") or None,
            "horizon": horizon,
            "prefetch_data": False,
            "historical_mode": True,
        }
        for key in (
            "phase2_enabled",
            "phase2_debate_rounds",
            "phase3_enabled",
            "phase3_debate_rounds",
            "analyst_model",
            "debate_model",
        ):
            if params.get(key) is not None:
                kwargs[key] = params[key]
        analysis_params = AnalysisParameters(**kwargs)
        return SingleAnalysisRequest(
            symbol=doc["symbol"],
            workflow_slug=params.get("workflow_slug"),
            parameters=analysis_params,
        )

    # ── 创建与执行 ────────────────────────────────────────────────────

    async def create_task(self, request: Any, user_id: Any) -> Dict[str, Any]:
        """创建验证任务（status=pending）并关联隔离分析任务（不在此处启动执行）。"""
        if isinstance(request, CreateVerificationRequest):
            req = request
        elif isinstance(request, dict):
            try:
                req = CreateVerificationRequest.model_validate(request)
            except ValidationError as e:
                raise VerificationValidationError(f"创建验证任务参数非法: {e}") from e
        else:
            raise VerificationValidationError(
                f"创建验证任务参数非法: 期望 CreateVerificationRequest/dict，收到 {type(request).__name__}"
            )

        as_of_date = parse_as_of_date(req.as_of_date)
        horizon_days = horizon_days_of(req.horizon) or DEFAULT_HORIZON_DAYS
        try:
            spec, _ = await asyncio.to_thread(load_analysis_workflow, req.parameters.workflow_slug)
        except WorkflowLoadError as exc:
            raise VerificationValidationError(str(exc)) from exc
        params_snapshot = self._build_parameters_snapshot(req, spec)
        params_snapshot["workflow_slug"] = spec.slug
        if not params_snapshot.get("analyst_model") or not params_snapshot.get("debate_model"):
            rec_analyst, rec_debate = await self._resolve_default_models()
            if rec_analyst and not params_snapshot.get("analyst_model"):
                params_snapshot["analyst_model"] = rec_analyst
            if rec_debate and not params_snapshot.get("debate_model"):
                params_snapshot["debate_model"] = rec_debate
        task_id = str(uuid.uuid4())
        now = now_tz()
        doc: Dict[str, Any] = {
            "task_id": task_id,
            "user_id": str(user_id),
            "symbol": req.symbol,
            "market": req.market,
            "as_of_date": as_of_date,
            "horizon": req.horizon,
            "horizon_days": horizon_days,
            "parameters": params_snapshot,
            "status": "pending",
            "analysis_task_id": None,
            "report_id": None,
            "decision": None,
            "data_cutoff": None,
            "outcome": None,
            "prelim_score": None,
            "review": ReviewOut().model_dump(),
            "channel": "backtest",
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        await self._ensure_indexes()
        await self._coll().insert_one(doc)

        try:
            analysis_req = self._build_analysis_request(doc)
            analysis_svc = self._get_analysis_service()
            created = await analysis_svc.create_analysis_task(str(user_id), analysis_req)
            analysis_task_id = created["task_id"]
            await self._coll().update_one(
                {"task_id": task_id},
                {"$set": {"analysis_task_id": analysis_task_id, "updated_at": now_tz()}},
            )
            doc["analysis_task_id"] = analysis_task_id
        except Exception as e:
            logger.error(
                f"验证任务创建分析任务失败 task_id={task_id} symbol={req.symbol} as_of={as_of_date}: {e}",
                exc_info=True,
            )
            update = {"status": "failed", "error": f"创建分析任务失败: {e}"[:500], "updated_at": now_tz()}
            await self._coll().update_one({"task_id": task_id}, {"$set": update})
            doc.update(update)
            raise VerificationStateError(f"验证任务 {task_id} 创建分析任务失败: {e}") from e
        return self._to_out(doc).model_dump()

    async def _linked_analysis_status(self, analysis_task_id: Optional[str]) -> Optional[str]:
        """读取关联分析任务的当前状态，只用于判定失败说明，不写任务文档。"""
        if not analysis_task_id:
            return None
        try:
            doc = await get_mongo_db().analysis_tasks.find_one(
                {"task_id": analysis_task_id}, {"status": 1}
            )
        except Exception as e:
            logger.warning(f"读取关联分析任务状态失败 task_id={analysis_task_id}: {e}")
            return None
        return (doc or {}).get("status")

    async def _mark_verification_failed(self, task_id: str, reason: str, run_id: str) -> Dict[str, Any]:
        """仅将仍处于 running 的验证任务落为 failed，失败说明经安全过滤。"""
        await self._coll().update_one(
            {"task_id": task_id, "status": "running", "analysis_run_id": run_id},
            {
                "$set": {
                    "status": "failed",
                    "error": lifecycle.safe_failure_reason(reason),
                    "updated_at": now_tz(),
                }
            },
        )
        return self._to_out(await self._load_task(task_id)).model_dump()

    async def _linked_loss_reason(self, analysis_task_id: str, default_reason: str) -> str:
        """关联任务已被取消时给出明确原因，其余情况沿用默认失败说明。"""
        if await self._linked_analysis_status(analysis_task_id) == "cancelled":
            return "分析任务已取消"
        return default_reason

    async def run_analysis_task(self, task_id: str, owner_id: Optional[str] = None) -> Dict[str, Any]:
        """执行验证任务的隔离分析（pending → running → analyzed / failed）。

        验证任务仅允许从 pending 条件更新进入 running，重复调用返回当前记录；
        关联分析任务与普通分析共用执行名额并通过 lifecycle 条件更新认领、保存与收尾。
        任何取消或保存失败都不发布预测、不登记回测结算、不覆盖关联任务终态。
        """
        doc = await self._load_task(task_id, owner_id)
        if doc.get("status") != "pending":
            return self._to_out(doc).model_dump()

        coll = self._coll()
        analysis_svc = self._get_analysis_service()
        analysis_task_id = doc.get("analysis_task_id")
        run_id = str(uuid.uuid4())
        owns_validation = False
        try:
            async with analysis_svc.execution_slot():
                now = now_tz()
                transitioned = await coll.update_one(
                    {"task_id": task_id, "status": "pending"},
                    {"$set": {"status": "running", "error": None, "updated_at": now, "analysis_run_id": run_id}},
                )
                if transitioned.modified_count == 0:
                    return self._to_out(await self._load_task(task_id, owner_id)).model_dump()
                owns_validation = True
                doc.update({"status": "running", "error": None, "updated_at": now})

                request = self._build_analysis_request(doc)
                if not analysis_task_id:
                    created = await analysis_svc.create_analysis_task(str(doc["user_id"]), request)
                    analysis_task_id = created["task_id"]
                    await coll.update_one(
                        {"task_id": task_id, "status": "running", "analysis_run_id": run_id},
                        {"$set": {"analysis_task_id": analysis_task_id, "updated_at": now_tz()}},
                    )
                    doc["analysis_task_id"] = analysis_task_id

                claimed = await lifecycle.claim(analysis_task_id, run_id)
                if not claimed:
                    reason = await self._linked_loss_reason(analysis_task_id, "分析任务无法领取")
                    return await self._mark_verification_failed(task_id, reason, run_id)

                runner = self._resolve_runner(run_id)
                result = runner(request, analysis_task_id, str(doc["user_id"]))
                if inspect.isawaitable(result):
                    result = await result
                if not isinstance(result, dict):
                    raise VerificationStateError(
                        f"验证任务 {task_id} 分析执行器返回非法结果类型 {type(result).__name__}"
                    )

                if not await lifecycle.begin_save(analysis_task_id, run_id):
                    reason = await self._linked_loss_reason(analysis_task_id, "分析任务未取得保存权")
                    return await self._mark_verification_failed(task_id, reason, run_id)

                # 已获得保存权。即使宿主收到退出信号，也要等引用和终态写入后再释放名额。
                saving = asyncio.create_task(
                    self._publish_analysis(doc, result, run_id, owner_id, analysis_svc)
                )
                try:
                    return await asyncio.shield(saving)
                except asyncio.CancelledError:
                    await saving
                    raise
        except (Exception, asyncio.CancelledError) as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            if not cancelled:
                logger.error("验证任务 %s 的关联分析 %s 执行失败", task_id, analysis_task_id, exc_info=True)
            reason = "分析任务超时或中断" if cancelled else str(exc)
            if analysis_task_id and owns_validation:
                reason = await self._linked_loss_reason(analysis_task_id, reason)
                try:
                    # claim 的返回值也可能在传输中丢失，直接用 run_id 匹配，不影响其他执行者。
                    await lifecycle.finish(analysis_task_id, run_id, success=False, error=reason)
                except Exception:
                    logger.warning("关联分析任务 %s 失败收尾异常", analysis_task_id, exc_info=True)
            if not owns_validation and not cancelled:
                raise
            failed = await self._mark_verification_failed(task_id, reason, run_id)
            if cancelled:
                raise
            return failed

    async def _publish_analysis(
        self, doc: Dict[str, Any], result: Dict[str, Any], run_id: str, owner_id: Optional[str], analysis_svc: Any
    ) -> Dict[str, Any]:
        """保存同一执行者的分析报告与预测，登记有有效信号的回测样本。"""
        task_id, analysis_task_id = doc["task_id"], doc["analysis_task_id"]
        if not has_analysis_output(result):
            reason = lifecycle.NO_ANALYSIS_OUTPUT
            if not await lifecycle.finish(
                analysis_task_id, run_id, success=False, error=reason,
                workflow_snapshot=lifecycle.take_workflow_snapshot(result),
            ):
                reason = await self._linked_loss_reason(analysis_task_id, "分析任务未完成收尾")
            return await self._mark_verification_failed(task_id, reason, run_id)
        coll = self._coll()
        try:
            await analysis_svc._save_analysis_result_web_style(
                analysis_task_id, str(doc["user_id"]), result, run_id=run_id
            )
        except Exception as save_err:
            raise VerificationError("分析报告保存失败") from save_err

        if not await lifecycle.finish(analysis_task_id, run_id, success=True):
            reason = await self._linked_loss_reason(analysis_task_id, "分析任务未完成收尾")
            return await self._mark_verification_failed(task_id, reason, run_id)

        report_id = None
        try:
            report = await analysis_svc._find_report_by_task_id(
                analysis_task_id, str(doc["user_id"])
            )
            if isinstance(report, dict):
                report_id = report.get("analysis_id") or (
                    str(report["_id"]) if report.get("_id") is not None else None
                )
        except Exception as e:
            logger.warning(
                f"读取验证任务报告引用失败 task_id={task_id} analysis_task_id={analysis_task_id}: {e}"
            )
        if not report_id:
            report_id = result.get("analysis_id")

        decision = extract_decision(result)
        signal = _scoreable_signal(decision)
        data_cutoff = result.get("data_cutoff") or doc["as_of_date"]
        published_at = now_tz()
        update = {
            "status": "analyzed",
            "report_id": report_id,
            "decision": decision,
            "data_cutoff": data_cutoff,
            "error": None,
            "updated_at": published_at,
        }
        if signal is not None:
            update["auto_score_queue_at"] = published_at
        written = await coll.update_one(
            {"task_id": task_id, "status": "running", "analysis_run_id": run_id}, {"$set": update}
        )
        if written.matched_count == 0:
            return self._to_out(await self._load_task(task_id, owner_id)).model_dump()
        doc.update(update)

        # 仅在分析结果已成功发布后登记回测结算，取消或失败路径不落结算
        if signal is not None:
            try:
                await self.settlement.register_backtest(
                    task_id=task_id,
                    user_id=doc["user_id"],
                    symbol=doc["symbol"],
                    stock_name=None,
                    market=doc["market"],
                    decision_date=doc["as_of_date"],
                    signal=signal,
                    stated_confidence=decision.get("confidence"),
                    key_prices=decision.get("key_indicators") or {},
                    horizon_days=doc.get("horizon_days") or DEFAULT_HORIZON_DAYS,
                    board=infer_board(doc["symbol"]) if doc["market"] == "CN" else None,
                    decision_summary=decision.get("summary") or "",
                    signal_source=decision.get("signal_source") or "verification",
                    outcome=None,
                )
            except Exception as e:
                logger.warning(f"验证任务回测结算登记失败(忽略) task_id={task_id}: {e}")
        return self._to_out(doc).model_dump()

    # ── 查询 ──────────────────────────────────────────────────────────

    async def get_task(self, task_id: str, owner_id: Optional[str] = None) -> Dict[str, Any]:
        doc = await self._load_task(task_id, owner_id)
        return self._to_out(doc).model_dump()

    async def list_tasks(
        self,
        *,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        market: Optional[str] = None,
        horizon: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        user_id: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> VerificationTaskListOut:
        query: Dict[str, Any] = {}
        if status:
            if status not in _VALID_STATUS:
                raise VerificationValidationError(f"status 非法: {status!r}（允许 {'/'.join(_VALID_STATUS)}）")
            query["status"] = status
        if symbol:
            query["symbol"] = symbol.strip()
        if market:
            if market not in _VALID_MARKETS:
                raise VerificationValidationError(f"market 非法: {market!r}")
            query["market"] = market
        if horizon:
            if horizon not in _VALID_HORIZONS:
                raise VerificationValidationError(f"horizon 非法: {horizon!r}")
            query["horizon"] = horizon
        if user_id:
            query["user_id"] = str(user_id)
        start = _validate_date_str(start_date, "start_date")
        end = _validate_date_str(end_date, "end_date")
        if start or end:
            dr: Dict[str, str] = {}
            if start:
                dr["$gte"] = start
            if end:
                dr["$lte"] = end
            query["as_of_date"] = dr
        page = max(1, int(page))
        page_size = min(100, max(1, int(page_size)))

        await self._ensure_indexes()
        coll = self._coll()
        total = await coll.count_documents(query)
        cursor = (
            coll.find(query, {"_id": 0, "outcome.window_quotes": 0})
            .sort([("created_at", -1), ("task_id", 1)])
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)
        items = [self._to_out(d) for d in docs]
        return VerificationTaskListOut(items=items, total=total, page=page, page_size=page_size)

    # ── 对照与初步评分 ────────────────────────────────────────────────

    async def _load_window_quotes(
        self, market: str, symbol: str, entry_date: str, exit_date: str, task_id: str
    ) -> List[Dict[str, Any]]:
        try:
            rows = await read_daily_quotes_adjusted(
                market, symbol, start_date=entry_date, end_date=exit_date
            )
        except Exception as e:
            logger.warning(
                f"读取持有期行情失败(区间/回撤降级 None) task_id={task_id} {market}/{symbol} "
                f"{entry_date}~{exit_date}: {e}"
            )
            return []
        return [
            r
            for r in (rows or [])
            if entry_date <= str(r.get("trade_date") or "")[:10] <= exit_date
        ]

    async def _collect_events(
        self, market: str, symbol: str, start_date: str, end_date: str
    ) -> Tuple[List[Dict[str, Any]], int, List[str]]:
        """区间内事件摘要：公司行为（除权除息）与新闻/公告，仅经 DataInterface 标准库读取。

        两域统一以出场日为 as_of 只读，晚于出场日公告或缺失实施日/公告日的 A 股
        公司行动不可见。返回 (截取后的可见事件, 截取前总条数, 读取失败域名)。
        截取优先公司行为、公告、新闻，同类按时间从早到晚，超过上限后按日期重排。
        """
        events: List[Dict[str, Any]] = []
        event_errors: List[str] = []
        di = DataInterface.get_instance()
        try:
            resp = await di.read(
                market,
                "corporate_actions",
                symbol,
                start_date=start_date,
                end_date=end_date,
                as_of=end_date,
            )
            for r in (resp or {}).get("data") or []:
                day = str(r.get("ex_date") or r.get("announce_date") or "")[:10]
                if not day or not (start_date <= day <= end_date):
                    continue
                detail: Dict[str, Any] = {
                    k: r.get(k)
                    for k in (
                        "action_type",
                        "amount",
                        "currency",
                        "ratio_from",
                        "ratio_to",
                        "rights_price",
                        "announce_date",
                        "ex_date",
                        "record_date",
                        "pay_date",
                    )
                    if r.get(k) is not None
                }
                if r.get("components") is not None:
                    detail["components"] = r.get("components")
                events.append(
                    {
                        "type": "corporate_action",
                        "date": day,
                        "action_type": r.get("action_type"),
                        "data_source": r.get("data_source"),
                        "title": f"除权除息：{r.get('action_type') or '公司行为'}",
                        "detail": detail,
                        "source_domain": "corporate_actions",
                    }
                )
        except Exception as e:
            event_errors.append("corporate_actions")
            logger.debug(f"读取公司行为事件失败 {market}/{symbol}: {e}")

        try:
            resp = await di.read(
                market, "news", symbol, start_date=start_date, end_date=end_date, as_of=end_date
            )
            for r in (resp or {}).get("data") or []:
                day = str(r.get("publish_time") or "")[:10]
                if not day or not (start_date <= day <= end_date):
                    continue
                is_announcement = str(r.get("type") or "").lower() in ("announcement", "公告")
                events.append(
                    {
                        "type": "announcement" if is_announcement else "news",
                        "date": day,
                        "publish_time": r.get("publish_time"),
                        "title": r.get("title") or "",
                        "summary": str(r.get("summary") or r.get("content") or "")[:200],
                        "source": r.get("source"),
                        "source_domain": "news",
                    }
                )
        except Exception as e:
            event_errors.append("news")
            logger.debug(f"读取新闻事件失败 {market}/{symbol}: {e}")

        events_total = len(events)
        priority = {"corporate_action": 0, "announcement": 1, "news": 2}
        ordered = sorted(
            events,
            key=lambda e: (
                priority.get(str(e.get("type")), 3),
                str(e.get("date") or ""),
                str(e.get("publish_time") or ""),
            ),
        )
        selected = ordered[:_EVENT_LIMIT]
        selected.sort(key=lambda e: (str(e.get("date") or ""), str(e.get("publish_time") or "")))
        return selected, events_total, event_errors

    @staticmethod
    def _has_human_judgment(doc: Dict[str, Any]) -> bool:
        """审核记录中是否已有人工判定（verdict 非空，含待复核 pending）。"""
        review = doc.get("review") if isinstance(doc.get("review"), dict) else {}
        return bool(review.get("verdict"))

    def _score_stored_result(self, doc: Dict[str, Any], *, reason: str) -> Dict[str, Any]:
        """不重新评分的响应：保持既有 API 结构，返回当前已存任务。"""
        out = self._to_out(doc)
        return {
            "task_id": doc.get("task_id"),
            "task_status": out.status,
            "scored": False,
            "reason": reason,
            "days_remaining": None,
            "task": out.model_dump(),
        }

    def _check_review_version(self, doc: Dict[str, Any], expected_updated_at: str) -> None:
        """管理页依据已展示的结果复核，版本改变时要求重读，禁止覆盖确认结论。"""
        current = self._to_out(doc).model_dump()
        if (
            not expected_updated_at
            or current.get("updated_at") != expected_updated_at
            or current.get("status") != "scored"
            or not current.get("outcome")
            or not current.get("prelim_score")
            or (current.get("review") or {}).get("review_status") == "reviewed"
        ):
            raise VerificationStateError("验证任务的评分或审核状态已变更，请重新查询")

    async def _resolve_legacy_prices(
        self, doc: Dict[str, Any], decision: Dict[str, Any]
    ) -> tuple[Dict[str, Any], bool]:
        """按同任务、同用户、同编号原始报告复核旧版可疑价格。

        无旧版可疑价格时不查库；报告缺失、归属/编号不匹配或缺少可核验内容时
        抛 VerificationStateError 拒绝重评并保持原记录；仅更新可疑金额字段。
        """
        suspicious = _suspicious_price_fields(decision)
        if not suspicious:
            return decision, False
        identity = {
            "task_id": doc.get("analysis_task_id"),
            "user_id": doc.get("user_id"),
            "analysis_id": doc.get("report_id"),
        }
        report = None
        if all(identity.values()):
            report = await get_mongo_db().analysis_reports.find_one(
                identity, {"_id": 0, "structured_summary": 1, "decision": 1}
            )
        original = extract_decision(report or {})
        # 即使引用号相同，缺失原始指标也不能证明旧价格来自这份报告。
        if not report or not original["key_indicators"] or any(
            original["key_indicators"].get(alias) != decision["key_indicators"].get(alias)
            for field, aliases in _PRICE_FIELD_ALIASES if field in suspicious
            for alias in aliases
        ):
            raise VerificationStateError("旧版价格与原始报告无法核对，已保留原记录，不能重新评分")
        updated = {**decision, **{key: original[key] for key in suspicious}}
        return updated, updated != decision

    async def score_task(
        self, task_id: str, owner_id: Optional[str] = None, *, expected_updated_at: Optional[str] = None
    ) -> Dict[str, Any]:
        """到期后对照真实结果与区间事件并做初步评分；未到期不结算。

        已有人工判定（含 pending）或已审核（reviewed）的任务只返回已存结果，
        不改 outcome/scored_at，也不重写结算记录。已评分但无人审核时允许重试。
        传入 expected_updated_at 则只校验并返回预览时已展示的评分，过期时拒绝。
        """
        doc = await self._load_task(task_id, owner_id)
        if expected_updated_at is not None:
            self._check_review_version(doc, expected_updated_at)
            return self._score_stored_result(doc, reason="previewed_score")
        status = doc.get("status")
        if status not in ("analyzed", "scored", "reviewed"):
            raise VerificationStateError(
                f"验证任务 {task_id} 当前状态为 {status}，需先完成隔离分析（analyzed）后才能评分"
            )
        if status == "reviewed" or self._has_human_judgment(doc):
            return self._score_stored_result(doc, reason="already_reviewed")

        market = doc["market"]
        symbol = doc["symbol"]
        as_of_date = doc["as_of_date"]
        horizon_days = doc.get("horizon_days") or horizon_days_of(doc.get("horizon")) or DEFAULT_HORIZON_DAYS
        decision = self._decision_of(doc)
        signal = _scoreable_signal(decision)
        if signal is None:
            return self._score_stored_result(doc, reason="no_signal")
        board = infer_board(symbol) if market == "CN" else None

        settlement = self.settlement
        evaluation = await settlement.evaluate_outcome(
            market=market,
            symbol=symbol,
            decision_date=as_of_date,
            signal=signal,
            horizon_days=horizon_days,
            board=board,
        )
        eval_status = evaluation.get("status")
        if eval_status == "pending":
            days_remaining = await settlement.days_remaining(market, as_of_date, horizon_days)
            out = self._to_out(doc)
            return {
                "task_id": task_id,
                "task_status": out.status,
                "scored": False,
                "reason": "not_due",
                "days_remaining": days_remaining,
                "task": out.model_dump(),
            }

        decision, decision_changed = await self._resolve_legacy_prices(doc, decision)
        params = doc.get("parameters") if isinstance(doc.get("parameters"), dict) else {}
        range_mode = params.get("range_mode") or "target_based"
        band_pct = float(params.get("return_band_pct") or 5.0)
        confidence = to_confidence(decision.get("confidence"), unit="percent")

        if eval_status == "unfillable":
            outcome: Dict[str, Any] = {
                "settlement_status": "unfillable",
                "entry_date": evaluation.get("entry_date"),
                "entry_price": evaluation.get("entry_price"),
                "failure_reason": evaluation.get("failure_reason"),
                "events": [],
                "events_total": 0,
                "event_errors": [],
            }
            prelim: Dict[str, Any] = {
                "direction_hit": None,
                "direction_hit_vs_benchmark": None,
                "range_hit": None,
                "confidence_calibrated": None,
                "confidence": confidence,
                "range_mode": range_mode,
                "range_band_pct": band_pct,
            }
        else:
            entry_date = evaluation["entry_date"]
            exit_date = evaluation["exit_date"]
            rows = await self._load_window_quotes(market, symbol, entry_date, exit_date, task_id)
            window_quotes = _build_window_quotes(rows, entry_date, exit_date)
            max_dd = _compute_max_drawdown_pct(rows, entry_date)
            range_hit = _compute_range_hit(
                signal, decision, range_mode, band_pct, evaluation.get("return_pct"), rows
            )
            direction_hit = evaluation.get("direction_hit")
            bench_hit = evaluation.get("direction_hit_vs_benchmark")
            events, events_total, event_errors = await self._collect_events(
                market, symbol, as_of_date, exit_date
            )
            outcome = {
                "settlement_status": "settled",
                "entry_date": entry_date,
                "entry_price": evaluation.get("entry_price"),
                "exit_date": exit_date,
                "exit_price": evaluation.get("exit_price"),
                "return_pct": evaluation.get("return_pct"),
                "benchmark_symbol": evaluation.get("benchmark_symbol"),
                "bench_entry": evaluation.get("bench_entry"),
                "bench_exit": evaluation.get("bench_exit"),
                "benchmark_return_pct": evaluation.get("benchmark_return_pct"),
                "alpha_pct": evaluation.get("alpha_pct"),
                "max_drawdown_pct": max_dd,
                "actual_direction": evaluation.get("actual_direction"),
                "events": events,
                "events_total": events_total,
                "event_errors": event_errors,
                "window_quotes": window_quotes,
            }
            calibrated = None
            if confidence is not None and direction_hit is not None:
                calibrated = (confidence >= 50) == bool(direction_hit)
            prelim = {
                "direction_hit": direction_hit,
                "direction_hit_vs_benchmark": bench_hit,
                "range_hit": range_hit,
                "confidence_calibrated": calibrated,
                "confidence": confidence,
                "range_mode": range_mode,
                "range_band_pct": band_pct,
            }

        new_status = "scored"
        # 人工复核会改写 updated_at，评分结果的可见时间需随本次结果单独保存。
        scored_at = now_tz()
        update = {
            "status": new_status,
            "outcome": outcome,
            "prelim_score": prelim,
            "error": None,
            "scored_at": scored_at,
            "updated_at": scored_at,
        }
        score_filter: Dict[str, Any] = {
            "task_id": task_id,
            "status": status,
            "scored_at": doc.get("scored_at"),
            "$or": [
                {"review.verdict": {"$exists": False}},
                {"review.verdict": {"$in": [None, ""]}},
            ],
        }
        if decision_changed:
            # 旧版价格修正和初评一并写入；若在取行情期间原快照已变，放弃本次结果。
            score_filter["decision"] = doc["decision"]
            update["decision"] = decision
        written = await self._coll().update_one(score_filter, {"$set": update})
        if written.matched_count == 0:
            latest = await self._load_task(task_id, owner_id)
            reason = (
                "already_reviewed"
                if latest.get("status") == "reviewed" or self._has_human_judgment(latest)
                else "concurrent_update"
            )
            return self._score_stored_result(latest, reason=reason)
        doc.update(update)

        try:
            await settlement.register_backtest(
                task_id=task_id,
                user_id=doc["user_id"],
                symbol=symbol,
                stock_name=None,
                market=market,
                decision_date=as_of_date,
                signal=signal,
                stated_confidence=confidence,
                key_prices=decision.get("key_indicators") or {},
                horizon_days=horizon_days,
                board=board,
                decision_summary=decision.get("summary") or "",
                signal_source=decision.get("signal_source") or "verification",
                outcome=evaluation,
            )
        except Exception as e:
            logger.warning(f"验证任务回测结算同步失败(忽略) task_id={task_id}: {e}")

        return {
            "task_id": task_id,
            "task_status": new_status,
            "scored": True,
            "reason": None,
            "days_remaining": None,
            "task": self._to_out(doc).model_dump(),
        }

    async def score_due_tasks(self, limit: int = 200) -> Dict[str, int]:
        """批量对到期 analyzed 任务执行对照评分（每日调度入口）。

        无方向报告不占评分名额。固定队首至多 limit 条，逐条复用 score_task。尚未到期和异常条目留在
        analyzed 并移到队尾，不改变业务时间或复核版本。旧记录无排队时间，
        按原创建时间和唯一编号排在已有排队时间的记录前，首次尝试后自然轮转。
        返回 checked、scored、skipped 和 failed 计数。单条异常不阻断其他任务。
        """
        stats = {"checked": 0, "scored": 0, "skipped": 0, "failed": 0}
        await self._ensure_indexes()
        batch = max(1, int(limit or 200))
        coll = self._coll()
        docs = await (
            coll.find(_AUTO_SCORE_FILTER, {"task_id": 1, "auto_score_queue_at": 1})
            .sort(_AUTO_SCORE_ORDER)
            .limit(batch)
            .to_list(length=batch)
        )
        if not docs:
            return stats

        # BSON 日期只保留毫秒。检查时间若与队尾同毫秒或遇到时钟回拨，
        # 按队尾后一毫秒入队，否则较早的 created_at 会让本条一直占据队首。
        last = await coll.find_one(
            {**_AUTO_SCORE_FILTER, "auto_score_queue_at": {"$type": "date"}},
            {"auto_score_queue_at": 1},
            sort=[("auto_score_queue_at", -1)],
        )
        tail = last["auto_score_queue_at"] if last else None
        for doc in docs:
            stats["checked"] += 1
            task_id = doc.get("task_id")
            outcome = "failed"
            if not task_id:
                logger.warning("验证自动评分跳过缺少 task_id 的记录 _id=%s", doc["_id"])
            else:
                try:
                    res = await self.score_task(str(task_id))
                    outcome = "scored" if res.get("scored") else "skipped"
                except Exception as exc:
                    logger.warning("验证自动评分单条失败(继续) task_id=%s: %s", task_id, exc)

            if outcome != "scored":
                checked_at = now_tz()
                tail = max(checked_at, tail + timedelta(milliseconds=1)) if tail else checked_at
                try:
                    # 只轮转本次看到的排队版本，避免覆盖并行评分、复核或其他调度者的新位置。
                    await coll.update_one(
                        {
                            "_id": doc["_id"],
                            **_AUTO_SCORE_FILTER,
                            "auto_score_queue_at": doc.get("auto_score_queue_at"),
                        },
                        {"$set": {"auto_score_queue_at": tail}},
                    )
                except Exception as exc:
                    outcome = "failed"
                    logger.warning("验证自动评分轮转失败(继续) _id=%s: %s", doc["_id"], exc)
            stats[outcome] += 1
        if any(stats.values()):
            logger.info(f"验证到期自动评分完成: {stats}")
        return stats

    # ── 人工审核 ──────────────────────────────────────────────────────

    async def review_task(
        self,
        task_id: str,
        review: Any,
        reviewer: str = "",
        owner_id: Optional[str] = None,
        *,
        expected_updated_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """保存人工判定。带预览版本的请求只接受已展示且没有变化的评分。"""
        doc = await self._load_task(task_id, owner_id)
        if expected_updated_at is not None:
            self._check_review_version(doc, expected_updated_at)
        if isinstance(review, ReviewRequest):
            req = review
        elif isinstance(review, dict):
            try:
                req = ReviewRequest.model_validate(review)
            except ValidationError as e:
                raise VerificationValidationError(f"验证任务 {task_id} 审核参数非法: {e}") from e
        else:
            raise VerificationValidationError(
                f"验证任务 {task_id} 审核参数非法: 期望 ReviewRequest/dict，收到 {type(review).__name__}"
            )

        status = doc.get("status")
        if status not in ("scored", "reviewed"):
            raise VerificationStateError(
                f"验证任务 {task_id} 当前状态为 {status}，需先完成初步评分（scored）后才能审核"
            )

        now = now_tz()
        review_doc: Dict[str, Any] = {
            "verdict": req.verdict,
            "reason": req.reason,
            "controllable_factors": list(req.controllable_factors),
            "uncontrollable_factors": list(req.uncontrollable_factors),
            "review_status": req.review_status,
            "reviewer": reviewer or None,
            "reviewed_at": now.isoformat() if req.review_status == "reviewed" else None,
        }
        new_status = "reviewed" if req.review_status == "reviewed" else "scored"
        written = await self._coll().update_one(
            {
                "task_id": task_id,
                "status": status,
                "review": doc.get("review"),
                "scored_at": doc.get("scored_at"),
                "updated_at": doc.get("updated_at"),
            },
            {"$set": {"review": review_doc, "status": new_status, "updated_at": now}},
        )
        if written.matched_count == 0:
            raise VerificationStateError(f"验证任务 {task_id} 评分或审核已更新，请刷新后再审核")
        doc["review"] = review_doc
        doc["status"] = new_status
        doc["updated_at"] = now
        return self._to_out(doc).model_dump()

    async def confirm_review(
        self, task_id: str, reviewer: str = "", owner_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """二次确认复核：把已提交审核置为 reviewed；已确认时幂等返回原记录。"""
        doc = await self._load_task(task_id, owner_id)
        review = doc.get("review") if isinstance(doc.get("review"), dict) else {}
        if not review.get("verdict"):
            raise VerificationStateError(f"验证任务 {task_id} 尚未提交审核内容，无法复核确认")
        status = doc.get("status")
        if status not in ("scored", "reviewed"):
            raise VerificationStateError(
                f"验证任务 {task_id} 当前状态为 {status}，无法复核确认"
            )
        if status == "reviewed" or review.get("review_status") == "reviewed":
            return self._to_out(doc).model_dump()
        now = now_tz()
        review_doc = {
            **review,
            "review_status": "reviewed",
            "reviewer": review.get("reviewer") or reviewer or None,
            "reviewed_at": now.isoformat(),
        }
        written = await self._coll().update_one(
            {"task_id": task_id, "status": status, "review": review},
            {"$set": {"review": review_doc, "status": "reviewed", "updated_at": now}},
        )
        if written.matched_count == 0:
            latest = await self._load_task(task_id, owner_id)
            latest_review = latest.get("review") or {}
            # 同一内容已由并发请求确认，保留首次确认的时间和审核人。
            if latest.get("status") == "reviewed" and all(
                latest_review.get(key) == review.get(key)
                for key in ("verdict", "reason", "controllable_factors", "uncontrollable_factors")
            ):
                return self._to_out(latest).model_dump()
            raise VerificationStateError(
                f"验证任务 {task_id} 审核记录已被并发修改，无法复核确认"
            )
        doc["review"] = review_doc
        doc["status"] = "reviewed"
        doc["updated_at"] = now
        return self._to_out(doc).model_dump()

    # ── 统计聚合 ──────────────────────────────────────────────────────

    @staticmethod
    def _decision_of(doc: Dict[str, Any]) -> Dict[str, Any]:
        d = doc.get("decision")
        return d if isinstance(d, dict) else {}

    @staticmethod
    def _prelim_of(doc: Dict[str, Any]) -> Dict[str, Any]:
        p = doc.get("prelim_score")
        return p if isinstance(p, dict) else {}

    @staticmethod
    def _outcome_of(doc: Dict[str, Any]) -> Dict[str, Any]:
        o = doc.get("outcome")
        return o if isinstance(o, dict) else {}

    @staticmethod
    def _review_of(doc: Dict[str, Any]) -> Dict[str, Any]:
        r = doc.get("review")
        return r if isinstance(r, dict) else {}

    @staticmethod
    def _hit_samples(docs: List[Dict[str, Any]], flag: str) -> List[Tuple[Dict[str, Any], bool]]:
        out: List[Tuple[Dict[str, Any], bool]] = []
        for d in docs:
            sig = _scoreable_signal(VerificationService._decision_of(d))
            val = VerificationService._prelim_of(d).get(flag)
            if sig in ("Buy", "Sell") and isinstance(val, bool):
                out.append((d, val))
        return out

    @staticmethod
    def _confidence_of(doc: Dict[str, Any]) -> Optional[float]:
        prelim = VerificationService._prelim_of(doc)
        conf = to_confidence(prelim.get("confidence"), unit="percent")
        if conf is None:
            conf = to_confidence(VerificationService._decision_of(doc).get("confidence"), unit="percent")
        return conf

    def _group_dim_stats(self, docs: List[Dict[str, Any]]) -> Dict[str, Any]:
        settled = [
            d
            for d in docs
            if d.get("status") in ("scored", "reviewed")
            and self._outcome_of(d).get("settlement_status") == "settled"
        ]
        hit_samples = self._hit_samples(settled, "direction_hit")
        hits = sum(1 for _, h in hit_samples if h)
        range_samples = self._hit_samples(settled, "range_hit")
        range_hits = sum(1 for _, h in range_samples if h)
        returns = [
            float(self._outcome_of(d)["return_pct"])
            for d in settled
            if isinstance(self._outcome_of(d).get("return_pct"), (int, float))
        ]
        return {
            "total": len(docs),
            "settled": len(settled),
            "hit_n": len(hit_samples),
            "hits": hits,
            "hit_rate": round(hits / len(hit_samples), 4) if hit_samples else None,
            "hit_ci": wilson_ci(hits, len(hit_samples)),
            "range_n": len(range_samples),
            "range_hit_rate": round(range_hits / len(range_samples), 4) if range_samples else None,
            "avg_return_pct": round(sum(returns) / len(returns), 2) if returns else None,
        }

    async def get_statistics(
        self,
        *,
        horizon: Optional[str] = None,
        market: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        symbol: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> VerificationStatisticsOut:
        """按 horizon / 市场 / 日期范围聚合统计（校验置信度校准 / Brier / ECE）。"""
        query: Dict[str, Any] = {}
        filters_used: Dict[str, Any] = {}
        if horizon:
            if horizon not in _VALID_HORIZONS:
                raise VerificationValidationError(f"horizon 非法: {horizon!r}")
            query["horizon"] = horizon
            filters_used["horizon"] = horizon
        if market:
            if market not in _VALID_MARKETS:
                raise VerificationValidationError(f"market 非法: {market!r}")
            query["market"] = market
            filters_used["market"] = market
        if symbol:
            query["symbol"] = symbol.strip()
            filters_used["symbol"] = symbol.strip()
        if user_id:
            query["user_id"] = str(user_id)
        start = _validate_date_str(start_date, "start_date")
        end = _validate_date_str(end_date, "end_date")
        if start or end:
            dr: Dict[str, str] = {}
            if start:
                dr["$gte"] = start
            if end:
                dr["$lte"] = end
            query["as_of_date"] = dr
            filters_used["start_date"] = start or None
            filters_used["end_date"] = end or None

        projection = {
            "_id": 0,
            "task_id": 1,
            "status": 1,
            "market": 1,
            "horizon": 1,
            "symbol": 1,
            "as_of_date": 1,
            "decision": 1,
            "outcome": 1,
            "prelim_score": 1,
            "review": 1,
        }
        docs = await self._coll().find(query, projection).to_list(length=None)

        scored_status = ("scored", "reviewed")
        settled = [
            d
            for d in docs
            if d.get("status") in scored_status
            and self._outcome_of(d).get("settlement_status") == "settled"
        ]
        unfillable = [
            d
            for d in docs
            if d.get("status") in scored_status
            and self._outcome_of(d).get("settlement_status") == "unfillable"
        ]
        analyzed = [self._decision_of(d) for d in docs if d.get("status") == "analyzed"]
        no_signal_count = sum(_scoreable_signal(decision) is None for decision in analyzed)
        pending = [d for d in docs if d.get("status") in ("pending", "running")]
        failed = [d for d in docs if d.get("status") == "failed"]
        reviewed_docs = [
            d
            for d in docs
            if self._review_of(d).get("review_status") == "reviewed" or d.get("status") == "reviewed"
        ]
        hold_count = sum(1 for d in settled if _scoreable_signal(self._decision_of(d)) == "Hold")

        hit_samples = self._hit_samples(settled, "direction_hit")
        hit_n = len(hit_samples)
        hits = sum(1 for _, h in hit_samples if h)
        hit_rate = round(hits / hit_n, 4) if hit_n else None

        bench_samples = self._hit_samples(settled, "direction_hit_vs_benchmark")
        bench_n = len(bench_samples)
        bench_hits = sum(1 for _, h in bench_samples if h)
        range_samples = self._hit_samples(settled, "range_hit")
        range_n = len(range_samples)
        range_hits = sum(1 for _, h in range_samples if h)

        returns = [
            float(self._outcome_of(d)["return_pct"])
            for d in settled
            if isinstance(self._outcome_of(d).get("return_pct"), (int, float))
        ]
        alphas = [
            float(self._outcome_of(d)["alpha_pct"])
            for d in settled
            if isinstance(self._outcome_of(d).get("alpha_pct"), (int, float))
        ]

        # 置信度校准（仅非 Hold、已结算、置信度与 direction_hit 均可用）
        calib_samples: List[Tuple[float, int]] = []
        for d, hit in hit_samples:
            conf = self._confidence_of(d)
            if conf is not None:
                calib_samples.append((conf, 1 if hit else 0))
        bucket_acc: Dict[str, Dict[str, float]] = {
            b: {"n": 0.0, "hits": 0.0, "conf_sum": 0.0} for b in _CALIBRATION_BUCKETS
        }
        for conf, y in calib_samples:
            acc = bucket_acc[_bucket_of(conf)]
            acc["n"] += 1
            acc["hits"] += y
            acc["conf_sum"] += conf
        calibration = []
        for b in _CALIBRATION_BUCKETS:
            acc = bucket_acc[b]
            n = int(acc["n"])
            calibration.append(
                CalibrationBucketOut(
                    bucket=b,
                    count=n,
                    avg_confidence=round(acc["conf_sum"] / n, 1) if n else None,
                    hit_rate=round(acc["hits"] / n, 4) if n else None,
                    avg_probability=round(acc["conf_sum"] / n / 100, 4) if n else None,
                )
            )
        calib_n = len(calib_samples)
        brier_score = None
        ece = None
        if calib_n:
            brier_score = round(
                sum((conf / 100.0 - y) ** 2 for conf, y in calib_samples) / calib_n, 4
            )
            ece_val = 0.0
            for b in _CALIBRATION_BUCKETS:
                acc = bucket_acc[b]
                n = int(acc["n"])
                if not n:
                    continue
                ece_val += (n / calib_n) * abs(acc["conf_sum"] / n / 100.0 - acc["hits"] / n)
            ece = round(ece_val, 4)

        # 按期限 / 市场分组
        by_horizon_groups: Dict[str, List[Dict[str, Any]]] = {}
        by_market_groups: Dict[str, List[Dict[str, Any]]] = {}
        for d in docs:
            hz = d.get("horizon") or "unknown"
            mk = d.get("market") or "unknown"
            by_horizon_groups.setdefault(hz, []).append(d)
            by_market_groups.setdefault(mk, []).append(d)
        by_horizon = []
        for hz, group in sorted(
            by_horizon_groups.items(), key=lambda kv: (_HORIZON_ORDER.get(kv[0], 99), kv[0])
        ):
            g = self._group_dim_stats(group)
            by_horizon.append(
                HorizonVerificationStatOut(
                    horizon=hz,
                    total=g["total"],
                    settled=g["settled"],
                    hit_n=g["hit_n"],
                    hit_rate=g["hit_rate"],
                    hit_ci=g["hit_ci"],
                    range_n=g["range_n"],
                    range_hit_rate=g["range_hit_rate"],
                    avg_return_pct=g["avg_return_pct"],
                )
            )
        by_market = []
        for mk, group in sorted(
            by_market_groups.items(), key=lambda kv: (_MARKET_ORDER.get(kv[0], 99), kv[0])
        ):
            g = self._group_dim_stats(group)
            by_market.append(
                MarketVerificationStatOut(
                    market=mk,
                    total=g["total"],
                    settled=g["settled"],
                    hit_n=g["hit_n"],
                    hit_rate=g["hit_rate"],
                    range_n=g["range_n"],
                    range_hit_rate=g["range_hit_rate"],
                )
            )

        # 按审核判定分组
        verdict_groups: Dict[str, List[Dict[str, Any]]] = {v: [] for v in _VALID_VERDICTS}
        for d in docs:
            verdict = self._review_of(d).get("verdict")
            if verdict in verdict_groups:
                verdict_groups[verdict].append(d)
        reviewed_total = sum(len(g) for g in verdict_groups.values())
        by_verdict = []
        for v in _VALID_VERDICTS:
            group = verdict_groups[v]
            g_settled = [
                d
                for d in group
                if d.get("status") in scored_status
                and self._outcome_of(d).get("settlement_status") == "settled"
            ]
            hs = self._hit_samples(g_settled, "direction_hit")
            h_hits = sum(1 for _, h in hs if h)
            by_verdict.append(
                VerdictStatOut(
                    verdict=v,
                    count=len(group),
                    ratio=round(len(group) / reviewed_total, 4) if reviewed_total else None,
                    hit_n=len(hs),
                    hit_rate=round(h_hits / len(hs), 4) if hs else None,
                )
            )

        return VerificationStatisticsOut(
            filters=filters_used,
            total=len(docs),
            settled_count=len(settled),
            not_due_count=len(analyzed) - no_signal_count,
            no_signal_count=no_signal_count,
            pending_count=len(pending),
            unfillable_count=len(unfillable),
            failed_count=len(failed),
            hold_count=hold_count,
            reviewed_count=len(reviewed_docs),
            hit_n=hit_n,
            hit_rate=hit_rate,
            hit_ci=wilson_ci(hits, hit_n),
            benchmark_hit_n=bench_n,
            benchmark_hit_rate=round(bench_hits / bench_n, 4) if bench_n else None,
            range_n=range_n,
            range_hit_rate=round(range_hits / range_n, 4) if range_n else None,
            avg_return_pct=round(sum(returns) / len(returns), 2) if returns else None,
            median_return_pct=round(statistics.median(returns), 2) if returns else None,
            avg_alpha_pct=round(sum(alphas) / len(alphas), 2) if alphas else None,
            alpha_n=len(alphas),
            calibration=calibration,
            brier_score=brier_score,
            ece=ece,
            calibration_n=calib_n,
            by_horizon=by_horizon,
            by_market=by_market,
            by_verdict=by_verdict,
        )

    # ── 导出 ──────────────────────────────────────────────────────────

    @staticmethod
    def _fmt_val(v: Any) -> str:
        if v is None:
            return "—"
        if isinstance(v, bool):
            return "是" if v else "否"
        return str(v)

    @staticmethod
    def _flatten_task(out: VerificationTaskOut) -> Dict[str, Any]:
        dec = out.decision or DecisionOut()
        outcome = out.outcome or OutcomeOut()
        prelim = out.prelim_score or PrelimScoreOut()
        review = out.review or ReviewOut()
        return {
            "task_id": out.task_id,
            "user_id": out.user_id,
            "symbol": out.symbol,
            "market": out.market,
            "as_of_date": out.as_of_date,
            "horizon": out.horizon,
            "horizon_days": out.horizon_days,
            "status": out.status,
            "analysis_task_id": out.analysis_task_id,
            "report_id": out.report_id,
            "data_cutoff": out.data_cutoff,
            "signal": dec.signal,
            "confidence": dec.confidence,
            "target_price": dec.target_price,
            "stop_loss": dec.stop_loss,
            "summary": dec.summary,
            "degraded": dec.degraded,
            "degraded_inputs": ",".join(dec.degraded_inputs),
            "summary_fallback": dec.summary_fallback,
            "settlement_status": outcome.settlement_status,
            "entry_date": outcome.entry_date,
            "entry_price": outcome.entry_price,
            "exit_date": outcome.exit_date,
            "exit_price": outcome.exit_price,
            "return_pct": outcome.return_pct,
            "benchmark_symbol": outcome.benchmark_symbol,
            "benchmark_return_pct": outcome.benchmark_return_pct,
            "alpha_pct": outcome.alpha_pct,
            "max_drawdown_pct": outcome.max_drawdown_pct,
            "actual_direction": outcome.actual_direction,
            "direction_hit": prelim.direction_hit,
            "direction_hit_vs_benchmark": prelim.direction_hit_vs_benchmark,
            "range_hit": prelim.range_hit,
            "confidence_calibrated": prelim.confidence_calibrated,
            "verdict": review.verdict,
            "review_status": review.review_status,
            "reviewer": review.reviewer,
            "reviewed_at": review.reviewed_at,
            "review_reason": review.reason,
            "controllable_factors": ",".join(review.controllable_factors),
            "uncontrollable_factors": ",".join(review.uncontrollable_factors),
            "events_count": len(outcome.events),
            "created_at": out.created_at.isoformat() if out.created_at else None,
            "updated_at": out.updated_at.isoformat() if out.updated_at else None,
        }

    def _render_markdown(self, out: VerificationTaskOut) -> str:
        dec = out.decision or DecisionOut()
        outcome = out.outcome or OutcomeOut()
        prelim = out.prelim_score or PrelimScoreOut()
        review = out.review or ReviewOut()
        if dec.summary_fallback:
            integrity_hint = (
                "汇总节点失败并返回占位摘要，占位信号、置信度与自动价格未视为真实结果；"
                "仅保留真实交易决策的方向与信心。"
            )
        elif dec.degraded or dec.degraded_inputs:
            integrity_hint = "部分输入失败或降级，结论基于剩余有效输入生成，请结合降级输入标签评估可靠性。"
        else:
            integrity_hint = "未记录输入缺失。旧任务可能没有完整性标记。"
        lines: List[str] = [
            f"# 预测验证任务 {out.task_id}",
            "",
            "## 基本信息",
            f"- 标的：{out.symbol}（{out.market}）",
            f"- 历史分析截止日：{out.as_of_date}",
            f"- 投资期限：{out.horizon}（{out.horizon_days} 个交易日）",
            f"- 状态：{out.status}",
            f"- 分析任务：{self._fmt_val(out.analysis_task_id)}",
            f"- 报告引用：{self._fmt_val(out.report_id)}",
            f"- 数据截止：{self._fmt_val(out.data_cutoff)}",
            f"- 通道：{out.channel}",
            "",
            "## 当时视角结论",
            f"- 信号：{self._fmt_val(dec.signal)}",
            f"- 置信度：{self._fmt_val(dec.confidence)}",
            f"- 目标价：{self._fmt_val(dec.target_price)}",
            f"- 止损价：{self._fmt_val(dec.stop_loss)}",
            f"- 摘要：{self._fmt_val(dec.summary)}",
            "",
            "## 输入完整性",
            f"- 降级（degraded）：{self._fmt_val(dec.degraded)}",
            f"- 汇总占位兜底（summary_fallback）：{self._fmt_val(dec.summary_fallback)}",
            f"- 降级输入（degraded_inputs）：{('、'.join(dec.degraded_inputs)) or '—'}",
            f"- 提示：{integrity_hint}",
            "",
            "## 真实结果对照",
            f"- 结算状态：{self._fmt_val(outcome.settlement_status)}",
            f"- 入场：{self._fmt_val(outcome.entry_date)} @ {self._fmt_val(outcome.entry_price)}",
            f"- 出场：{self._fmt_val(outcome.exit_date)} @ {self._fmt_val(outcome.exit_price)}",
            f"- 持有期收益：{self._fmt_val(outcome.return_pct)}%",
            f"- 基准（{self._fmt_val(outcome.benchmark_symbol)}）收益：{self._fmt_val(outcome.benchmark_return_pct)}%",
            f"- 超额收益 alpha：{self._fmt_val(outcome.alpha_pct)}%",
            f"- 最大回撤：{self._fmt_val(outcome.max_drawdown_pct)}%",
            f"- 实际方向：{self._fmt_val(outcome.actual_direction)}",
        ]
        if outcome.failure_reason:
            lines.append(f"- 不可成交原因：{outcome.failure_reason}")
        lines.extend(["", "## 区间事件"])
        if outcome.events:
            for ev in outcome.events:
                lines.append(
                    f"- {self._fmt_val(ev.get('date'))} [{self._fmt_val(ev.get('type'))}] "
                    f"{self._fmt_val(ev.get('title'))}"
                )
                if ev.get("type") == "corporate_action":
                    detail = ev.get("detail") if isinstance(ev.get("detail"), dict) else {}
                    fields: List[str] = []
                    for label, key in (
                        ("公司行为", "action_type"),
                        ("实施公告日", "announce_date"),
                        ("除权日", "ex_date"),
                        ("登记日", "record_date"),
                        ("到账日", "pay_date"),
                        ("金额", "amount"),
                        ("币种", "currency"),
                    ):
                        value = detail.get(key) if key in detail else ev.get(key)
                        if value is not None:
                            fields.append(f"{label}={value}")
                    if detail.get("ratio_from") is not None or detail.get("ratio_to") is not None:
                        fields.append(
                            f"比例={self._fmt_val(detail.get('ratio_from'))}"
                            f"→{self._fmt_val(detail.get('ratio_to'))}"
                        )
                    if detail.get("components"):
                        fields.append(
                            f"分项={json.dumps(detail['components'], ensure_ascii=False)}"
                        )
                    source = ev.get("data_source") or detail.get("data_source")
                    if source:
                        fields.append(f"来源={source}")
                    if fields:
                        lines.append(f"  - 明细：{'；'.join(fields)}")
                elif ev.get("source"):
                    lines.append(f"  - 来源：{self._fmt_val(ev.get('source'))}")
        else:
            lines.append("- 无")
        if outcome.events_total is not None and outcome.events_total > len(outcome.events):
            lines.append(
                f"- 事件已截断：可见共 {outcome.events_total} 条，仅保存前 {len(outcome.events)} 条"
            )
        if outcome.event_errors:
            lines.append(
                "- 未覆盖提示：事件读取失败域 "
                + "、".join(outcome.event_errors)
                + "，缺失内容不能视为没有发生"
            )
        if outcome.events_total is None:
            lines.append("- 未覆盖提示：旧记录未记录事件可见总数，不能据此断定已完整覆盖")
        elif not outcome.events and not outcome.event_errors:
            lines.append("- 未覆盖提示：未记录到事件不代表未发生，数据可能未覆盖该区间")
        lines.extend(
            [
                "",
                "## 初步评分",
                f"- 方向命中：{self._fmt_val(prelim.direction_hit)}",
                f"- 超额方向命中：{self._fmt_val(prelim.direction_hit_vs_benchmark)}",
                f"- 区间命中（{self._fmt_val(prelim.range_mode)}）：{self._fmt_val(prelim.range_hit)}",
                f"- 置信度校准：{self._fmt_val(prelim.confidence_calibrated)}",
                "",
                "## 人工审核",
                f"- 判定：{self._fmt_val(review.verdict)}",
                f"- 审核状态：{self._fmt_val(review.review_status)}",
                f"- 审核人：{self._fmt_val(review.reviewer)}",
                f"- 审核时间：{self._fmt_val(review.reviewed_at)}",
                f"- 理由：{self._fmt_val(review.reason or None)}",
                "- 可控因素："
                + (
                    "、".join(
                        CONTROLLABLE_FACTOR_LABELS.get(f, f) for f in review.controllable_factors
                    )
                    or "—"
                ),
                f"- 不可控因素：{('、'.join(review.uncontrollable_factors)) or '—'}",
                "",
            ]
        )
        return "\n".join(lines)

    def _render_csv(self, out: VerificationTaskOut) -> str:
        row = self._flatten_task(out)
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=list(row.keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
        return buf.getvalue()

    async def export_task(
        self, task_id: str, fmt: str = "md", owner_id: Optional[str] = None
    ) -> Tuple[str, str]:
        """导出验证任务（md/csv/json），返回 (内容字符串, content-type)。"""
        doc = await self._load_task(task_id, owner_id)
        out = self._to_out(doc)
        fmt_norm = str(fmt or "md").strip().lower()
        if fmt_norm not in _EXPORT_MEDIA_TYPES:
            raise VerificationValidationError(
                f"不支持的导出格式 {fmt!r}（验证任务 {task_id} 支持 md/csv/json）"
            )
        if fmt_norm == "md":
            content = self._render_markdown(out)
        elif fmt_norm == "csv":
            content = self._render_csv(out)
        else:
            content = json.dumps(out.model_dump(), ensure_ascii=False, indent=2)
        return content, _EXPORT_MEDIA_TYPES[fmt_norm]


_verification_service: Optional[VerificationService] = None


def get_verification_service() -> VerificationService:
    global _verification_service
    if _verification_service is None:
        _verification_service = VerificationService()
    return _verification_service
