"""
中国A股市场工具 - 市场概览、龙虎榜、大宗交易

所有数据通过 DataInterface 统一获取，走 FallbackRouter 自动降级；
板块行情走标准数据域 sector_quotes（上游源内回退封装在数据层）。
"""

import json
import logging
import math
from datetime import date as calendar_date
from decimal import Decimal
from typing import Optional

from app.utils.time_utils import now_utc, now_config_tz, get_current_date, get_current_date_compact
from app.engine.tools.common.tool_result import (
    success_result,
    no_data_result,
    error_result,
    format_tool_result,
    ErrorCodes,
)
from app.engine.tools.common.date_window import normalize_day, resolve_window
from app.engine.tools.common.index_snapshot import MARKET_INDICES, index_row
from app.data.core.interface import DataInterface
from app.core.async_utils import run_async

logger = logging.getLogger(__name__)

_SECTOR_TOP_N = 5
_BLOCK_TRADE_SHOWN_LIMIT = 50
_BLOCK_TRADE_FETCH_LIMIT = _BLOCK_TRADE_SHOWN_LIMIT + 1


def _sector_change_text(value) -> str:
    """板块涨跌幅展示：数值保留两位小数，缺失显示 N/A。"""
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def _sector_line(row: dict) -> str:
    """单条板块展示行（名称/涨跌幅，成交额存在时补充亿元口径）。"""
    name = row.get("sector_name") or row.get("sector_code") or "N/A"
    change = _sector_change_text(row.get("pct_chg"))
    amount = row.get("amount")
    amount_text = (
        f"（成交额 {float(amount) / 1e8:.2f} 亿元）"
        if isinstance(amount, (int, float))
        else ""
    )
    return f"- {name}: {change}%{amount_text}"


def _sort_sector_rows(rows: list) -> list:
    """按涨跌幅降序（缺失值排末尾），返回新列表。"""
    return sorted(
        rows,
        key=lambda r: (
            isinstance(r.get("pct_chg"), (int, float)),
            r.get("pct_chg") if isinstance(r.get("pct_chg"), (int, float)) else float("-inf"),
        ),
        reverse=True,
    )


def _format_sector_section(rows: list) -> str:
    """把同一快照的板块记录渲染为原有 Markdown 结构（涨幅前5/跌幅前5）。"""
    ordered = _sort_sector_rows(rows)
    top = ordered[:_SECTOR_TOP_N]
    bottom = ordered[-_SECTOR_TOP_N:]
    data_date = max(
        (str(r.get("trade_date") or "") for r in rows),
        default="",
    )
    lines = ["## 板块表现", ""]
    if data_date:
        lines.append(f"*数据日期: {data_date}*")
        lines.append("")
    lines.append("### 涨幅前5")
    lines.extend(_sector_line(r) for r in top)
    lines.append("")
    lines.append("### 跌幅前5")
    lines.extend(_sector_line(r) for r in bottom)
    return "\n".join(lines) + "\n"


