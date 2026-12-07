# Phase 6 design: client plans and spreadsheet batches

- **Status:** Approved (2026-12-07)
- **Date:** 2026-12-07
- **Owner:** Senior DevOps Engineer
- **Replaces:** Phase 6 as written in `docs/PLAN.md`, by extending it. `client_plan_onboard` is still built; the batch layer is added on top.

## 1. Intent

**Today.** Every client change is several separate plan-and-approve rounds. A new client takes seven: repo, groups, permissions, CI, policies, release and access. A change to existing clients goes one client and one tool at a time.

**What the DevOps Engineer wants:**

1. **One spreadsheet.** It lists the clients for a round, new and existing, with their values.
2. **Checked before planning.** The plugin checks the whole sheet first and reports every problem by row.
3. **One review.** It plans everything in advance; the DevOps Engineer reviews the whole round once.
4. **One approval.** They approve once, with a list of the clients that will change.
5. **One apply,** which runs every client.

A round is 10, 20 or up to 100 clients.

**The changes to existing clients that matter most:**
- **New variable values,** which differ for each client and come from the sheet.
- **Structural changes,** such as a new stage or a new task on a stage. These are made once, in the release template (`PHR-ABC`), and spread to every client by a template-wide sync. Every client is meant to follow the template. A sync replacing a client's stage-level values is accepted.

## 2. Goals, non-goals, anti-goals

**Goals**
- `client_plan_onboard`: one plan that onboards one new client end to end, in the order repo → groups → permissions → CI → policies → release → access.
- `client_plan_change`: one plan that changes one existing client. It syncs the release with the template and/or sets the sheet's values. Before a sync, it lists what the client would lose, and refuses the irreversible losses unless they are allowed.
- A template-wide sync to every client, split into batches of up to 100, each approved on its own.
- A batch built from a spreadsheet (`.xlsx` or `.csv`). The batch holds one client plan per row, is approved once, and applied once, with clients running in parallel.
- The write rule changes. The `PHR_WRITE_TARGETS` allowlist is replaced by an approval of the listed clients. The templates are still never written.
- Batch rollback: restore the release definitions a batch changed, from the backups that batch made.
- Skills that walk a person through these: `client-onboard`, `client-change`, `bulk-change`, `client-inspect`.
- The parked Phase 6 entry criteria are fixed first (section 7).

**Non-goals (this phase)**
- Re-applying repo, CI, policy, group, permission or read-access stages to *existing* clients from the sheet. The single-client plan tools already do this; a batch doesn't. Possible later.
- Structural edits described in the sheet, such as "add task X to stage Y". Structure comes only from the template, through sync.
- Secret values. The sheet holds secret *names* only, as everywhere else.
- Deleting anything: repos, pipelines, groups or stages. A stage the template no longer has is removed only when the existing `allow_stage_removal` flag is set for that row.
- Phase 7 (pipeline route) and Phase 8 (template v2 migration).

**Anti-goals: these would make it a failure even if it works**
- **An approval that doesn't match what runs.** A client plan that changes after approval, or a client added silently.
- **One bad client blocks or corrupts the others.** It must not stop other clients, and it must not force re-planning the good ones.
- **The AI makes write decisions.** Checking the sheet and applying are deterministic code. Claude only explains, summarises and asks.
- **Any template is written,** or a secret value gets into a sheet, a plan, a log or the output.
- **A 100-client run that can't be resumed** after a failure or a closed session.

## 3. Constraints

- `CLAUDE.md` hard rules still hold, except rule 10, which this phase replaces (section 5).
  - Plan first; only `apply` writes, after the user types the confirmation.
  - Every write is an idempotent `ensure_*` step.
  - Back up before every release PUT; a 409 aborts that item.
  - No secrets anywhere; no top-level `bin/`.
  - Runtime data lives in `~/.phr-devops/`; `core/` stays free of MCP code.
  - Python with `uv` only, on Windows and Linux.
- **One write tool.** `apply` stays the only tool that changes Azure DevOps (hard rule 9). It accepts a batch id as well as a plan id.
- **Plans and batches are immutable** once saved (ADR-0015). They hold inputs, ids, revisions and hashes, never bodies or secrets.
- **Rate limits.** Azure DevOps throttles each user. The client already retries 429s with `Retry-After`. Parallelism must stay modest.
- **Duration.** A 100-client apply can take many minutes. An MCP tool call in Claude Code may not be allowed to run that long (the time limit is not known here).
- **Excel parsing** adds one pure-Python dependency, `openpyxl`, locked with `uv`.

