"""
Tushare 财务数据 API（利润表/资产负债表/现金流量表/财务指标 + TTM 计算）
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

import pandas as pd

from app.data.core.as_of import financial_day
from app.data.sources.base.exceptions import (
    DataNotFoundError,
    DataSourceUnavailableError,
    InsufficientCreditsError,
    TokenInvalidError,
)
from app.data.sources.base.mappers import (
    map_network_exception,
    map_tushare_code,
)
from app.data.sources.tushare_common.caller import call_tushare_paged
from app.utils.time_utils import now_utc

from .connection import TushareConnection

logger = logging.getLogger(__name__)

_DOMAIN = "financial"


def _safe_float(value) -> Optional[float]:
    """安全浮点数转换"""
    if value is None:
        return None
    try:
        if isinstance(value, str):
            value = value.strip()
            if not value or value.lower() in ("nan", "null", "none", "--"):
                return None
            value = value.replace(",", "").replace("万", "").replace("亿", "")
        if isinstance(value, float) and value != value:
            return None
        return float(value)
    except (ValueError, TypeError, AttributeError):
        return None


_MISSING_DATE_TEXTS = frozenset({"", "nan", "none", "nat", "null"})


def _is_missing_value(value) -> bool:
    """日期/可选字段是否为缺失值（None、NaN、NaT、空串或常见空值文本）。"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _MISSING_DATE_TEXTS
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return False


def _compact_date(value) -> Optional[str]:
    """把日期值归一为 YYYYMMDD；缺失或无法解析返回 None。"""
    if _is_missing_value(value):
        return None
    day = financial_day(value)
    return day.replace("-", "") if day else None


def effective_announcement(row) -> Optional[str]:
    """返回财报行的有效公告日（YYYYMMDD），无法证明有效时返回 None。

    Tushare 三表以 f_ann_date 表示实际公告日、ann_date 表示公告日期，
    fina_indicator 只有 ann_date。f_ann_date 缺失（None、NaN、空串）时回退
    ann_date；明确提供但格式非法时不得回退到较早日期，也不得以报告期代替。
    兼容 YYYYMMDD、ISO 日期与带时间的时间戳。
    """
    if row is None or not hasattr(row, "get"):
        return None
    f_ann_date = row.get("f_ann_date")
    if not _is_missing_value(f_ann_date):
        return _compact_date(f_ann_date)
    return _compact_date(row.get("ann_date"))


def _row_period(row) -> Optional[str]:
    """财报行报告期（优先 end_date，其次 report_period），归一为 YYYYMMDD。"""
    if row is None or not hasattr(row, "get"):
        return None
    return _compact_date(row.get("end_date")) or _compact_date(
        row.get("report_period")
    )


def _report_type_text(row) -> str:
    """report_type 归一为文本（数值型 1/1.0 都视为 "1"）。"""
    raw = row.get("report_type")
    if _is_missing_value(raw):
        return ""
    number = _safe_float(raw)
    if number is not None and number.is_integer():
        return str(int(number))
    return str(raw).strip()


def _matches_stock(row, ts_code: Optional[str]) -> bool:
    """行是否属于目标股票；行内无代码视为单股查询上下文内的同股记录。"""
    if not ts_code or row is None or not hasattr(row, "get"):
        return True
    row_code = row.get("ts_code")
    if _is_missing_value(row_code):
        return True
    return str(row_code).strip() == ts_code


def _select_best_statement(rows: list):
    """同组优先合并报表，再比较更新标志和实际可用日期。"""
    candidates = [row for row in rows if row is not None and hasattr(row, "get")]
    if not candidates:
        return None
    merged = [row for row in candidates if _report_type_text(row) in ("1", "")]
    if merged:
        candidates = merged

    def _rank(row):
        update_flag = _safe_float(row.get("update_flag"))
        ann_date = effective_announcement(row)
        return (
            -1.0 if update_flag is None else update_flag,
            ann_date or "",
        )

    return max(candidates, key=_rank)


