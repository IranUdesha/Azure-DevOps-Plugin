---
name: client-change
description: Change one existing PHR client's release pipeline: sync it with the release template and/or set variables, secrets, approvals, deployment group, trigger branch or variable groups. Use when the user asks to update, change or sync one client.
---

# phr-fleet client change

Change ONE existing client in a single plan. For many clients, use the `bulk-change` skill. Every target is PRODUCTION Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

## 1. Collect the inputs

- The client (`RIL`, `ril` or `PHR-RIL`).
- Whether to sync with the release template (`sync`, on by default) and/or which values to set: variables, secret **names** only, approvals, deployment group, trigger branch, variable groups.
- Never accept or repeat a secret value.

Optionally run `client_inspect` and `release_diff` first to show what differs from the template.

## 2. Plan

Call `client_plan_change`. It makes one release step: sync, then set the values, with one backup and one write. It is refused when the client has no release definition: use the `client-onboard` skill. Change plans never add members and take no e-mails: to add or remove people in the client's group, use the `client-members` skill.

Explain what a sync replaces: the client's stage variables, release-level variable groups and other stage settings come from the release template. The plan lists what only the client has and the sync would drop:
- stage secret variables (lost for good) and release-level variable groups: **refused** unless `allow_sync_loss` is set. Set it only if the user understands the loss;
- non-secret stage variables removed or changed (names only, never values): warnings;
- stage pre- and post-deployment gates, conditions and schedules that differ from the template's: warnings;
- stages the template no longer has: removed only with `allow_stage_removal`. A removed stage's secret variables are lost with it: the plan warns, naming them.

## 3. Approve and apply

Ask the user to type `"<plan id> <n>"`: the plan id, a space, and the number of clients it changes. **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves. A backup of the definition is saved first; a 409 revision conflict means someone edited it, so plan again.

To undo, use `release_plan_rollback`, which restores a backup. It cannot restore secret values.
