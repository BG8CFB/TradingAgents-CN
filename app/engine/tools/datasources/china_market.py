"""
中国A股市场工具 - 市场概览、龙虎榜、大宗交易

主要数据通过 DataInterface 统一获取，走 FallbackRouter 自动降级。
板块行情属于高频实时快照，通过东方财富 API 直接获取（不经过 DataInterface）。
"""
# data-access-exempt: 板块行情为高频实时快照，标准库无此 domain；akshare 板块接口
# 在本环境实测不可用（ConnectionError），需 akshare 优先 + eastmoney 直连兜底双通道。
# 若后续板块数据入标准库（market_quotes 扩展），应移除本豁免。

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


def get_china_market_overview(date: str = None, include_indices: bool = True, include_sectors: bool = True) -> str:
    """
    获取中国A股市场整体概览。

    返回市场指数、板块表现等宏观市场数据。指数读取以 date 为历史时点（as_of）：
    取基准日或之前最近交易日的指数数据，不读实时最新；历史基准日下不调用
    实时板块接口（板块历史行情未入标准库，仅当日/最新分析保留实时快照）。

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
        if historical:
            # 板块行情是实时快照：历史基准日不得使用（防前视）
            result_sections.append(
                f"## 板块表现\n\n历史基准日 {date_day} 未使用实时板块行情（板块历史行情未纳入标准库）"
            )
        else:
            try:
                sector_df = None

                # 板块行情是高频实时快照：优先 akshare 库（由其维护反爬），
                # 失败时回退到数据层 eastmoney 直连通道（push2delay，实战验证过的替代路径）
                try:
                    import akshare as ak

                    raw = ak.stock_board_industry_name_em()
                    if raw is not None and not raw.empty:
                        import pandas as pd

                        sector_df = pd.DataFrame(raw)
                        # akshare 返回中文列名（板块名称/涨跌幅/最新价等），直接使用
                        sector_df = sector_df.sort_values("涨跌幅", ascending=False)
                        logger.info(f"akshare 板块数据获取成功: {len(sector_df)} 条")
                except Exception as e:
                    logger.warning(f"akshare 板块数据获取失败，回退 eastmoney 直连: {e}")

                if sector_df is None or sector_df.empty:
                    try:
                        from app.data.sources.cn.eastmoney.direct import fetch_em_board_direct

                        board_data = fetch_em_board_direct()
                        if board_data:
                            import pandas as pd

                            sector_df = pd.DataFrame(board_data)
                            sector_df = sector_df.rename(columns={"f14": "板块名称", "f3": "涨跌幅", "f2": "最新价"})
                            sector_df = sector_df.sort_values("涨跌幅", ascending=False)
                            logger.info(f"eastmoney 直连板块数据获取成功: {len(sector_df)} 条")
                    except Exception as e:
                        logger.warning(f"eastmoney 直连板块数据失败: {e}")

                if sector_df is not None and not sector_df.empty:
                    top_sectors = sector_df.head(5)
                    bottom_sectors = sector_df.tail(5)

                    sector_info = "## 板块表现\n\n"
                    sector_info += "### 涨幅前5\n"
                    for _, row in top_sectors.iterrows():
                        name = row.get("板块名称", "N/A")
                        change = row.get("涨跌幅", "N/A")
                        sector_info += f"- {name}: {change}%\n"

                    sector_info += "\n### 跌幅前5\n"
                    for _, row in bottom_sectors.iterrows():
                        name = row.get("板块名称", "N/A")
                        change = row.get("涨跌幅", "N/A")
                        sector_info += f"- {name}: {change}%\n"

                    result_sections.append(sector_info)
                elif not result_sections:
                    result_sections.append("## 板块表现\n\n板块数据暂时无法获取 (空数据)")

            except Exception as e:
                logger.error(f"[中国市场工具] 获取板块数据失败: {e}", exc_info=True)
                result_sections.append(f"## 板块表现\n\n获取失败: {e}")

    execution_time = (now_utc() - start_time).total_seconds()
    if historical:
        source_note = (
            "指数取基准日或之前最近交易日的标准库数据（as_of 过滤）；"
            "历史基准日不使用实时板块快照"
        )
    else:
        source_note = (
            "标准数据库（DataInterface，自动降级）；板块行情为实时快照，"
            "经标准字段（板块名称/涨跌幅/最新价）转换"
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
