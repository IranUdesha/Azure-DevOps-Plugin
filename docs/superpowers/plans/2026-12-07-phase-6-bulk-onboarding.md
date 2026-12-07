# Phase 6: Client Plans and Spreadsheet Batches Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Onboard new clients and change existing ones from one spreadsheet: one batch of per-client plans, one approval (id + client count), and one parallel apply that can be resumed and rolled back.

**Architecture:**
- Each toolset gets a uniform `collect_*` builder that returns a `StepSet`.
- `toolsets/clients/` composes the builders into one plan per client:
  - onboard: repo → groups → permissions → CI → policies → release → access;
  - change: one release step, sync and/or values.
- `toolsets/batch/` does the rest:
  - reads and checks the sheet;
  - saves one client plan per row plus an immutable batch record that pins each plan file's SHA-256;
  - applies the client plans in a thread pool, one `AdoClient` per worker.
- The `PHR_WRITE_TARGETS` allowlist is replaced by the typed confirmation `"<id> <client count>"`; templates stay unwritable.

**Tech Stack:**
- Python 3.12 with `uv`.
- `requests` for Azure DevOps.
- The `mcp` SDK (`MCPServer`).
- `openpyxl`, new.
- pytest.
- Azure DevOps REST 7.1.

**Spec:** `docs/superpowers/specs/2026-12-07-phase-6-bulk-onboarding-design.md` (approved 2026-12-07). Section references below (§) point there.

## Global Constraints

**Paths and commands**
- Repo root: `D:/OneDrive - hSenid Business Solutions PLC/DevOps Projects/PHR DevOps Plugins`.
- Branch: `phase-6-bulk-onboarding`.
- Python package: `plugins/phr-devops/server/phr_devops`; tests in `plugins/phr-devops/server/tests`.
- Test command, from `plugins/phr-devops/server`:
  ```
  UV_LINK_MODE=copy uv run --frozen --no-sync pytest <tests> -p no:cacheprovider -q --basetemp "C:/Users/iran.u.HBIZ/.claude/jobs/fcfff726/tmp/pt-<name>"
  ```
  - `--no-sync` is needed because a running MCP server locks `.venv`.
  - The full suite must pass at the end of every task.
- Before every commit that touches plugin files, run `claude plugin validate .` from the repo root.

**Hard rules (CLAUDE.md)**
- Plan first; only `apply` writes.
- Every write is an idempotent `ensure_*` step.
- Back up before every release PUT; a 409 aborts that client, never forced.
- No secrets in code, tests, plans, batch records, logs or output; secret values are never accepted.
- Python with `uv` only, on Windows and Linux (`pathlib`); no top-level `bin/`.
- Runtime data lives under `~/.phr-devops/`. Batches go in `~/.phr-devops/batches/`.
- `core/` holds no MCP code.

**Fixed values from the spec**

| Item | Value |
|---|---|
| Confirm format | `"<id> <n>"`, where n = the number of distinct clients with at least one step, fixed at plan time |
| Batch id | `B` + plan-id form, e.g. `B20261207-093000-d4e5f6` |
| `PHR_BATCH_MAX` | default 100 |
| `PHR_APPLY_WORKERS` | default 4, allowed 1–8 |
| `PHR_MCP_BATCH_MAX` | default 20 |
| `PHR_WRITE_TARGETS` | removed; ignored with a one-line notice |
| Sheet files | `.xlsx` and `.csv` only, at most 5 MB, values read with `data_only=True` |
| Sheet tabs | `Clients` (`client`, `action` = `onboard`\|`change`, `sync`, `deployment_group`, `trigger_branch`, `secrets` `;`-separated, `allow_stage_removal`, `allow_sync_loss`, `notes`), `Variables` (`client`, `name`, `value`), `Approvals` (`client`, `stage`, `pre`, `post`, `mode`), `VariableGroups` (`client`, `stage`, `group_ids`) |
| Sync losses refused unless `allow_sync_loss` | stage **secret** variables, release-level variable groups |
| Sync losses that only warn | non-secret stage variables, stage gates, conditions, schedules |

**Other rules**
- Tool naming: `<toolset>_<verb>`. Plan tools are `READ_ONLY`; `apply` is the only `WRITE` tool.
- Docs name roles, not people; the only exception is the creator credit.
- No new ADR may rewrite an accepted one. ADR-0020 supersedes ADR-0015 in part and replaces CLAUDE.md hard rule 10.

## Review Focus

These are input classes the spec implies but doesn't spell out. Each has a test in the task that owns it.

1. **Excel cell types** (Task 6). A number cell (deployment group `12` read as `12.0`), a boolean, a date, cells with spaces, and empty trailing rows. Expected:
   - integers become `"12"`;
   - `yes/no/true/false/1/0` are read as booleans;
   - text is stripped;
   - blank rows are ignored;
   - headers match regardless of case and spaces.
2. **The same client written different ways in one sheet** (Task 6): `ril`, ` PHR-RIL `, `Phr-Ril`. Expected: canonicalised, then reported as a duplicate with both row numbers.
3. **CSV saved by Excel** (Task 6): "CSV UTF-8" has a BOM, and some locales use `;` as the delimiter. Expected: the BOM is ignored. A `;`-delimited file is refused with "use comma-separated CSV or .xlsx", never read as one column.
4. **A killed apply leaves a lock** (Task 8). Expected: a lock older than 6 hours, or whose PID is not running, is reported and replaced. A live lock refuses with "batch is already being applied".
5. **One client in two approved batches** (Task 8). Expected: the second batch's plan for that client fails stale ("create a new plan") on that client only, and the other clients in the batch still apply.

