# Group members: add users to a client's security group, remove only with approval (design)

- **Date:** 2026-12-08
- **Status:** Approved by the Senior DevOps Engineer (2026-12-08)
- **Size:** project
- **ADR:** ADR-0023 (amends ADR-0018 "members are never passed" and the order of ADR-0022)

## 1. Intent and why

When a client is onboarded, the plugin creates the client's security group from the repo template (ADR-0018). Everyone who needs access to the client's repo, CI and release must be in that group. Today the group is always created EMPTY and people are added by hand in Azure DevOps. The DevOps Engineer wants the plugin to add them, from e-mail addresses they supply, and to remove people only with their explicit approval.

An empty group also has a side effect today: a required-reviewer branch policy that names the client group blocks every pull request into `main` until someone adds members by hand (server README, "Required reviewers"). Adding members at onboarding removes that manual step.

## 2. Goals, non-goals, anti-goals

**Goals**

- Onboarding (`client_plan_onboard`, sheet `onboard` rows) can take a list of e-mails. They are added to the client's group as the LAST step: repo → CI → release → groups → permissions → policies → access → **members** (step 8 of 8).
- No e-mails → no member step at all. The group stays empty, exactly as today.
- Standalone plan tools for existing clients and for clients whose onboarding stopped after the release step: `group_plan_add_members` and `group_plan_remove_members`.
- A sheet can add members to many existing clients, through a new Clients-tab action `members`.
- A new skill guides adding and removing members, and gets the user's explicit approval before a removal plan is even made.

**Non-goals**

- Entra / AAD groups as members. Users only, for now.
- Members in change plans. `client_plan_change` and sheet `change` rows stay release-only (Phase 6 non-goal kept).
- Adding a user to the Azure DevOps organization, or setting an access level. The plugin never does this.
- Members of any group other than the client's own group (made from the single template group).
- Syncing membership to a list (removing whoever is not listed). There is no "desired set" mode.

**Anti-goals** (a failure even if it works)

- Members added before branch policies are on `main` (they could push straight to `main` → CI → CD → PRODUCTION).
- A removal that happens without the user's explicit approval, or as a side effect of onboarding, a sheet add or a template sync.
- A user silently added to the organization because the membership API accepted an outside directory user.
- Members copied from the template's group.
- A removal hidden among other steps of a plan.

## 3. Decisions (made by the DevOps Engineer)

1. **Target:** the client's own security group created at onboarding. The repo template produces exactly ONE client group: the live `PHR-ABC` has one project group with the template code in its name, `PHR-ABC`, which becomes `PHR-<CODE>` (confirmed by the DevOps Engineer, 2026-12-08). The `PHR-ABC Developers` example in the server README and ADR-0019 is illustrative only. Members come only from e-mails the user supplies; never from the template's group.
2. **Users only**, no Entra/AAD groups.
3. **Order:** repo → CI → release → groups → permissions → policies → access → members.
   - **Why last:** permissions (step 5) give the group repo rights, and branch policies only arrive at step 6. If members were added at step 4, they could push straight to `main` (CI → CD → PRODUCTION) until policies apply, and longer if the policy step fails. Last also means people get access only once the client is fully built.
   - **Nothing depends on membership:** policies point at the group, release approvers come from their own e-mails, access needs only the groups.
4. **No e-mails → no member step.**
5. **Standalone tools** (MCP tool + skill) for existing clients and stopped onboardings (`client_plan_onboard` refuses a client with a release definition, ADR-0022).
6. **Not in the organization → never added.** The plan tells the user clearly that this user is not in the Azure DevOps organization and must be invited with the appropriate access level first, then re-planned.
7. **Removal only with explicit approval**, never as a side effect.
8. **Spreadsheet:** onboard rows carry a members column; existing clients get members through a separate `members` row (see 3b below).

Decisions made in the design conversation:

