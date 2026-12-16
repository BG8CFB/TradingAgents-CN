"""
中国A股市场工具 - 市场概览、龙虎榜、大宗交易

所有数据通过 DataInterface 统一获取，走 FallbackRouter 自动降级；
板块行情走标准数据域 sector_quotes（上游源内回退封装在数据层）。
"""

import json
import logging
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
from app.data.core.interface import DataInterface
from app.core.async_utils import run_async

logger = logging.getLogger(__name__)

_SECTOR_TOP_N = 5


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

    if include_indices:
        # (指数日线规范码, 快照口径 symbol, 展示名)
        indices_to_fetch = [
            ("000001.SH", "000001", "上证指数"),
            ("399001.SZ", "399001", "深证成指"),
            ("399006.SZ", "399006", "创业板指"),
        ]

        indices_data = []
        try:
            di = DataInterface.get_instance()
            for index_symbol, snapshot_symbol, name in indices_to_fetch:
                price = None
                # 优先：指数日线历史（基准日或之前最近交易日）
                try:
                    result = run_async(
                        di.read(
                            "CN", "index_quotes", symbol=index_symbol,
                            end_date=date_day, as_of=date_day,
                        )
                    )
                    rows = result.get("data")
                    if isinstance(rows, list) and rows:
                        doc = max(rows, key=lambda d: str(d.get("trade_date") or ""))
                        price = doc.get("close", "N/A")
                except Exception as e:
                    logger.debug(f"读取 {name} 指数日线失败: {e}")
                # 兜底：market_quotes 快照（as_of 过滤 trade_date <= 基准日，
                # 历史基准日读不到当日之后的实时快照）
                if price is None or price == "N/A":
                    try:
                        result = run_async(
                            di.read(
                                "CN", "market_quotes", symbol=snapshot_symbol,
                                as_of=date_day,
                            )
                        )
                        data = result.get("data")
                        doc = data[0] if isinstance(data, list) and data else data
                        if isinstance(doc, dict):
                            price = doc.get("last_price", doc.get("close", "N/A"))
                    except Exception as e:
                        logger.debug(f"读取 {name} 快照失败: {e}")
                if price is not None and price != "N/A":
                    indices_data.append(f"- **{name}**: {price}")

            if indices_data:
                result_sections.append("## 主要指数\n\n" + "\n".join(indices_data))
            else:
                result_sections.append("## 主要指数\n\n无记录：market_quotes 无指数数据（未同步或读取失败，详见服务日志）")
        except Exception as e:
            logger.warning(f"获取指数数据异常: {e}")

    if include_sectors:
        di = DataInterface.get_instance()
        try:
            if historical:
                # 历史基准日只读 as_of 快照（<= 基准日），不触发刷新、不引入未来数据
                envelope = run_async(
                    di.read("CN", "sector_quotes", as_of=date_day)
                )
                rows = envelope.get("data") or []
                if rows:
                    result_sections.append(_format_sector_section(rows))
                else:
                    result_sections.append(
                        f"## 板块表现\n\n历史基准日 {date_day} 无板块行情数据"
                        "（未使用实时板块行情）"
                    )
            else:
                # 当日快照：先读库；库空时经数据层按需刷新一次并重读
                envelope = run_async(
                    di.read(
                        "CN", "sector_quotes",
                        start_date=date_day, end_date=date_day,
                    )
                )
                rows = envelope.get("data") or []
                refresh_note = None
                if not rows:
                    try:
                        refresh_result = run_async(
                            di.refresh(
                                "CN", "__all__", domains=["sector_quotes"],
                                force=False, timeout=15,
                            )
                        )
                        domain_result = (
                            refresh_result.domains.get("sector_quotes")
                            if refresh_result else None
                        )
                        if domain_result is not None and domain_result.status in (
                            "failed", "timeout", "skipped",
                        ):
                            refresh_note = (
                                f"板块行情刷新降级（{domain_result.status}: "
                                f"{domain_result.error or '数据源不可用'}），"
                                "以下为库内已有数据"
                            )
                        elif domain_result is not None and domain_result.status == "no_data":
                            refresh_note = "板块行情数据源暂无新数据，以下为库内已有数据"
                        envelope = run_async(
                            di.read(
                                "CN", "sector_quotes",
                                start_date=date_day, end_date=date_day,
                            )
                        )
                        rows = envelope.get("data") or []
                    except Exception as e:
                        logger.warning(f"[中国市场工具] 板块行情刷新失败，降级读库: {e}")
                        refresh_note = f"板块行情刷新失败（{e}），以下为库内已有数据"

                if not rows:
                    # 当日无数据时回退到库内最近一个交易日快照
                    envelope = run_async(
                        di.read("CN", "sector_quotes", as_of=date_day)
                    )
                    rows = envelope.get("data") or []
                    if rows and not refresh_note:
                        refresh_note = "当日板块行情暂未入库，以下为库内最近交易日数据"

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
                        f"## 板块表现\n\n{refresh_note}\n\n板块数据暂时无法获取 (空数据)"
                    )
                else:
                    result_sections.append("## 板块表现\n\n板块数据暂时无法获取 (空数据)")
        except Exception as e:
            logger.error(f"[中国市场工具] 获取板块数据失败: {e}", exc_info=True)
            result_sections.append(f"## 板块表现\n\n获取失败: {e}")

    execution_time = (now_utc() - start_time).total_seconds()
    if historical:
        source_note = (
            "指数与板块均取基准日或之前最近交易日的标准库数据（as_of 过滤），"
            "不使用实时数据"
        )
    else:
        source_note = (
            "标准数据库（DataInterface，自动降级）；板块行情为 sector_quotes "
            "标准域当日快照，库空时经数据层按需刷新"
        )

    combined_result = f"""# 中国A股市场概览

**查询日期**: {date}
**执行时间**: {execution_time:.2f}秒

{chr(10).join(result_sections)}

---
*数据来源: {source_note}*
"""
    logger.info(f"[中国市场工具] 数据获取完成，总长度: {len(combined_result)}")
    return format_tool_result(success_result(combined_result))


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

        if symbol:
            result = read_with_refresh(
                "CN", "block_trade", symbol=symbol,
                start_date=start_date, end_date=end_date, as_of=as_of,
            )
        else:
            result = run_async(
                DataInterface.get_instance().read(
                    "CN", "block_trade", start_date=start_date, end_date=end_date,
                    as_of=as_of,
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
    except Exception as e:
        logger.error(f"get_block_trade failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))