---

## File Structure

| File | Responsibility |
|---|---|
| `phr_devops/core/plans.py` (modify) | `Plan.warnings`/`Plan.states`; `StepSet`; `compose`; `affected_clients`; apply-time pending re-check; audit lock |
| `phr_devops/core/settings.py` (modify) | remove `write_targets`; add `batch_max`, `apply_workers`, `mcp_batch_max`, `batches_dir`, `notices` |
| `phr_devops/core/guard.py` (modify) | template-only guard; `expected_confirm`, `check_confirm` |
| `phr_devops/toolsets/*/plans.py`, `security/access.py` (modify) | `collect_*` builders returning `StepSet` |
| `phr_devops/toolsets/release/plans.py` (modify) | create without the CI at plan time; `collect_release_create`, `collect_release_change`; multi-client sync makes a batch |
| `phr_devops/toolsets/release/losses.py` (create) | `sync_losses` |
| `phr_devops/toolsets/clients/plans.py`, `tools.py` (create) | `client_plan_onboard`, `client_plan_change` |
| `phr_devops/toolsets/batch/sheet.py` (create) | read, check and template the spreadsheet |
| `phr_devops/toolsets/batch/batches.py` (create) | `Batch`, `BatchStore`, plan-from-sheet, show, replace, sync-all, rollback |
| `phr_devops/toolsets/batch/apply.py` (create) | parallel apply, lock, result file |
| `phr_devops/toolsets/batch/tools.py` (create) | MCP batch tools |
| `phr_devops/toolsets/core_tools/tools.py`, `cli.py`, `mcp_support.py`, `server.py` (modify) | apply takes a batch id; confirm; CLI commands; instructions |
| `plugins/phr-devops/.mcp.json`, `.claude-plugin/plugin.json` (modify) | drop `PHR_WRITE_TARGETS`; add the three batch options |
| `plugins/phr-devops/skills/{bulk-change,client-onboard,client-change,client-inspect}/SKILL.md` (create) | skills |
| `docs/adr/0020-approved-client-list-replaces-write-targets.md` (create), `docs/adr/README.md`, `CLAUDE.md`, `docs/PLAN.md`, `server/README.md`, `skills/setup/SKILL.md` (modify) | docs |

---

### Task 1: Plan metadata, StepSet, composition, pending re-check at apply

**Files:**
- Modify: `phr_devops/core/plans.py`
- Test: `tests/test_plans.py`

**Interfaces:**
- Produces:
  - `Plan.warnings: Dict[str, List[str]]` (client → warnings) and `Plan.states: Dict[str, str]` (step id → plan-time state). Both default to empty. `to_dict` writes them only when non-empty; `from_dict` accepts their absence.
  - `@dataclass StepSet(steps: List[Step], warnings: List[str] = [], states: Dict[str, str] = {}, unchanged: List[str] = [])`.
  - `compose(title: str, client: str, parts: Sequence[StepSet], *, route: str = "local", route_reason: str = "pipeline route arrives in Phase 7") -> Plan`:
    - renumbers steps `"1".."n"` in order;
    - remaps `states` keys to the new ids;
    - `warnings = {client: all part warnings}` when any exist.
  - `affected_clients(plan: Plan) -> List[str]`: sorted distinct `step.target`.
  - In `_run_step`, when `apply=True` and `check()` returns pending, re-check with `core.ado.read_back(lambda: ensurer.check(step, ado), lambda v: not _is_pending(v))` before failing with "dependency missing" (spec §7.4).
  - `AUDIT_LOCK: threading.Lock`, held around each audit line write.

- [ ] **Step 1: Write the failing tests**

```python
def test_plan_round_trips_warnings_and_states(tmp_path):
    p = new_plan("t", [Step("1", "k", "PHR-ZZTEST", "s", "perm", {})])
    p.warnings = {"PHR-ZZTEST": ["w1"]}; p.states = {"1": "would_change"}
    PlanStore(tmp_path).save(p)
    q = PlanStore(tmp_path).load(p.id)
    assert q.warnings == {"PHR-ZZTEST": ["w1"]} and q.states == {"1": "would_change"}

def test_old_plan_file_without_metadata_loads(tmp_path): ...   # from_dict on a dict with no warnings/states -> {} and {}

def test_compose_renumbers_and_remaps_states():
    a = StepSet([Step("1", "k", "PHR-X", "a", "p", {}), Step("2", "k", "PHR-X", "b", "p", {})], ["wa"], {"2": "pending: needs repo PHR-X"})
    b = StepSet([Step("1", "k", "PHR-X", "c", "p", {})], [], {"1": "would_change"})
    plan = compose("Onboard PHR-X", "PHR-X", [a, b])
    assert [s.id for s in plan.steps] == ["1", "2", "3"] and [s.summary for s in plan.steps] == ["a", "b", "c"]
    assert plan.states == {"2": "pending: needs repo PHR-X", "3": "would_change"}
    assert plan.warnings == {"PHR-X": ["wa"]}

def test_affected_clients_counts_distinct_targets(): ...   # steps for PHR-B, PHR-A, PHR-A -> ["PHR-A", "PHR-B"]

def test_apply_rechecks_pending_before_failing(tmp_path, monkeypatch):
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)
    calls = iter([Pending("needs group X"), Pending("needs group X"), False])
    # ensurer.check returns from `calls`; apply returns {"ok": 1}
    res = execute(plan, {"k": E()}, None, apply=True, audit_dir=tmp_path)
    assert res[0].status == "changed"

def test_dry_run_pending_does_not_wait(monkeypatch): ...   # sleep patched to raise; dry run returns "pending"
```