- **(a) Removal approval: removal-only plans.** A removal is always a plan of its own, never mixed with adds or any other step. Its title starts `REMOVE members`; every step names the user (e-mail and display name) and the group. The skill asks the user to approve the removal in plain words BEFORE it calls the plan tool. Apply then needs the usual typed `"<id> <n>"` (ADR-0020); the confirmation format is unchanged.
- **(b) Separate tools:** `group_plan_add_members(client, emails)` and `group_plan_remove_members(client, emails)`. The sheet never removes.
- **(c) An e-mail not in the organization refuses the whole plan.** Nothing is saved; the refusal lists every such e-mail with the invite instruction. In a sheet the row is an error, so no batch is saved (the existing "any error, no batch" rule). Way out: onboard without that address now, add the person later with `group_plan_add_members`.
- **(d) Members are kept out of change plans.** A sheet adds members to an existing client through a new Clients-tab action `members`, whose plan holds only the member steps. A client is listed once per sheet, so changing a client's release and adding its members takes two sheets or two batches.
- **(e) One step per user.** `ensure_group_member` adds one user; `ensure_group_member_removed` removes one. Each access change is its own audit line; a failure names the user; re-applying skips users already done.
- **(f) "In the organization" check (proposed by Claude, accepted):** resolve the e-mail with Identities (as approvers are resolved), then require the user to exist in Graph Users. No new PAT scope. Fails closed. UNVERIFIED, on the LIVE CHECK list.

## 4. Approaches considered

| | Approach | Trade-off | Outcome |
|---|---|---|---|
| A | One `ensure_group_members` step per client listing all users | Short plans; one audit line for many access changes; a single bad user fails the whole step | Rejected |
| B | One step per user (`ensure_group_member`, `ensure_group_member_removed`) | Longer plans (`batch_show` groups identical changes); per-user audit, failure and resume; removal plans name every user naturally | **Chosen** |
| C | Members on the existing `ensure_group` step | Changes its stale hash (saved plans invalidated); mixes creating a group with granting access; members would land at step 4, which decision 3 forbids | Rejected |

Removal approval: A (any plan, usual confirm) rejected because a removal could hide among other steps; C (a second confirm format such as `<id> <n> remove 3`) rejected because it forks ADR-0020's format across MCP, CLI and batch apply for a rare action. B chosen (above).

Organization check: the User Entitlements API (`vsaex`) answers "is this user in the org" directly, but needs a new "Member Entitlement Management (Read)" scope on every PAT. Rejected in favour of Identities + Graph Users (no new scope).

## 5. Design

### 5.1 Where the code goes

- New module `toolsets/security/members.py`: `KINDS = ("ensure_group_member", "ensure_group_member_removed")`, `registry(settings)`, `collect_members_add`, `plan_group_add_members`, `plan_group_remove_members` and the two ensurers. Added to `TOOLSET_PLANS` in `toolsets/registry.py`.
- Reuses from `security/plans.py`: `_project_id`, `_scope`, `_project_groups`, `_find_group`, `_template_groups`, `_renamed`, `_identities`, `_verify`-style param checks, `_build`, `collect_from_info`, `_finish`. Reuses `core.ado.read_back`, `core.guard.guard_step` / `guard_target` / `guard_not_template`, `core.plans.compose`, `Pending`, `pending_note`.
- MCP tools in `toolsets/security/tools.py`. `core/` stays free of MCP code.

### 5.2 The client group

- The client group's name is derived, never stored as an id: the single template group from `_template_groups(groups, settings)`, renamed with `_renamed(settings, source, client)`.
- Exactly one template group is required. Zero or more than one → refuse ("the repo template <T> must have exactly one client-specific group; found N: ..."). Never guess.
- At apply the group is looked up by name (ADR-0018 "resolve by name at apply"). The group must not be the template's group: `guard_not_template` on the group's name, and a refusal if its descriptor equals the template group's descriptor.

### 5.3 Resolving an e-mail (add)

For each e-mail, at plan time and again at apply:

1. Normalise: strip, casefold for comparisons, keep the typed form for display. Reject anything that is not one address (same rule as the sheet's `_EMAIL_RE`). De-duplicate (casefolded).
2. **Identities lookup:** `GET {vssps}/identities?searchFilter=General&filterValue=<email>&queryMembership=None`. Keep active identities. Require exactly one, and it must be a user (`isContainer` false). Zero → "not in the organization"; more than one → refuse naming the count; a group → refuse ("<email> is a group; only users can be added").
3. **Organization check:** take the identity's `subjectDescriptor` (UNVERIFIED that Identities returns it for this search; fallback: `GET {vssps}/graph/descriptors/{identity id}`). Then `GET {vssps}/graph/users/{subjectDescriptor}`. A 404, or a user marked deleted / inactive, means not in the organization. (UNVERIFIED: that Graph Users holds only users materialised in the organization, and returns 404 for a directory user who was never added.)
4. Not in the organization → the e-mail is collected into the refusal: "`<email>` is not a user in the Azure DevOps organization PeoplesHR: invite them with the appropriate access level first, then plan again." Every such e-mail is listed; the whole plan is refused and nothing is saved.

The existing `AdoClient.resolve_identity` returns only the id; the member code needs the whole identity record, so it adds its own lookup (in `members.py`, or a small new `AdoClient` method returning the record; builder's call) and leaves `resolve_identity` unchanged.

### 5.4 Plan steps

**Add** (`ensure_group_member`, one per e-mail, sorted by casefolded e-mail):

- `params`: `client`, `target`, `org`, `project`, `repo_template`, `source_group` (template group name), `group_name` (client group name), `email` (as typed), `user_descriptor` (the Graph subject descriptor at plan time; the user existed at plan time, so storing it as a stale check is allowed by ADR-0018), `group_hash` (hash of `source_group` + `group_name`).
- Plan-time state:
  - group exists and the user is already a member → `unchanged` (left out, listed in `unchanged`);
  - group exists, user not a member → `would_change`;
  - group does not exist yet (onboarding plan) → `pending: needs group <name> (created by an earlier step)`.
- Summary: `add <display name> <<email>> to group <group>`. Permission line: "Graph: manage group membership (PAT: Graph (Read & manage))".

**Remove** (`ensure_group_member_removed`, one per e-mail):

- Resolved against the group's CURRENT members, not the organization: list the group's direct members (`GET {vssps}/graph/memberships/{groupDescriptor}?direction=down`), resolve each user member's `mailAddress` / `principalName` (Graph Users), match the e-mail casefolded. A user who left the organization can still be removed if still a member.
- The group must exist at plan time; otherwise refuse ("group <name> not found; nothing to remove").
- E-mail not a member → `unchanged` (left out, listed: "`<email>` is not a member of <group>"). A plan where no e-mail is a member has no steps ("Nothing to change").
- A member e-mail that matches more than one member → refuse.
- `params` as for add, with the member's `user_descriptor`.
- Title: `REMOVE members from <group> (<client>): <n> user(s)`. Summary: `REMOVE <display name> <<email>> from group <group>`.

### 5.5 Apply (ensurers)

Both ensurers: `guard_step`, fail-closed param verification (all required keys, same client, same org / project / repo template; the template is never a target), then re-derive the client group from the live template and refuse `template changed: create a new plan` if `group_hash` or `group_name` differs.

**`ensure_group_member`**

- `check`: re-resolve the e-mail as in 5.3. Not in the organization → fail ("<email> is no longer a user in the organization; nothing was written"). The resolved `user_descriptor` must equal the stored one, else `user changed: create a new plan`. Group missing → `Pending("needs group <name> (created by an earlier step)")`. Already a member → unchanged detail. Else `False`.
- `apply`: same checks; if already a member return `{"added": False}`; else `PUT {vssps}/graph/memberships/{userDescriptor}/{groupDescriptor}` (Graph 7.1-preview.1). Then `read_back` the membership (Check Membership Existence `HEAD`, or the down list) until present; if still absent after `READBACK_ATTEMPTS`, raise the "accepted but not visible yet: plan again to confirm" message used elsewhere. Never the org: the user's existence in Graph Users is re-checked right before the PUT, so the PUT cannot be the call that brings a user into the organization.
- Membership check for "already a member": direct membership only (UNVERIFIED: whether `HEAD graph/memberships/{subject}/{container}` reports direct or transitive membership; the code uses the down list of the group if HEAD is ambiguous).

**`ensure_group_member_removed`**

- `check`: group missing → fail ("group not found"); user (stored descriptor) not a direct member → unchanged; else `False`.
- `apply`: if not a member return `{"removed": False}`; else `DELETE {vssps}/graph/memberships/{userDescriptor}/{groupDescriptor}`, then `read_back` until absent.

`scope_hint` already maps Graph writes to Graph (Read & manage); its operation text becomes "creating security groups or changing group members (Graph)".

### 5.6 Composing plans

- `ONBOARD_ORDER = ("repo", "ci", "release", "groups", "permissions", "policies", "access", "members")`. `collect_client_onboard` adds the members part only when `inputs["members"]` is a non-empty list; otherwise no part (and no step).
- `client_plan_onboard` gains `members: Optional[List[str]] = None`.
- `client_plan_change` is unchanged.
- `STOPPED_ONBOARDING` adds `group_plan_add_members` after `access_plan_apply` ("... and access_plan_apply, then group_plan_add_members if it had members, in that order").
- `plan_group_add_members` / `plan_group_remove_members` save a single-client plan via `_finish`; the result carries `clients`, the usual `next` text and the confirm format. The add plan has NO removal steps and the remove plan has NO add steps; `collect_*` refuses any other mix. The batch and client composers never call the remove collector.

### 5.7 MCP tools (`security/tools.py`, both `READ_ONLY`, both only plan)

- `group_plan_add_members(client: str, emails: List[str])`: "Onboarding step 8 of 8 ... Adds users (by e-mail) to the client's security group. Users only. A user who is not in the Azure DevOps organization is never added to it: the plan is refused and names them; invite them first with the right access level, then plan again. Already a member: unchanged. Never removes anyone."
- `group_plan_remove_members(client: str, emails: List[str])`: "REMOVES users from the client's security group. Only after the user has explicitly approved removing these people, by name, in this conversation. A removal-only plan: never mixed with other changes. Not a member: unchanged."
- Cap: at most 100 e-mails per call (builder may pick the constant; a larger list is refused, not truncated).

### 5.8 Spreadsheet

- Clients tab gains a `members` column: `;`-separated e-mails, validated like Approvals e-mails. Allowed on `onboard` and `members` rows; a non-empty `members` on a `change` row is an error ("members are not added by change rows: use action members").
- New action `members`: only `client` and `members` are read; `members` is required; `deployment_group`, `trigger_branch`, `secrets`, `sync`, the allow flags and rows in the other tabs for that client are errors.
- `check_sheet_live`: for `onboard` and `members` rows, every e-mail is resolved as in 5.3 (cached per e-mail); each not-in-org e-mail is an error on that row with the invite text. For a `members` row, the client's group must exist (else error: "group <name> not found: finish onboarding first"); no release-definition check for `members` rows.
- `batches._collect` gains `action == "members"` → `collect_members_add` only, title `Add members: <client>`. `_row_inputs` carries `members`. The instructions tab and `write_template` gain the column and the action.
- The batch notes no longer say "Groups are created EMPTY" when an onboard row had members; they say it only for onboard rows without members.

### 5.9 Text that changes

- "Onboarding step N of 7" → "of 8" in every tool docstring (repos, pipelines, release, security, policies, access), and the order string gains `-> members` there, in `PENDING_NOTE`, `client_plan_*` docstrings and the server instructions in `server.py`.
- Every "groups are created EMPTY / add members in Azure DevOps": `security/plans.py` (docstring, summary, note), `security/tools.py`, `security/access.py` note, `clients/plans.py` note, `clients/tools.py`, `batch/batches.py` note, `server.py`. New wording: groups are created empty; members are added only from e-mails the user supplies, as the last onboarding step, never copied from the template.
- Server README: tool table (two new tools), "Group members" safety bullet, the onboarding order and step numbers, "Required reviewers" paragraph, PAT scope table ("Needed for" of Graph (Read & manage) and Identity (Read)), the LIVE CHECK list.
- Skills: `client-onboard` (ask for member e-mails, explain step 8 and the not-in-org refusal), `bulk-change` (members column, `members` action), `client-change` (point to the members skill; change plans never add members), new skill `client-members` (5.10).
- `docs/PLAN.md`: tick/describe the members work; plugin version.
- Root `README.md` user table: add the members task. (The root README currently has uncommitted edits on `main` by the DevOps Engineer: the builder must coordinate, not overwrite them.)
- `CLAUDE.md` "Current state": tool count and list.

### 5.10 New skill `client-members`

- Add: collect the client and e-mails, call `group_plan_add_members`, show the plan (each user, the group, unchanged users), explain any not-in-org refusal (invite first with the right access level, then ask again).
- Remove: before calling `group_plan_remove_members`, list the client, the group and every e-mail, and ask the user to approve removing exactly these people. Only an explicit yes in the user's own words counts; never infer it from an earlier request, a sheet or a sync. Then show the REMOVE plan; apply still needs the typed `"<id> <n>"`.
- Never offers removal on its own initiative, and other skills never call the remove tool.

### 5.11 PAT scopes

| Call | Documented scope | Developer PAT | Admin PAT |
|---|---|---|---|
| Identities search by e-mail | Identity (Read) `vso.identity` | already has it | already has it |
| Graph Users get, Memberships list / check | Graph (Read) `vso.graph` | already has it | already has it |
| Memberships add (PUT) and remove (DELETE) | Graph (Read & manage) `vso.graph_manage` | not needed (plans only) | already has it (used for creating groups) |

- **No new scope for either PAT.** Identity "Manage membership" (`vso.identity_manage`) is NOT expected to be needed; it is listed in the LIVE CHECK so a 403 on the PUT is diagnosed quickly.
- `whoami` / `check_connection`: no new probe. The `graph` and `identity` probes already cover planning; write scopes are never probed (probes are reads).
- The README scope table's "Needed for" text changes: Graph (Read & manage) adds "adding and removing group members"; Identity (Read) adds "member e-mails to users"; Graph (Read) adds "member lookups".

### 5.12 Safety summary

- Plan only; `apply` is the only write, with the typed `"<id> <n>"`.
- Every write is idempotent: add an existing member = unchanged; remove a non-member = unchanged.
- Identities resolved by e-mail at plan and again at apply; a different user behind the e-mail → `user changed: create a new plan`.
- Template group never written; template never a target.
- No user is ever added to the organization (5.3, 5.5).
- Removal: removal-only plans, explicit approval in the skill, never in onboarding, sheet or sync.
- No e-mail addresses in logs beyond what the plan already shows; plans hold e-mails and descriptors (no secrets). E-mails are personal data: they stay in `~/.phr-fleet/` like approver e-mails already do.

## 6. Tests (fakes only, no network)

- `members.py` add: already a member → unchanged; not a member → would_change; group missing → pending; e-mail not in org (Identities empty) → whole plan refused, every such e-mail named with the invite text; Identities hit but Graph Users 404 → refused as not in org; two identities → refused; identity is a group → refused; duplicates de-duplicated; template with 0 or 2 client groups → refused.
- Add apply: PUT issued with the right descriptors; idempotent second apply → `added: False`; user left the org between plan and apply → fails, nothing written; e-mail now resolves to another user → `user changed`; template group renamed → `template changed`; group resolves to the template's group → refused; read-back delay handled; template never written.
- Remove: member → step; non-member → unchanged; no member at all → no steps; apply DELETE; idempotent; removal plan contains only `ensure_group_member_removed` steps; add plans never contain removal steps.
- Onboarding: with members → 8 areas, member steps last and pending; without members → no member step (existing onboarding tests unchanged); `ONBOARD_ORDER` and `STOPPED_ONBOARDING` text; step-number docstrings "of 8".
- Change plan: still release-only; `client_plan_change` has no members parameter.
- Sheet: members column parsed and validated; `change` row with members → error; `members` action rules; live check not-in-org error per row; `members` row with missing group → error; `_collect` for `members`; template includes the column and action.
- Registry: new kinds registered once; guarded `apply`.
- MCP: both tools registered, `READ_ONLY`, names follow `<toolset>_<verb>`; tool count updated.

## 7. Live check (added to the server README LIVE CHECK list; run by the DevOps Engineer on PHR-ZZTEST, never on the templates)

UNVERIFIED until then:

- Identities `searchFilter=General&filterValue=<email>`: returns `subjectDescriptor` and `isContainer`? Does it return directory (Entra) users who are NOT in the organization?
- Graph Users - Get: 404 (or a deleted/inactive flag) for a directory user never added to the organization?
- Graph Memberships - Add (`PUT graph/memberships/{subject}/{container}`): does it add a directory user to the organization as a side effect? (The plan's org check must stop this before the call; confirm it does.)
- Memberships - Check (`HEAD`): direct or transitive membership?
- Memberships - Remove (`DELETE`): response shape; idempotent on a non-member (404?).
- PAT: PUT and DELETE succeed with Graph (Read & manage) alone; Identity (Manage) not needed.
- Graph delay between creating the group (step 4) and adding members (step 8) in one onboarding run.
- After apply, a member can see the client repo, CI and release (ADR-0019), and a required-reviewer policy no longer blocks pull requests.

## 8. Delivery order

1. ADR-0023 and the ADR index (with this spec).
2. `security/members.py` add path: resolution, org check, `ensure_group_member`, `collect_members_add`, `plan_group_add_members`, registry; tests.
3. Removal path: `ensure_group_member_removed`, `plan_group_remove_members`; tests.
4. MCP tools; tool-count tests.
5. Onboarding: `ONBOARD_ORDER`, `STOPPED_ONBOARDING`, `client_plan_onboard(members)`, "of 8" everywhere; tests.
6. Sheet and batch: column, `members` action, live check, `_collect`; tests.
7. Text and docs: EMPTY notes, `scope_hint`, server README (tools, scopes, LIVE CHECK), skills (incl. new `client-members`), PLAN.md, CLAUDE.md current state, plugin version 0.10.0 in `plugin.json` and `marketplace.json`.
8. `uv run --frozen pytest`, `claude plugin validate .`, PR to `main`.

## 9. Calls made after the builder check (Claude's, for the DevOps Engineer to check)

- **Organization check fails closed and is one replaceable function** (`_require_org_user(ado, email)` or similar). Until the live check confirms the Graph Users behaviour, member steps are applied only on `PHR-ZZTEST` (CLAUDE.md rule 10: a new kind of change runs on 1–2 clients first). If the live check shows Graph Users cannot tell an outside directory user from an organization user, the fallback (for example the User Entitlements API with its extra PAT scope) is a new ADR, not a silent change; until then member apply stays limited to the test client.
- **Removal approval lives in the skill and the plan, not the server.** The server cannot know what the user said; a parameter such as `approved_by_user_text` would be filled in by the model and prove nothing. The guard is: the removal tool's description says it is only called after explicit approval; the plan is removal-only and names every user; apply needs the typed `"<id> <n>"`. This is option B as chosen; no extra plan field.
- **`members` is a first-class batch action.** `ClientRow.action` and `BatchEntry.action` accept `members`; `batch_show` counts it in its header like the others; `plan_batch_replace` re-plans it from its stored inputs through `_collect`. `plan_batch_rollback` restores release definitions only, so it skips `members` entries and never removes members (removal is never a side effect, decision 7); rolling back an onboard batch leaves its members in place, and the rollback result says so.
- **Plans saved before 0.10.0 stay valid.** The new step kinds are additive; an old onboarding plan simply has no member step. Nothing is invalidated.

## 10. Left to the builder

- Whether the identity-record lookup lives in `members.py` or as a new `AdoClient` method.
- The e-mail cap constant (around 100).
- Exact wording of messages, within the meanings above.
- Whether "already a member" uses `HEAD` or the group's down list (the down list is the fail-safe default until the live check).
