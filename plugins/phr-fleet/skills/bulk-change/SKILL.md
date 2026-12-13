---
name: bulk-change
description: Onboard or change many PHR clients at once from a spreadsheet, or sync the release template to many or all clients. Use when the user has a sheet (.xlsx or .csv) of clients, asks for a batch, a bulk onboarding, a bulk change, "sync all clients", or wants to resume, fix or roll back a batch.
---

# phr-fleet bulk change

Plan, review and apply a batch of clients. Every target is PRODUCTION Azure DevOps. Planning changes nothing; only `apply` writes. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

## 1. Get the sheet

- If the user has a sheet, ask for its full path (`.xlsx` or `.csv`, at most 5 MB).
- If not, call `batch_sheet_template(path)` with a new full path ending in `.xlsx`. It writes a blank sheet and never overwrites a file. The user fills it in.
- Tabs: `Clients` (`client`, `action` = `onboard`, `change` or `members`, `sync`, `deployment_group`, `trigger_branch`, `secrets`, `members`, `allow_stage_removal`, `allow_sync_loss`, `notes`), `Variables`, `Approvals`, `VariableGroups`. A `.csv` carries only `Clients`.
- **Members.** The `members` column holds e-mail addresses separated by `;`. On an `onboard` row they are added to the new client's group as the last step (step 8 of 8). The `members` action adds people to an EXISTING client's group: only the `client` and `members` columns are read, and no other tab may name that client. A `change` row never takes members. A client is listed once per sheet, so changing a client's release and adding its members takes two sheets. People must already be users in the Azure DevOps organization; an address that is not is an error on its row (invite them with the appropriate access level first). Member steps (an `onboard` row's `members` and the `members` action) are applied only on the test client `PHR-ZZTEST` until the group members live check in the server README ("Group members") is done. A `members` row is refused until the client's `main` has an enabled, blocking branch policy (apply `policy_plan_apply` first). **The sheet never removes anyone.** Removal is the `client-members` skill, one client at a time.
- **Client values (ADR-0029).** An `onboard` row must give, on the `Variables` tab, the client's own `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port`; a new client never inherits the release template's (`client_name` defaults to the code). A batch never starts runs: after a batch onboarding, run the Onboarding release and the first CI build per client with the `client-runs` skill (`run_plan_initiate`, then `run_plan_ci`), one or two clients at a time.
- **Secret values never go in the sheet.** Secrets are names only, separated by `;`. They are created empty and set in Azure DevOps.

For a template sync with no sheet, use `release_plan_sync(clients)` for a list of clients, or `batch_plan_sync_all(first_batch_size)` for every client. A `first_batch_size` of 1 or 2 makes a small first batch to look at first. These make their batches directly: **skip the sheet steps (1 and 2)** and go to step 3 (Review) with each batch id.

## 2. Plan

Call `batch_plan_from_sheet(path)`. For a large sheet (for example 100 onboarding rows), planning in one call here can be slow: suggest the user plans it in their own terminal with `phr-fleet batch-plan <sheet>` (it changes nothing in Azure DevOps and prints the batch id), then review that batch here with `batch_show`. Any problem in any row refuses the whole sheet and saves nothing; every client that cannot be planned is listed with its sheet row. Explain each refused row by tab and row in plain words, tell the user what to fix, and plan again after they edit the sheet. Do not fix the sheet yourself.

## 3. Review

Call `batch_show(batch id)` and present it:
- the counts (new clients, existing clients, syncs, value updates, blocked clients);
- **clients marked BLOCKED first**: a step of their plan is blocked (for example an explicit Deny); say what blocks it and that it will fail until fixed;
- the grouped changes (for example "30 clients: sync adds stage `UAT`");
- **highlight** clients that set `allow_stage_removal` or `allow_sync_loss`, every warning, and any change that hits many clients at once (one variable on a large group);
- for one client's detail, call `plan_show` with its plan id.

A sync can drop things only the client has: stage secret variables (lost for good), release-level variable groups, stage gates, conditions and schedules. The first two are refused unless `allow_sync_loss` is set. Say so plainly.

Recommend a first run on one or two clients, for any new kind of change.

## 4. Approve and apply

Ask the user to type `"<batch id> <count>"`: the batch id, a space, and the number of clients it changes. **Never fill this in yourself.** Then call `apply` with that text as `confirm`, only after the user typed it and answered the permission prompt for `apply` themselves.

- Up to `PHR_MCP_BATCH_MAX` clients (default 20): `apply` runs here.
- More than `PHR_MCP_BATCH_MAX`: `apply` refuses and says where and how to run it. Tell the user, in plain words:
  - open their own terminal in the server folder the refusal names (`plugins/phr-fleet/server` inside the installed plugin);
  - set `ADO_ORG`, `ADO_PROJECT`, `PHR_RELEASE_TEMPLATE`, `PHR_REPO_TEMPLATE`, `PHR_FLEET_HOME` (if they set it) and `ADO_PAT` to **exactly** the plugin option values, or the batch is refused (server README, "Settings and environment variables" and "Applying a large batch from your terminal");
  - run `uv run --frozen phr-fleet apply <batch id>` and type `<batch id> <count>` at its prompt.

  Never add a confirmation option or the client count to that command, and **never run `phr-fleet apply` yourself.**
- A batch applies clients in parallel (`PHR_APPLY_WORKERS`). Each client stops at its first failed step; the other clients carry on.

## 5. After apply

- Explain each result: done, unchanged, failed (step and reason) or not run. Point to the result file.
- A failed or not-run client: the user fixes the cause (a 409 revision conflict means someone edited the pipeline: plan again), then applies the same batch id again with the same confirmation. Finished work comes back unchanged.
- If the plan itself must change, call `batch_plan_replace(batch id, client)`. It makes a NEW batch with that one client re-planned; approve the new batch.
- `batch_plan_replace` of an `onboard` client whose release definition now exists (an earlier apply created it) is refused: onboarding refuses an existing client. Finish that client with the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`, `group_plan_add_members`), each of which plans only what is missing.
- To undo, call `batch_plan_rollback(batch id)`. It restores release definitions only, from the oldest backup each apply wrote. It never deletes repos, groups, CI definitions or policies, and it never removes group members (a rolled-back onboarding keeps its members; removal is the `client-members` skill). It cannot restore secret values: set those again in Azure DevOps.
