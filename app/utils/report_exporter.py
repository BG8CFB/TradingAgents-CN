"""
报告导出工具 - 支持 Markdown、Word、PDF 格式

pip 依赖（均在 pyproject 核心依赖中）:
    pypandoc / markdown / pdfkit

系统级二进制（缺失时对应导出不可用，需在运行后端的环境安装）:
    - pandoc: Word 导出（pypandoc 只是调用壳，pip 装它不能替代二进制）
    - wkhtmltopdf: PDF 导出（链路为 Markdown → HTML → pdfkit/wkhtmltopdf，
      不依赖 pandoc）
"""

import html
import logging
import math
import os
import re
import tempfile
from datetime import date
from typing import Any, Dict, List, Optional

from app.utils.report_evidence import (
    MAX_EXCERPT_CHARS,
    is_unsafe_evidence_text,
    parse_macd,
    parse_rsi14,
)
from app.utils.report_prefetch import normalize_prefetch_status
from app.utils.tool_markup import has_tool_markup

logger = logging.getLogger(__name__)

# 依赖能力探测（find_spec 避免在模块顶层 import 重量级可选依赖）
from importlib.util import find_spec  # noqa: E402 (intentional late import)

PYPANDOC_INSTALLED = find_spec("pypandoc") is not None
MARKDOWN_INSTALLED = find_spec("markdown") is not None
PDFKIT_INSTALLED = find_spec("pdfkit") is not None

# Word 导出链路只依赖 pypandoc + pandoc 二进制
PANDOC_AVAILABLE = False
if PYPANDOC_INSTALLED:
    import pypandoc

    try:
        pypandoc.get_pandoc_version()
        PANDOC_AVAILABLE = True
        logger.info("✅ Pandoc 可用")
    except OSError:
        PANDOC_AVAILABLE = False
        logger.warning("⚠️ Pandoc 二进制不可用，Word 导出功能将不可用")

EXPORT_AVAILABLE = PYPANDOC_INSTALLED and MARKDOWN_INSTALLED
if not EXPORT_AVAILABLE:
    _missing_pkgs = [n for n, ok in (("pypandoc", PYPANDOC_INSTALLED), ("markdown", MARKDOWN_INSTALLED)) if not ok]
    logger.warning(f"⚠️ 导出功能依赖包缺失: {', '.join(_missing_pkgs)}")
    logger.info("💡 请安装: pip install pypandoc markdown")

# PDF 链路：markdown(pip) → pdfkit(pip) → wkhtmltopdf(系统二进制)
WKHTMLTOPDF_AVAILABLE = False
PDFKIT_ERROR = None

if PDFKIT_INSTALLED:
    import pdfkit

    try:
        pdfkit.configuration()
        WKHTMLTOPDF_AVAILABLE = True
        logger.info("✅ pdfkit + wkhtmltopdf 可用（PDF 生成工具）")
    except Exception as e:
        PDFKIT_ERROR = str(e)
        logger.warning("⚠️ wkhtmltopdf 未安装，PDF 导出功能不可用")
        logger.info("💡 安装方法: https://wkhtmltopdf.org/downloads.html")
else:
    logger.warning("⚠️ pdfkit 未安装，PDF 导出功能不可用")
    logger.info("💡 安装方法: pip install pdfkit")

# 兼容既有属性名：PDF 导出链路完整可用（pip 包 + 系统二进制齐备）
PDFKIT_AVAILABLE = PDFKIT_INSTALLED and WKHTMLTOPDF_AVAILABLE

# 证据附录与刷新说明的展示上限/白名单（与网页 ReportDataEvidence 保持同一规则）
_EVIDENCE_META_LIMIT = 200
_EVIDENCE_REF_RE = re.compile(r"^D[0-9a-f]{8}$")
_EVIDENCE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_WINDOW_DAYS = frozenset((3, 5, 10, 20, 60))
_EVIDENCE_PCT_TOLERANCE = 0.000051
_EVIDENCE_DAY_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