## 4. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | One big plan: every step of every client in a single plan file | Simplest model. But one bad client means re-planning and re-approving the whole batch, and at 100 clients the file holds 1,000+ steps. | Rejected |
| B | A batch of client plans: one normal plan per client, plus a batch record that pins each plan's fingerprint; approve the batch once; apply runs client plans in parallel | One extra layer. In return, one client is fixed alone, each client plan is reviewable alone, and `client_plan_onboard` (already in PLAN.md) is the per-client unit. | **Chosen by the DevOps Engineer** |
| C | Claude orchestrates: a skill reads the sheet, calls today's tools per client, and a new `apply_many` applies them | Least code. But the checks would rest on Claude's judgment, nothing records what was approved, the CLI and pipeline can't run it, and long sessions are fragile. | Rejected |

**Fanning out to AI sub-agents for the apply** was also considered and rejected. The work is fixed API calls with no judgment left. Several agents writing to production would be actors you can't watch, it's unclear how one approval would pass to them, and they would compete for the rate limit. The parallelism lives in the apply code instead.

## 5. The write rule (new ADR-0020)

Replaces the allowlist decision in ADR-0015 and `CLAUDE.md` hard rule 10 ("test writes only against PHR-ZZTEST until Phase 8").

- **`PHR_WRITE_TARGETS` is removed** as a gate. Settings and the plugin option go. A value still set is ignored, with a one-line notice.
- **Templates stay blocked.** `PHR_RELEASE_TEMPLATE`, `PHR_REPO_TEMPLATE`, and any resource that resolves to a template's id, are never written: at plan time, at apply, and in every ensurer (ADR-0018 guard).
- **Every plan and batch lists the clients it changes.**
  - Each apply asks for `confirm` to be the id followed by the number of clients, e.g. `20261207-093000-a1b2c3 1` or `B20261207-093000-d4e5f6 42`.
  - The number must equal the number of distinct clients in the plan or batch with at least one step. It is fixed when the plan is made, so a resume uses the same confirmation. A plan that grew, or a wrong id, is refused before anything runs.
- The CLI's `--yes` becomes `--confirm "<id> <n>"`.
- **Batch size limit:** `PHR_BATCH_MAX`, default 100 clients. A larger sheet is refused; split it.
- **`CLAUDE.md`:** rule 10 is reworded to say the templates are never written, and every apply needs the typed id plus client count.
- **Recommended practice, documented, not enforced:** run a new kind of change on 1–2 clients first.

## 6. The design

### 6.1 Client plans (one client, the unit of everything)

**`client_plan_onboard(client, <release inputs>)`**, for a new client.
- It composes the existing builders into one plan, steps numbered in order:
  - `steps_repo_create`
  - `steps_group_create`
  - `steps_permissions_apply`
  - `steps_ci_create`
  - `steps_policy_apply`
  - the release create step
  - `steps_access_apply`
