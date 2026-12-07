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
- approvals per stage as `{pre, post, mode}`, and variable groups per stage, if wanted.

Run `client_inspect` first if the client may already exist.

## 2. Plan

Call `client_plan_onboard`. The order is repo, CI, release, groups, permissions, policies, access (ADR-0022): the groups are made once the pipelines exist. Parts the client already has come back `unchanged`, so a half-onboarded client plans only what is missing. It is refused when the client already has a release definition: use the `client-change` skill.

Explain the result: each step and its state, the warnings, and steps that are `pending` (they need an earlier step of the same plan; they resolve at apply). Groups are created empty and secret values are never copied.

## 3. Approve and apply

Ask the user to type `"<plan id> <n>"`: the plan id, a space, and the number of clients it changes. **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves. Run a new kind of change on one or two clients first.

Afterwards, call `client_inspect` to show the facts. To confirm nothing is left, re-plan with the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`) or `client_plan_change` with `sync=False`: each should come back unchanged. `client_plan_onboard` now refuses the client, because it has a release definition. Remind the user to set secret values in Azure DevOps and to add members to the new groups.
