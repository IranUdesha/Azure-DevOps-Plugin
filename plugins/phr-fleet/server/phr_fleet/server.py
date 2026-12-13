"""PHR-DEVOPS MCP server (stdio).

Started by the plugin's ``.mcp.json`` as ``uv run ... phr-fleet-mcp``. It starts
without ADO_PAT; tools that call Azure DevOps report the missing PAT themselves.
Nothing here may write to stdout (the MCP channel); logs go to stderr.
"""
from __future__ import annotations

import importlib
from typing import List

from mcp.server.mcpserver import MCPServer

from . import __version__
from .mcp_support import configure_logging

SERVER_NAME = "phr-fleet"

INSTRUCTIONS = (
    "Azure DevOps tools for the organization and project set in the plugin's options "
    "(run whoami to see them): "
    "client repos (PHR-<CODE>), CI pipelines, branch policies, security groups and "
    "classic release pipelines. Every target is PRODUCTION. The show, diff, inspect and "
    "*_plan_* tools change nothing: a plan tool only reads Azure DevOps and saves a plan. "
    "apply is the only tool that changes PRODUCTION: show the plan to the user first and "
    "call apply only after the user explicitly approves that plan id in the conversation, "
    "with confirm in the form \"<plan id> <n>\" (the plan id and the number of clients it "
    "changes). confirm must come from the user typing it in the conversation; never fill it "
    "in on your own. One exception (ADR-0029): an onboarding plan that ends with the Onboarding release "
    "and the first CI build is approved once; after its first apply, once run_status says that release "
    "passed, call apply again with the same plan id and no confirm (the server accepts that only for "
    "that plan, within 24 hours of the typed confirmation). "
    "apply also takes a batch id (B...), confirmed with \"<batch id> <count>\" (the "
    "batch id and the number of clients it changes); a batch of more than PHR_MCP_BATCH_MAX clients "
    "is refused here: relay the phr-fleet apply command it returns for the user to run in their own "
    "terminal, where they type the confirmation at the prompt. Never run phr-fleet apply yourself. "
    "Secrets are never accepted as values: give secret "
    "names only; their values are set in Azure DevOps. Clients may be named RIL, ril or PHR-RIL. "
    "The release template (PHR_RELEASE_TEMPLATE) and the repo template (PHR_REPO_TEMPLATE) "
    "are copied from and never written. "
    "Plan tools: release_plan_create, release_plan_sync, release_plan_update, "
    "release_plan_rollback, repo_plan_create, group_plan_create, permissions_plan_apply, "
    "ci_plan_create, policy_plan_apply and access_plan_apply. Every plan tool is safe: it only reads and saves a "
    "plan. release_plan_sync with a list of clients returns a batch. Batch tools, all safe (they only read and "
    "save): batch_sheet_template (writes a blank local .xlsx), batch_plan_from_sheet, batch_show, "
    "batch_plan_replace, batch_plan_sync_all (every client, one batch per chunk) and batch_plan_rollback. "
    "Show each batch to the user and ask them to type \"<batch id> <count>\". To onboard or change ONE client, prefer client_plan_onboard (a new client, everything in one plan) "
    "or client_plan_change (an existing client's release); both are safe plan tools. The step-by-step way: "
    "plan and apply in this order, one plan at a time: "
    "repo_plan_create -> group_plan_create -> permissions_plan_apply -> ci_plan_create -> "
    "policy_plan_apply -> release_plan_create -> access_plan_apply. The repo, CI pipeline, branch policies, groups "
    "and permissions are copied from the repo template; groups are created EMPTY (members are "
    "added only from e-mails the user gives, with group_plan_add_members as the last onboarding step "
    "(onboarding order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members); "
    "they are never copied), secret variable values are never copied (CI secret variables are "
    "created EMPTY), and repo files are copied as-is from the template's default branch. "
    "access_plan_apply gives the client groups a fixed read-only standard on the project, the "
    "client CI and the client release (ADR-0019): it only adds Allow bits and never overrides a Deny. "
    "A step marked pending needs something "
    "an earlier step or plan creates: apply that first (a step still pending at apply fails "
    "and writes nothing), then make the plan again if needed. "
    "Run tools: run_list, run_show, run_status and run_explain only read builds and releases; "
    "poll run_status every 30-60 seconds until its state is final, and use run_explain to see why a run "
    "failed (log_tail prints task log lines that may carry credentials: warn the user first). "
    "For a missing PAT, 401/403 or other connection problem, run check_connection and point "
    "the user to /phr-fleet:setup."
)


TOOLSET_MODULES: List[str] = [
    "phr_fleet.toolsets.core_tools.tools",
    "phr_fleet.toolsets.release.tools",
    "phr_fleet.toolsets.repos.tools",
    "phr_fleet.toolsets.pipelines.tools",
    "phr_fleet.toolsets.policies.tools",
    "phr_fleet.toolsets.security.tools",
    "phr_fleet.toolsets.onboarding.tools",
    "phr_fleet.toolsets.clients.tools",
    "phr_fleet.toolsets.batch.tools",
    "phr_fleet.toolsets.runs.tools",
]


def build_server() -> MCPServer:
    """Create the server and let every toolset register its tools."""
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS, version=__version__)
    for module_name in TOOLSET_MODULES:
        importlib.import_module(module_name).register(server)
    return server


def main() -> None:
    configure_logging()
    build_server().run()  # stdio transport


if __name__ == "__main__":
    main()
