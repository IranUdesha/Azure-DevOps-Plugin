# Pipeline runs: queue CI and releases, read run status and failures, verify onboarding (design)

- **Date:** 2026-12-09
- **Status:** Approved by the Senior DevOps Engineer (2026-12-09)
- **Size:** project
- **Later:** ADR-0028 (2026-12-12, plugin 0.12.0) lifted the test-phase scope of section 5.5 and replaced the database lock of decision 8 with a check against the client's own release variables. This design is kept as written.
- **ADRs to write:** ADR-0025 (runs are plan steps applied by `apply`; templates may be *run*, never *written*), ADR-0026 (test-phase run scope). Both amend CLAUDE.md hard rules 9 and 10.

## 1. Intent and why

Every tool in `phr-fleet` today works on *definitions* (repos, CI definitions, release definitions, groups, policies). Nothing reads or starts *runs*. The DevOps Engineer wants the plugin to:

1. **Queue a CI pipeline** for a client, and create a **release** when one is needed.
2. **Read releases** that already exist: their status, which stages failed and **why**.
3. **Redeploy a stage** of an existing release.
4. **Prove a newly onboarded client works end to end:** run the Onboarding release (DB users, DAB DB setup), then the client's CI, then check that the automatic release deployed every stage it should.

Today all of this is done by hand in the Azure DevOps UI, and a new client is only known to work after someone queues and watches its first release.

Facts this design rests on (facts file section 5; `PHR-Pipelines/src/ci/detect_changes.py`; `PHR-Pipelines/onboarding/README.md`):

- A CI run on `main` completes → the client's classic release is **created automatically** → stages run by **build-tag artifact filters** (`dab` → DAB stages, `customizations` → customization stages). Queuing CI on `main` is therefore a **production deployment**.
- `detect_changes.py` diffs against the last succeeded build's commit; a repo's **first** run diffs against the empty tree, so it tags **both** `dab` and `customizations`. A re-queue at the same commit falls back to `HEAD~1` (it redeploys the last commit's changes).
- The Onboarding release is a classic release with queue-time variables `client_code`, `db_server_name`, `db_name`, `site_name`, `email`, `rotate_password` (default `false`), `update_location` (default `false`), `run_dab` (default `true`). Stage 1 **DB User** is idempotent. Stage 2 **DAB** is **not**: it rotates the DAB user's password and overwrites `DAB_info`; `run_dab=false` skips its job (a job condition, so the stage itself still shows).
- The template `PHR-ABC` (repo, CI and release) is **not a production environment**: it may be run and re-run freely, including the Onboarding release for `client_code=abc`.

## 2. Goals, non-goals, anti-goals

**Goals**

- Read tools for any CI or release pipeline in the project: list runs, show a run with its stages, explain a failure, and give a pass/fail verdict.
- Plan tools that queue a CI run, create a release, redeploy one stage, and queue the Onboarding release. `apply` starts them after the user's typed approval.
- Onboarding gets two run steps after the existing eight: **9. the Onboarding release**, **10. client CI + watch the automatic release**.
- A **test-phase run scope**: until the run tools pass their live check, only the template's pipelines (and the Onboarding release for the template's code) can be run. Enforced in code.

**Non-goals**

- Approving or rejecting release approvals/gates. The plugin reports "waiting for approval"; a person approves in Azure DevOps.
- Cancelling or abandoning runs, deleting releases.
- Batch runs (many clients in one plan or sheet). One client per run plan.
- The `PHR-Onboarding` pipeline route (Phase 7) for runs. A later ADR can add it on top, as ADR-0011 does for other writes.
- Rotating passwords or moving databases through the Onboarding release (`rotate_password`, `update_location`). They stay manual.
- Editing any definition. Run tools never PUT or POST a definition.

**Anti-goals** (a failure even if it works)

