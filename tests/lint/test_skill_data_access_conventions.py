"""Skill 数据访问边界 lint：Skill 脚本不得绕开数据层访问上游。

扫描 config/skills/**/scripts/*.py 与 app/engine/tools/skill/builtin/**/*.py：
禁止 import 数据源 SDK、数据层内部实现以及 HTTP 客户端；数字计算走内置工具，
数据读写一律经 DataInterface 或应用服务公开接口（见 docs/skill-architecture.md）。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent

FORBIDDEN_TOPS = {
    "akshare", "tushare", "baostock", "yfinance", "finnhub", "alpha_vantage",
    "requests", "httpx", "curl_cffi", "aiohttp",
}
FORBIDDEN_PREFIXES = (
    "app.data.sources",
    "app.data.processor",
    "app.data.storage",
    "app.data.core.reader",
)


def _skill_script_files():
    files = []
    for base in (
        ROOT / "config" / "skills",
        ROOT / "app" / "engine" / "tools" / "skill" / "builtin",
    ):
        if not base.exists():
            continue
        for f in base.rglob("*.py"):
            if "__pycache__" in f.parts or ".cache" in f.parts:
                continue
            files.append(f)
    return files


def _label(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _violations_for_file(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    label = _label(path)
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module]
        for mod in mods:
            top = mod.split(".")[0]
            if top in FORBIDDEN_TOPS:
                out.append(f"{label}: 禁止 import {mod}")
            elif mod.startswith(FORBIDDEN_PREFIXES):
                out.append(f"{label}: 禁止 import 数据层内部 {mod}")
    return out


def test_skill_scripts_do_not_bypass_data_layer():
    violations = []
    for f in _skill_script_files():
        violations.extend(_violations_for_file(f))
    assert not violations, "Skill 数据访问边界违规:\n" + "\n".join(violations)


def test_scanner_detects_violation_and_allows_data_interface(tmp_path):
    """扫描器自检：非法脚本被识别，经 DataInterface 的脚本被放行。"""
    bad = tmp_path / "bad.py"
    bad.write_text("import akshare\nfrom app.data.storage import get_motor_db\n", encoding="utf-8")
    hits = _violations_for_file(bad)
    assert any("akshare" in h for h in hits)
    assert any("app.data.storage" in h for h in hits)

    good = tmp_path / "good.py"
    good.write_text(
        "from app.data.core.interface import DataInterface\n"
        "async def get(di):\n    return await di.read('CN', 'daily_quotes', symbol='000001')\n",
        encoding="utf-8",
    )
    assert _violations_for_file(good) == []