def get_china_market_overview(date: str = None, include_indices: bool = True, include_sectors: bool = True) -> str:
    """
    获取中国A股市场整体概览。

    返回市场指数、板块表现等宏观市场数据。指数与板块读取均以 date 为历史
    时点（as_of）：取基准日或之前最近交易日的标准库数据，不读实时最新。
    历史基准日只读库（不触发刷新）；当日/最新分析在库空时经数据层按需刷新。

    Args:
        date: 查询日期，格式 YYYY-MM-DD，默认今天
        include_indices: 是否包含主要指数数据（上证、深证、创业板等）
        include_sectors: 是否包含板块表现数据

    Returns:
        JSON 格式的 ToolResult
    """
    logger.info("[中国市场工具] 获取市场概览")
    start_time = now_utc()

    if not date:
        date = get_current_date()
    date_day = normalize_day(date) or str(date)
    today = now_config_tz().strftime("%Y-%m-%d")
    historical = date_day < today

    result_sections = []
    index_snapshot = []

    if include_indices:
        # 指数统一读 index_quotes 标准域（带交易所后缀）。market_quotes 是
        # 个股实时快照域（无后缀代码），000001 会与平安银行撞码，不能用它兜底。
        normalized = normalize_day(date_day)
        cutoff_day = calendar_date.fromisoformat(normalized) if normalized else None
        indices_data = []
        missing_indices = []
        try:
            di = DataInterface.get_instance()
        except Exception as e:
            logger.warning(f"获取 DataInterface 失败: {e}")
            di = None

        for index_symbol, name in MARKET_INDICES.items():
            if di is None:
                missing_indices.append(f"- **{name}**（{index_symbol}）：读取失败")
                continue
            # 指数日线历史（基准日或之前最近交易日）
            try:
                result = run_async(
                    di.read(
                        "CN", "index_quotes", symbol=index_symbol,
                        end_date=date_day, as_of=date_day,
                    )
                )
                rows = result.get("data")
                valid_rows = [
                    row for row in (
                        index_row(doc, cutoff_day, expected=index_symbol)
                        for doc in (rows if isinstance(rows, list) else [])
                    ) if row is not None
                ]
                if valid_rows:
                    latest = max(valid_rows, key=lambda row: row["trade_date"])
                    indices_data.append(
                        f"- **{name}**: {latest['close']}（交易日: {latest['trade_date']}）"
                    )
                    index_snapshot.append(latest)
                else:
                    missing_indices.append(f"- **{name}**（{index_symbol}）：库内未查到")
            except Exception as e:
                logger.debug(f"读取 {name} 指数日线失败: {e}")
                missing_indices.append(f"- **{name}**（{index_symbol}）：读取失败")

        if indices_data or missing_indices:
            index_lines = list(indices_data)
            if missing_indices:
                if index_lines:
                    index_lines.append("")
                index_lines.append("未取得数据的指数：")
                index_lines.extend(missing_indices)
            result_sections.append("## 主要指数\n\n" + "\n".join(index_lines))
        index_snapshot.sort(key=lambda row: row["symbol"])

    if include_sectors:
        try:
            di = DataInterface.get_instance()
            if historical:
                # 历史基准日只读 as_of 快照（<= 基准日），不触发刷新、不引入未来数据
                read_note = None
                try:
                    envelope = run_async(
                        di.read("CN", "sector_quotes", as_of=date_day)
                    )
                    rows = envelope.get("data") or []
                except Exception as e:
                    logger.warning(
                        f"[中国市场工具] 历史板块行情读取失败: {e}", exc_info=True,
                    )
                    rows = []
                    read_note = "板块行情读取失败（详见服务日志）"

                if rows:
                    result_sections.append(_format_sector_section(rows))
                else:
                    note = f"{read_note}；" if read_note else ""
                    result_sections.append(
                        f"## 板块表现\n\n{note}历史基准日 {date_day} 无板块行情数据"
                        "（未使用实时板块行情）"
                    )
            else:
                # 当日快照：库空时经数据层按需补采，自动遵循只读库上下文
                rows = []
                refresh_note = None
                try:
                    envelope = run_async(
                        di.read(
                            "CN", "sector_quotes",
                            symbol="__all__",
                            start_date=date_day, end_date=date_day,
                            auto_refresh=True, refresh_timeout=15,
                        )
                    )
                    rows = envelope.get("data") or []
                    refresh_info = (
                        envelope.get("refresh")
                        if envelope.get("auto_refreshed") else None
                    )
                    status = (
                        refresh_info.get("status")
                        if isinstance(refresh_info, dict) else None
                    )
                    if status == "skipped":
                        refresh_note = "板块行情本轮未执行刷新"
                    elif status == "timeout":
                        refresh_note = "板块行情刷新超时"
                    elif status == "failed":
                        refresh_note = "板块行情刷新失败"
                    elif status == "no_data":
                        refresh_note = "板块行情数据源暂无新数据"
                    elif status == "fresh":
                        refresh_note = "板块行情已是最新"
                    elif status == "refreshed":
                        refresh_note = "板块行情已按需刷新"
                    elif envelope.get("auto_refreshed"):
                        refresh_note = "板块行情补采未返回明确状态"
                except Exception as e:
                    logger.warning(
                        f"[中国市场工具] 当日板块行情读取失败: {e}", exc_info=True,
                    )
                    refresh_note = "板块行情读取失败（详见服务日志）"

                if not rows:
                    # 当日无数据时回退到库内最近一个交易日快照
                    try:
                        envelope = run_async(
                            di.read("CN", "sector_quotes", as_of=date_day)
                        )
                        rows = envelope.get("data") or []
                    except Exception as e:
                        logger.warning(
                            f"[中国市场工具] 回退最近交易日板块行情读取失败: {e}",
                            exc_info=True,
                        )
                        if not refresh_note:
                            refresh_note = "板块行情读取失败（详见服务日志）"
                    else:
                        if rows:
                            fallback_note = (
                                "当日板块行情暂未入库，以下为库内最近交易日数据"
                            )
                            refresh_note = (
                                f"{refresh_note}；{fallback_note}"
                                if refresh_note else fallback_note
                            )

                if rows:
                    section = _format_sector_section(rows)
                    if refresh_note:
                        section = section.replace(
                            "## 板块表现\n\n",
                            f"## 板块表现\n\n{refresh_note}\n\n",
                            1,
                        )
                    result_sections.append(section)
                elif refresh_note:
                    result_sections.append(
                        f"## 板块表现\n\n{refresh_note}；板块数据暂时无法获取 (空数据)"
                    )
                else:
                    result_sections.append("## 板块表现\n\n板块数据暂时无法获取 (空数据)")
        except Exception as e:
            logger.error(f"[中国市场工具] 获取板块数据失败: {e}", exc_info=True)
            result_sections.append(
                "## 板块表现\n\n板块数据暂时无法获取（详见服务日志）"
            )

    execution_time = (now_utc() - start_time).total_seconds()
    if historical:
        source_note = (
            "指数与板块均取基准日或之前最近交易日的标准库数据（as_of 过滤），"
            "不使用实时数据"
        )
    else:
        source_note = (
            "标准数据库（DataInterface，自动降级）；板块行情为 sector_quotes "
            "标准域当日快照，缺失时按任务设置补采或使用最近交易日记录"
        )

    combined_result = f"""# 中国A股市场概览

**查询日期**: {date}
**执行时间**: {execution_time:.2f}秒

{chr(10).join(result_sections)}

---
*数据来源: {source_note}*
"""
    logger.info(f"[中国市场工具] 数据获取完成，总长度: {len(combined_result)}")
    tool_result = success_result(combined_result)
    if index_snapshot:
        tool_result["index_snapshot"] = index_snapshot
    return format_tool_result(tool_result)