- A run started without the user's typed approval of that specific plan.
- A second production deployment because a plan was applied twice or an apply was retried.
- The Onboarding release re-running DAB on a client whose DAB is already live (breaks that client's running DAB).
- Any non-template pipeline run during the test phase.
- Secrets from release logs (CI and release logs are known to print passwords, facts file G4) copied into the conversation, plan files or the audit log.
- A run reported as passed when a stage its tags selected did not succeed.

## 3. Decisions (made by the DevOps Engineer)

1. **Approach A:** runs are plans. Plan tools make a run plan; `apply` starts it after the user types `"<id> <n>"` (ADR-0020 format unchanged; `n` is 1). No second write path.
2. **Test-phase scope is a hard rule:** while the tools are developed and live-checked, they may run only the template's CI and release, plus the Onboarding release for the template's client code. Afterwards, any CI or CD pipeline in the project, each upon the DevOps Engineer's approval.
3. **Success rule:** read the CI build's tags; from the release definition, work out which stages those tags select; the run passes only when every selected stage `succeeded`. Stages the tags did not select are not counted.
4. **Onboarding smoke test:** after onboarding, queue the client's CI on `main`. The first run tags `dab` and `customizations`: customizations runs only the sample SQL in `customizations/db`; DAB runs the sample DAB DB scripts, deploys the DAB container with the sample `dab-config.json` and sets up the IIS proxy.
5. **The Onboarding release is queued during client onboarding** (before the smoke test) to create the DB users and the DAB DB setup.
6. **Onboarding re-run rule:**

   | Earlier Onboarding release for this `client_code` | Plugin queues |
   |---|---|
   | none | `run_dab=true` |
   | found, DAB **succeeded** | `run_dab=false` |
   | found, DAB failed / never ran | `run_dab=true`, flagged in the plan as needing the user's attention |

   `rotate_password` and `update_location` are always `false`.
7. **Template runs may repeat** freely (template is not production), with any `run_dab`. The Onboarding release runs on the **QA Upgrade** deployment group, so test-phase runs of it are safe.
8. **Test-phase DB lock:** during the test phase, `run_plan_initiate` for the template's code accepts `db_server_name` and `db_name` only if they equal the values the template already uses: the template release definition's `db_server_name` / `db_name` variables or, if absent there, the latest Onboarding release for that code. Anything else is refused at plan time, so a typo cannot create `abc_user` (a server-level `securityadmin`) on a production DB server. Lifted together with the run scope (ADR-0026).

Decisions proposed in the conversation and accepted:

- **(a) Two separate plans at onboarding.** `client_plan_onboard` stays the eight idempotent configuration steps. Step 9 and step 10 are their own run plans, each approved separately, so a failed smoke test never blocks re-applying the setup.
- **(b) Step 10 only after step 9 passed.** `run_plan_ci` for a client with no succeeded Onboarding release (both stages passed, or DB User passed and DAB skipped by `run_dab=false` after an earlier succeeded DAB) refuses at plan time, unless the client is not new (see 5.3).
- **(c) The test-phase scope is lifted by code, not a setting:** a later plugin version removes the check, recorded in ADR-0026's follow-up. No option or environment variable can widen it.
- **(d) Long runs are polled, not waited on:** `run_status` returns at once; the skill calls it again until the run is finished. No background process.
- **(e) DAB skipped by `run_dab=false` counts as a pass**, not a failure (README line 360 check is on the live-check list).

## 4. Approaches considered

| | Approach | Trade-off | Picked |
|---|---|---|---|
| A | Runs are plan steps; `apply` starts them | One write path: guard, audit, typed confirm, PAT checks shared. Runs are not natural `ensure_*` steps, so `apply` gets a run step kind and an ADR. | **Yes** |
| B | A separate `run_queue` tool with its own confirm | Simpler, but a second write path: breaks rule 9, duplicates the guard and audit. | No |
| C | Hand runs to the `PHR-Onboarding` pipeline (Phase 7) | Audited service principal, but Phase 7 is not built. Can be added later on top of A. | Later |

## 5. Design

### 5.1 Tools

New toolset `toolsets/runs/` (`service.py`, `plans.py`, `tools.py`, plus `verdict.py` for the success rule and `logs.py` for failure text). `core/` gets only REST helpers that MCP and CLI share (no MCP code, rule 8).

**Read tools** (`READ_ONLY` annotation; Build (Read) and Release (Read) scopes only):

| Tool | Does |
|---|---|
| `run_list(client \| definition, kind="ci"\|"release", top=10, status=None)` | Recent builds of the client's CI definition, or recent releases of its release definition (or of a named definition such as `Onboarding`), newest first: id, name, status/result, branch/commit (CI), tags (CI), created, requested by. |
| `run_show(build_id \| release_id)` | One run. For a build: status, result, tags, commit, timeline summary, and the releases created from it. For a release: every stage with status, attempt number, start/finish, pending approvals; the CI build it came from and its tags; the **expected stages** and the **verdict** (5.4). |
| `run_status(build_id \| release_id)` | The short form of `run_show` for polling: state (`queued`, `running`, `waiting_for_approval`, `succeeded`, `failed`, `partially_succeeded`, `canceled`), verdict once finished, and for a build the id of the release it triggered once that exists. |
| `run_explain(build_id \| release_id, stage=None, log_tail=False)` | Why it failed: for every failed stage/job/task, the task name, its error and warning **issues** (the messages Azure DevOps records), and the step that failed first. `log_tail=True` adds the last 50 lines of each failed task's log, scrubbed (5.6). |

**Plan tools** (produce a saved plan; change nothing):

| Tool | Step kind | Does at apply |
|---|---|---|
| `run_plan_ci(client, branch="main")` | `run_ci` | Queues the client's CI definition on `branch`. Plan text says plainly: on `main` this will create a release and deploy to the client's servers. |
| `run_plan_release(client, build_id=None)` | `run_release` | Creates a release of the client's release definition from `build_id` (default: the latest succeeded `main` build). For when the automatic release did not happen. |
| `run_plan_redeploy(client, release_id, stage)` | `run_redeploy` | Redeploys one stage of an existing release. Plan text warns that a redeploy reuses the variables copied when the release was created (README section 2). |
| `run_plan_initiate(client, db_server_name, db_name, site_name, email)` | `run_initiate` | Creates an Onboarding release with the queue-time variables; `run_dab` per decision 6. Values validated like the Onboarding release's Job 1 (lowercase, allowed characters) at plan time. |

All four: one step, target = the client (`PHR-<CODE>`, or the template), confirm `"<id> 1"`.

**Changed tools:** `apply` accepts run plans (5.2). `client_inspect` gains a short "last runs" line (latest CI build, latest release, latest Onboarding release for the client). The CLI `apply` handles run plans through the same core.

### 5.2 Run steps inside `apply`

- Run kinds are registered by `toolsets/runs/plans.py` like every other toolset (`TOOLSET_PLANS`), but wrapped with a **run guard** instead of the write guard (5.5). `GuardedEnsurer` picks the guard by kind; a run kind can never reach `guard_target` (which would refuse the template), and a non-run kind can never use the run guard. Fail closed: a kind in both sets raises when the registry is built.
- **`check` = "has this step already started its run?"** If yes: `unchanged`, with the run id. If no: `apply` starts it and returns the run id and its web link.
- **No duplicate runs.** POSTs are never retried (`core.ado._req` already). Each step's run is recorded under `~/.phr-fleet/runs/<plan id>-<step id>.json` (run id, kind, definition, created) right after the POST returns. Releases also carry the plan and step id in their `description`. `check` reads the record first, then (for releases) searches by description. If the POST outcome is unknown (timeout/connection drop), the step fails with "outcome unknown: look at `run_list` before re-applying", and a re-apply refuses until a record exists or the user makes a new plan. The exact build-side marker (record only, or record plus a build tag added after queue) is left to the builder; the requirement is: applying a plan twice never starts two runs.
- **Stale check at apply:** the definition's id and revision captured at plan time must match (a changed definition means re-plan); for `run_release` the build must still exist and have succeeded; for `run_redeploy` the release and stage must exist and the stage must not be in progress; for `run_initiate` the re-run rule (decision 6) is evaluated again and must give the same `run_dab` as the plan.
- Apply returns at once with the run id; it does **not** wait for the run.

### 5.3 Onboarding flow (skill `client-onboard`)

1. Steps 1–8 unchanged (`client_plan_onboard` → typed approval → `apply`).
2. **Step 9:** `run_plan_initiate` → typed approval → `apply` → poll `run_status` until finished. Passed = DB User `succeeded` and DAB `succeeded` (or its job skipped because `run_dab=false` after an earlier succeeded DAB). On failure: `run_explain`, stop.
3. **Step 10:** `run_plan_ci(client)` → typed approval → `apply` → poll the build; when it finishes, `run_status` gives the automatic release → poll that release → verdict (5.4). On failure: `run_explain`.
4. `run_plan_ci` refuses at plan time when the client has no passed Onboarding release **and** no earlier succeeded CI build (an existing, already-running client does not need Onboarding release history to be queued).
5. The skill also offers steps 9–10 on their own, for a client whose onboarding stopped after step 8.

Prerequisites the skill checks and names before step 9 (README section 5): the deployment group has an agent tagged with `db_server_name` (Deployment Group read), the client's release definition exists. The `srv-<db_server_name>` App Configuration entries and the database itself cannot be checked by the plugin (no App Configuration access, ADR pinned item); the skill asks the user to confirm them.

### 5.4 Success rule (verdict)

1. Read the build's tags (`dab`, `customizations`).
2. Read the release definition **as it was for this release** (the release carries the definition snapshot): for each stage, its trigger conditions: artifact conditions (build tag filters on the CI artifact) and stage-after-stage conditions.
3. A stage is **expected** when its conditions are satisfied by the tags and by its predecessor stages being expected. Stages with no automatic trigger (manual only) are not expected.
4. Verdict:
   - `passed`: every expected stage `succeeded`.
   - `failed`: any expected stage `rejected`, `canceled`, `partiallySucceeded` or failed.
   - `waiting_for_approval`: an expected stage waits on an approval or gate.
   - `running`: otherwise unfinished.
   - Stages that are not expected are listed for information, never counted.
5. For the Onboarding release (no CI artifact tags): both stages are expected; DAB passes when it `succeeded`, or when `run_dab=false` and its job was skipped (decision (e)).
6. The expected-stage logic lives in one module (`verdict.py`) because template v2's loader stage (ADR-0009) changes how stages are selected (job conditions on `run_dab`/`run_customizations`, every stage runs); v2 replaces that one function.

### 5.5 Run guard and test-phase scope

- `guard_run(step, settings)` replaces the write guard for run kinds. It checks: the plan's org/project match the settings; the target is a canonical client name; the definition the step names is the one that belongs to that target (the client's CI definition resolved from repo `PHR-<CODE>`, the client's release definition `PHR-<CODE>`, or the Onboarding definition with `client_code` = the target's code, lowercase).
- **Test phase (ADR-0026):** a module constant `RUN_SCOPE = "template"`. The guard then also requires: the target equals `PHR_RELEASE_TEMPLATE` / `PHR_REPO_TEMPLATE`, so only the template's CI, the template's release and the Onboarding release with `client_code` = the template's code (`abc`) can run. Every other target is refused with "run tools are in their test phase: only the template's pipelines may run". The plan tools refuse the same way at plan time, so no plan for another client is even saved. Lifting it is a code change in a later version (`RUN_SCOPE = "project"`), with its own ADR.
- **Templates may be run, never written:** run kinds may target the template (in both phases). Definition writes keep `guard_target` and `guard_not_template` unchanged.
- New setting `PHR_INITIATE_RELEASE` (plugin option `phr_initiate_release`, default `Onboarding`), the name of the Onboarding release definition. Read-only for the plugin; never written.

