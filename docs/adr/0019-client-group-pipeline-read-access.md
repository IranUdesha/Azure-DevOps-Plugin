# ADR-0019: Give client groups a fixed read-only standard on the project, CI and release

- **Status:** Accepted
- **Date:** 2026-12-06
- **Decision owner:** Senior DevOps Engineer
- **Adds to:** ADR-0018 (template-driven provisioning)

## Context

ADR-0018 copies the client's groups and repo permissions from the repo template (`PHR-ABC`). The live run on `PHR-ZZTEST` showed that a group member still cannot see the client's pipelines. The project, the CI pipeline and the release pipeline each need permissions that are not on the repo:

- **Project:** "View project-level information".
- **CI pipeline:** "View builds" and "View build pipeline".
- **Release pipeline:** "View release pipeline" and "View releases".

The DevOps Engineer wants these on every client, whatever `PHR-ABC` happens to have. The release pipeline is created last, so its permission can only be set after it.

## Decision

- **A fixed standard, not a copy.** Every client group gets Allow for the permissions above. A client group is each group made from a client-specific repo-template group (`PHR-ABC` → `PHR-ZZTEST`, `PHR-ABC Developers` → `PHR-ZZTEST Developers`).
  - It is a rule in code (`toolsets/security/access.py`, `STANDARD`). When Phase 4b adds `standards/`, it moves there.
- **New plan tool `access_plan_apply(client)`, run last.** The order is repo → groups → permissions → CI → policies → release → access. It has three steps:
  - `ensure_project_access`
  - `ensure_ci_access`
  - `ensure_release_access`

  Groups, the CI and the release are resolved by name when a step runs; a missing one makes the step pending. The tool also works for clients that already exist.
- **Only Allow bits are added.**
  - Each write is ACE Set with `merge: false`. It sends the group's current Allow bits plus the required ones, and the current Deny bits unchanged.
  - A required permission that is explicitly denied is never overridden. The step fails and names it.
  - An entry that already allows every required bit is unchanged.
- **Bit values come from Azure DevOps.**
  - They are read from Security Namespaces by action name: `GENERIC_READ`, `ViewBuilds`, `ViewBuildDefinition`, `ViewReleaseDefinition` and `ViewReleases`.
  - The plan stores them, and apply checks them again.
  - A missing name, or a value that changed, fails closed. So does a change in the list of client groups ("template changed: create a new plan").
- **Tokens.**
  - **Project:** `$PROJECT:vstfs:///Classification/TeamProject/{projectId}`.
  - **CI pipeline:** `{projectId}/{folder…}/{definitionId}`. The folder form for build definitions is not documented.
  - **Release pipeline:** `{projectId}/{folder…}/{definitionId}`, which is documented.
  - **Check against the templates.** Before planning, the tool compares the CI and release forms with the templates' own ACL tokens.
    - If the template's token has another form, the plan is refused.
    - If the template has no explicit entries, the plan carries a LIVE CHECK warning.
- **The same safety as other writes.**
  - The write guard applies (`PHR_WRITE_TARGETS`).
  - The templates are never written: a client CI or release that resolves to the template's definition is refused.
  - The ACL is read back up to 5 times, because Azure DevOps can show new entries late. If it still differs, the step says the write was accepted and asks for a re-plan.

## Alternatives considered

- **Copy the template group's entries from `PHR-ABC`'s project, CI and release (ADR-0018 style).** Rejected: the access would then depend on `PHR-ABC` being set up by hand first, and the DevOps Engineer wants a standard.
- **Add the steps to the group, CI and release plans.** Rejected for now:
  - `PHR-ZZTEST` already has its CI and release, so it would need new create plans just to get these steps.
  - The release create plan does not fit a release that already exists.
- **ACE Set with `merge: true`.** Rejected: how merge treats a Deny on the same bit is not documented. Sending the full value keeps the result predictable and checkable.

## Consequences

- One more plan tool (22 tools). The onboarding order gains a last step, and Phase 6 (`client_plan_onboard`) must compose it.
- Applying needs **Security (Manage)**, already listed for repo permissions. Planning reads Security Namespaces and ACLs, which may also need it, as `permissions_plan_apply` may.
- **LIVE CHECK on `PHR-ZZTEST`:**
  - the build token form for a definition in a folder
  - that a group member can see the CI and release after apply
  - the Security Namespaces action names
- The standard is read-only on purpose. Write access to pipelines stays a manual decision.
