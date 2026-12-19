"""报告导出器测试 — 真实生成路径（pandoc 可用时真实产出 Word；PDF 链路能力判定）。

修复背景：路由层曾要求 PDF 提供 pandoc，而 PDF 链路实际是
Markdown → HTML（markdown 包）→ pdfkit/wkhtmltopdf，全程不用 pandoc；
缺 pdfkit（pip 包）时又被报成缺 wkhtmltopdf。
"""
import pytest

from app.utils.report_exporter import report_exporter


def _sample_doc() -> dict:
    return {
        "stock_symbol": "000001",
        "analysis_date": "2026-12-04",
        "analysts": ["market_analyst"],
        "summary": "测试摘要",
        "reports": {
            "market_report": "## 市场分析\n内容段落",
            "technical_analysis": "技术分析内容",
        },
    }


def test_markdown_generation_contains_sections():
    md = report_exporter.generate_markdown_report(_sample_doc())
    assert "000001" in md
    assert "测试摘要" in md
    assert "市场分析" in md
    assert "技术分析内容" in md


def test_pdf_capability_matches_real_chain():
    """PDF 链路不依赖 pandoc：能力清单只反映 markdown/pdfkit/wkhtmltopdf。"""
    if report_exporter.pdfkit_available:
        assert report_exporter.pdf_missing_dependencies() == []
    else:
        missing = " ".join(report_exporter.pdf_missing_dependencies())
        assert "wkhtmltopdf" in missing
        # 关键回归：本机装有 pandoc 时不得把 pandoc 报成 PDF 的缺失项
        assert "pandoc" not in missing


def test_docx_capability_matches_real_chain():
    """Word 链路依赖 pandoc（pypandoc 只是调用壳）。"""
    if report_exporter.pandoc_available:
        assert report_exporter.docx_missing_dependencies() == []
    else:
        missing = " ".join(report_exporter.docx_missing_dependencies())
        assert "pandoc" in missing


@pytest.mark.slow
def test_docx_generation_real_output():
    """pandoc 可用的环境真实生成 Word（zip 魔数 PK 开头）。"""
    if not report_exporter.pandoc_available:
        pytest.skip("pandoc 不可用，跳过真实 Word 生成")
    content = report_exporter.generate_docx_report(_sample_doc())
    assert content[:2] == b"PK"
    assert len(content) > 1000


def _tool_markup_marker() -> str:
    return "<｜｜DSML｜｜ calls>rawrequest"


def test_unfinished_summary_is_replaced_and_warns():
    doc = _sample_doc()
    doc["summary"] = "原始摘要正文" + _tool_markup_marker()
    md = report_exporter.generate_markdown_report(doc)
    assert "部分分析未完成" in md
    assert "未执行" in md
    assert md.index("部分分析未完成") < md.index("## 执行摘要")
    assert "## 执行摘要" in md
    assert "原始摘要正文" not in md
    assert _tool_markup_marker() not in md
    assert "市场分析" in md
    assert "技术分析内容" in md


def test_unfinished_module_is_replaced_and_retains_heading():
    doc = _sample_doc()
    doc["reports"]["technical_analysis"] = "技术分析原始正文" + _tool_markup_marker()
    md = report_exporter.generate_markdown_report(doc)
    assert "部分分析未完成" in md
    assert "未执行" in md
    assert "📈 技术分析" in md
    assert "技术分析原始正文" not in md
    assert _tool_markup_marker() not in md
    assert "测试摘要" in md
    assert "市场分析" in md


def test_unfinished_mixed_keeps_normal_content():
    doc = _sample_doc()
    doc["summary"] = "原始摘要正文" + _tool_markup_marker()
    doc["reports"]["technical_analysis"] = "技术分析原始正文" + _tool_markup_marker()
    doc["reports"]["market_report"] = "## 市场分析\n正常保留内容"
    md = report_exporter.generate_markdown_report(doc)
    assert md.count("部分分析未完成") == 1
    assert "未执行" in md
    assert md.index("部分分析未完成") < md.index("## 执行摘要")
    assert "原始摘要正文" not in md
    assert "技术分析原始正文" not in md
    assert _tool_markup_marker() not in md
    assert "正常保留内容" in md
    assert "## 执行摘要" in md
    assert "📈 技术分析" in md


def test_markdown_generation_does_not_mutate_input():
    doc = _sample_doc()
    doc["summary"] = "原始摘要正文" + _tool_markup_marker()
    doc["reports"]["technical_analysis"] = "技术分析原始正文" + _tool_markup_marker()
    before = {
        "summary": doc["summary"],
        "reports": dict(doc["reports"]),
        "keys": sorted(doc.keys()),
    }
    report_exporter.generate_markdown_report(doc)
    assert doc["summary"] == before["summary"]
    assert doc["reports"] == before["reports"]
    assert sorted(doc.keys()) == before["keys"]


def test_unfinished_legacy_heading_must_not_restore_request_text():
    doc = _sample_doc()
    doc["reports"]["market_report"] = "## " + _tool_markup_marker() + "\n未执行参数"
    md = report_exporter.generate_markdown_report(doc)
    assert "部分分析未完成" in md and "未执行" in md
    assert "rawrequest" not in md and "未执行参数" not in md
    assert "技术分析内容" in md