- Release inputs are those of `release_plan_create` today: `deployment_group` (required), `trigger_branch`, `variables`, `secrets` (names), `approvals`, `variable_groups`, `path`.
- Steps whose dependency an earlier step creates are pending at plan time and resolve by name at apply.
- Refused when the client already has a release definition: that is an existing client, so use `client_plan_change`.
  - A repo, groups, CI or policies that already exist are fine: their steps come back unchanged. This is how a half-onboarded client, or one whose repo was made by hand, is planned again (builder's call, from the review).

**`client_plan_change(client, sync=True, variables=…, secrets=…, approvals=…, deployment_group=…, trigger_branch=…, variable_groups=…, allow_stage_removal=False)`**, for an existing client.
- **One release step:** one PUT per client. It means "sync with the template, then set these values":
  - render the template sync, keeping the client's CI, trigger branch and secrets;
  - then set the values given;
  - back up first; a 409 aborts that client.
- **Why one step:** a separate sync then update would be two PUTs on the same definition, and the second would always see a new revision and refuse.
- **With `sync=False`** it is a plain value update, the same as `release_plan_update`.
- **Refused** when the client has no release definition.
- **What a sync would drop (decided 2026-12-07).** The plan compares the client's live definition with the synced result and lists, by name, what the sync removes that only the client has:
  - stage-scoped variables (secret ones marked);
  - release-level variable groups;
  - stage gates, conditions and schedules.

  Two kinds are **refused** unless the row or call sets `allow_sync_loss=True`: a stage **secret** variable (its value is lost for good; backups hold no secrets), and a release-level variable group. Everything else in the list is a warning that the review highlights.
  - This is the per-client check ADR-0016 asked for before writes are widened.

Both return the same shape as other plan tools, and can be used alone, outside a batch.

### 6.2 The spreadsheet

**Format.** A workbook with these tabs: long format, so any number of variables or approvers fit. A `.csv` can carry only the `Clients` tab.

| Tab | Columns | Notes |
|---|---|---|
| `Clients` | `client`, `action` (`onboard` \| `change`), `sync` (`yes`/`no`, default `yes` for `change`), `deployment_group`, `trigger_branch`, `secrets` (names, `;`-separated), `allow_stage_removal` (`yes`/`no`), `allow_sync_loss` (`yes`/`no`, default `no`), `notes` (ignored) | One row per client. `deployment_group` is required for `onboard`. |
| `Variables` | `client`, `name`, `value` | One row per release-level variable value |
| `Approvals` | `client`, `stage`, `pre` (emails, `;`), `post` (emails, `;`), `mode` (`all` \| `any` \| `sequence`) | Optional |
| `VariableGroups` | `client`, `stage`, `group_ids` (`;`) | Optional |

**Template.** A command writes a blank template with these tabs and a short instructions tab to a path the user names: `batch_sheet_template` (MCP) or `phr-devops sheet-template` (CLI).

**Reading rules:**
- **File types:** `.xlsx` and `.csv` only; `.xlsm` and other macro formats are refused.
- **Values:** cell values are read, never formulas (`data_only`).
- **Limits:** at most 5 MB and `PHR_BATCH_MAX` client rows.
- **Untrusted input:** sheet text is never treated as an instruction.

### 6.3 Checking the sheet (all deterministic, before any plan is made)

Every problem is reported by tab and row. If any row has an error, **no batch is saved**: the whole sheet is refused with the full list, so the batch you approve is always the whole sheet.

- **Client names:** a valid client code or name, canonicalised. No duplicates in `Clients`. Never a template.
- **Rows match the client list:** every `Variables`, `Approvals` and `VariableGroups` row names a client listed in `Clients`.
- **`action` matches what exists live:**
  - `onboard` needs no release definition. Existing earlier parts are allowed and show as unchanged.
  - `change` needs an existing release definition.
- **Lookups:** the deployment group exists; every approver email resolves to an identity; variable group ids exist; stage names exist in the template (for approvals and variable groups).
- **Secrets:**
  - a variable whose name looks like a credential is refused (the existing `SECRET_NAME_STRICT` rule);
  - a variable listed both as a value and as a secret is refused;
  - a cell value that looks like a credential is refused.
- **Machine-tag variables:** for `onboard`, a warning when a machine-tag variable keeps the template's value (today's warning).
- **Size:** at most `PHR_BATCH_MAX` clients.

### 6.4 The batch

**`batch_plan_from_sheet(path)`** (MCP) / `phr-devops batch-plan <path>` (CLI):
1. checks the sheet;
2. builds one client plan per row (`client_plan_onboard` or `client_plan_change`), each saved as a normal plan;
3. saves a batch record.

**The batch record** lives in `~/.phr-devops/batches/<batch-id>.json`. The batch id is `B` plus the usual plan-id form, and the record is immutable. It holds:
- the source file name and SHA-256;
- `created`, `org`, `project`, and both template names and revisions;
- per client: client name, `action`, plan id, the SHA-256 of that plan file, and a per-client summary;
- notes and warnings, with each warning saved against its client.