_PREFETCH_DOMAIN_LABELS = {
    "basic_info": "基础信息",
    "daily_quotes": "日K线",
    "daily_indicators": "每日指标",
    "adj_factors": "复权因子",
    "financial_data": "财务数据",
    "market_quotes": "实时行情",
    "news": "新闻",
    "trade_calendar": "交易日历",
    "corporate_actions": "公司行为",
    "intraday_quotes": "分时行情",
    "money_flow": "资金流向",
    "margin_trading": "融资融券",
    "dragon_tiger": "龙虎榜",
    "block_trade": "大宗交易",
    "connect_status": "互联互通",
    "southbound_holding": "南向持股",
    "pre_post_market": "盘前盘后",
    "index_quotes": "指数行情",
    "sector_quotes": "板块行情",
    "dividend": "分红送转",
    "shareholder": "股东股本",
    "research_reports": "研报评级",
    "announcements": "公司公告",
    "macro": "宏观指标",
    "concepts": "概念题材",
    "trading_suspensions": "停复牌",
    "earnings_forecast": "业绩预告",
    "factor_scores": "因子得分",
}


def _scalar_text(value: Any, limit: int = _EVIDENCE_META_LIMIT) -> str:
    """只读取字符串标量并压缩空白、限制长度；不展开字典、列表或对象内部状态。"""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.replace("\x00", " ").split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _md_text(value: Any, limit: int = _EVIDENCE_META_LIMIT) -> str:
    """把元信息转为安全的行内 Markdown 文本：转义 HTML 字符并中和链接/强调语法。"""
    text = _scalar_text(value, limit)
    if not text:
        return ""
    text = html.escape(text, quote=False)
    text = text.replace("\\", "\\\\")
    text = re.sub(r"(?i)(https?://|ftp://)", lambda m: m.group(1).replace("://", "\\://"), text)
    text = re.sub(r"(?i)www\.", "www\\.", text)
    text = re.sub(r"([\[\]`*])", r"\\\1", text)
    return text


def _evidence_day(value: Any) -> str:
    """只接受真实存在的 YYYY-MM-DD 日期。"""
    text = value.strip() if isinstance(value, str) else ""
    if not _EVIDENCE_DAY_RE.fullmatch(text):
        return ""
    try:
        date.fromisoformat(text)
    except ValueError:
        return ""
    return text


