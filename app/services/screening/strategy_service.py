# data-access-exempt: FactorScores/ScreeningRecommendations 仓储直连；仓储归位后移除
"""选股策略运行服务 — L0 消费层（读 factor_scores，过滤+排序+落库推荐）与自定义策略模板 CRUD。

边界：只经 DataInterface/repo 读标准库，不直连数据源；
LLM 相关（L1）在 insight_service，本服务不触 LLM（自动研判由
generate_daily_recommendations 的调用方（worker job）串联，见 Task 8/9）。
自定义策略模板存 screening_strategy_templates 集合；内置策略保持 YAML 只读。
"""

import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from app.data.core.interface import DataInterface
from app.data.factors.strategy_config import get_strategies
from app.data.schema.domains.factor_scores import FACTOR_FIELDS
from app.data.storage.mongo.repositories.screening_recommendations_repo import (
    ScreeningRecommendationsRepo,
)
from app.data.storage.mongo.repositories.screening_strategy_templates_repo import (
    ScreeningStrategyTemplatesRepo,
)
from app.models import screening_dsl as dsl
from app.services.screening.status_service import get_data_status, screening_date_filter
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

_OPS = {
    ">": lambda v, t: v is not None and v > t,
    ">=": lambda v, t: v is not None and v >= t,
    "<": lambda v, t: v is not None and v < t,
    "<=": lambda v, t: v is not None and v <= t,
    "==": lambda v, t: v is not None and v == t,
    "!=": lambda v, t: v is not None and v != t,
    "between": lambda v, t: v is not None and t[0] <= v <= t[1],
}

# 策略结果条目里回传给前端的因子子集（控制响应体大小）
_KEY_FACTORS = [
    "ret_5d", "ret_20d", "bias_ma20", "ma20_slope", "macd_golden_days",
    "turnover_amp", "main_inflow_5d_pct", "pe_ttm_percentile", "roe",
    "net_profit_yoy",
]

# 策略叠加条件白名单（因子字段 + industry）
_STRATEGY_ALLOWED_FIELDS = set(FACTOR_FIELDS) | {"industry"}
_VALID_STYLES = {"short_term", "balanced", "value"}
_MAX_TAIL_N = 500
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SORT_FIELDS = (
    set(FACTOR_FIELDS) | {"score", "score_short_term", "score_balanced",
                          "score_value", "symbol", "code", "name", "industry"}
)


class StrategyNotFoundError(LookupError):
    """策略模板不存在。"""


class StrategyTemplateExistsError(ValueError):
    """自定义策略 slug/id 与已有策略冲突。"""