- [ ] **Step 2: Run the tests:** expect FAIL. `compose`/`StepSet` are not defined.
- [ ] **Step 3: Implement the Interfaces above in `core/plans.py`.** Importing `read_back` from `core.ado` is allowed; both are in `core`.
- [ ] **Step 4: Run `tests/test_plans.py`, then the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Core: plan warnings and states, StepSet/compose, pending re-check at apply, audit lock"`

---

### Task 2: Uniform `collect_*` builders in every provisioning toolset

**Files:**
- Modify:
  - `toolsets/repos/plans.py`
  - `toolsets/security/plans.py`
  - `toolsets/security/access.py`
  - `toolsets/pipelines/plans.py`
  - `toolsets/policies/plans.py`
- Test: one new test per toolset in its existing `tests/test_<area>_plans.py` and in `tests/test_access_plans.py`.

**Interfaces:**
- Consumes: `StepSet` (Task 1).
- Produces. Every builder has the signature `(ado, settings, client: str, *, first_id: int = 1) -> StepSet`:
  - `collect_repo_create`
  - `collect_group_create`
  - `collect_permissions_apply`
  - `collect_access_apply`
  - `collect_ci_create`
  - `collect_policy_apply`
- Rules for every builder:
  - **Decide by the ensurer's `check()`.** A step whose check is truthy and not pending is left out and its detail goes in `unchanged`.
  - **Every kept step gets a state:** `"would_change"`, `"pending: needs …"`, or the toolset's existing `blocked: …` text.
  - **Plan-time warnings** go in `warnings`.
  - **Ids** start at `first_id`.
  - **The existing `steps_*` stay as thin wrappers** returning `.steps`. The existing `plan_*` tools keep their current output.
  - **Errors raise `ValueError`,** as the `steps_*` do today.

- [ ] **Step 1: Write the failing tests.** One per toolset, same shape:

```python
def test_collect_<area>_states_and_unchanged(ado, settings):
    s = plans.collect_<area>(ado, settings, "zztest", first_id=5)
    assert [st.id for st in s.steps] == [str(5 + i) for i in range(len(s.steps))]
    assert set(s.states) == {st.id for st in s.steps}
    # after applying, nothing is kept and unchanged is non-empty
    run(new_plan("t", s.steps), settings, ado, apply=True)
    again = plans.collect_<area>(ado, settings, "zztest")
    assert again.steps == [] and again.unchanged
```

- [ ] **Step 2: Run them:** expect FAIL. `collect_*` is not defined.
- [ ] **Step 3: Implement each `collect_*`** by reusing the module's existing builder (`_build`, `_perm_steps`, `_access_steps`, …) and the ensurer's `check`.
- [ ] **Step 4: Run all `test_*_plans.py` and the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Toolsets: uniform collect_* builders returning StepSet"`

---

### Task 3: Release create without the client CI at plan time; release collectors

**Files:**
- Modify:
  - `toolsets/release/plans.py`
  - `toolsets/release/service.py` (`build_context`)
- Create: `toolsets/release/losses.py`
- Test: `tests/test_release_plans.py`, new `tests/test_release_losses.py`

**Interfaces:**
- Consumes: `StepSet`, `Pending`.
- Produces:
  - **`build_context(ado, settings, cfg, need_ci: bool, ci_optional: bool = False) -> Context`.** When `ci_optional` and the CI is missing, it sets `ctx.ci_definition_id = None` and `ctx.ci_pending = True`, and the project id comes from `GET {org_api}/projects/{project}`.
  - **`create_hash(body) -> str`:** `body_hash` of the body with every artifact's `definitionReference.definition` and `definitionReference.project` removed.
    - The CREATE step stores `create_hash` as `body_hash`, plus `ci_pending: bool`.
    - Old CREATE plans fail with "create a new plan". That's acceptable, and the README notes it.
  - **CREATE `check`:**
    - returns `EXISTS_DETAIL` if the release exists;
    - else returns `Pending(f"needs CI definition {ci} (created by an earlier step)")` when the CI is missing;
    - else `False`.
  - **CREATE `apply`:** renders with the real CI, by name, and compares `create_hash`.
  - **`sync_losses(current: Mapping, body: Mapping) -> Tuple[List[str], List[str]]` in `losses.py`,** returning `(refused, warned)`:
    - **refused:** each stage secret variable (`isSecret`) in `current` that is missing from `body` for that stage, or present there but not secret: `"stage '<s>': secret variable '<v>' would be dropped (its value cannot be restored)"`. Each release-level variable group id in `current["variableGroups"]` missing from `body`.
    - **warned:** non-secret stage variables removed or changed in value, and stages whose `preDeploymentGates`, `postDeploymentGates`, `conditions` or `schedules` differ after stripping ids.
  - **`collect_release_create(ado, settings, inputs: Mapping, *, first_id=1) -> StepSet`:** same input keys as `plan_create`; `deployment_group` required.
  - **`collect_release_change(ado, settings, inputs: Mapping, *, sync: bool, allow_stage_removal: bool = False, allow_sync_loss: bool = False, first_id=1) -> StepSet`:**
    - `sync=True` gives one SYNC step whose `inputs` = `_sync_inputs(live)` overlaid with the given values;
    - `sync=False` gives one UPDATE step;
    - for SYNC, when `sync_losses` reports any refused item and `not allow_sync_loss`, it raises `ValueError` listing them and naming `allow_sync_loss`;
    - warned items go to `warnings`;
    - an unchanged render gives an empty `steps` plus `unchanged`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_create_plans_without_ci_and_applies_once_ci_exists(...):
    # fake has no build definition PHR-ZZTEST
    s = rp.collect_release_create(ado, settings, {"client": "zztest", "deployment_group": 7})
    assert s.states["1"].startswith("pending: needs CI definition PHR-ZZTEST")
    ado.add_build_definition("PHR-ZZTEST", id=42)
    res = run(new_plan("t", s.steps), settings, ado, apply=True)
    assert res[0].status == "changed" and ado.created_release["artifacts"][0]["definitionReference"]["definition"]["id"] == "42"

