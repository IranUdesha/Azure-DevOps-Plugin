# PHR-DEVOPS-PLUGINS

Private Claude Code plugin marketplace for PeoplesHR DevOps automation.

| Plugin | What it does |
| --- | --- |
| `phr-devops` | Creates and maintains PHR client repos, CI, branch policies, groups, permissions and classic release pipelines in Azure DevOps |

- Design and phased plan: [docs/PLAN.md](docs/PLAN.md)
- Architecture decisions: [docs/adr/](docs/adr/README.md)
- Diagrams (open in draw.io): [docs/diagrams/](docs/diagrams/)
- Working rules for Claude Code: [CLAUDE.md](CLAUDE.md)

## Author

Designed and built by **Iran Udesha**, Senior DevOps Engineer ([iran.u@hsenidbiz.com](mailto:iran.u@hsenidbiz.com)).

## Status

Phase 0 (foundations) in progress. Install instructions arrive with Phase 1.

## Develop

```powershell
cd plugins\phr-devops\server
uv run pytest
```