def _find_statement(records: list, ts_code: Optional[str], period: Optional[str] = None):
    """按股票（与可选报告期）筛行并选出最优一行。"""
    matched = []
    for row in records or []:
        if row is None or not hasattr(row, "get") or not _matches_stock(row, ts_code):
            continue
        if period is not None and _row_period(row) != period:
            continue
        matched.append(row)
    return _select_best_statement(matched)


def _first_float(row, *keys) -> Optional[float]:
    """按顺序取首个可解析数值；显式 0 值不被后续键覆盖。"""
    if row is None or not hasattr(row, "get"):
        return None
    for key in keys:
        value = _safe_float(row.get(key))
        if value is not None:
            return value
    return None


def _ttm_statements(records: list) -> list:
    """返回实际用于滚动计算的当期、上一年报与去年同期，缺期则不可计算。"""
    # 单股调用已在上游限定代码。独立计算若收到混合行，以首个显式股票代码
    # 定位目标，须先隔离再选最新报告和更正版，不能让另一股票决定计算基期。
    stock = next(
        (str(row["ts_code"]).strip() for row in records
         if hasattr(row, "get") and not _is_missing_value(row.get("ts_code"))),
        None,
    )
    scoped = [row for row in records if _matches_stock(row, stock)]
    current = max((day for row in scoped if (day := _row_period(row))), default=None)
    if current is None:
        return []
    latest = _find_statement(scoped, stock, current)
    if latest is None:
        return []
    if current.endswith("1231"):
        return [latest]
    previous_year = str(int(current[:4]) - 1).zfill(4)
    annual = _find_statement(scoped, stock, previous_year + "1231")
    comparable = _find_statement(scoped, stock, previous_year + current[4:])
    return [latest, annual, comparable] if annual is not None and comparable is not None else []


def _trailing_value(statements: list, field: str) -> Optional[float]:
    """利润表采用年初至报告期累计值，年报自身即滚动全年值。"""
    values = [_safe_float(row.get(field)) for row in statements]
    if not values or any(value is None for value in values):
        return None
    if len(values) == 1:
        return values[0]
    current, annual, comparable = values
    return annual + (current - comparable)


def calculate_ttm(income_statements: list, field: str) -> Optional[float]:
    """取首个显式股票的最新报告期，使用同股累计利润表计算滚动十二个月值，缺期返回 None。"""
    return _trailing_value(_ttm_statements(income_statements or []), field)


def _determine_report_type(report_period: str) -> str:
    if not report_period:
        return "quarterly"
    try:
        return "annual" if report_period[4:8] == "1231" else "quarterly"
    except Exception as e:
        logger.debug(f"判断报告类型失败: {e}")
        return "quarterly"