def test_create_hash_ignores_ci_reference_only(): ...   # two bodies differing in definition id -> equal; differing in a task input -> different
def test_old_create_step_without_ci_pending_is_refused(...): ...   # "create a new plan"

def test_sync_losses_refuses_stage_secret_and_release_group():
    cur = {"variableGroups": [3, 9], "environments": [{"name": "QA", "variables": {"pw": {"value": None, "isSecret": True}, "x": {"value": "1"}}}]}
    body = {"variableGroups": [3], "environments": [{"name": "QA", "variables": {}}]}
    refused, warned = sync_losses(cur, body)
    assert any("secret variable 'pw'" in r for r in refused) and any("9" in r for r in refused)
    assert any("'x'" in w for w in warned)

def test_change_sync_refused_without_allow_sync_loss(...): ...   # ValueError mentions allow_sync_loss; with True -> step + warnings
def test_change_sync_with_values_is_one_put(...): ...   # one SYNC step; after apply the variable value is the sheet's and the template stage was added
def test_change_without_sync_is_update(...): ...
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement the Interfaces.**
- [ ] **Step 4: Run the release tests and the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Release: create resolves the CI at apply; sync-loss check; release collectors"`

---

### Task 4: The write rule: approved client list replaces `PHR_WRITE_TARGETS` (ADR-0020)

**Files:**
- Modify:
  - `core/settings.py`
  - `core/guard.py`
  - `toolsets/core_tools/tools.py` (`apply`, `CONFIRM_MESSAGE`)
  - `mcp_support.py` (`NEXT_STEP`)
  - `cli.py` (`apply`: `--confirm`, drop `--yes`)
  - every `tools.py` docstring that names `PHR_WRITE_TARGETS`
  - `plugins/phr-devops/.mcp.json`
  - `plugins/phr-devops/.claude-plugin/plugin.json`
  - `CLAUDE.md` (hard rule 10, current state)
- Create: `docs/adr/0020-approved-client-list-replaces-write-targets.md`; add a row to `docs/adr/README.md`.
- Test: `tests/test_settings.py`, `tests/test_guard.py`, `tests/test_cli.py`, `tests/test_mcp_server.py`. Remove `write_targets=` from every test that passes it (33 call sites).

**Interfaces:**
- **Settings:**
  - `Settings` has no `write_targets`.
  - New fields: `batch_max: int = 100`, `apply_workers: int = 4`, `mcp_batch_max: int = 20`, `notices: Tuple[str, ...] = ()`.
  - New property `batches_dir`.
  - `from_env` reads `PHR_BATCH_MAX`, `PHR_APPLY_WORKERS` (1–8) and `PHR_MCP_BATCH_MAX`. An invalid value raises `ValueError` naming the variable.
  - A set `PHR_WRITE_TARGETS` adds the notice `"PHR_WRITE_TARGETS is no longer used (ADR-0020): every apply asks for the plan id and the number of clients"`.
  - `can_write(name)` is True for any canonical client name that is not a template.
- **Guard:**
  - `guard_target` refuses templates only; the messages are unchanged for templates.
  - `expected_confirm(item_id: str, n: int) -> str` returns `f"{item_id} {n}"`.
  - `check_confirm(item_id: str, confirm: str, n: int) -> None` raises `PermissionError(CONFIRM_MESSAGE)` unless `confirm.split()` equals `[item_id, str(n)]`.
- **MCP `apply(plan_id, confirm, continue_on_error=False)`:** n = `len(affected_clients(plan))`. Its docstring explains the format.
- **`with_next`:**
  - names the clients, up to 20, then "and N more";
  - gives the confirm format `"<plan id> <n>"`;
  - never pre-fills the user's typing ("the user types it").
- **CLI:** `phr-devops apply <id> [--confirm "<id> <n>"]`. Without `--confirm` it prompts for the typed `"<id> <n>"`.
- **`.mcp.json`:**
  - drops `PHR_WRITE_TARGETS`;
  - adds `PHR_BATCH_MAX: "${user_config.batch_max}"`, `PHR_APPLY_WORKERS: "${user_config.apply_workers}"`, `PHR_MCP_BATCH_MAX: "${user_config.mcp_batch_max}"`.
