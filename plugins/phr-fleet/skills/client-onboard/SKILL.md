---
name: client-onboard
description: Onboard one new PHR client in Azure DevOps (repo, CI, release pipeline, groups, permissions, branch policies, read access) in a single plan. Use when the user asks to onboard, add or create a client such as PHR-RIL.
---

# phr-fleet client onboarding

Onboard ONE new client in a single plan. For many clients, use the `bulk-change` skill. Every target is PRODUCTION Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

## 1. Collect the inputs

Ask for, in conversation:
- the client code or name (`RIL`, `ril` or `PHR-RIL`; never a template);
- the **deployment group** (required, name or id);
- the trigger branch, if it is not the template's;
- variables as name and value (non-secret values only; check the machine-tag variables such as `db_server_name`, or the pipeline would deploy to the template's servers);
- secrets as **names only**; they are created empty and set in Azure DevOps. Never accept or repeat a secret value;
- approvals per stage as `{pre, post, mode}`, and variable groups per stage, if wanted;
- **member e-mails** for the new client's group (optional, a list). They must already be users in the Azure DevOps organization: the plugin never invites anyone. If none are given, the group stays empty.

Run `client_inspect` first if the client may already exist.

## 2. Plan

Call `client_plan_onboard`. The order is repo, CI, release, groups, permissions, policies, access, members (ADR-0022, ADR-0023): the groups are made once the pipelines exist. Pass the e-mails as `members`; each becomes its own step. Members are step 8 of 8, added last so nobody has access before the branch policies are on `main`. With no `members`, there is no member step. Member steps are applied only on the test client `PHR-ZZTEST` until the group members live check in the server README ("Group members") is done. A member step is skipped if any earlier step failed, even with `continue_on_error`: apply the same plan again once the problem is fixed. Parts the client already has come back `unchanged`, so a client whose onboarding stopped before the release plans only what is missing. It is refused when the client already has a release definition: use the `client-change` skill (but see "If apply stops partway").

Explain the result: each step and its state, the warnings, and steps that are `pending` (they need an earlier step of the same plan; they resolve at apply). Groups are created empty and secret values are never copied; members come only from the e-mails the user gave, never from the template's group.

If the plan is refused because an e-mail is not a user in the Azure DevOps organization, nothing was saved: say which addresses, and tell the user to invite them with the appropriate access level first. They can plan again, or onboard now without those addresses and add the people later with the `client-members` skill.

## 3. Approve and apply

Ask the user to type `"<plan id> <n>"`: the plan id, a space, and the number of clients it changes. **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves. Run a new kind of change on one or two clients first.

Afterwards, call `client_inspect` to show the facts. To confirm nothing is left, re-plan with the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`, `group_plan_add_members`) or `client_plan_change` with `sync=False`: each should come back unchanged. `client_plan_onboard` now refuses the client, because it has a release definition. Remind the user to set secret values in Azure DevOps. If no members were given, the group is empty: add people with the `client-members` skill.

## If apply stops partway

Apply stops at the first failed step. Every step is idempotent, so finishing is safe.

- **Fix the cause** the failed step names, for example a missing PAT scope.
- **Apply the same plan id again**, with the same typed confirmation. Finished steps come back unchanged, and the rest run.
- **If the plan is out of date** ("template changed" or "client changed: create a new plan"):
  - If the client has **no release yet**, call `client_plan_onboard` again.
  - If the client **has its release** (the stop was at groups, permissions, policies, access or members), `client_plan_onboard` refuses it. Plan the rest with the per-area tools, in this order: `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply`, `access_plan_apply`, then `group_plan_add_members` if the client had members. Each is a plan of its own with its own typed confirmation.