async def fetch_financial_data(
    conn: TushareConnection,
    ts_code: str,
    period: str = None,
    limit: int = 8,
    start_date: str = None,
    end_date: str = None,
) -> Optional[Dict[str, Any]]:
    """获取多表联合财务数据（income/balancesheet/cashflow/fina_indicator/fina_mainbz）

    日期过滤策略：Tushare 财务接口不支持按日期范围直接查询，只支持单 period
    或 limit 取最近 N 期。这里先按 limit 拉取较新数据，再在内存中按
    start_date/end_date 对报告期（end_date 字段）做过滤，避免冗余返回。
    """
    if not conn.is_available():
        # 未配置 / 连接不可用属源故障：返回 None 会被路由当业务空结果豁免熔断
        raise DataSourceUnavailableError(
            "tushare", "financial_data", "Tushare 未配置或连接不可用"
        )

    query_params: Dict[str, Any] = {"ts_code": ts_code, "limit": limit}
    if period:
        query_params["period"] = period

    financial_data: Dict[str, Any] = {}

    tables = [
        ("income_statement", "income"),
        ("balance_sheet", "balancesheet"),
        ("cashflow_statement", "cashflow"),
        ("financial_indicators", "fina_indicator"),
        ("main_business", "fina_mainbz"),
    ]

    # 致命异常：一旦遇到立即透传（鉴权/积分/网络）
    fatal_error: Optional[Exception] = None

    for key, api_name in tables:
        try:
            params = query_params
            if api_name == "fina_indicator":
                params = {**query_params, "fields": _FINA_INDICATOR_PERIOD_FIELDS}
            df = await asyncio.to_thread(getattr(conn.api, api_name), **params)
        except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
            # 网络异常：整批请求视为失败
            raise map_network_exception(exc, "tushare", _DOMAIN)
        except Exception as exc:
            error_code = getattr(exc, "code", None) or getattr(exc, "error_code", None)
            mapped = map_tushare_code(error_code, "tushare", _DOMAIN, str(exc))
            if mapped is not None:
                # 鉴权/积分/限流类异常：致命，直接透传
                raise mapped
            # 其他未知异常：fina_mainbz 缺失属正常（部分公司无主营构成），其余记 warning
            if api_name != "fina_mainbz":
                logger.warning(f"Tushare 获取 {api_name} 失败: {exc}")
                if fatal_error is None:
                    fatal_error = DataSourceUnavailableError(
                        "tushare", _DOMAIN, f"{api_name}: {exc}"
                    )
            continue

        if df is not None and not df.empty:
            # 同股同期多行（修正前后 / 不同报表类型）先收敛为每期一行
            df = _pick_latest_statement(df, subset=("ts_code", "end_date"))
            records = df.to_dict("records")
            # 按报告期（end_date）做内存过滤，避免返回 start_date/end_date 范围外的冗余数据
            if start_date or end_date:
                records = _filter_by_report_period(records, start_date, end_date)
            if records:
                financial_data[key] = records

    # 核心表校验：income_statement 是 TTM 计算 / 标准化必依赖的表。
    # 若缺失则不能继续标准化（否则会输出 revenue/net_profit 全空的半残数据）。
    if "income_statement" not in financial_data:
        if fatal_error is not None:
            raise fatal_error
        raise DataSourceUnavailableError(
            "tushare", _DOMAIN, f"ts_code={ts_code} 缺少核心表 income_statement"
        )

    if not financial_data:
        # 没有任何表成功：若扫描过程中有致命异常则透传，否则视为无数据
        if fatal_error is not None:
            raise fatal_error
        logger.warning(f"Tushare 财务数据为空: ts_code={ts_code}")
        raise DataNotFoundError("tushare", _DOMAIN, f"ts_code={ts_code} 无数据")

    return _standardize(financial_data, ts_code)


def _filter_by_report_period(
    records: List[Dict[str, Any]], start_date: str, end_date: str
) -> List[Dict[str, Any]]:
    """按报告期 end_date 过滤 Tushare 财务记录。

    end_date 格式为 YYYYMMDD（Tushare 原始格式），start_date/end_date 可能是
    YYYY-MM-DD 或 YYYYMMDD，统一去掉分隔符后做字符串比较。
    """
    start = str(start_date).replace("-", "") if start_date else None
    end = str(end_date).replace("-", "") if end_date else None
    result = []
    for rec in records:
        rp = str(rec.get("end_date") or rec.get("report_period") or "")
        rp = rp.replace("-", "")
        if start and rp < start:
            continue
        if end and rp > end:
            continue
        result.append(rec)
    return result