- **`plugin.json` `userConfig`:** adds the three as `"type": "string"`, not required, with defaults `"100"`, `"4"`, `"20"`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_write_targets_ignored_with_notice(): s = Settings.from_env({**BASE, "PHR_WRITE_TARGETS": "PHR-ZZTEST"}); assert "no longer used" in s.notices[0] and s.can_write("PHR-RIL")
def test_templates_never_writable(): assert not s.can_write("PHR-ABC") and not s.can_write("abc")
@pytest.mark.parametrize("var,val", [("PHR_APPLY_WORKERS", "0"), ("PHR_APPLY_WORKERS", "9"), ("PHR_BATCH_MAX", "x")])
def test_bad_batch_settings_refused(var, val): ...
def test_check_confirm():
    check_confirm("20261207-093000-a1b2c3", "20261207-093000-a1b2c3 2", 2)
    for bad in ("20261207-093000-a1b2c3", "20261207-093000-a1b2c3 3", "other 2"):
        with pytest.raises(PermissionError): check_confirm("20261207-093000-a1b2c3", bad, 2)
def test_mcp_apply_needs_count(...): ...   # confirm == plan id alone -> ToolError; "<id> 1" -> applies
def test_cli_apply_confirm_flag(...): ...  # --confirm "<id> 1" applies; wrong count exits 1 with nothing written
def test_mcp_json_has_no_write_targets_and_batch_options_declared(): ...
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.** Write ADR-0020 (Status Accepted, Date 2026-12-07, Supersedes ADR-0015 in part, Replaces CLAUDE.md hard rule 10), using the content of spec §5.
  - Reword CLAUDE.md rule 10 to: "**Templates are never written; every apply needs the user to type the plan or batch id and the number of clients it changes** (ADR-0020). Run a new kind of change on 1–2 clients first."
- [ ] **Step 4: Run the full suite, then `claude plugin validate .`:** expect PASS / "Validation passed".
- [ ] **Step 5: Commit:** `git commit -m "Write rule: approved client list replaces PHR_WRITE_TARGETS (ADR-0020)"`

---

### Task 5: Client plans: `client_plan_onboard`, `client_plan_change`

**Files:**
- Create:
  - `toolsets/clients/__init__.py`
  - `toolsets/clients/plans.py`
  - `toolsets/clients/tools.py`
- Modify:
  - `server.py`: `TOOLSET_MODULES`, `INSTRUCTIONS`
  - `tests/test_mcp_server.py`: `EXPECTED_TOOLS` +2
- Test: `tests/test_client_plans.py`. Its fake combines the existing fakes, or uses `monkeypatch` on the `collect_*` functions for composition tests, plus one end-to-end test on the combined fakes.

**Interfaces:**
- Consumes:
  - the `collect_*` builders (Task 2);
  - `collect_release_create` and `collect_release_change` (Task 3);
  - `compose` and `affected_clients` (Task 1).
- Produces:
  - **`ONBOARD_ORDER = ("repo", "groups", "permissions", "ci", "policies", "release", "access")`.**
  - **`collect_client_onboard(ado, settings, inputs: Mapping) -> List[StepSet]`:**
    - raises `ValueError("<name> already has a release definition: use client_plan_change")` if it does;
    - each part's `first_id` is 1; `compose` renumbers.
  - **`collect_client_change(ado, settings, inputs: Mapping, *, sync: bool = True, allow_stage_removal=False, allow_sync_loss=False) -> List[StepSet]`:** raises `ValueError` when the client has no release definition.
  - **`plan_client_onboard(ado, settings, inputs) -> Tuple[Plan, Dict]` and `plan_client_change(...)`:**
    - save the composed plan, with `warnings` and `states`;
    - the result shape is that of the provisioning tools (`plan_id`, `title`, `steps[{id, kind, target, summary, state}]`, `warnings`, `unchanged`, `notes`, `route`) plus `clients: [name]` and `confirm_format: "<plan id> 1"`;
    - a plan with no steps returns `plan_id` with `unchanged: [name]`.
  - **MCP tools:**
    - `client_plan_onboard(client, deployment_group, trigger_branch=None, variables=None, secrets=None, approvals=None, variable_groups=None, path=None)`;
    - `client_plan_change(client, sync=True, variables=None, secrets=None, approvals=None, deployment_group=None, trigger_branch=None, variable_groups=None, allow_stage_removal=False, allow_sync_loss=False)`.

    Both are `READ_ONLY`; their docstrings state the order and "changes nothing".

- [ ] **Step 1: Write the failing tests:**

```python
def test_onboard_composes_all_stages_in_order(...):   # kinds in order: ensure_repo, ensure_repo_seed, ensure_group..., ensure_repo_permissions, ensure_build_folder..., ensure_branch_policy..., ensure_release_created, ensure_project_access, ensure_ci_access, ensure_release_access
def test_onboard_refused_when_release_exists(...)
def test_half_onboarded_client_plans_only_what_is_missing(...):   # repo + groups exist -> no repo/group steps; unchanged lists them
def test_onboard_end_to_end_apply_then_replan_empty(...):   # combined fakes: apply all changed; plan again -> no steps
def test_change_refused_without_release(...)
def test_plan_file_has_no_secret_values(...):   # secrets passed as names only; a credential-looking value is refused
def test_tools_registered_read_only(...)
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.** Add both tools to `INSTRUCTIONS` as the preferred way for one client.
- [ ] **Step 4: Run the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Clients: client_plan_onboard and client_plan_change"`