**`batch_show(batch_id)`** gives the review view:
- **Header:** counts of new clients, existing clients, syncs, value updates, rejected rows (always 0 for a saved batch).
- **Grouped summary:** e.g. "30 clients: sync adds stage `UAT`", "18 clients: `db_server_name` changes".
- **One line per client:** action, number of steps, warnings.
- **Detail:** one client's detail is the existing `plan_show` of its plan.
- **Size:** for 100 clients, the per-client lines and grouped changes are capped; the whole review is written to a file under `~/.phr-devops/batches/` for reading in full.

**`batch_plan_replace(batch_id, client)`** fixes one client:
- it re-plans that client from the same sheet row, which the batch record keeps (inputs only, no secrets);
- it saves a NEW batch with that one plan swapped, so the approval is always of a complete, unchanged record;
- clients already applied re-run as unchanged.

### 6.4a Template-wide sync to all clients (decided 2026-12-07)

- **Multi-client sync makes batches.** `release_plan_sync` with a client list produces a batch (one change plan per client, `sync` only), not one multi-client plan. The `all_clients` option moves to a new tool, `batch_plan_sync_all()`:
  - It lists every client release definition: every `PHR-*` release definition except the templates.
  - It splits them into batches of at most `PHR_BATCH_MAX`, in name order.
  - It returns every batch id. Each batch is reviewed and approved on its own, so the first batch is naturally the small, first-look one.
  - It can take `first_batch_size` (e.g. 2) for a canary batch at the front.
- **`all_clients=True` on `release_plan_sync` is removed.** A multi-client plan that runs clients one after another, outside the batch protections, no longer exists.
- **No "every client" shortcut in the sheet.** The sheet lists clients explicitly; "all clients" is only `batch_plan_sync_all`.
- Each client plan in these batches carries the "what a sync would drop" check (6.1). A refused client is reported, and its batch is not saved until it is fixed or flagged. The other batches are unaffected.

### 6.5 Apply

- **One write tool.** `apply(id, confirm)` takes a plan id or a batch id. `confirm` is `"<id> <client count>"` (section 5).
- **Before anything runs, for a batch:**
  1. the batch record loads;
  2. every plan file's SHA-256 matches the record;
  3. every plan's org, project and templates match the settings;
  4. no client is a template;
  5. the count matches.

  Any mismatch refuses the whole batch.
- **Parallel clients.** Up to `PHR_APPLY_WORKERS` clients at once, default 4.
  - Each worker has its own `AdoClient` and HTTP session.
  - Within a client, steps run in order and stop at the first failure.
  - Clients are independent: one failure never stops the others.
