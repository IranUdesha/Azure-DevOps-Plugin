# ADR-0018: Provision clients from the live PHR-ABC template for now (Phase 4a)

- **Status:** Accepted
- **Date:** 2026-12-05
- **Decision owner:** Senior DevOps Engineer
- **Supersedes:** ADR-0016 in part (how the CLI applies the write guard)
- **Temporary exception to:** ADR-0012 and PLAN.md decision 12 (until `PHR-TEMPLATE` exists)

## Context

PLAN.md put the provisioning tools (Phase 5) after Phase 4: release template v2, a clean `PHR-TEMPLATE` repo and `standards/`. Phase 4 waits for the runtime-config proof of concept (Phase 3), so the provisioning tools would wait too. New clients are still created by hand meanwhile.

The release tools (Phase 2) already work from the live template: they read `PHR-ABC`, swap the template's code for the client's, plan, and re-read at apply time to refuse stale plans. The same approach works for the repo, the CI definition, branch policies, security groups and repo permissions, which `PHR-ABC` also has.

ADR-0012 and PLAN.md decision 12 say new repos are seeded from a clean `PHR-TEMPLATE`, so that nothing client-specific is copied from PHR-ABC. `PHR-TEMPLATE` does not exist yet.

## Decision

- **Phase 4 is split.**
  - **4a, template-driven provisioning:** the provisioning tools copy from a live template, `PHR-ABC` for now. 4a does not wait for Phase 3.
  - **4b, release template v2 and `PHR-TEMPLATE`:** as PLAN.md describes Phase 4. It follows Phase 3.
  - Phase 5 depends on 4a only.
- **Two template settings.**
  - The release template setting is renamed `PHR_RELEASE_TEMPLATE` / `phr_release_template`. It is still the release definition the release tools copy.
  - The new repo template setting is `PHR_REPO_TEMPLATE` / `phr_repo_template`. It drives the repo, CI, branch policies, groups and permissions.
  - Both are required, with no default in the code (ADR-0014). Both default to `PHR-ABC` in the plugin options (ADR-0017).
  - The old release variable is never read. When only the old one is set, the "missing variable" error says it was renamed.
  - When `PHR-TEMPLATE` exists, only `PHR_REPO_TEMPLATE` changes.
  - In code, output and plans the release template is always named as such: `Settings.release_template`, the `release_template` key in `whoami`, `release_diff` and `client_inspect` output, and the `release_template` and `release_template_revision` step params. Plans saved with the old `template` keys are refused with "create a new plan".
- **Temporary exception to decision 12.** While `PHR_REPO_TEMPLATE` is `PHR-ABC`, client content is copied from PHR-ABC. ADR-0012 stays the target state and is not superseded.
- **Repo content is copied as-is.**
  - The template's default branch is pushed into an empty client repo as one fresh initial commit, with no history.
  - Nothing is rewritten. The plan lists every file whose path or text mentions the template code, for the developer to review.
  - A repo that already has commits is left unchanged.
- **Groups are created empty.** Client-specific groups (template groups whose name contains the template code) are created with the client code, without members. Members are never copied or passed.
- **Template code substitution is shared.**
  - One helper renames `ABC` to `<CODE>`, and so `PHR-ABC` to `PHR-<CODE>`. It replaces whole tokens only: a letter or digit next to the code means another word (`ABCD` and `FABC` stay as they are).
  - Only the exact upper-case code is replaced.
  - Reports of what mentions the template ignore case.
- **Order of onboarding:** repo → groups → permissions → CI → policies → release.
  - CI comes before policies because the build-validation policy points at the client's CI definition.
  - This corrects PLAN.md, which listed policies before CI.
- **Ids are resolved by name at apply time.** A step that depends on a resource created by an earlier step stores that resource's name, not its id. Examples are the repo id, the CI definition id and group descriptors. Apply looks the id up by name when the step runs. Plans still hold no bodies and no secrets (ADR-0015), and stale checks hash the template-derived rendering without ids.
- **One write guard for every step kind.**
  - Every plan step names its client in `params.target`. It must equal the step's target.
  - The guard refuses:
    - a missing or invalid target;
    - a client not in `PHR_WRITE_TARGETS`;
    - the release template;
    - the repo template.
  - The MCP `apply` and the CLI `apply` both refuse the whole plan up front when any step is refused. This replaces the CLI wording in ADR-0016's "CLI write guard" bullet.
  - Every ensurer is guarded again right before it writes.
  - A plan saved before this change has no `params.target`, so it is refused with "create a new plan".
- **One registry for apply.** Every toolset lists its step kinds. Apply merges them into one registry. A kind registered twice is an error, and an unknown kind fails its step.

## Alternatives considered

- Wait for Phase 4 as planned: no provisioning tools until the Phase 3 proof of concept is done.
- Build `PHR-TEMPLATE` by hand now: it would drift from PHR-ABC, which is the template every release and CI definition is checked against today.
- Rewrite files that mention the template code: risky without review, because the code also appears in unrelated words and data. Listing them is safer.
- Copy group members: would give a new client's groups people from the template client.
- Store ids of created resources in the plan: they don't exist at plan time.

## Consequences

- New clients can be provisioned before Phase 3 ends. Their content comes from PHR-ABC, so the listed files must be reviewed after the repo is created.
- Switching to `PHR-TEMPLATE` later is a settings change (`PHR_REPO_TEMPLATE`), not a code change.
- CLI users must rename their release template variable to `PHR_RELEASE_TEMPLATE` and set `PHR_REPO_TEMPLATE`. Plugin users re-enter both options once.
- Plans saved by earlier versions cannot be applied and must be made again.
- ADR-0012, ADR-0015 and ADR-0016 stay accepted. Their files are not edited.