class StrategyService:

    # ── 内置策略列表 ────────────────────────────────────────

    async def list_strategies(self) -> List[Dict[str, Any]]:
        strategies = []
        for s in get_strategies():
            strategies.append({
                "id": s["id"], "name": s["name"], "description": s.get("description", ""),
                "style": s["style"], "top_n": s.get("top_n", 30),
                "is_default": bool(s.get("default")), "is_custom": False,
                "filters": s.get("filters", []),
                "risks": s.get("risks", ""),
                "applicable_scene": s.get("applicable_scene", ""),
                "data_domains": s.get("data_domains", []),
            })
        return strategies

    # ── 自定义策略模板 CRUD ─────────────────────────────────

    async def list_custom_strategies(self) -> List[Dict[str, Any]]:
        docs = await ScreeningStrategyTemplatesRepo().list_all()
        return [self._public_template(d) for d in docs]

    async def get_custom_strategy(self, key: str) -> Dict[str, Any]:
        doc = await ScreeningStrategyTemplatesRepo().get_by_id_or_slug(key)
        if not doc:
            raise StrategyNotFoundError(f"自定义策略模板不存在: {key}")
        return self._public_template(doc)

    async def create_custom_strategy(self, payload: Dict[str, Any],
                                     user_id: str) -> Dict[str, Any]:
        repo = ScreeningStrategyTemplatesRepo()
        slug = payload.get("slug")
        if not isinstance(slug, str) or not _SLUG_RE.match(slug):
            raise ValueError("slug 必须为 1-64 位字母、数字、下划线或连字符")
        if any(s["id"] == slug for s in get_strategies()):
            raise StrategyTemplateExistsError(f"slug 与内置策略冲突: {slug}")
        if await repo.get_by_slug(slug):
            raise StrategyTemplateExistsError(f"slug 已存在: {slug}")
        data = self._validate_template_fields(payload, partial=False)
        now = now_tz().isoformat()
        doc = {
            "id": f"tpl_{uuid.uuid4().hex[:12]}",
            "slug": slug,
            **data,
            "created_by": user_id,
            "created_at": now,
            "updated_at": now,
        }
        await repo.insert(doc)
        return self._public_template(doc)

    async def update_custom_strategy(self, key: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        repo = ScreeningStrategyTemplatesRepo()
        existing = await repo.get_by_id_or_slug(key)
        if not existing:
            raise StrategyNotFoundError(f"自定义策略模板不存在: {key}")
        updates = self._validate_template_fields(payload, partial=True)
        if "slug" in updates and updates["slug"] != existing.get("slug"):
            slug = updates["slug"]
            if not isinstance(slug, str) or not _SLUG_RE.match(slug):
                raise ValueError("slug 必须为 1-64 位字母、数字、下划线或连字符")
            other = await repo.get_by_slug(slug)
            if other and other.get("id") != existing.get("id"):
                raise StrategyTemplateExistsError(f"slug 已存在: {slug}")
        updates["updated_at"] = now_tz().isoformat()
        updated = await repo.update(existing["id"], updates)
        return self._public_template(updated or {**existing, **updates})

    async def delete_custom_strategy(self, key: str) -> None:
        deleted = await ScreeningStrategyTemplatesRepo().delete(key)
        if not deleted:
            raise StrategyNotFoundError(f"自定义策略模板不存在: {key}")

    @staticmethod
    def _public_template(doc: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in doc.items() if k != "_id"}
        out["is_custom"] = True
        out.setdefault("filters", [])
        out.setdefault("risks", "")
        out.setdefault("applicable_scene", "")
        return out

    @staticmethod
    def _validate_conditions_or_filters(payload: Dict[str, Any]) -> Dict[str, Any]:
        """校验并规范化 conditions 条件树 / filters 扁平列表。"""
        out: Dict[str, Any] = {}
        if "conditions" in payload:
            raw = payload.get("conditions")
            if raw in (None, {}, []):
                out["conditions"] = None
            else:
                node = dsl.normalize_tree(raw)
                dsl.validate_tree(node, _STRATEGY_ALLOWED_FIELDS)
                out["conditions"] = node
        if "filters" in payload:
            raw = payload.get("filters")
            if raw in (None, []):
                out["filters"] = []
            else:
                if not isinstance(raw, list):
                    raise ValueError("filters 必须为数组")
                tree = dsl.normalize_tree(raw)
                dsl.validate_tree(tree, _STRATEGY_ALLOWED_FIELDS)
                flat = []
                for leaf in dsl.leaves(tree):
                    item = {"field": leaf["field"], "op": leaf["operator"]}
                    if leaf.get("target_field") is not None:
                        item["target_field"] = leaf["target_field"]
                    else:
                        item["value"] = leaf.get("value")
                    flat.append(item)
                out["filters"] = flat
        return out

    def _validate_template_fields(self, payload: Dict[str, Any],
                                  partial: bool) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if not partial or "name" in payload:
            name = payload.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name 不能为空")
            out["name"] = name.strip()
        if not partial or "style" in payload:
            style = payload.get("style")
            if style not in _VALID_STYLES:
                raise ValueError(f"style 必须为 {sorted(_VALID_STYLES)} 之一")
            out["style"] = style
        for key in ("description", "risks", "applicable_scene"):
            if key in payload:
                val = payload.get(key)
                if val is None:
                    val = ""
                if not isinstance(val, str):
                    raise ValueError(f"{key} 必须为字符串")
                out[key] = val
        if "data_domains" in payload:
            out["data_domains"] = payload.get("data_domains")
        if "score_style" in payload:
            ss = payload.get("score_style")
            if ss in (None, ""):
                out["score_style"] = None
            elif ss not in _VALID_STYLES:
                raise ValueError(f"score_style 必须为 {sorted(_VALID_STYLES)} 之一")
            else:
                out["score_style"] = ss
        if not partial or "top_n" in payload:
            top_n = payload.get("top_n", 30)
            if isinstance(top_n, bool) or not isinstance(top_n, int) \
                    or not (1 <= top_n <= _MAX_TAIL_N):
                raise ValueError(f"top_n 必须为 1-{_MAX_TAIL_N} 的整数")
            out["top_n"] = top_n
        if "slug" in payload and payload["slug"] is not None:
            out["slug"] = payload["slug"]
        if partial and "slug" in out:
            slug = out["slug"]
            if not isinstance(slug, str) or not _SLUG_RE.match(slug):
                raise ValueError("slug 必须为 1-64 位字母、数字、下划线或连字符")
        out.update(self._validate_conditions_or_filters(payload))
        if not partial:
            out.setdefault("conditions", None)
            out.setdefault("filters", [])
            out.setdefault("description", "")
            out.setdefault("risks", "")
            out.setdefault("applicable_scene", "")
            out.setdefault("data_domains", None)
            out.setdefault("score_style", None)
        return out

    # ── 自定义条件结果的多因子打分补齐 ──────────────────────

    @staticmethod
    def validate_score_style(score_style: str) -> str:
        """校验评分风格覆盖值（与策略路径同口径；非法值抛 ValueError）。"""
        if score_style not in _VALID_STYLES:
            raise ValueError(f"score_style 必须为 {sorted(_VALID_STYLES)} 之一")
        return score_style

    async def enrich_items_with_factor_scores(
        self, items: List[Dict[str, Any]], score_style: str, *, date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """为自定义条件筛选结果补齐因子得分（按截止日读取同一截面，与策略路径同源）。

        字段口径对齐策略结果项：score 取 ``score_<score_style>``，同时带三风格
        分组分与关键因子子集。无因子行或该风格覆盖不足时 score 置 None 并在
        missing_fields 标注 ``score_<style>``，不伪造得分；排序由调用方按
        dsl.sort_records 处理（None 排最后）。
        """
        self.validate_score_style(score_style)
        symbols = sorted({str(it.get("symbol")) for it in items if it.get("symbol")})
        score_map: Dict[str, Dict[str, Any]] = {}
        dsl.validate_screening_date(date)
        if symbols:
            trade_date = await self.resolve_factor_date(date)
            if trade_date:
                res = await DataInterface.get_instance().screen(
                    "CN", "factor_scores",
                    filters={"trade_date": trade_date,
                             "symbol": {"$in": symbols}},
                    limit=0,
                )
                for row in res.get("items", []):
                    sym = row.get("symbol")
                    if sym:
                        score_map[str(sym)] = row
        return [
            self._attach_factor_scores(item, score_map.get(str(item.get("symbol"))),
                                       score_style)
            for item in items
        ]

    @staticmethod
    def _attach_factor_scores(
        item: Dict[str, Any], factor_row: Optional[Dict[str, Any]], score_style: str
    ) -> Dict[str, Any]:
        out = dict(item)
        out.setdefault("code", out.get("symbol"))
        row = factor_row or {}
        out["score"] = row.get(f"score_{score_style}")
        out["factor_date"] = row.get("trade_date")
        out["score_short_term"] = row.get("score_short_term")
        out["score_balanced"] = row.get("score_balanced")
        out["score_value"] = row.get("score_value")
        out["factors"] = {k: row.get(k) for k in _KEY_FACTORS if row.get(k) is not None}
        if out["score"] is None:
            missing = list(out.get("missing_fields") or [])
            tag = f"score_{score_style}"
            if tag not in missing:
                missing.append(tag)
            out["missing_fields"] = missing
        return out

    # ── 策略解析与运行 ──────────────────────────────────────

    async def _resolve_strategy(self, strategy_id: str) -> Dict[str, Any]:
        builtin = next((s for s in get_strategies() if s["id"] == strategy_id), None)
        if builtin:
            return {**builtin, "is_custom": False}
        doc = await ScreeningStrategyTemplatesRepo().get_by_id_or_slug(strategy_id)
        if doc:
            return self._public_template(doc)
        raise StrategyNotFoundError(f"未知策略模板: {strategy_id}")

    @staticmethod
    async def resolve_factor_date(date: Optional[str]) -> Optional[str]:
        """同榜使用同一个因子交易日，防止把不同截面的分数混排。"""
        result = await DataInterface.get_instance().screen(
            "CN", "factor_scores", filters=screening_date_filter("trade_date", date),
            projection={"trade_date": 1}, sort=[("trade_date", -1)], limit=1, include_total=False,
        )
        rows = result.get("items") or []
        return rows[0].get("trade_date") if rows else None

    async def _load_latest_factors(self, date: Optional[str] = None) -> tuple:
        trade_date = await self.resolve_factor_date(date)
        if not trade_date:
            return []
        result = await DataInterface.get_instance().screen(
            "CN", "factor_scores", filters={"trade_date": trade_date}, limit=0)
        items = result.get("items", [])
        return items, trade_date

    @staticmethod
    def _apply_universe(rows: List[Dict], universe: Optional[Dict[str, Any]]) -> List[Dict]:
        if not universe:
            return rows
        out = rows
        symbols = universe.get("symbols")
        if symbols:
            if isinstance(symbols, str):
                symbols = [symbols]
            from app.data.core.symbols import normalize_symbol
            norm = set()
            for s in symbols:
                try:
                    norm.add(normalize_symbol(str(s), "CN"))
                except Exception:
                    norm.add(str(s).zfill(6))
            out = [r for r in out if str(r.get("symbol")) in norm]
        industries = universe.get("industries")
        if industries:
            if isinstance(industries, str):
                industries = [industries]
            inds = set(industries)
            out = [r for r in out if r.get("industry") in inds]
        return out

    @staticmethod
    async def _load_suspension_quotes(syms: List[str], as_of: str) -> Dict[str, Dict]:
        """按 as_of 取停牌判断依据：当日 daily_quotes 优先，缺日线才回退同日 market_quotes。"""
        quote_map: Dict[str, Dict] = {}
        missing = set(syms)
        try:
            res = await DataInterface.get_instance().screen(
                "CN", "daily_quotes",
                filters={"symbol": {"$in": syms}, "trade_date": as_of,
                         "period": "daily"},
                projection={"symbol": 1, "trade_date": 1, "volume": 1,
                            "suspended": 1, "status": 1},
                limit=0,
            )
            for q in res.get("items", []):
                s = q.get("symbol")
                if s in missing and q.get("trade_date") == as_of:
                    quote_map[s] = q
                    missing.discard(s)
        except Exception as e:
            logger.warning("策略筛选读取 %s 日线失败（跳过停牌判断）: %s", as_of, e)
            return quote_map
        if missing:
            try:
                res = await DataInterface.get_instance().screen(
                    "CN", "market_quotes",
                    filters={"symbol": {"$in": sorted(missing)}, "trade_date": as_of},
                    projection={"symbol": 1, "trade_date": 1, "volume": 1,
                                "last_volume": 1, "suspended": 1, "status": 1},
                    limit=0,
                )
                for q in res.get("items", []):
                    s = q.get("symbol")
                    if s in missing and q.get("trade_date") == as_of:
                        quote_map[s] = q
            except Exception as e:
                logger.warning("策略筛选读取 %s 行情快照失败（跳过停牌判断）: %s",
                               as_of, e)
        return quote_map

    async def _apply_exclusion_rules(
        self, rows: List[Dict], exclude_st: bool, exclude_suspended: bool,
        exclude_new_days: int, as_of: Optional[str] = None,
    ) -> tuple:
        """按 st → suspended → new 顺序剔除并计数，返回 (eligible_rows, exclusions)。

        传 as_of 时停牌判断只用该日行情（daily_quotes 优先，缺行才看同日
        market_quotes）；未传 as_of 沿用 market_quotes 现状。
        """
        exclusions = {"st": 0, "suspended": 0, "new": 0, "missing": 0}
        remaining = rows
        if exclude_st:
            kept = []
            for r in remaining:
                if dsl.is_st_name(r.get("name")):
                    exclusions["st"] += 1
                else:
                    kept.append(r)
            remaining = kept

        if exclude_suspended and remaining:
            syms = [str(r.get("symbol")) for r in remaining if r.get("symbol")]
            quote_map: Dict[str, Dict] = {}
            if syms:
                if as_of is not None:
                    quote_map = await self._load_suspension_quotes(syms, as_of)
                else:
                    try:
                        res = await DataInterface.get_instance().screen(
                            "CN", "market_quotes",
                            filters={"symbol": {"$in": syms}},
                            projection={"symbol": 1, "volume": 1, "last_volume": 1,
                                        "suspended": 1, "status": 1},
                            limit=0,
                        )
                        for q in res.get("items", []):
                            s = q.get("symbol")
                            if s:
                                quote_map[str(s)] = q
                    except Exception as e:
                        logger.warning("策略筛选读取行情失败（跳过停牌判断）: %s", e)
            kept = []
            for r in remaining:
                q = quote_map.get(str(r.get("symbol")))
                if q and dsl.is_suspended_quote(q):
                    exclusions["suspended"] += 1
                else:
                    kept.append(r)
            remaining = kept

        if exclude_new_days > 0 and remaining:
            syms = [str(r.get("symbol")) for r in remaining if r.get("symbol")]
            list_map: Dict[str, Any] = {}
            trade_dates: List[str] = []
            if syms:
                try:
                    res = await DataInterface.get_instance().screen(
                        "CN", "basic_info",
                        filters={"symbol": {"$in": syms}},
                        projection={"symbol": 1, "list_date": 1},
                        limit=0,
                    )
                    for b in res.get("items", []):
                        s = b.get("symbol")
                        if s:
                            list_map[str(s)] = b.get("list_date")
                except Exception as e:
                    logger.warning("策略筛选读取上市日期失败（跳过新股判断）: %s", e)
                try:
                    from app.data.query.screening_query import ScreeningQueryService
                    trade_dates = await ScreeningQueryService().get_trade_dates(
                        "CN", end=as_of)
                except Exception as e:
                    logger.warning("策略筛选读取交易日历失败（跳过新股判断）: %s", e)
            kept = []
            for r in remaining:
                sym = str(r.get("symbol"))
                if dsl.is_new_stock(list_map.get(sym), trade_dates, as_of,
                                    exclude_new_days):
                    exclusions["new"] += 1
                else:
                    kept.append(r)
            remaining = kept
        return remaining, exclusions

    @staticmethod
    def _normalize_strategy_order_by(
        order_by: Optional[List[Dict[str, str]]]
    ) -> Optional[List[Dict[str, str]]]:
        if not order_by:
            return None
        out = []
        for item in order_by:
            field = item.get("field")
            if field == "code":
                field = "symbol"
            if field not in _SORT_FIELDS:
                raise ValueError(f"策略结果不支持的排序字段: {item.get('field')}")
            direction = str(item.get("direction", "desc")).lower()
            if direction not in ("asc", "desc"):
                raise ValueError(f"不支持的排序方向: {item.get('direction')}")
            out.append({"field": field, "direction": direction})
        return out

    async def run_strategy(self, strategy_id: str,
                           extra_conditions: Any = None,
                           limit: Optional[int] = None,
                           offset: int = 0,
                           order_by: Optional[List[Dict[str, str]]] = None,
                           exclude_st: bool = True,
                           exclude_suspended: bool = True,
                           exclude_new_days: int = 60,
                           universe: Optional[Dict[str, Any]] = None,
                           score_style: Optional[str] = None,
                           date: Optional[str] = None) -> Dict[str, Any]:
        """按同日因子运行模板，历史请求只使用不晚于截止日的最新截面。"""
        dsl.validate_screening_date(date)
        strategy = await self._resolve_strategy(strategy_id)
        style = strategy["style"]
        scoring_style = score_style or strategy.get("score_style") or style
        if scoring_style not in _VALID_STYLES:
            raise ValueError(f"score_style 必须为 {sorted(_VALID_STYLES)} 之一")
        order_norm = self._normalize_strategy_order_by(order_by)
        exclusions = {"st": 0, "suspended": 0, "new": 0, "missing": 0}

        loaded = await self._load_latest_factors(date)
        if not loaded:
            return {
                "total": 0, "items": [], "as_of": None,
                "strategy": strategy_id, "style": style,
                "score_style": scoring_style,
                "strategy_name": strategy.get("name"),
                "exclusions": exclusions,
                "data_status": await get_data_status("CN", as_of=date),
            }
        items, trade_date = loaded

        rows = self._apply_universe(list(items), universe)
        rows, exclusions = await self._apply_exclusion_rules(
            rows, exclude_st, exclude_suspended, exclude_new_days,
            as_of=trade_date,
        )

        # 策略自身过滤（内置 filters / 自定义 conditions+filters）
        strategy_nodes: List[Dict[str, Any]] = []
        filters_raw = strategy.get("filters") or []
        if filters_raw:
            node = dsl.normalize_tree(filters_raw)
            if node:
                strategy_nodes.append(node)
        cond_raw = strategy.get("conditions")
        if cond_raw:
            node = dsl.normalize_tree(cond_raw)
            if node:
                strategy_nodes.append(node)
        if len(strategy_nodes) > 1:
            strategy_node: Optional[Dict[str, Any]] = {
                "type": "group", "logic": "AND", "children": strategy_nodes,
            }
        elif strategy_nodes:
            strategy_node = strategy_nodes[0]
        else:
            strategy_node = None

        # 请求叠加条件：裁剪到因子白名单（非白名单字段忽略，兼容旧行为）
        extra_node = None
        if extra_conditions:
            raw_node = dsl.normalize_tree(extra_conditions)
            validate_node = dsl.prune_tree(raw_node, _STRATEGY_ALLOWED_FIELDS)
            if validate_node is not None:
                dsl.validate_tree(validate_node, _STRATEGY_ALLOWED_FIELDS)
            extra_node = validate_node

        matched: List[Dict[str, Any]] = []
        for r in rows:
            extra_detail = (dsl.evaluate_detail(extra_node, r.get)
                            if extra_node else {"matched": True, "hits": [], "missing_fields": []})
            filt_detail = (dsl.evaluate_detail(strategy_node, r.get)
                           if strategy_node else {"matched": True, "hits": [], "missing_fields": []})
            missing_fields: List[str] = []
            for f in list(filt_detail["missing_fields"]) + list(extra_detail["missing_fields"]):
                if f not in missing_fields:
                    missing_fields.append(f)
            if extra_detail["matched"] and filt_detail["matched"]:
                hits = list(filt_detail["hits"]) + list(extra_detail["hits"])
                matched.append({"record": r, "hits": hits,
                                "missing_fields": missing_fields})
            elif missing_fields:
                exclusions["missing"] += 1

        score_field = f"score_{scoring_style}"
        if order_norm:
            augmented = []
            for m in matched:
                rec = dict(m["record"])
                rec["score"] = rec.get(score_field)
                rec["code"] = rec.get("symbol")
                m["_sort_rec"] = rec
                augmented.append(rec)
            sorted_rows = dsl.sort_records(augmented, order_norm)
            rank = {id(rec): i for i, rec in enumerate(sorted_rows)}
            matched.sort(key=lambda m: rank.get(id(m["_sort_rec"]), 10**9))
        else:
            sorted_records = dsl.sort_records(
                [m["record"] for m in matched],
                [{"field": score_field, "direction": "desc"}],
            )
            rank = {}
            for i, r in enumerate(sorted_records):
                rank.setdefault(id(r), i)
            matched.sort(key=lambda m: rank.get(id(m["record"]), 10**9))

        total = len(matched)
        top_n = limit if limit is not None else strategy.get("top_n", 30)
        page = matched[offset: offset + top_n]

        out_items = [
            self._to_item(m["record"], strategy, scoring_style,
                          hits=m["hits"], missing_fields=m["missing_fields"])
            for m in page
        ]
        return {
            "total": total,
            "items": out_items,
            "as_of": trade_date,
            "strategy": strategy_id,
            "style": style,
            "score_style": scoring_style,
            "strategy_name": strategy.get("name"),
            "exclusions": exclusions,
            "data_status": await get_data_status("CN", as_of=date),
        }

    async def get_daily(self, strategy_id: Optional[str] = None) -> Dict[str, Any]:
        """读最新交易日落库推荐（router /daily 委托此方法，避免 routers 触 storage）。"""
        repo = ScreeningRecommendationsRepo()
        if strategy_id:
            docs = [d for d in [await repo.get_latest_by_strategy("CN", strategy_id)] if d]
        else:
            latest = await repo.get_latest_any("CN")
            docs = await repo.list_strategies_on_date("CN", latest["trade_date"]) if latest else []
        trade_date = docs[0]["trade_date"] if docs else None
        return {
            "trade_date": trade_date,
            "strategies": [
                {"strategy_id": d["strategy_id"], "strategy_name": d.get("strategy_name"),
                 "style": d.get("style"), "total": d.get("total"),
                 "items": d.get("items", []), "insight_status": d.get("insight_status"),
                 "generated_at": d.get("generated_at")}
                for d in docs
            ],
        }

    async def generate_daily_recommendations(self) -> Dict[str, Any]:
        """对全部模板跑 Top-N 并落库当日推荐（幂等覆盖）。"""
        written = 0
        for s in get_strategies():
            try:
                result = await self.run_strategy(s["id"])
                if not result["as_of"]:
                    logger.warning("factor_scores 无数据，跳过 %s", s["id"])
                    continue
                await ScreeningRecommendationsRepo().upsert_daily({
                    "strategy_id": s["id"],
                    "trade_date": result["as_of"],
                    "strategy_name": s["name"],
                    "style": s["style"],
                    "total": result["total"],
                    "items": result["items"],
                    "insight_status": "none",
                    "generated_at": now_tz().isoformat(),
                    "data_source": "computed",
                }, market="CN")
                written += 1
            except Exception as e:
                # 单模板失败不阻塞其余模板（spec §13 降级）
                logger.error("每日推荐生成失败 %s: %s", s["id"], e, exc_info=True)
        logger.info("每日推荐生成完成：%d/%d 个模板", written, len(get_strategies()))
        return {"strategies_written": written}

    # ── 内部 ────────────────────────────────────────────────

    @staticmethod
    def _match(record: Dict, conditions: List[Dict]) -> bool:
        for cond in conditions:
            field, op, target = cond.get("field"), cond.get("op"), cond.get("value")
            fn = _OPS.get(op)
            if fn is None:
                logger.warning("未知操作符 %s，条件忽略: %s", op, cond)
                continue
            if not fn(record.get(field), target):
                return False
        return True

    @staticmethod
    def _to_item(r: Dict, strategy: Dict, scoring_style: Optional[str] = None,
                 hits: Optional[List[Dict]] = None,
                 missing_fields: Optional[List[str]] = None) -> Dict:
        factors = {k: r.get(k) for k in _KEY_FACTORS if r.get(k) is not None}
        # 双写：英文 signals 兼容既有消费方；signal_items 供前端中文化渲染
        matched = [c for c in strategy.get("filters", [])
                   if r.get(c["field"]) is not None]
        signals = [
            f"{c['field']} {c.get('op') or c.get('operator')} "
            f"{c.get('value', c.get('target_field'))}" for c in matched
        ]
        signal_items = [
            {"field": c["field"], "op": c.get("op") or c.get("operator"),
             "value": c.get("value", c.get("target_field"))}
            for c in matched
        ]
        style = strategy["style"]
        score_style = scoring_style or strategy.get("score_style") or style
        return {
            "symbol": r.get("symbol"),
            "code": r.get("symbol"),  # 前端既有列用 code（兼容）
            "name": r.get("name"),
            "industry": r.get("industry"),
            "score": r.get(f"score_{score_style}"),
            "factor_date": r.get("trade_date"),
            "score_short_term": r.get("score_short_term"),
            "score_balanced": r.get("score_balanced"),
            "score_value": r.get("score_value"),
            "factors": factors,
            "signals": signals,
            "signal_items": signal_items,
            "hits": hits or [],
            "missing_fields": missing_fields or [],
        }
