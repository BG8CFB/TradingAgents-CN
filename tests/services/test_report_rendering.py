"""报告导出格式与证据附录的集成验收：真实证据构建与真实导出器，不使用 mock。"""
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from app.engine.orchestrator.data_evidence import build_data_evidence
from app.engine.tools.common.tool_result import format_tool_result, success_result
from app.utils.report_exporter import report_exporter

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ROWS = [
    {"trade_date": "2026-12-11", "close": 12.1, "volume": 900},
    {"trade_date": "2026-12-12", "close": 12.34, "volume": 1000},
]
_EXPECTED_EXCERPT = (
    "| trade_date | close | volume |\n"
    "| --- | --- | --- |\n"
    "| 2026-12-11 | 12.1 | 900 |\n"
    "| 2026-12-12 | 12.34 | 1000 |"
)
_STATUS_LINES = [
    "## 数据截止与刷新说明",
    "- **报告声明的数据截止**：2026-12-12",
    "- **分析前数据刷新**：已完成但部分域降级（1 个数据域未取得新数据）"
    "（记录时间：2026-12-15T09:30:00+00:00）",
    "  - 日K线（daily_quotes）：已刷新，写入 5 条",
    "  - 基础信息（basic_info）：上游刷新失败，记录 0 条",
]


def _report_doc():
    """用真实 build_data_evidence 构造带证据附录的报告文档。"""
    payload = format_tool_result(success_result(json.dumps(_ROWS, ensure_ascii=False)))
    evidence = build_data_evidence(
        tool_id="daily_quotes",
        display_name="日线行情",
        symbol="600519",
        as_of="2026-12-12",
        payload=payload,
    )
    assert evidence is not None
    ref = evidence["ref"]
    summary = f"纯中文执行摘要，引用本地行情证据 [{ref}]。"
    technical = f"中文技术分析正文：价格与成交量均来自本地快照 [{ref}]。"
    investment = "中文投资建议正文：仅基于已核对的本地数据，不引用新编号。"
    doc = {
        "stock_symbol": "600519",
        "analysis_date": "2026-12-15",
        "analysts": ["技术分析师", "基本面分析师"],
        "analysts_basis": "executed",
        "summary": summary,
        "reports": {
            "technical_analysis": technical,
            "investment_recommendation": investment,
        },
        "structured_summary": {
            "data_cutoff": "2026-12-12",
            "data_evidence": [
                {**evidence, "report_key": "technical_analysis", "cited": True},
                {**evidence, "report_key": "investment_recommendation", "cited": False},
            ],
        },
        "prefetch_status": {
            "enabled": True,
            "status": "completed",
            "checked_at": "2026-12-15T09:30:00+00:00",
            "domains": {
                "daily_quotes": {"status": "refreshed", "record_count": 5, "error": None},
                "basic_info": {
                    "status": "failed",
                    "record_count": 0,
                    "error": "TimeoutError at https://internal.example/secret",
                },
            },
        },
    }
    return doc, evidence, summary, technical, investment


def _assert_pdf_structure(data: bytes) -> None:
    """仅用标准库校验 PDF 头尾、startxref 偏移与根对象声明。"""
    assert data.startswith(b"%PDF-1.")
    assert data.rstrip().endswith(b"%%EOF")
    marker = data.rfind(b"startxref")
    assert marker != -1
    match = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*\Z", data[marker:])
    assert match is not None
    offset = int(match.group(1))
    assert 0 < offset < len(data)
    at_offset = data[offset : offset + 64]
    tail = data[offset:]
    assert b"/Root" in tail and b"/Size" in tail
    if at_offset.startswith(b"xref"):
        assert b"trailer" in tail
    else:
        assert re.match(rb"\d+\s+\d+\s+obj\b", at_offset)
        assert re.search(rb"/Type\s*/XRef\b", tail)


