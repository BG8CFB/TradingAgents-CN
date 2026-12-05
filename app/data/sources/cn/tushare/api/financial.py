"""
Tushare 财务数据 API（利润表/资产负债表/现金流量表/财务指标 + TTM 计算）
"""
import asyncio
import logging
from typing import Any, Dict, List, Optional

import pandas as pd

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


def calculate_ttm(income_statements: list, field: str) -> Optional[float]:
    """
    从 Tushare 利润表数据计算 TTM（最近 12 个月）。

    Tushare 利润表数据是年初到报告期的累计值：
      Q1(0331) = 1-3月累计, Q2(0630) = 1-6月累计, ..., Q4(1231) = 1-12月

    TTM = 基准年报 + (本期累计 - 去年同期累计)
    例如 2025Q2 TTM = 2024年报 + (2025Q2 - 2024Q2)
    """
    if not income_statements:
        return None
    try:
        latest = income_statements[0]
        latest_period = latest.get("end_date")
        latest_value = _safe_float(latest.get(field))
        if not latest_period or latest_value is None:
            return None

        month_day = latest_period[4:8]
        if month_day == "1231":
            return latest_value

        latest_year = latest_period[:4]
        last_year = str(int(latest_year) - 1)
        last_year_same_period = last_year + latest_period[4:]

        last_year_same = None
        for stmt in income_statements:
            if stmt.get("end_date") == last_year_same_period:
                last_year_same = stmt
                break
        if not last_year_same:
            return None

        last_year_value = _safe_float(last_year_same.get(field))
        if last_year_value is None:
            return None

        base_period = None
        for stmt in income_statements:
            period = stmt.get("end_date")
            if period and period > last_year_same_period and period[4:8] == "1231":
                base_period = stmt
                break
        if not base_period:
            return None

        base_value = _safe_float(base_period.get(field))
        if base_value is None:
            return None

        ttm = base_value + (latest_value - last_year_value)
        logger.debug(
            f"TTM: {base_period.get('end_date')}({base_value:.2f}) + "
            f"({latest_period}({latest_value:.2f}) - {last_year_same_period}({last_year_value:.2f})) = {ttm:.2f}"
        )
        return ttm
    except Exception as e:
        logger.warning(f"TTM 计算异常: {e}")
        return None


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
            df = await asyncio.to_thread(getattr(conn.api, api_name), **query_params)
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
    """标准化 Tushare 财务数据"""
    def _first(key):
        records = financial_data.get(key, [])
        return records[0] if records else {}

    latest_income = _first("income_statement")
    latest_balance = _first("balance_sheet")
    latest_cashflow = _first("cashflow_statement")
    latest_indicator = _first("financial_indicators")

    symbol = ts_code.split(".")[0] if "." in ts_code else ts_code
    report_period = (
        latest_income.get("end_date")
        or latest_balance.get("end_date")
        or latest_cashflow.get("end_date")
    )
    ann_date = (
        latest_income.get("ann_date")
        or latest_balance.get("ann_date")
        or latest_cashflow.get("ann_date")
    )

    income_stmts = financial_data.get("income_statement", [])
    revenue_ttm = calculate_ttm(income_stmts, "revenue")
    net_profit_ttm = calculate_ttm(income_stmts, "n_income_attr_p")

    return {
        "symbol": symbol,
        "ts_code": ts_code,
        "report_period": report_period,
        "ann_date": ann_date,
        "report_type": _determine_report_type(report_period),
        "revenue": _safe_float(latest_income.get("revenue")),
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
        "gross_margin": _safe_float(latest_indicator.get("grossprofit_margin")),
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
    "ts_code,end_date,ann_date,report_type,update_flag,total_revenue,n_income_attr_p"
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
    6+ 为母公司报表；update_flag 标记修正后数据；ann_date 为公告日期，
    越晚越新。规则：优先保留合并报表（report_type=="1"，仅当该列存在且
    有命中时），再按 update_flag 数值降序、ann_date 降序取首行。
    批量路径按 ("ts_code",) 全局去重；逐股路径传 ("ts_code", "end_date")
    保留多报告期。
    """
    if df.empty:
        return df
    df = df.copy()
    if "report_type" in df.columns:
        rt = df["report_type"].fillna("").astype(str)
        merged_mask = rt.isin(["1", ""])
        if merged_mask.any():
            df = df[merged_mask]
    if "update_flag" in df.columns:
        uf = pd.to_numeric(df["update_flag"], errors="coerce").fillna(-1)
    else:
        uf = pd.Series(-1.0, index=df.index)
    ann = (
        df["ann_date"].fillna("").astype(str)
        if "ann_date" in df.columns
        else pd.Series("", index=df.index)
    )
    ranked = df.assign(_uf=uf, _ann=ann).sort_values(
        [*subset, "_uf", "_ann"],
        ascending=[True] * len(subset) + [False, False],
        kind="mergesort",
    )
    out = ranked.drop_duplicates(subset=list(subset), keep="first")
    return out.drop(columns=[c for c in ("_uf", "_ann") if c in out.columns])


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
        ind = _pick_latest_statement(ind)
        try:
            inc = await fetch_income_by_period(conn, period)
        except DataNotFoundError:
            inc = None
            logger.warning(f"报告期 {period} income 无数据，仅用 indicator 字段")
        if inc is not None and not inc.empty:
            inc = _pick_latest_statement(inc)
            ind = ind.merge(
                inc[["ts_code", "total_revenue", "n_income_attr_p"]],
                on="ts_code", how="left",
            )
        ind["statement_type"] = "indicator"
        frames.append(ind)
        logger.info(f"报告期 {period} 财务批量: {len(ind)} 行")
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