def get_dragon_tiger_inst(trade_date: Optional[str] = None, symbol: Optional[str] = None) -> str:
    """
    获取龙虎榜机构明细。

    Args:
        trade_date: 交易日期，格式 YYYYMMDD，默认今天
        symbol: 股票代码，可选

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        if not trade_date:
            trade_date = get_current_date_compact()
        trade_day = normalize_day(trade_date) or str(trade_date)

        logger.info(f"获取龙虎榜数据: 日期{trade_day}, 股票{symbol}")

        from app.engine.tools.common.data_access import read_with_refresh

        filters = {"limit": 100}

        if symbol:
            result = read_with_refresh(
                "CN", "dragon_tiger", symbol=symbol, filters=filters, as_of=trade_day,
            )
        else:
            result = run_async(
                DataInterface.get_instance().read(
                    "CN", "dragon_tiger", start_date=trade_day, filters=filters,
                    as_of=trade_day,
                )
            )

        data = result.get("data") if result else None

        if data:
            if isinstance(data, list):
                records = data[:50]
            else:
                records = [data]

            json_data = json.dumps(records, ensure_ascii=False, default=str)
            return format_tool_result(success_result(data=json_data))

        if symbol:
            # 个股路径经补数确认上游无记录：当日未上榜 / 榜单未发布，属正常状态
            return format_tool_result(
                no_data_result(
                    message=f"{symbol} 在 {trade_day} 无龙虎榜记录（当日未上榜或榜单未发布）",
                    suggestion="这是正常状态，不要重试；龙虎榜非每只股票每个交易日都有",
                )
            )
        # 全市场查询不触发补数：空结果无法区分「当日无榜」与「未同步」，用中性文案
        return format_tool_result(
            no_data_result(
                message=f"{trade_day} 全市场龙虎榜库中无记录",
                suggestion="库中没有记录，可能尚未同步，不要因无数据重试；如需该数据请先完成 dragon_tiger 同步",
            )
        )
    except Exception as e:
        logger.error(f"get_dragon_tiger_inst failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))


def _block_trade_amount_incomplete(value) -> bool:
    """逐笔成交额缺失、非有限或为负均视为不完整；旧版未知单位保持空值，不补零。"""
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, Decimal):
        return not value.is_finite() or value < 0
    if isinstance(value, (int, float)):
        return not math.isfinite(value) or value < 0
    return True


def _block_trade_scope(records: list) -> dict:
    """描述本次展示样本的范围与完整性，不把旧明细、空金额或截断样本当完整。"""
    shown = records[:_BLOCK_TRADE_SHOWN_LIMIT]
    return {
        "shown": len(shown),
        "truncated": len(records) > _BLOCK_TRADE_SHOWN_LIMIT,
        "legacy": any(
            not isinstance(r, dict) or r.get("detail_status") != "grouped"
            for r in shown
        ),
        "incomplete_amounts": any(
            not isinstance(r, dict) or _block_trade_amount_incomplete(r.get("amount"))
            for r in shown
        ),
    }


def _block_trade_suggestion(scope: dict) -> str:
    """生成单位与范围提示，明确合计仅限所列样本、不能代表全市场或全天成交额。"""
    parts = ["成交额单位为元"]
    if scope["legacy"]:
        parts.append("包含非 grouped 的旧版明细，字段口径可能不完整，旧版 Tushare 未知单位保持空值且不补零")
    if scope["truncated"]:
        parts.append(f"结果已截断，仅展示前 {scope['shown']} 条，不能视为完整样本")
    if scope["incomplete_amounts"]:
        parts.append("存在缺失、非有限或为负的逐笔成交额，合计不可用")
    parts.append("文中合计仅限所列样本，不能代表全市场或全天成交额")
    return "；".join(parts) + "。"


def get_block_trade(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    symbol: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取大宗交易数据。

    Args:
        start_date: 开始日期，格式 YYYYMMDD，默认基准日 7 天前
        end_date: 结束日期，格式 YYYYMMDD，默认基准日（不得晚于基准日）
        symbol: 股票代码，可选
        current_date: 分析基准日（注入 trade_date）；窗口上界与 as_of 过滤锚定该日

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        start_date, end_date, as_of = resolve_window(
            start_date, end_date, current_date, 7,
        )

        logger.info(f"获取大宗交易数据: 日期范围 {start_date}-{end_date}, 股票{symbol}")

        from app.engine.tools.common.data_access import read_with_refresh

        window = {
            "start_date": start_date, "end_date": end_date, "as_of": as_of,
            "filters": {"limit": _BLOCK_TRADE_FETCH_LIMIT},
        }
        if symbol:
            result = read_with_refresh("CN", "block_trade", symbol=symbol, **window)
        else:
            # 市场查询只读标准库，避免单次分析触发全市场同步。
            result = run_async(DataInterface.get_instance().read("CN", "block_trade", **window))

        data = result.get("data") if result else None

        if data:
            if isinstance(data, list):
                records = data[:_BLOCK_TRADE_FETCH_LIMIT]
            else:
                records = [data]

            scope = _block_trade_scope(records)
            json_data = json.dumps(
                records[:_BLOCK_TRADE_SHOWN_LIMIT], ensure_ascii=False, default=str,
            )
            tool_result = success_result(data=json_data)
            tool_result["block_trade_scope"] = scope
            tool_result["suggestion"] = _block_trade_suggestion(scope)
            return format_tool_result(tool_result)

        if symbol:
            return format_tool_result(
                no_data_result(
                    message=f"{symbol} 在 {start_date}~{end_date} 无大宗交易记录",
                    suggestion="这是正常状态，不要重试；无大宗交易是常见情形",
                )
            )
        # 全市场查询不触发补数：空结果无法区分「窗口内无交易」与「未同步」
        return format_tool_result(
            no_data_result(
                message=f"{start_date}~{end_date} 全市场大宗交易库中无记录",
                suggestion="库中没有记录，可能尚未同步，不要因无数据重试；如需该数据请先完成 block_trade 同步",
            )
        )
    except Exception:
        logger.error("get_block_trade failed", exc_info=True)
        return format_tool_result(
            error_result(
                ErrorCodes.DATA_FETCH_ERROR,
                "大宗交易数据读取失败，请稍后重试或检查数据同步状态",
            )
        )
