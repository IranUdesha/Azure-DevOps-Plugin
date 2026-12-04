# ADR-0002: Run a Python MCP server locally with uv

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

The existing release tooling is Python. Developers use Windows and Linux. Installing extra runtimes on every machine should be avoided.

## Decision

Write the MCP server in Python and start it with `uv run --frozen --project ${CLAUDE_PLUGIN_ROOT}/server`. `uv` downloads the pinned Python version and the locked dependencies on first run. The server source ships inside the plugin.

## Alternatives considered

- Docker image: needs Docker Desktop (licensing, WSL2), registry logins and a running daemon.
- Node/TypeScript: a rewrite plus a second runtime.
- Compiled single executable (PyInstaller/Nuitka): per-OS builds, large binaries, antivirus false positives. Kept only as a fallback if `uv` is blocked.

## Consequences

- Developers install only `uv`.
- First run needs access to GitHub (Python) and PyPI (packages), or internal mirrors.