- **Audit.** Every step writes its audit line under a lock. A batch adds one line per client and one for the batch.
- **Result.** Per client: done / unchanged / failed (step, reason) / not run. Plus totals, and the path of a result file under `~/.phr-devops/batches/`.
- **Resume.** Apply the same batch id again, with the same confirmation. Finished steps are unchanged; failed and not-run clients continue.
- **One run at a time.** A lock file per batch stops two applies of the same batch running at once (builder's call).
- **MCP vs CLI.**
  - Over MCP, a batch of more than `PHR_MCP_BATCH_MAX` clients (default 20) is refused, pointing to `phr-devops apply <batch-id> --confirm "<id> <n>"` on the command line.
  - **Note (as built):** the refusal carries **no `--confirm`** and no client count. Per ADR-0020 and the controller ruling, nothing handed to the model fills in a confirmation: the user runs `uv run --frozen phr-devops apply <batch id>` in their own terminal (from the server folder, with the plugin options as environment variables) and types `<batch id> <count>` at the prompt.
  - The CLI prints progress per client as it runs.
  - Both run the same code.

### 6.6 Batch rollback

**`batch_plan_rollback(batch_id)`** builds a batch of rollback plans for the clients whose release definition the batch changed, from the backups that batch made.
- It is approved and applied like any batch.
- It also covers clients written by an earlier batch that `batch_plan_replace` superseded (builder's call).
- It cannot restore secret values: backups hold none. Secret values lost by a sync must be set again in Azure DevOps.
- It restores release definitions only. Repos, groups, CI and policies created by onboarding are not deleted (no-delete rule); it lists them so a person can decide.

### 6.7 Skills (Claude only explains, checks nothing itself)

Each skill starts by running `check_connection`, and stops and points to `/phr-devops:setup` if it fails.

- **`bulk-change`:**
  1. gets the sheet path, or offers the template;
  2. runs `batch_plan_from_sheet`;
  3. explains rejected rows in plain words;
  4. presents `batch_show`, highlighting risky items: stage removals, many clients changing one variable, warnings;
  5. asks the user to type the confirmation;
  6. for batches over the MCP limit, gives the CLI command.
- **`client-onboard`:** collects one client's release inputs in conversation, then `client_plan_onboard`, review, apply.
- **`client-change`:** one existing client, sync and/or values.
- **`client-inspect`:** read-only overview using `client_inspect`, `release_diff` and the show tools.

### 6.8 Decisions from the builder review (2026-12-07, DevOps Engineer)

- **Sync losses:** option (b). Refuse the irreversible losses (stage secret variables, release-level variable groups) unless `allow_sync_loss` is set; warn about the rest (6.1).
- **All clients:** batches of up to `PHR_BATCH_MAX`, each approved separately; `all_clients` leaves `release_plan_sync`; the sheet has no "every client" shortcut (6.4a).

## 7. Engine work that comes first (the parked Phase 6 entry criteria)

1. **Release create without the CI at plan time.** The release step stores its inputs and a hash of the rendered body with the CI artifact reference left out. It resolves the client CI by name at apply, re-renders, and compares. A missing CI at plan time makes the step pending.
2. **Plans carry warnings and step state.** The `Plan` gets warnings (per client) and each step's plan-time state, so `plan_show` and `batch_show` can show them.
3. **Uniform `steps_*`.** Every builder returns `(steps, info)` with warnings, errors and per-step state, decides by `check()`, and takes `first_id`. The composer renumbers.
4. **Graph eventual consistency.** A group created by step 2 may not show at once in Groups - List or Identities when step 3 runs. Dependency lookups inside apply retry briefly (shared `read_back`) before calling a step "dependency missing".
5. Groups and permissions re-plans keep returning their steps with state `unchanged`. Composition treats an all-unchanged client plan as "nothing to apply" for that client.

## 8. Settings

| Setting | Default | Notes |
|---|---|---|
| `PHR_WRITE_TARGETS` | removed | ignored with a notice when set |
| `PHR_BATCH_MAX` | 100 | most clients in one batch |
| `PHR_APPLY_WORKERS` | 4 | clients applied at once (1–8) |
| `PHR_MCP_BATCH_MAX` | 20 | larger batches apply from the CLI |

These are environment variables for the CLI. The plugin gets them as `userConfig` options with these defaults (ADR-0017 pattern). Leaving them out uses the defaults, so ADR-0014's "no code defaults" applies only to org, project and the templates.

## 9. Testing and live check

- **Unit tests** with fakes, as in Phase 5:
  - sheet parsing and every validation rule;
  - client plan composition;
  - the batch record and its fingerprint refusal;
  - confirm count;
  - parallel apply with one failing client;
  - resume;
  - replace;
  - batch rollback;
  - MCP size limit;
  - no secret values in batches or output;
  - templates refused everywhere.
- **Live check (DevOps Engineer)** with throwaway test clients, e.g. `PHR-ZZTEST` plus one or two more:
  1. onboard two in one batch;
  2. a change batch that syncs both after a small template change and sets a variable;
  3. resume after a forced failure;
  4. batch rollback.
- Then a first real round of 1–2 clients.

## 10. Delivery order (for the plan)

1. Section 7 engine work.
2. ADR-0020 and the write-rule change, including `CLAUDE.md` rule 10 and the removal of `PHR_WRITE_TARGETS`.
3. `client_plan_onboard`, then `client_plan_change` with the sync-loss check.
4. Sheet template, parser and checks.
5. Batch record, `batch_plan_from_sheet`, `batch_show`, `batch_plan_replace`; multi-client `release_plan_sync` producing batches and `batch_plan_sync_all` (removing `all_clients`).
6. Parallel `apply` for batches and the CLI; batch rollback.
7. Skills, docs (README, setup skill, PLAN.md, CLAUDE.md), version, live check.

## 11. Left to the builder

- Internal module layout: e.g. `toolsets/clients/` for client plans and `toolsets/batch/` for sheet and batch.
- The exact wording of messages.
- How warnings group into the summary lines.
- Thread versus process pool: threads are expected, since the work is network-bound.
- The result file format.