### 5.6 Secrets in failure text

- `run_explain` returns **issues** (error/warning messages) by default; raw log lines only with `log_tail=True`.
- Every line from Azure DevOps goes through `core.redact` (existing scrubbing) and is capped. Lines matching password/key patterns are masked; variable names that are secret in the release (`isSecret`) have their values masked if they appear.
- Log text never goes into plan files or the audit log; the audit records run ids and statuses only.
- The skill warns, when `log_tail=True` is used, that release logs are known to print credentials (facts file G4) and that masking is best-effort.

### 5.7 Permissions

| Need | Scope | Who |
|---|---|---|
| Read tools | Build (Read), Release (Read): already in the developer PAT | everyone |
| Agent-tag check (5.3) | Deployment Group (Read & manage): already in the developer PAT | everyone |
| `apply` of `run_ci` | Build (Read & execute) | admin PAT (DevOps Engineer) |
| `apply` of `run_release`, `run_redeploy`, `run_initiate` | Release (Read, write & execute) | admin PAT |

No new scope beyond what the admin PAT already lists. `check_connection` gains a probe line for runs (read only). A 403 at apply names the scope.

### 5.8 Details settled during review (Claude's calls, for the DevOps Engineer to check)

- **Build → release link:** the automatic release is the release of the client's release definition whose primary artifact version is the build id. After the build succeeds, `run_status` reports `waiting_for_release` for up to 10 minutes; no release by then is a **failure** ("no release was created: check the CD trigger"). A build that failed or was canceled never expects a release.
- **Unrecognised stage conditions fail closed:** a stage whose triggers the verdict module cannot read (schedule, multiple artifact sources, wildcard or exclude tag filters, anything unknown) makes the verdict `unknown`, naming the stage and the condition; never `passed`. The first live check exports the real `PHR-ABC` definition and the unit tests use a scrubbed copy of its stage conditions.
- **Duplicate guard for builds:** the local run record, plus a build tag `phr-fleet-<plan id>` added right after the queue call (an extra tag does not affect artifact tag filters, which only require their own tags). `check` searches recent builds of that definition for the tag when the local record is missing. Plans are local files, so a second person cannot apply the same plan; a new plan is meant to start a new run.
- **Redeploy:** allowed for a stage in `succeeded`, `partiallySucceeded`, `rejected` or `canceled`. Refused for `inProgress`/`queued` (already running) and `notStarted` (never deployed: use the release's own flow). Approvals and gates on the stage apply as configured; the plugin does not bypass them.
- **Onboarding release history:** list every release of the Onboarding definition (they are few: about one per client) and read each release's `client_code` variable, newest first; cache per apply. A release whose DAB job was skipped is judged by the stage and job statuses Azure DevOps reports; if live check 6 shows such a release marked failed, the fix is the job condition in the Onboarding release (PHR-Pipelines), not a special case in the plugin.
- **Template code** for the Onboarding test-phase rule comes from `PHR_RELEASE_TEMPLATE` only (`PHR-ABC` → `abc`).
- **`run_plan_ci` refusal 4** counts succeeded builds on `main` only.
- **`run_dab=true` re-run on a live client** is unit-tested with mocks; the live check exercises only `abc`.

## 6. Constraints

- All CLAUDE.md hard rules apply. Changed by this design (through the ADRs): rule 9 ("only `apply` changes Azure DevOps" stays true; run plans are plans) and rule 10 ("templates are never written" stays; templates may be *run*).
- Python with `uv` only; Windows and Linux.
- Runtime data (run records) in `~/.phr-fleet/runs/`.
- Tool naming `<toolset>_<verb>`: `run_list`, `run_show`, `run_status`, `run_explain`, `run_plan_*`.
- Docs name roles by job title.
- Tests with mocked REST only; fixtures hold no real secrets or real log content.

## 7. Live check (test phase, on the template only)

1. `run_list` / `run_show` / `run_explain` on existing `PHR-ABC` builds and releases, including a failed one.
2. `run_plan_ci(PHR-ABC)` → apply → automatic release appears → verdict matches what the UI shows; a commit touching only `customizations/` shows the DAB stages as not expected.
3. Apply the same CI plan again → `unchanged`, no second build.
4. `run_plan_redeploy` of one stage → stage re-runs.
5. `run_plan_release` from an older succeeded build.
6. `run_plan_initiate` for `abc`: first with no history (`run_dab=true`), then again (`run_dab=false`); confirm the release is not marked failed when DAB's job is skipped (README line 360).
7. Any plan tool for another client is refused at plan time; a hand-edited plan file targeting another client is refused by the run guard at apply.
8. `run_explain(log_tail=True)` on a DAB stage: no credential appears unmasked.

When all eight hold, ADR-0026's follow-up lifts the scope.

## 8. How it is built (decided by the DevOps Engineer)

Built in Claude Code with multi-agent development, agents running in parallel where tasks don't touch the same files:

| Role | Model |
|---|---|
| Main session: coordination, plan tracking, hand-off | Opus |
| **Critical tasks:** run guard and test-phase scope incl. the DB lock (5.5, decision 8); run steps in `apply`, duplicate guard and stale checks (5.2, 5.8); verdict module (5.4); secret scrubbing of failure text (5.6); Onboarding re-run rule (decision 6) | **Opus** implements |
| **Less critical / simple tasks:** REST read helpers, `run_list` / `run_show` / `run_status` / `run_explain` wiring, plan tool wrappers, CLI wiring, `client_inspect` line, `check_connection` probe, skill text, README, ADR drafts, plain unit tests | **Sonnet** implements |
| Review of **every** task (spec compliance and code quality) and the final whole-branch review | **Opus** |

Parallel agents edit disjoint files, each in its own git worktree; shared files (`toolsets/registry.py`, `core/guard.py`, `core/settings.py`, `plugin.json`) are owned by one task at a time. The plan marks which tasks may run in parallel.

## 9. Left to the builder

- The exact Azure DevOps REST calls (builds queue, releases create, environment PATCH for redeploy, timeline and log endpoints) and api-versions; follow the existing `core/ado.py` patterns.
- The build-side duplicate marker (5.2) within the stated requirement.
- How `run_show` shapes its output and how much timeline detail it carries.
- Poll interval guidance in the skill (suggest 30–60 s; releases take minutes).
- Splitting the work into tasks and the order of the ADRs, tests and skill changes.
