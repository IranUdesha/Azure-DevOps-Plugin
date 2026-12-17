---
name: client-onboard
description: Onboard one new PHR client in Azure DevOps (repo, CI, release pipeline, groups, permissions, branch policies, read access) in a single plan, then prove it works end to end with the Onboarding release and the client's first CI run. Use when the user asks to onboard, add or create a client such as PHR-RIL.
---

# phr-fleet client onboarding

Onboard ONE new client in a single plan, approved once. For many clients, use the `bulk-change` skill. Every target is PRODUCTION Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

## 1. Collect the inputs

Ask for, in conversation:
- the client code or name (`RIL`, `ril` or `PHR-RIL`; never a template);
- the **deployment group** (required, name or id);
- the trigger branch, if it is not the template's;
- the client's **own values** (required, ADR-0029; a new client never inherits the release template's): `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port`. Server names and `site_name` in lower case. `client_name` is set from the client code unless the user gives another. Other non-secret variables as name and value, if wanted;
- for the Onboarding release (step 9): the `email` and the `default_schema` (the client database user's default schema, sent as typed, e.g. `Peopleshr`). Every other Onboarding value comes from the variables above, so the user gives each value once;
- secrets as **names only**; they are created empty. Never accept or repeat a secret value. `db_user_pw` is not one to ask about: the Onboarding release generates it and the client's release reads it from App Configuration at release time, so it stays empty in Azure DevOps;
- approvals per stage as `{pre, post, mode}`, and variable groups per stage, if wanted;
- **member e-mails** for the new client's group (optional, a list). They must already be users in the Azure DevOps organization: the plugin never invites anyone. If none are given, the group stays empty.

Do not ask the user to confirm App Configuration entries, the DB server's provisioning (SA) login or the database: the provisioning login comes from a variable group every run uses, and a missing prerequisite fails the Onboarding release's first stage before it changes anything (`run_explain` then says why).

Run `client_inspect` first if the client may already exist.

## 2. Plan

Call `client_plan_onboard` with the inputs, `email` and `default_schema`. The steps are, in order (ADR-0022, ADR-0023, ADR-0029): repo, CI, release, groups, permissions, policies, access, members (step 8 of 10, only when e-mails are given), the **Onboarding release** (step 9) and the client's **first CI build** on `main` (step 10). Pass the e-mails as `members`; each becomes its own step, added after the branch policies are on `main`. Member steps are applied only on the test client `PHR-ZZTEST` until the group members live check in the server README ("Group members") is done. Pass `skip_runs=True` only when the user asks to onboard without the two runs (they can be run later with the `client-runs` skill).

Parts the client already has come back `unchanged`, so a client whose onboarding stopped before the release plans only what is missing. It is refused when the client already has a release definition: use the `client-change` skill (but see "If apply stops partway").

Explain the result: each step and its state, the warnings, the `onboarding_release_values`, and steps that are `pending` (they need an earlier step of the same plan). Say plainly that the plan ends by starting two PRODUCTION runs: the Onboarding release creates the client's database users and DAB setup (`run_dab`, `rotate_password` and `update_location` are shown; the last two are always false), and the first CI build is tagged `dab` and `customizations`, so its automatic release deploys the sample customizations and the DAB container to the client's servers. Groups are created empty and secret values are never copied; members come only from the e-mails the user gave.

If the plan is refused because an e-mail is not a user in the Azure DevOps organization, nothing was saved: say which addresses, and tell the user to invite them with the appropriate access level first. If it is refused because a client value is missing (for example "needs its own value for db_server_ip"), ask the user for it. Never take the template's value. Never change a value just to get past a refusal: ask the user which value is right.

## 3. Approve once and apply

Ask the user to type `"<plan id> 1"`: the plan id, a space, and the number of clients it changes. **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves. This one approval covers every step, including both runs.

The first `apply` creates everything, starts the Onboarding release (step 9) and returns at once. Step 10 comes back `waiting`: it is not a failure. Then:

1. Poll `run_status(release_id=...)` (step 9's `run_id`) every 30 to 60 seconds. Step 9 passed when the verdict is `passed`: DB User succeeded, and DAB succeeded or was skipped by `run_dab=false` after an earlier success.
2. Once it passed, call `apply` again with the **same plan id and no `confirm`** (ADR-0029). The server accepts that only for this plan, within 24 hours of the typed confirmation and once step 9's release has started, and starts the build only if that release passed. If the first `apply` stopped before step 9 started, fix the cause and ask the user to type the confirmation again. Do not ask the user to type again and never re-send their typed text yourself. Claude Code may still show its permission prompt for `apply`.
3. Poll `run_status(build_id=...)`; when the build succeeds it gives the `release_id` of the automatic release; poll that release until the verdict is final (it may also stop at `waiting_for_approval`, as below). Step 10 passed only when the verdict is `passed`.

On `failed`, `unknown` or `no_stages_selected` (step 9 or 10), or a `partially_succeeded` build, call `run_explain`, tell the user what failed and stop. If step 9 failed, the second `apply` fails step 10 and never starts the build. On `waiting_for_approval`, report who it waits on (`run_show`) and stop polling until the user says it was approved. If the user leaves while a run is still going, stop polling and give the run id and the plan id: they can check later with `run_status` and finish with `apply` on the same plan (after 24 hours, the typed confirmation is needed again).

Afterwards, call `client_inspect` to show the facts. To confirm nothing is left, re-plan with the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`, `group_plan_add_members`) or `client_plan_change` with `sync=False`: each should come back unchanged. `client_plan_onboard` now refuses the client, because it has a release definition. If the plan warned about other secrets created empty, remind the user to set those in Azure DevOps. If no members were given, the group is empty: add people with the `client-members` skill.

## Runs for a client whose onboarding stopped

For a client that already has its release definition (its onboarding stopped after step 3, or it was onboarded with `skip_runs`), run the two steps as separate plans with the `client-runs` tools, each with its own typed approval: `run_plan_initiate` (the same values as above), then, only after step 9 passed, `run_plan_ci` on `main` (it refuses a client with neither a succeeded `main` build nor a passed Onboarding release). Run them for any client (ADR-0028); when the run tools are new to a team, do the first real clients one or two at a time.

## If apply stops partway

Apply stops at the first failed step, and the runs start only when every earlier step succeeded. Every step is idempotent, so finishing is safe.

- **Fix the cause** the failed step names, for example a missing PAT scope.
- **Apply the same plan id again**, with the same typed confirmation. Finished steps come back unchanged, a run that already started is never started twice, and the rest run.
- **If the plan is out of date** ("template changed" or "client changed: create a new plan"):
  - If the client has **no release yet**, call `client_plan_onboard` again.
  - If the client **has its release** (the stop was at groups, permissions, policies, access, members or a run), `client_plan_onboard` refuses it. Plan the rest with the per-area tools, in this order: `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply`, `access_plan_apply`, then `group_plan_add_members` if the client had members, then the runs as in "Runs for a client whose onboarding stopped". Each is a plan of its own with its own typed confirmation.