def test_markdown_renders_local_evidence_appendix_and_data_status():
    doc, evidence, summary, technical, investment = _report_doc()
    ref, digest = evidence["ref"], evidence["sha256"]
    assert re.fullmatch(r"D[0-9a-f]{8}", ref)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert evidence["excerpt"] == _EXPECTED_EXCERPT

    md = report_exporter.generate_markdown_report(doc)
    lines = md.splitlines()
    expected_lines = [
        "# 600519 股票分析报告",
        "**分析日期**: 2026-12-15",
        "**实际执行的分析师**: 技术分析师, 基本面分析师",
        *_STATUS_LINES,
        "## 执行摘要",
        summary,
        "## 📈 技术分析",
        technical,
        "## 🎯 投资建议",
        investment,
        "## 数据证据附录",
        f"### [{ref}] 日线行情（daily_quotes）",
        "- **工具**：日线行情（daily_quotes）",
        "- **标的**：600519",
        "- **截止日**：2026-12-12",
        f"- **完整指纹 (SHA-256)**：{digest}",
        "- **归属**：正文引用：technical_analysis；仅提供未引用：investment_recommendation",
        "摘录（限定长度原文）：",
        "*本报告由 TradingAgents-CN 自动生成*",
    ]
    for line in expected_lines:
        assert line in lines
    assert lines[0] == "# 600519 股票分析报告"
    assert "不构成投资建议" in md
    assert f"```text\n{_EXPECTED_EXCERPT}\n```" in md
    assert sum(line.startswith(f"### [{ref}]") for line in lines) == 1
    assert (
        md.index("## 数据截止与刷新说明")
        < md.index("## 执行摘要")
        < md.index("## 📈 技术分析")
        < md.index("## 🎯 投资建议")
        < md.index("## 数据证据附录")
    )
    assert "![" not in md
    assert "<" not in md
    assert not re.search(r"https?://|ftp://", md)
    assert "TimeoutError" not in md and "internal.example" not in md


def test_docx_word_document_xml_contains_evidence_appendix():
    if not report_exporter.pandoc_available:
        pytest.skip("pandoc 不可用，跳过 Word 格式集成验证")
    doc, evidence, summary, technical, investment = _report_doc()
    ref, digest = evidence["ref"], evidence["sha256"]

    content = report_exporter.generate_docx_report(doc)
    assert isinstance(content, bytes) and content.startswith(b"PK")
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        assert "word/document.xml" in archive.namelist()
        root = ET.fromstring(archive.read("word/document.xml"))

    paragraphs = []
    for paragraph in root.iter(f"{_W_NS}p"):
        text = "".join(node.text or "" for node in paragraph.iter(f"{_W_NS}t"))
        if text:
            paragraphs.append(text)
    full_text = "\n".join(paragraphs)
    expected_paragraphs = [
        "600519 股票分析报告",
        "分析日期: 2026-12-15",
        "实际执行的分析师: 技术分析师, 基本面分析师",
        "数据截止与刷新说明",
        "报告声明的数据截止：2026-12-12",
        "分析前数据刷新：已完成但部分域降级（1 个数据域未取得新数据）"
        "（记录时间：2026-12-15T09:30:00+00:00）",
        "日K线（daily_quotes）：已刷新，写入 5 条",
        "基础信息（basic_info）：上游刷新失败，记录 0 条",
        "执行摘要",
        summary,
        "📈 技术分析",
        technical,
        "🎯 投资建议",
        investment,
        "数据证据附录",
        f"[{ref}] 日线行情（daily_quotes）",
        "工具：日线行情（daily_quotes）",
        "标的：600519",
        "截止日：2026-12-12",
        f"完整指纹 (SHA-256)：{digest}",
        "归属：正文引用：technical_analysis；仅提供未引用：investment_recommendation",
        "摘录（限定长度原文）：",
        "本报告由 TradingAgents-CN 自动生成",
    ]
    for paragraph in expected_paragraphs:
        assert paragraph in paragraphs
    for line in _EXPECTED_EXCERPT.splitlines():
        assert line in full_text
    assert list(root.iter(f"{_W_NS}hyperlink")) == []
    assert list(root.iter(f"{_W_NS}drawing")) == []
    assert "TimeoutError" not in full_text and "internal.example" not in full_text


def test_pdf_output_has_valid_structure():
    if not report_exporter.pdfkit_available:
        pytest.skip("PDF 导出链路不可用，跳过 PDF 格式集成验证")
    doc, *_ = _report_doc()

    content = report_exporter.generate_pdf_report(doc)
    assert isinstance(content, bytes) and len(content) > 1000
    _assert_pdf_structure(content)
