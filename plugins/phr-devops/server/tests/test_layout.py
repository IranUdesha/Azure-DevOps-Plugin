import re
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent / "phr_devops" / "core"
TOOLSET_IMPORT = re.compile(
    r"^\s*(from\s+\.+toolsets\b|from\s+phr_devops\.toolsets\b|import\s+phr_devops\.toolsets\b)", re.M)
MCP_IMPORT = re.compile(r"^\s*(import\s+mcp\b|from\s+mcp\b)", re.M)


def test_core_has_no_mcp_imports():
    files = sorted(CORE.rglob("*.py"))
    assert files
    offenders = [f.name for f in files if MCP_IMPORT.search(f.read_text(encoding="utf-8"))]
    assert offenders == []


def test_core_does_not_import_toolsets():
    files = sorted(CORE.rglob("*.py"))
    assert files
    offenders = [f.name for f in files if TOOLSET_IMPORT.search(f.read_text(encoding="utf-8"))]
    assert offenders == []
