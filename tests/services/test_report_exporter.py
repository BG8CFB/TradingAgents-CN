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