---

### Task 6: The spreadsheet: read, check, template

**Files:**
- Create:
  - `toolsets/batch/__init__.py`
  - `toolsets/batch/sheet.py`
- Modify: `pyproject.toml`: add `"openpyxl>=3.1"`, then run `uv lock`.
  - `uv lock` needs network. `uv sync` needs the MCP server stopped; if `.venv` is locked, ask the user to close Claude sessions.
- Test: `tests/test_sheet.py`. Test workbooks are built in `tmp_path` with openpyxl; there are no binary fixtures in git.

**Interfaces:**
- Produces:
  - **`ClientRow`:** `row: int`, `client: str` (canonical), `action: Literal["onboard","change"]`, `sync: bool`, `deployment_group: Optional[str]`, `trigger_branch: Optional[str]`, `secrets: List[str]`, `allow_stage_removal: bool`, `allow_sync_loss: bool`, `variables: Dict[str,str]`, `approvals: Dict[str, Dict]` (the `{pre, post, mode}` shape `make_client_config` takes), `variable_groups: Dict[str, List[int]]`.
  - **`SheetError`:** `tab: str`, `row: int`, `message: str`.
  - **`Sheet`:** `path: Path`, `sha256: str`, `rows: List[ClientRow]`, `errors: List[SheetError]`.
  - **`read_sheet(path: Path, *, max_rows: int) -> Sheet`:** parsing only, no Azure DevOps. It enforces:
    - file type and size;
    - headers;
    - cell normalisation (Review Focus 1);
    - duplicates (Review Focus 2);
    - the CSV rules (Review Focus 3);
    - cross-tab client references;
    - `deployment_group` required for `onboard`;
    - `SECRET_NAME_STRICT` on variable names, and `looks_secret_value` on values;
    - a name not listed both as a variable and as a secret;
    - `mode` in `APPROVAL_MODES`.
  - **`check_sheet_live(ado, settings, sheet: Sheet) -> List[SheetError]`:**
    - `action` vs the live release definition;
    - the deployment group exists;
    - approvers resolve;
    - variable group ids exist;
    - stage names exist in the release template.

    Look-ups are cached per value.
  - **`write_template(path: Path) -> Path`:** an `.xlsx` with the four tabs, their headers, and an `Instructions` tab. It refuses to overwrite an existing file.

- [ ] **Step 1: Write the failing tests:**

```python
def test_reads_all_tabs(tmp_path): ...   # 2 clients, variables, approvals, variable groups -> ClientRow values
def test_cell_types_normalised(tmp_path): ...   # 12.0 -> "12"; " yes " -> True; trailing blank rows ignored; header " Client " matches
def test_duplicate_client_after_canonicalisation(tmp_path): ...   # rows 2 and 4 ("ril", "PHR-RIL") -> one error naming both rows
def test_csv_bom_ok_and_semicolon_refused(tmp_path): ...
@pytest.mark.parametrize("name", ["db_password", "api_token"])
def test_secret_looking_variable_refused(tmp_path, name): ...
def test_credential_value_refused_and_never_echoed(tmp_path): ...   # error text has no value
def test_xlsm_and_large_file_refused(tmp_path): ...
def test_onboard_without_deployment_group_refused(tmp_path): ...
def test_live_checks(fake_ado): ...   # change w/o release; onboard with release; unknown DG; unknown approver; unknown stage -> one error each with row
def test_write_template_refuses_overwrite(tmp_path): ...
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Batch: spreadsheet reader, checks and template (openpyxl)"`

---

### Task 7: Batch record, plan-from-sheet, show, replace

**Files:**
- Create: `toolsets/batch/batches.py`
- Test: `tests/test_batches.py`