def _standardize(financial_data: Dict[str, Any], ts_code: str) -> Dict[str, Any]:
    """标准化 Tushare 单股财务数据。

    以目标股票最新利润表报告期为准，其他表只取同股同期行；公告日取实际
    参与合并的各表有效公告日中最晚一天，任一参与表无法证明有效则留空。
    """
    income_rows = financial_data.get("income_statement", []) or []
    income_stock = [
        row
        for row in income_rows
        if row is not None and hasattr(row, "get") and _matches_stock(row, ts_code)
    ]
    report_period = max((d for row in income_stock if (d := _row_period(row))), default=None)
    latest_income = _find_statement(income_stock, ts_code, report_period) or {}

    def _same_period(table: str) -> Dict[str, Any]:
        if report_period is None:
            return {}
        row = _find_statement(financial_data.get(table, []), ts_code, report_period)
        return row if row is not None else {}

    latest_balance = _same_period("balance_sheet")
    latest_cashflow = _same_period("cashflow_statement")
    latest_indicator = _same_period("financial_indicators")

    ttm_statements = _ttm_statements(income_stock)
    revenue_ttm = _trailing_value(ttm_statements, "revenue")
    net_profit_ttm = _trailing_value(ttm_statements, "n_income_attr_p")
    participating = [
        row for row in (latest_income, latest_balance, latest_cashflow, latest_indicator) if row
    ]
    if revenue_ttm is not None or net_profit_ttm is not None:
        participating.extend(ttm_statements[1:])
    dates = [effective_announcement(row) for row in participating]
    ann_date = max(dates) if dates and all(dates) else None
    symbol = ts_code.split(".")[0]

    return {
        "symbol": symbol,
        "ts_code": ts_code,
        "report_period": report_period,
        "ann_date": ann_date,
        "report_type": _determine_report_type(report_period),
        "revenue": _first_float(latest_income, "revenue", "total_revenue"),
        "revenue_ttm": revenue_ttm,
        "net_income": _safe_float(latest_income.get("n_income")),
        "net_profit": _safe_float(latest_income.get("n_income_attr_p")),
        "net_profit_ttm": net_profit_ttm,
        "oper_cost": _safe_float(latest_income.get("oper_cost")),
        "total_assets": _safe_float(latest_balance.get("total_assets")),
        "total_liab": _safe_float(latest_balance.get("total_liab")),
        "total_equity": _safe_float(latest_balance.get("total_hldr_eqy_exc_min_int")),
        "n_cashflow_act": _safe_float(latest_cashflow.get("n_cashflow_act")),
        "roe": _safe_float(latest_indicator.get("roe")),
        "roa": _safe_float(latest_indicator.get("roa")),
        "gross_margin": _first_float(
            latest_indicator, "grossprofit_margin", "gross_margin"
        ),
        "netprofit_margin": _safe_float(latest_indicator.get("netprofit_margin")),
        "debt_to_assets": _safe_float(latest_indicator.get("debt_to_assets")),
        "current_ratio": _safe_float(latest_indicator.get("current_ratio")),
        "quick_ratio": _safe_float(latest_indicator.get("quick_ratio")),
        "eps": _safe_float(latest_indicator.get("eps")),
        "bps": _safe_float(latest_indicator.get("bps")),
        "raw_data": {k: v for k, v in financial_data.items()},
        "data_source": "tushare",
        "updated_at": now_utc(),
    }


# ── 按报告期批量模式（全市场，同步任务 __all__ 路径专用）─────────────
# 逐 symbol 模式（fetch_financial_data）对全市场 ~5400 股 × 5 表 ≈ 2.7 万次
# 调用，在 200/min 限流下必然熔断；fina_indicator/income 均支持 period 参数
# 按报告期一次拉全市场，5 期 × 2 接口 = 10 次调用即覆盖全市场最近 5 期。
# 注意：period-only 全市场查询受 tushare 积分档限制（低档要求必填
# ts_code），失败时回退链自动落 AKShare 批量（东财业绩报表+资产负债表）。
# 报告期窗口函数 recent_report_periods 位于 cn/reporting.py（两源共享）。

_FINA_INDICATOR_PERIOD_FIELDS = (
    # update_flag 为非默认输出字段，必须显式请求（用于修正后数据去重）
    "ts_code,ann_date,end_date,roe,roa,grossprofit_margin,"
    "netprofit_margin,debt_to_assets,current_ratio,eps,bps,update_flag"
)
# n_income_attr_p = 归母净利润（不含少数股东损益），与逐股路径 net_profit
# 口径一致；A股净利润同比惯用归母口径。report_type/update_flag 用于去重。
_INCOME_PERIOD_FIELDS = (
    "ts_code,end_date,ann_date,f_ann_date,report_type,update_flag,"
    "revenue,total_revenue,n_income_attr_p"
)

