import re
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent / "phr_devops" / "core"
TOOLSET_IMPORT = re.compile(
    r"^\s*(from\s+\.+toolsets\b|from\s+phr_devops\.toolsets\b|import\s+phr_devops\.toolsets\b)", re.M)
MCP_IMPORT = re.compile(r"^\s*(import\s+mcp\w*\b|from\s+mcp\w*\b)", re.M)   # mcp, mcp_types, mcp_*
SUPPORT_IMPORT = re.compile(
    r"^\s*(from\s+(\.+|phr_devops\.)mcp_support\b|import\s+phr_devops\.mcp_support\b"
    r"|from\s+(\.+|phr_devops)\s+import\s+[^\n]*\bmcp_support\b)", re.M)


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


PKG = CORE.parent


def _mcp_allowed(rel: Path) -> bool:
    parts = rel.parts
    if parts in (("server.py",), ("mcp_support.py",)):
        return True
    return len(parts) == 3 and parts[0] == "toolsets" and parts[2] == "tools.py"


def test_mcp_imported_only_in_server_support_and_tools():
    files = sorted(PKG.rglob("*.py"))
    offenders = [str(f.relative_to(PKG)) for f in files
                 if MCP_IMPORT.search(f.read_text(encoding="utf-8"))
                 and not _mcp_allowed(f.relative_to(PKG))]
    assert offenders == []
    assert MCP_IMPORT.search((PKG / "server.py").read_text(encoding="utf-8"))


def test_core_does_not_import_mcp_support():
    files = sorted(CORE.rglob("*.py"))
    offenders = [f.name for f in files if SUPPORT_IMPORT.search(f.read_text(encoding="utf-8"))]
    assert offenders == []


def test_mcp_support_imported_only_by_server_and_tools():
    files = sorted(PKG.rglob("*.py"))
    offenders = [str(f.relative_to(PKG)) for f in files
                 if SUPPORT_IMPORT.search(f.read_text(encoding="utf-8"))
                 and not _mcp_allowed(f.relative_to(PKG))]
    assert offenders == []
    assert SUPPORT_IMPORT.search((PKG / "server.py").read_text(encoding="utf-8"))