**Interfaces:**
- Consumes: `read_sheet`, `check_sheet_live` (Task 6); `plan_client_onboard`, `plan_client_change` (Task 5); `PlanStore`.
- Produces:
  - **`BATCH_ID_RE = re.compile(r"B\d{8}-\d{6}-[0-9a-f]{6}")`.**
  - **`BatchEntry`:** `client: str`, `action: str`, `plan_id: str`, `plan_sha256: str`, `steps: int`, `summary: str`, `inputs: Dict` (the sheet row's inputs, for replace; never secret values), `warnings: List[str]`.
  - **`Batch`:**
    - `id`, `created`, `source_name`, `source_sha256`, `org`, `project`, `release_template`, `repo_template`;
    - `entries: List[BatchEntry]`, `notes: List[str]`, `supersedes: Optional[str]`;
    - property `count` = the number of entries with `steps > 0`.
  - **`BatchStore(dir).save(batch)`, `.load(batch_id)`:** atomic; an existing id raises `FileExistsError`; ids are checked against `BATCH_ID_RE`.
  - **`plan_batch_from_sheet(ado, settings, path) -> Tuple[Batch, Dict]`:**
    - any `read_sheet` or `check_sheet_live` error raises `ValueError` with every error, `tab row N: message`, capped at 200, and saves nothing;
    - a client plan that raises also refuses the whole batch, with that client named;
    - the result is `batch_show`'s output.
  - **`batch_show(settings, batch_id) -> Dict`:**
    - header counts: `new`, `existing`, `syncs`, `updates`, `clients`, `count`;
    - `groups`: summary lines grouping identical change lines across clients, e.g. `"30 clients: sync adds stage 'UAT'"`, capped at 50;
    - `clients`: one line per client, capped at 100;
    - `confirm_format: "<batch id> <count>"`;
    - `review_file`: the full text written to `batches_dir/<id>-review.txt`.
  - **`plan_batch_replace(ado, settings, batch_id, client) -> Tuple[Batch, Dict]`:** re-plans that client from `entry.inputs`, then saves a NEW batch with `supersedes=batch_id`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_batch_from_sheet_saves_one_plan_per_client(...): ...   # 3 rows -> 3 plans; record pins sha256 of each plan file
def test_any_row_error_saves_nothing(...): ...   # plans_dir and batches_dir unchanged
def test_count_ignores_clients_with_no_steps(...): ...
def test_show_groups_identical_changes(...): ...
def test_replace_makes_new_batch_superseding_old(...): ...   # old record untouched; new has same other plan ids
def test_batch_record_has_no_secret_values(...): ...
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Batch: batch record, plan from sheet, show, replace"`

---

### Task 8: Parallel batch apply, lock, resume; `apply` and CLI take a batch id

**Files:**
- Create: `toolsets/batch/apply.py`
- Modify:
  - `toolsets/core_tools/tools.py` (`apply` accepts a batch id)
  - `cli.py` (`apply <batch-id>` with per-client progress)
- Test: `tests/test_batch_apply.py`

**Interfaces:**
- Consumes: `BatchStore`, `check_confirm`, `affected_clients`, `combined.apply_plan_id`, `Settings.apply_workers`, `Settings.mcp_batch_max`.
- Produces:
  - **`preflight_batch(settings, batch_id) -> Batch`.** Raises `ValueError` and applies nothing when:
    - a plan file's SHA-256 differs from the record;
    - org, project or a template differs from the settings;
    - any client is a template;
    - a plan's targets are not exactly its entry's client.
  - **`apply_batch(settings, batch_id, confirm: str, *, ado_factory: Callable[[], Any], workers: Optional[int] = None, on_progress: Optional[Callable[[str, str], None]] = None) -> Dict`:**
    1. `check_confirm(batch_id, confirm, batch.count)`;
    2. preflight;
    3. takes the lock `batches_dir/<id>.lock` (JSON: pid, started);
    4. runs `ThreadPoolExecutor(max_workers=workers or settings.apply_workers)`, one `ado_factory()` per client task;
    5. steps within a client stop at the first failure;
    6. writes the result to `batches_dir/<id>-result-<UTC time>.json`.

    It returns `{batch_id, totals: {done, unchanged, failed, not_run}, clients: [{client, status, failed_step?, detail?, backups: []}], result_file}`.
  - **The lock:**
    - a live lock (PID running and younger than 6 h) raises `"batch <id> is already being applied"`;
    - a stale one is replaced, with a note in the result.
  - **Audit:** after the step lines, one audit line per client (`kind: "batch_client"`) and one for the batch (`kind: "batch"`).
  - **MCP `apply`:**
    - when `plan_id` matches `BATCH_ID_RE`, it uses `apply_batch`;
    - when `batch.count > settings.mcp_batch_max`, it raises `ToolError` with the CLI command `phr-devops apply <id> --confirm "<id> <n>"`.
  - **CLI:** `cmd_apply` takes the same branch and prints `[k/n] PHR-X: done|unchanged|failed …`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_parallel_apply_one_client_fails_others_done(...): ...   # 5 clients, client 3's ensurer raises; totals done=4 failed=1
def test_resume_applies_only_unfinished(...): ...   # second apply: done ones unchanged, failed one now done
def test_tampered_plan_file_refuses_whole_batch(...): ...   # nothing written
def test_wrong_count_refused(...)
def test_live_lock_refuses_stale_lock_replaced(tmp_path, monkeypatch): ...   # Review Focus 4
def test_client_in_two_batches_second_is_stale_for_that_client_only(...): ...   # Review Focus 5
def test_mcp_refuses_large_batch_with_cli_command(...)
def test_each_worker_gets_own_client(...): ...   # ado_factory called once per client task
def test_audit_lines_not_interleaved(...): ...   # every line is valid JSON
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.** Thread pool; `ado_factory` is `lambda: get_ado(settings)` in MCP and `lambda: _client(settings)` in the CLI.
- [ ] **Step 4: Run the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Batch: parallel apply with lock and resume; apply and CLI take a batch id"`

---

### Task 9: Multi-client sync makes batches; `batch_plan_sync_all`; batch rollback; MCP batch tools

**Files:**
- Modify:
  - `toolsets/release/plans.py` (`plan_sync`: clients list → batch; `all_clients` removed)
  - `toolsets/release/tools.py` (`release_plan_sync(clients, allow_stage_removal=False, allow_sync_loss=False)`)
  - `cli.py` (`batch-plan`, `batch-show`, `batch-replace`, `sync-all`, `batch-rollback`, `sheet-template`)
- Create: `toolsets/batch/tools.py`, registered in `server.py`.
  - The tools are `batch_sheet_template`, `batch_plan_from_sheet`, `batch_show`, `batch_plan_replace`, `batch_plan_sync_all` and `batch_plan_rollback`.
  - All are `READ_ONLY` except `batch_sheet_template`, which writes only a local file and is also `READ_ONLY` towards Azure DevOps (say so in its docstring).
  - `EXPECTED_TOOLS` goes from 22 + 2 (Task 5) to 30.
- Test: `tests/test_batch_tools.py`

**Interfaces:**
- Consumes: `collect_release_change`, `Batch`/`BatchStore`, backups (`core/backup.py`), `plan_rollback`.
- Produces:
  - **`plan_batch_sync(ado, settings, clients: List[str], *, allow_stage_removal=False, allow_sync_loss=False) -> Tuple[Batch, Dict]`:** one change plan per client (`sync=True`, no values); a client that fails is reported and refuses the batch.
  - **`plan_batch_sync_all(ado, settings, *, first_batch_size: int = 0, allow_stage_removal=False, allow_sync_loss=False) -> Dict`:**
    - lists every `PHR-*` release definition except the templates, sorted by name;
    - chunks into `first_batch_size`, if over 0, then pieces of `settings.batch_max`;
    - saves each batch;
    - returns `{batches: [{batch_id, count, clients_first_last}], refused: {client: [reasons]}}`. A chunk containing a refused client is not saved and its clients are listed under `refused`.
  - **`plan_batch_rollback(ado, settings, batch_id) -> Tuple[Batch, Dict]`:**
    - for each client whose release definition the batch, or a batch it superseded, changed, it builds a rollback plan from the newest backup that batch's apply wrote (read from the batch's result files);
    - its notes list resources created by onboarding that are not deleted, and say secret values are not restored.