# 进程内标记：VIP 批量接口对当前账号不可用（权限/积分不足）。
# 置位后同进程后续报告期直接抛权限异常，不再发注定失败的 VIP 调用，
# 也不回退普通接口（普通接口按报告期查询必填 ts_code，同样失败），
# 由上层回退链切 AKShare 批量。
_vip_unavailable: dict = {}


def _pick_latest_statement(
    df: pd.DataFrame, subset: tuple = ("ts_code",)
) -> pd.DataFrame:
    """同一公司同一报告期多行时，每个 subset 键取一行「最优」记录。

    官方语义（利润表 doc_id=33 / 财务指标 doc_id=79）：report_type 1=合并
    报表（最新，默认），5=调整前合并报表（数据变更后保留的原数据），
    6+ 为母公司报表。每组优先合并报表，再按 update_flag 和有效公告日
    降序取首行。批量先过滤到指定报告期，逐股保留多报告期。
    """
    if df.empty:
        return df
    df = df.copy()
    # 合并报表只在同一组内优先，不能过滤掉别的股票或报告期的唯一记录。
    df["_merged"] = True
    if "report_type" in df.columns:
        df["_merged"] = df["report_type"].fillna("").astype(str).str.strip().isin(["1", "1.0", ""])
    if "update_flag" in df.columns:
        uf = pd.to_numeric(df["update_flag"], errors="coerce").fillna(-1)
    else:
        uf = pd.Series(-1.0, index=df.index)
    ann = [effective_announcement(row) or "" for row in df.to_dict("records")]
    ranked = df.assign(_uf=uf, _ann=ann).sort_values(
        [*subset, "_merged", "_uf", "_ann"],
        ascending=[True] * len(subset) + [False, False, False],
        kind="mergesort",
    )
    out = ranked.drop_duplicates(subset=list(subset), keep="first")
    return out.drop(columns=["_merged", "_uf", "_ann"])


async def _call_period_all(
    conn: TushareConnection, vip_name: str, plain_name: str, period: str, fields: str
):
    """按报告期拉全市场（分页）。

    官网规则（doc_id=33/79）：普通 income/balancesheet/cashflow/fina_indicator
    的 `ts_code` **必填**，「获取某一季度全部上市公司数据」**必须用 *_vip 接口**
    （5000 积分档）。故优先 VIP；权限/积分不足时直接上抛（不可重试，普通
    接口按报告期查询同样必填 ts_code，回退必失败），交上层回退链切 AKShare；
    其余异常维持回退普通接口的行为。

    context 保留旧值 `period=...`，使既有日志/回退链匹配不变。
    """
    ctx = f"period={period}"
    known_reason = _vip_unavailable.get(vip_name)
    if known_reason:
        raise InsufficientCreditsError(
            "tushare", _DOMAIN, f"{vip_name} 本进程内已知不可用: {known_reason}"
        )
    try:
        return await call_tushare_paged(
            conn, vip_name, "tushare", _DOMAIN, ctx, period=period, fields=fields,
        )
    except DataNotFoundError:
        # 该报告期尚无披露数据（如刚过季度末）：属正常空结果，必须原样抛出，
        # 让批量层 skip 该期继续下一期——切勿回退普通接口，否则会把「本期无数据」
        # 掩盖成误导性的「必填参数, ts_code」。
        raise
    except (InsufficientCreditsError, TokenInvalidError) as exc:
        # 账号权限/积分不足：不可重试、重试纯开销；记住后本进程不再撞墙
        _vip_unavailable[vip_name] = str(exc)
        logger.warning(
            f"{vip_name} 账号权限/积分不足，本进程后续报告期直接跳过该接口: {exc}"
        )
        raise
    except Exception as exc:  # 其它异常：回退普通接口（行为与修复前一致）
        logger.warning(
            f"{vip_name} 不可用（{exc}），回退 {plain_name}（官网要求 ts_code，可能失败）"
        )
        return await call_tushare_paged(
            conn, plain_name, "tushare", _DOMAIN, ctx, period=period, fields=fields,
        )