def _evidence_number(value: Any, *, positive: bool = False) -> Optional[float]:
    """有限数值转 float；排除 bool、非有限值与超大整数。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) and not (positive and number <= 0) else None


def _parse_evidence_windows(raw: Any, as_of: Any, *, index: bool) -> List[tuple]:
    """校验日期顺序、正有限点位与持久化涨跌幅关系后返回可用窗口。"""
    cutoff = _evidence_day(as_of)
    if not isinstance(raw, list) or not cutoff:
        return []
    windows: Dict[int, tuple] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        days = row.get("days")
        if isinstance(days, bool) or not isinstance(days, int) or days not in _EVIDENCE_WINDOW_DAYS or days in windows:
            continue
        start, end = _evidence_day(row.get("start_date")), _evidence_day(row.get("end_date"))
        if not start or not end or end > cutoff or (start >= end if not index else start > end):
            continue
        change = row.get("price_change")
        if not isinstance(change, dict):
            continue
        base = _evidence_day(change.get("base_date"))
        base_close = _evidence_number(change.get("base_close"), positive=True)
        end_close = _evidence_number(change.get("end_close"), positive=True)
        pct = _evidence_number(change.get("pct"))
        if not base or base >= start or base_close is None or end_close is None or pct is None:
            continue
        try:
            expected = (end_close / base_close - 1) * 100
        except (OverflowError, ZeroDivisionError, ValueError):
            continue
        if not math.isfinite(expected) or abs(expected - pct) > _EVIDENCE_PCT_TOLERANCE:
            continue
        windows[days] = (days, base, end, base_close, end_close, pct)
    return [windows[days] for days in sorted(windows)]


def _format_evidence_windows(item: Dict[str, Any]) -> List[str]:
    """输出适合 PDF 的短行复算窗口，不暴露原始对象或无关字段。"""
    return [
        f"- {days}期：基期 {base}（{base_close}）；末期 {end}（{end_close}）；涨跌幅 {pct:.4f}%"
        for days, base, end, base_close, end_close, pct in (
            *(item.get("daily_stats") or ()), *(item.get("index_stats") or ())
        )
    ]


def _format_decimal(value: float, digits: int) -> str:
    """按给定小数位输出有限数值并去掉无意义的尾随零。"""
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _format_evidence_rsi14(item: Dict[str, Any]) -> List[str]:
    """输出适合 PDF 的单行 RSI(14) 复算摘要；未通过解析时不展示。"""
    rsi = item.get("rsi14")
    if not isinstance(rsi, dict):
        return []
    gain, loss, value = rsi.get("gain_sum"), rsi.get("loss_sum"), rsi.get("value")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (gain, loss, value)):
        return []
    return [
        f"- RSI(14)（原始收盘，简单平均法）：基日 {rsi.get('base_date')}；"
        f"变动区间 {rsi.get('start_date')} 至 {rsi.get('end_date')}；"
        f"涨跌额合计 涨 {_format_decimal(float(gain), 8)} / 跌 {_format_decimal(float(loss), 8)}；"
        f"结果 {float(value):.4f}"
    ]


def _format_evidence_macd(item: Dict[str, Any]) -> List[str]:
    """输出已通过 parse_macd 校验的日期和价格单位数值，每个交易日独占一行。"""
    macd = item.get("macd")
    if not macd:
        return []
    lines = [
        f"- 窗口自 {macd['start_date']} 起，取 {macd['samples']} 根原始日线收盘价。"
        "EMA 12/26/9 以首段均值初始化。",
        f"- DIF 自 {macd['dif_start_date']} 起共 35 个，DEA 自 {macd['signal_start_date']} 起。"
        "双倍柱 = 2 × (DIF − DEA)。",
    ]
    for label, point in (("前一交易日", macd["previous"]), ("末日", macd["latest"])):
        lines.append(
            f"- {label} {point['date']}，DIF {point['dif']:.4f}，DEA {point['dea']:.4f}，"
            f"双倍柱 {point['histogram']:.4f}"
        )
    if cross := macd.get("last_cross"):
        direction = "上穿" if cross["direction"] == "up" else "下穿"
        lines.append(
            f"- 最近一次 DIF {direction} DEA，{cross['previous_date']}（柱 {cross['previous_histogram']:.4f}）"
            f" → {cross['date']}（柱 {cross['histogram']:.4f}）"
        )
    return lines


def _parse_evidence_items(raw: Any) -> List[Dict[str, Any]]:
    """按编号与完整指纹聚合快照，保留独立摘录与各报告是否实际引用的记录。"""
    if not isinstance(raw, list):
        return []
    snapshots: Dict[tuple[str, str], Dict[str, Any]] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        ref, digest = entry.get("ref"), entry.get("sha256")
        if not isinstance(ref, str) or not _EVIDENCE_REF_RE.fullmatch(ref):
            continue
        if not isinstance(digest, str) or not _EVIDENCE_SHA256_RE.fullmatch(digest):
            continue
        item = snapshots.setdefault(
            (ref, digest), {"ref": ref, "sha256": digest, "excerpts": [], "uses": {}}
        )
        metadata = {key: _scalar_text(entry.get(key)) for key in ("tool_id", "label", "symbol", "as_of")}
        if any(item.get(k) and metadata[k] and item[k] != metadata[k] for k in ("tool_id", "symbol", "as_of")):
            continue
        for key, value in metadata.items():
            if not item.get(key):
                item[key] = value if not is_unsafe_evidence_text(value) else ""

        # 同一指纹下只补充当前记录自己能证明的统计，不借用其他记录的标的或截止日。
        tool = metadata["tool_id"]
        if item["symbol"] and metadata["symbol"] and tool in ("daily_quotes", "market_quotes"):
            index = tool == "market_quotes"
            field = "index_stats" if index else "daily_stats"
            if not item.get(field):
                stats = _parse_evidence_windows(entry.get(field), entry.get("as_of"), index=index)
                if stats:
                    item[field] = stats
        # 指标只接受当前日线记录自己的标的和截止日，不跨记录补元信息。
        if tool == "daily_quotes" and item["symbol"] and metadata["symbol"]:
            for field, parse in (("rsi14", parse_rsi14), ("macd", parse_macd)):
                if field not in item and (value := parse(entry.get(field), entry.get("as_of"))):
                    item[field] = value

        # 旧报告可能早于生成端过滤规则，不能靠 Markdown 围栏隐藏原始异常。
        excerpt = entry.get("excerpt")
        if isinstance(excerpt, str) and excerpt.strip() and not is_unsafe_evidence_text(excerpt):
            excerpt = excerpt[:MAX_EXCERPT_CHARS]
            if excerpt not in item["excerpts"]:
                item["excerpts"].append(excerpt)

        report = _scalar_text(entry.get("report_key"), 120)
        if report and not is_unsafe_evidence_text(report):
            uses = item["uses"]
            uses[report] = uses.get(report, False) or entry.get("cited") is True
    return list(snapshots.values())


def _format_evidence_usage(uses: Dict[str, bool]) -> str:
    """同一报告对相同快照只列一次，实际引用优先。"""
    parts = []
    for cited, label in ((True, "正文引用"), (False, "仅提供未引用")):
        names = [_md_text(key) for key, used in uses.items() if used == cited]
        if names:
            parts.append(label + "：" + "、".join(names))
    return "；".join(parts) if parts else "未记录归属"


def _fenced_block(text: str) -> List[str]:
    """用足够长的代码围栏包裹原文，避免摘录被解析为 HTML 或活动链接。"""
    clean = text.replace("\x00", " ")
    longest = max((len(run) for run in re.findall(r"`+", clean)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", *clean.splitlines(), fence]


def _prefetch_summary_text(normalized: Any) -> str:
    """生成全局刷新状态文案；只消费规范化快照，缺失时明确未记录。"""
    if normalized is None:
        return "未记录"

    status = normalized.get("status")
    if not normalized.get("enabled") or status == "skipped":
        text = "未执行（使用库内已有数据）"
    elif status == "completed":
        degraded = normalized.get("degraded_domains") or []
        if degraded:
            text = f"已完成但部分域降级（{len(degraded)} 个数据域未取得新数据）"
        else:
            text = "已完成"
    elif status == "failed":
        error = normalized.get("error")
        text = f"失败（{_md_text(error)}）" if error else "失败"
    else:
        text = "未能确认刷新状态"

    checked_at = _md_text(normalized.get("checked_at"))
    if checked_at:
        text += f"（记录时间：{checked_at}）"
    return text


def _prefetch_domain_lines(normalized: Any) -> List[str]:
    """按规范化快照输出逐域固定状态与记录数；不透传原始错误或内部字段。"""
    if not isinstance(normalized, dict):
        return []
    domains = normalized.get("domains")
    if not isinstance(domains, dict):
        return []

    lines: List[str] = []
    for domain, item in domains.items():
        label = _PREFETCH_DOMAIN_LABELS.get(domain, domain)
        status_text = _md_text(item.get("error")) or "未能确认"
        record_count = item.get("record_count")
        if not isinstance(record_count, int) or isinstance(record_count, bool):
            record_count = 0
        suffix = f"写入 {record_count} 条" if item.get("status") == "refreshed" else f"记录 {record_count} 条"
        lines.append(f"  - {label}（{domain}）：{status_text}，{suffix}")
    return lines


def _build_data_status_section(report_doc: Dict[str, Any]) -> List[str]:
    """构造数据截止与刷新说明；不根据分析日期推定数据截止或刷新结果。"""
    summary = report_doc.get("structured_summary")
    if not isinstance(summary, dict):
        summary = {}
    cutoff = _md_text(summary.get("data_cutoff"))
    prefetch = normalize_prefetch_status(report_doc.get("prefetch_status"))
    lines = [
        "## 数据截止与刷新说明",
        "",
        f"- **报告声明的数据截止**：{cutoff or '未记录'}",
        f"- **分析前数据刷新**：{_prefetch_summary_text(prefetch)}",
    ]
    lines.extend(_prefetch_domain_lines(prefetch))
    lines.extend(["", "---", ""])
    return lines


def _build_evidence_appendix(report_doc: Dict[str, Any]) -> List[str]:
    """构造证据附录；无合法条目时不输出，任何异常都不阻断报告导出。"""
    summary = report_doc.get("structured_summary")
    if not isinstance(summary, dict):
        return []
    items = _parse_evidence_items(summary.get("data_evidence"))
    if not items:
        return []

    lines = [
        "## 数据证据附录",
        "",
        "以下为分析时取得的本地数据快照。归属栏区分正文已引用和仅提供的材料。编号可用于核对摘录，计算与结论仍需另行验证。",
        "",
    ]
    for item in items:
        label = _md_text(item["label"])
        tool_id = _md_text(item["tool_id"])
        title_tool = label or tool_id or "未知工具"
        if label and tool_id and tool_id != label:
            title_tool += f"（{tool_id}）"
        lines.append(f"### [{item['ref']}] {title_tool}")
        lines.append("")
        lines.append(f"- **工具**：{title_tool}")
        lines.append(f"- **标的**：{_md_text(item['symbol']) or '未记录'}")
        lines.append(f"- **截止日**：{_md_text(item['as_of']) or '未记录'}")
        lines.append(f"- **完整指纹 (SHA-256)**：{item['sha256']}")
        lines.append(f"- **归属**：{_format_evidence_usage(item['uses'])}")
        window_lines = _format_evidence_windows(item)
        if window_lines:
            lines.extend(["", "**复算窗口（仅展示已通过校验的字段）**：", *window_lines])
        rsi_lines = _format_evidence_rsi14(item)
        if rsi_lines:
            lines.extend(["", "**RSI(14) 指标（仅展示已通过校验的字段）**：", *rsi_lines])
        macd_lines = _format_evidence_macd(item)
        if macd_lines:
            lines.extend(["", "**MACD 指标**", "", *macd_lines])
        lines.append("")

        excerpts = item["excerpts"]
        if not excerpts:
            lines.append("摘录：未保留数据片段")
            lines.append("")
        else:
            for index, excerpt in enumerate(excerpts, start=1):
                if len(excerpts) > 1:
                    lines.append(
                        f"摘录 {index}/{len(excerpts)}（同一编号与完整指纹下的不同摘录，分别列出）："
                    )
                else:
                    lines.append("摘录（限定长度原文）：")
                lines.append("")
                lines.extend(_fenced_block(excerpt))
                lines.append("")
        lines.extend(["---", ""])
    return lines


_UNFINISHED_SECTION_NOTICE = "模型返回了未执行的工具请求，未生成有效正文。请重新运行分析。"
_UNFINISHED_WARNING = "> **部分分析未完成**。以下已标出缺少有效正文的部分，请在复核前暂停使用相关结论。"


class ReportExporter:
    """报告导出器 - 支持 Markdown、Word、PDF 格式"""

    def __init__(self):
        self.export_available = EXPORT_AVAILABLE
        self.pandoc_available = PANDOC_AVAILABLE
        self.pdfkit_available = PDFKIT_AVAILABLE

        logger.info("📋 ReportExporter 初始化:")
        logger.info(f"  - export_available: {self.export_available}")
        logger.info(f"  - pandoc_available: {self.pandoc_available}")
        logger.info(f"  - pdfkit_available: {self.pdfkit_available}")

    def docx_missing_dependencies(self) -> List[str]:
        """Word 导出链路缺失的依赖清单（空列表 = 可用）。

        每项自带安装指引，供路由层原样返回给前端。
        """
        if PANDOC_AVAILABLE:
            return []
        if not PYPANDOC_INSTALLED:
            return ["pypandoc（pip 包：pip install pypandoc）"]
        return ["pandoc（系统工具，https://pandoc.org/installing.html）"]

    def pdf_missing_dependencies(self) -> List[str]:
        """PDF 导出链路（markdown→HTML→pdfkit/wkhtmltopdf）缺失的依赖清单。

        与 Word 链路无关：不要求 pandoc。每项自带安装指引。
        """
        missing: List[str] = []
        if not MARKDOWN_INSTALLED:
            missing.append("markdown（pip 包：pip install markdown）")
        if not PDFKIT_INSTALLED:
            missing.append("pdfkit（pip 包：pip install pdfkit）")
        elif not WKHTMLTOPDF_AVAILABLE:
            missing.append("wkhtmltopdf（系统工具，https://wkhtmltopdf.org/downloads.html）")
        return missing

    def generate_markdown_report(self, report_doc: Dict[str, Any]) -> str:
        """生成 Markdown 格式报告（Markdown/DOCX/PDF 共用的正文）。

        保留股票代码、分析日期、分析师名单及依据、原摘要、全部模块与原有
        免责声明；附加只依赖持久化字段的数据截止与刷新说明，并在有合法
        证据快照时附加归并、转义后的证据附录。
        """
        logger.info("📝 生成 Markdown 报告...")

        stock_symbol = _md_text(report_doc.get("stock_symbol", "unknown")) or "unknown"
        analysis_date = _md_text(report_doc.get("analysis_date", ""))
        analysts = report_doc.get("analysts", [])
        if isinstance(analysts, str):
            analysts = [analysts]
        analyst_names = [
            _md_text(name) for name in (analysts if isinstance(analysts, list) else [])
            if isinstance(name, str) and name.strip()
        ]
        reports = report_doc.get("reports", {})
        if not isinstance(reports, dict):
            reports = {}
        summary = report_doc.get("summary", "")
        summary_unfinished = isinstance(summary, str) and has_tool_markup(summary)
        reports_unfinished = {
            key
            for key, body in reports.items()
            if isinstance(key, str) and isinstance(body, str) and has_tool_markup(body)
        }
        has_unfinished = summary_unfinished or bool(reports_unfinished)

        basis = report_doc.get("analysts_basis")
        basis_label = {"executed": "实际执行的分析师", "planned": "计划分析师"}.get(basis, "候选分析师")

        content_parts = []

        # 标题和元信息
        content_parts.append(f"# {stock_symbol} 股票分析报告")
        content_parts.append("")
        content_parts.append(f"**分析日期**: {analysis_date}")
        content_parts.append("")
        content_parts.append(f"**{basis_label}**: {', '.join(analyst_names) or '无记录'}")
        content_parts.append("")
        content_parts.append("> 本报告仅供学习与研究，不构成投资建议。数据与模型判断可能存在偏差，请核对来源和截止时间。")
        content_parts.append("")
        content_parts.append("---")
        content_parts.append("")

        if has_unfinished:
            content_parts.extend([_UNFINISHED_WARNING, "", "---", ""])

        # 数据截止与刷新说明（只采信持久化字段）
        content_parts.extend(_build_data_status_section(report_doc))

        # 执行摘要：含未执行工具标记时整段替换，不展示原文
        if isinstance(summary, str) and summary:
            content_parts.append("## 执行摘要")
            content_parts.append("")
            content_parts.append(_UNFINISHED_SECTION_NOTICE if summary_unfinished else summary)
            content_parts.append("")
            content_parts.append("---")
            content_parts.append("")

        module_titles = {
            "company_overview": "🏢 公司概况",
            "financial_analysis": "💰 财务分析",
            "technical_analysis": "📈 技术分析",
            "market_analysis": "🌍 市场分析",
            "risk_analysis": "⚠️ 风险分析",
            "valuation_analysis": "💎 估值分析",
            "investment_recommendation": "🎯 投资建议",
        }
        # 旧模块维持既有顺序。工作流报告沿用快照标题和顺序，避免把内部键当成第二个标题。
        for key in dict.fromkeys((*module_titles, *reports)):
            body = reports.get(key)
            if not isinstance(key, str) or not isinstance(body, str) or not body.strip():
                continue
            title = module_titles.get(key)
            if key in reports_unfinished:
                # 旧稿的首行标题也可能含请求原文，仅用模块名定位。
                if not title and not has_tool_markup(key):
                    title = {"market_report": "市场报告", "short_term_capital_report": "短线资金报告"}.get(
                        key, _md_text(key)
                    )
                content_parts.extend([f"## {title or '未命名模块'}", "", _UNFINISHED_SECTION_NOTICE, "", "---", ""])
                continue
            if title or not re.match(r"^#{1,3}\s", body.lstrip()):
                content_parts.extend([f"## {title or _md_text(key) or '未命名模块'}", ""])
            content_parts.extend([body, "", "---", ""])

        content_parts.extend(_build_evidence_appendix(report_doc))
        content_parts.append("*本报告由 TradingAgents-CN 自动生成*")
        content_parts.append("")

        markdown_content = "\n".join(content_parts)
        logger.info(f"✅ Markdown 报告生成完成，长度: {len(markdown_content)} 字符")

        return markdown_content

    @staticmethod
    def _clean_markdown_for_pandoc(md_content: str) -> str:
        """将模型提供的图片保留为文字引用，Word 转换不得读取本地或远程资源。"""
        return md_content.replace("![", "图示 [")

    @staticmethod
    def _create_pdf_css() -> str:
        """A4 纸张边距由转换器提供，固定表宽，长摘录在可打印区域内折行。"""
        return """
        body {
            font: 15px/1.6 "Noto Sans CJK SC", "Microsoft YaHei", "SimHei", Arial, sans-serif;
            margin: 0;
            color: #263747;
            word-wrap: break-word;
        }
        h1, h2, h3, h4, h5, h6 {
            margin: 1.15em 0 .55em;
            color: #1d4055;
            line-height: 1.42;
            page-break-after: avoid;
        }
        h1 { font-size: 1.38em; }
        h1:first-child {
            font-size: 1.85em;
            padding-bottom: .36em;
            border-bottom: 3px solid #217a76;
            margin: 0 0 .6em;
        }
        h2 { font-size: 1.28em; border-bottom: 1px solid #afc8d3; padding-bottom: .32em; }
        h3 { font-size: 1.1em; color: #125851; }
        p, ul, ol { margin: .52em 0; orphans: 2; widows: 2; }
        ul, ol { padding-left: 1.8em; }
        li { margin: .25em 0; }
        table { width: 100%; table-layout: fixed; border-collapse: collapse; margin: 1em 0; font-size: .92em; }
        thead { display: table-header-group; }
        tr { page-break-inside: avoid; }
        th, td { border: 1px solid #c6d4db; padding: .44em .58em; text-align: left; word-break: break-all; }
        th { color: white; background: #286560; }
        tbody tr:nth-child(even) { background-color: #f3f7f8; }
        pre, code {
            font-family: Consolas, "Noto Sans Mono CJK SC", "Microsoft YaHei", monospace;
            white-space: pre-wrap;
            word-wrap: break-word;
            word-break: break-all;
        }
        code { font-size: .91em; }
        pre, blockquote {
            background: #f3f7f8;
            border-left: 3px solid #217a76;
            padding: .7em .9em;
            margin: .6em 0;
            line-height: 1.5;
        }
        pre { page-break-inside: avoid; }
        hr { border: 0; border-top: 1px solid #d7e2e4; margin: 1em 0; }
        a { color: #125851; text-decoration: none; }
        body > p:last-child { color: #536976; font-size: .88em; page-break-before: avoid; }
        """

    def generate_docx_report(self, report_doc: Dict[str, Any]) -> bytes:
        """生成 Word 文档格式报告"""
        logger.info("📄 开始生成 Word 文档...")

        if not self.pandoc_available:
            raise Exception("Pandoc 不可用，无法生成 Word 文档。请安装 pandoc 或使用 Markdown 格式导出。")

        # 生成 Markdown 内容
        md_content = self.generate_markdown_report(report_doc)

        try:
            # 创建临时文件
            with tempfile.NamedTemporaryFile(suffix='.docx', delete=False) as tmp_file:
                output_file = tmp_file.name

            logger.info(f"📁 临时文件路径: {output_file}")

            # Pandoc 参数
            extra_args = [
                '--sandbox',  # 禁止转换期间访问附加资源
                '--standalone',  # 生成独立文档
                '--wrap=preserve',  # 保留换行
                '--columns=120',  # 设置列宽
                '-M', 'lang=zh-CN',  # 🔥 明确指定语言为简体中文
                '-M', 'dir=ltr',  # 🔥 明确指定文本方向为从左到右
            ]

            # 清理内容
            cleaned_content = self._clean_markdown_for_pandoc(md_content)

            # 转换为 Word
            pypandoc.convert_text(
                cleaned_content,
                'docx',
                format='markdown-yaml_metadata_block-raw_html-raw_tex-raw_attribute',
                outputfile=output_file,
                extra_args=extra_args
            )

            logger.info("✅ pypandoc 转换完成")

            # 🔥 后处理：修复 Word 文档中的文本方向
            try:
                from docx import Document
                doc = Document(output_file)

                # 修复所有段落的文本方向
                for paragraph in doc.paragraphs:
                    # 设置段落为从左到右
                    if paragraph._element.pPr is not None:
                        # 移除可能的竖排设置
                        for child in list(paragraph._element.pPr):
                            if 'textDirection' in child.tag or 'bidi' in child.tag:
                                paragraph._element.pPr.remove(child)

                # 修复表格中的文本方向
                for table in doc.tables:
                    for row in table.rows:
                        for cell in row.cells:
                            for paragraph in cell.paragraphs:
                                if paragraph._element.pPr is not None:
                                    for child in list(paragraph._element.pPr):
                                        if 'textDirection' in child.tag or 'bidi' in child.tag:
                                            paragraph._element.pPr.remove(child)

                # 保存修复后的文档
                doc.save(output_file)
                logger.info("✅ Word 文档文本方向修复完成")
            except ImportError:
                logger.warning("⚠️ python-docx 未安装，跳过文本方向修复")
            except Exception as e:
                logger.warning(f"⚠️ Word 文档文本方向修复失败: {e}")

            # 读取生成的文件
            with open(output_file, 'rb') as f:
                docx_content = f.read()

            logger.info(f"✅ Word 文档生成成功，大小: {len(docx_content)} 字节")

            # 清理临时文件
            os.unlink(output_file)

            return docx_content

        except Exception as e:
            logger.error(f"❌ Word 文档生成失败: {e}", exc_info=True)
            # 清理临时文件
            try:
                if 'output_file' in locals() and os.path.exists(output_file):
                    os.unlink(output_file)
            except Exception as e:
                logger.debug(f"清理临时文件失败: {e}")
                pass
            raise RuntimeError(f"生成 Word 文档失败: {e}") from e

    def _markdown_to_html(self, md_content: str) -> str:
        """将 Markdown 转换为 HTML"""
        import markdown

        # 配置 Markdown 扩展
        extensions = [
            'markdown.extensions.tables',  # 表格支持
            'markdown.extensions.fenced_code',  # 代码块支持
            'markdown.extensions.nl2br',  # 换行支持
        ]

        # 转换为 HTML
        renderer = markdown.Markdown(extensions=extensions)
        # 只渲染文档结构和表格，报告内标记不能加载脚本、样式或外部图片。
        renderer.preprocessors.deregister("html_block")
        for name in ("html", "image_link", "image_reference", "short_image_ref"):
            renderer.inlinePatterns.deregister(name, strict=False)
        html_content = renderer.convert(md_content)

        return f"""<!DOCTYPE html>
<html lang="zh-CN" dir="ltr">
<head>
    <meta charset="UTF-8">
    <title>分析报告</title>
    <style>{self._create_pdf_css()}</style>
</head>
<body>
{html_content}
</body>
</html>"""

    def _generate_pdf_with_pdfkit(self, html_content: str) -> bytes:
        """使用 pdfkit 生成 PDF"""
        import pdfkit

        logger.info("🔧 使用 pdfkit + wkhtmltopdf 生成 PDF...")

        # 配置选项
        options = {
            'encoding': 'UTF-8',
            'disable-local-file-access': None,
            'disable-javascript': None,
            'page-size': 'A4',
            'margin-top': '16mm',
            'margin-right': '16mm',
            'margin-bottom': '19mm',
            'margin-left': '16mm',
            'footer-right': '[page] / [topage]',
            'footer-spacing': '6',
            'footer-font-size': '8',
        }

        # 生成 PDF
        pdf_bytes = pdfkit.from_string(html_content, False, options=options)

        logger.info(f"✅ pdfkit PDF 生成成功，大小: {len(pdf_bytes)} 字节")
        return pdf_bytes

    def generate_pdf_report(self, report_doc: Dict[str, Any]) -> bytes:
        """生成 PDF 格式报告（使用 pdfkit + wkhtmltopdf）"""
        logger.info("📊 开始生成 PDF 文档...")

        # 检查 pdfkit 是否可用
        if not self.pdfkit_available:
            missing = self.pdf_missing_dependencies()
            error_msg = (
                f"PDF 生成工具不可用，缺少：{'、'.join(missing)}。\n"
                "系统工具请在运行后端的环境安装（容器部署时需加入镜像）。"
            )
            if PDFKIT_ERROR:
                error_msg += f"\n错误详情: {PDFKIT_ERROR}"

            logger.warning(f"❌ {error_msg}")
            raise Exception(error_msg)

        # 生成 Markdown 内容
        md_content = self.generate_markdown_report(report_doc)

        # 使用 pdfkit 生成 PDF
        try:
            html_content = self._markdown_to_html(md_content)
            return self._generate_pdf_with_pdfkit(html_content)
        except Exception as e:
            error_msg = f"PDF 生成失败: {e}"
            logger.error(f"❌ {error_msg}", exc_info=True)
            raise Exception(error_msg)


# 创建全局导出器实例
report_exporter = ReportExporter()
