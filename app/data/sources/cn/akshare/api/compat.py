"""AKShare 接口名兼容解析。

akshare 各版本间函数名会调整（例如 1.20.78 移除了 ``stock_zh_a_hist``，
更名 ``stock_zh_a_hist_em``）。调用点统一通过逻辑名查表解析，候选顺序为
「旧名优先、新名兜底」：旧版 akshare 仍能命中原名，新版则回退到新名。
候选都不存在时抛 ``AkshareInterfaceError``（消息含已安装版本与候选名），
避免裸 ``AttributeError`` 或静默空结果。
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Dict, Sequence, Tuple, Union

# 逻辑接口名 → 按优先级排列的候选函数名（原名为旧版 akshare 导出名）
INTERFACE_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    # 1.20.78 改名/替换的接口
    "stock_zh_a_hist": ("stock_zh_a_hist", "stock_zh_a_hist_em"),
    "stock_zh_a_daily": ("stock_zh_a_daily", "stock_zh_a_hist_sina"),
    "stock_zh_a_spot": ("stock_zh_a_spot", "stock_zh_a_spot_sina"),
    "stock_zh_a_minute": ("stock_zh_a_minute", "stock_zh_a_hist_min_sina"),
    "stock_zh_index_daily": ("stock_zh_index_daily", "index_zh_daily_sina"),
    "stock_individual_fund_flow": (
        "stock_individual_fund_flow",
        "stock_fund_flow_individual_hist_em",
    ),
    "stock_individual_fund_flow_rank": (
        "stock_individual_fund_flow_rank",
        "stock_fund_flow_individual_rank_em",
    ),
    "stock_financial_abstract_ths": (
        "stock_financial_abstract_ths",
        "stock_financial_abstract",
    ),
    "stock_info_global_em": ("stock_info_global_em", "stock_news_global_em"),
    # 1.20.78 仍存在的接口：统一走解析器，未来源码移除时在调用点直接报明确错误
    "stock_zh_a_hist_em": ("stock_zh_a_hist_em", "stock_zh_a_hist"),
    "stock_zh_a_hist_min_em": ("stock_zh_a_hist_min_em",),
    "stock_zh_a_spot_em": ("stock_zh_a_spot_em",),
    "stock_zh_valuation_baidu": ("stock_zh_valuation_baidu",),
    "stock_balance_sheet_by_report_em": ("stock_balance_sheet_by_report_em",),
    "stock_profit_sheet_by_report_em": ("stock_profit_sheet_by_report_em",),
    "stock_cash_flow_sheet_by_report_em": ("stock_cash_flow_sheet_by_report_em",),
    "stock_yjbb_em": ("stock_yjbb_em",),
    "stock_zcfz_em": ("stock_zcfz_em",),
    "stock_info_a_code_name": ("stock_info_a_code_name",),
    "tool_trade_date_hist_sina": ("tool_trade_date_hist_sina",),
    "stock_individual_info_em": ("stock_individual_info_em",),
    "stock_margin_detail_sse": ("stock_margin_detail_sse",),
    "stock_margin_detail_szse": ("stock_margin_detail_szse",),
    "stock_dzjy_mrmx": ("stock_dzjy_mrmx",),
    "stock_lhb_detail_em": ("stock_lhb_detail_em",),
    "stock_board_industry_name_em": ("stock_board_industry_name_em",),
    "stock_board_concept_name_em": ("stock_board_concept_name_em",),
    "stock_board_concept_name_ths": ("stock_board_concept_name_ths",),
    "stock_fhps_em": ("stock_fhps_em",),
    "stock_gdfx_top_10_em": ("stock_gdfx_top_10_em",),
    "stock_gdfx_free_top_10_em": ("stock_gdfx_free_top_10_em",),
    "stock_zh_a_gdhs_detail_em": ("stock_zh_a_gdhs_detail_em",),
    "stock_research_report_em": ("stock_research_report_em",),
    "stock_notice_report": ("stock_notice_report",),
    "macro_china_gdp": ("macro_china_gdp",),
    "macro_china_cpi": ("macro_china_cpi",),
    "macro_china_ppi": ("macro_china_ppi",),
    "macro_china_pmi": ("macro_china_pmi",),
    "macro_china_money_supply_em": ("macro_china_money_supply_em", "macro_china_money_supply"),
    "stock_board_concept_cons_em": ("stock_board_concept_cons_em",),
    "stock_tfp_em": ("stock_tfp_em",),
    "stock_zh_a_stop_em": ("stock_zh_a_stop_em",),
    "stock_yjyg_em": ("stock_yjyg_em",),
}


class AkshareInterfaceError(RuntimeError):
    """已安装 akshare 中找不到候选接口函数。"""


NameSpec = Union[str, Sequence[str]]


def _resolve_names(names: NameSpec) -> Tuple[str, Tuple[str, ...]]:
    """把逻辑名或候选序列展开为 (逻辑名, 候选元组)。"""
    if isinstance(names, str):
        candidates = INTERFACE_CANDIDATES.get(names, (names,))
        return names, tuple(candidates)
    candidates = tuple(names)
    if not candidates:
        raise ValueError("AKShare 候选接口名列表为空")
    return candidates[0], candidates


def resolve_interface(
    names: NameSpec, ak_module: Any = None
) -> Tuple[str, Callable[..., Any]]:
    """解析逻辑名或候选序列，返回 (选中的函数名, 可调用对象)。

    候选按顺序检查；都不存在时抛 ``AkshareInterfaceError``，消息含已安装
    akshare 版本与全部候选名。
    """
    logical, candidates = _resolve_names(names)
    if ak_module is None:
        import akshare as ak_module  # 延迟导入：避免模块加载即引入 akshare

    for name in candidates:
        fn = getattr(ak_module, name, None)
        if callable(fn):
            return name, fn

    version = getattr(ak_module, "__version__", "unknown")
    raise AkshareInterfaceError(
        f"akshare {version} 中找不到可用接口：逻辑名 '{logical}'，"
        f"候选 {list(candidates)}；请核对已安装 akshare 的导出函数并更新 "
        "app/data/sources/cn/akshare/api/compat.py 的 INTERFACE_CANDIDATES"
    )


def resolve_callable(names: NameSpec, ak_module: Any = None) -> Callable[..., Any]:
    """解析逻辑名或候选序列，返回已安装 akshare 中的可调用函数。"""
    return resolve_interface(names, ak_module=ak_module)[1]


_HIST_TIMEOUT_SECONDS = 8.0
# 仅东财历史日线接口补默认请求超时；其余逻辑名保持原样传参
_TIMEOUT_LOGICAL_NAMES = frozenset({"stock_zh_a_hist", "stock_zh_a_hist_em"})


def _request_kwargs(
    logical: str, fn: Callable[..., Any], args: tuple, kwargs: Dict[str, Any]
) -> Dict[str, Any]:
    """只为声明了 timeout 且调用方未指定的日线接口提供默认网络超时。"""
    if logical not in _TIMEOUT_LOGICAL_NAMES or "timeout" in kwargs:
        return kwargs
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    param = signature.parameters.get("timeout")
    if param is None or param.kind not in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY,
    ):
        return kwargs
    if args and "timeout" in signature.bind_partial(*args).arguments:
        return kwargs
    return {**kwargs, "timeout": _HIST_TIMEOUT_SECONDS}


def call_akshare(
    names: NameSpec, *args: Any, ak_module: Any = None, **kwargs: Any
) -> Any:
    """解析并调用 akshare 接口；候选都不存在时抛 ``AkshareInterfaceError``。

    东财历史日线逻辑名且实际解析到的接口支持 ``timeout`` 时，调用方未显式
    传入则补 8 秒超时。显式参数与其他接口原样透传。
    """
    name, fn = resolve_interface(names, ak_module=ak_module)
    return fn(*args, **_request_kwargs(name, fn, args, kwargs))