async def fetch_financial_indicator_by_period(
    conn: TushareConnection, period: str
) -> Optional[pd.DataFrame]:
    """fina_indicator 按报告期一次拉全市场（分页，走 fina_indicator_vip）。"""
    return await _call_period_all(
        conn, "fina_indicator_vip", "fina_indicator", period, _FINA_INDICATOR_PERIOD_FIELDS
    )


async def fetch_income_by_period(
    conn: TushareConnection, period: str
) -> Optional[pd.DataFrame]:
    """income 利润表按报告期一次拉全市场（分页，走 income_vip；补营收/净利润供同比）。"""
    return await _call_period_all(
        conn, "income_vip", "income", period, _INCOME_PERIOD_FIELDS
    )


def _period_frame(df, period: str) -> pd.DataFrame:
    """先按目标期和股票键剔除无关行，再做组内版本选择，防止其他期抢占同股。"""
    target = _compact_date(period)
    if df is None or target is None:
        return pd.DataFrame()
    frame = pd.DataFrame(df).copy()
    if frame.empty or "ts_code" not in frame:
        return pd.DataFrame()
    frame["ts_code"] = frame["ts_code"].map(
        lambda value: None if _is_missing_value(value) else str(value).strip()
    )
    frame["end_date"] = [_row_period(row) for row in frame.to_dict("records")]
    frame = frame[frame["ts_code"].notna() & (frame["end_date"] == target)]
    return _pick_latest_statement(frame, subset=("ts_code", "end_date"))


def _merge_financial_period(ind, inc, period: str) -> pd.DataFrame:
    """同股同期指标左连利润表。参与行日期不明时，合并记录也没有可证实的可见日。"""
    merged = _period_frame(ind, period)
    if merged.empty:
        return merged
    merged = merged.copy()
    merged["ann_date"] = [effective_announcement(row) for row in merged.to_dict("records")]
    income = _period_frame(inc, period)
    if not income.empty:
        income = income.copy()
        # 用键是否存在区分「没有利润表」与「有利润表但实际公告日无效」。
        income_days = {
            row["ts_code"]: effective_announcement(row) for row in income.to_dict("records")
        }
        merged["ann_date"] = [
            own if code not in income_days
            else max(own, income_days[code]) if own and income_days[code] else None
            for code, own in zip(merged["ts_code"], merged["ann_date"])
        ]
        keys = ["ts_code", "end_date"]
        values = ["revenue", "total_revenue", "n_income_attr_p"]
        merged = merged.merge(
            income.reindex(columns=keys + values), on=keys, how="left", validate="one_to_one"
        )
    merged["f_ann_date"] = merged["ann_date"]
    merged["statement_type"] = "indicator"
    return merged


async def fetch_financial_data_batch(
    conn: TushareConnection, periods: List[str]
) -> Optional[pd.DataFrame]:
    """批量财务数据：逐期 indicator 为基表左连 income → 一报告期一行合并记录。

    列名保持 Tushare 原始口径（grossprofit_margin/debt_to_assets/
    n_income_attr_p 等），adapt_financial_data 兼容映射；statement_type
    显式为 "indicator"（合并记录同时含 income 列，_detect_stmt_type 会
    误判 income）。同股同期多行由 _pick_latest_statement 取「合并报表 +
    修正后 + 最新公告」的一行。income 缺失的行保留 indicator 字段
    （revenue/net_profit 为空不阻塞）。
    """
    frames = []
    for period in periods:
        try:
            ind = await fetch_financial_indicator_by_period(conn, period)
        except DataNotFoundError:
            logger.warning(f"报告期 {period} fina_indicator 无数据，跳过")
            continue
        if ind is None:
            return None  # 接口不存在/源不可用
        try:
            inc = await fetch_income_by_period(conn, period)
        except DataNotFoundError:
            inc = None
            logger.warning(f"报告期 {period} income 无数据，仅用 indicator 字段")
        merged = _merge_financial_period(ind, inc, period)
        if merged.empty:
            logger.warning(f"报告期 {period} 财务合并无匹配记录，跳过")
            continue
        frames.append(merged)
        logger.info(f"报告期 {period} 财务批量: {len(merged)} 行")
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