- [ ] **Step 1: Write the failing tests:**

```python
def test_release_plan_sync_list_returns_batch(...): ...   # result has batch_id and count
def test_all_clients_param_removed(...): ...   # calling with all_clients -> TypeError / ToolError
def test_sync_all_chunks_with_canary(...): ...   # 7 clients, batch_max 3, first 1 -> sizes [1, 3, 3]
def test_sync_all_refused_client_blocks_only_its_chunk(...)
def test_batch_rollback_restores_changed_definitions(...): ...   # after apply_batch; rollback batch apply restores revision content
def test_rollback_notes_no_delete_and_no_secrets(...)
def test_batch_tools_registered_read_only(...)
```

- [ ] **Step 2: Run:** expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite:** expect PASS.
- [ ] **Step 5: Commit:** `git commit -m "Batch: sync batches, sync-all with canary, batch rollback, MCP batch tools"`

---

### Task 10: Skills, docs, version

**Files:**
- Create: `plugins/phr-devops/skills/{bulk-change,client-onboard,client-change,client-inspect}/SKILL.md`
- Modify:
  - `plugins/phr-devops/server/README.md`: tools; the batch flow; the sheet format; confirm; settings; LIVE CHECK list for Phase 6 (spec §9); old CREATE plans must be re-made.
  - `plugins/phr-devops/skills/setup/SKILL.md`: the three options; no write-targets.
  - `docs/PLAN.md`: Phase 6 items as in the spec, ticked "code-complete; live check pending".
  - `CLAUDE.md`: current state, tool count 30, version.
  - Version 0.8.0 in `plugin.json`, `marketplace.json`, `pyproject.toml`, `phr_devops/__init__.py`, then `uv lock`.
- Test: `tests/test_skills.py` (new). Each SKILL.md has front matter `name` and `description`, mentions `check_connection` first, and never contains a sample PAT.

**Skill contents** (spec §6.7; Claude explains, the tools check):
- **`bulk-change`:**
  1. `check_connection`;
  2. get the sheet path, or `batch_sheet_template`;
  3. `batch_plan_from_sheet`;
  4. explain refused rows;
  5. present `batch_show`, highlighting `allow_stage_removal`/`allow_sync_loss` rows, warnings and large groups;
  6. ask the user to type `"<batch id> <count>"`;
  7. if `count > mcp_batch_max`, give the CLI command;
  8. after apply, explain failures and suggest `batch_plan_replace` or a resume.
- **`client-onboard`, `client-change`:** the same for one client.
- **`client-inspect`:** read-only.

- [ ] **Step 1: Write `tests/test_skills.py`** (front matter, `check_connection` mentioned, no `<your-pat>` filled in): expect FAIL.
- [ ] **Step 2: Write the skills and docs; bump the version; run `uv lock --offline`.**
- [ ] **Step 3: Run the full suite and `claude plugin validate .`:** expect PASS / "Validation passed".
- [ ] **Step 4: Commit:** `git commit -m "Phase 6: skills, docs, plugin 0.8.0"`

---

## Live check (DevOps Engineer, after Task 10; spec §9)

1. **Make test clients.** A sheet with two throwaway `onboard` rows (e.g. `PHR-ZZTEST2`, `PHR-ZZTEST3`). Run `batch_plan_from_sheet`, review, then `apply "<id> 2"`.
2. **Change both.** A small change to the release template, plus a `change` sheet for the same two clients with one variable. Expect "sync adds …" and the variable in the review; apply.
3. **Resume.** Force a failure, e.g. remove an approver identity, then resume.
4. **Roll back.** `batch_plan_rollback` → apply, and confirm the definitions are restored.
5. **Re-plan.** Every client plan comes back empty.
6. **Report what Azure DevOps actually did on:**
   - create without the CI at plan time;
   - Graph delay between creating a group and the permissions step in one plan;
   - sync-loss lists matching the UI;
   - apply duration at 4 workers.
