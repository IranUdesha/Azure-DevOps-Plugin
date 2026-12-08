# ADR-0023: Add client group members from supplied e-mails, last in onboarding; remove only in removal-only plans

- **Status:** Accepted
- **Date:** 2026-12-08
- **Decision owner:** Senior DevOps Engineer
- **Amends:** ADR-0018 (the line "Members are never copied or passed") and ADR-0022 (the onboarding order)
- **Design:** [docs/superpowers/specs/2026-12-08-group-members-design.md](../superpowers/specs/2026-12-08-group-members-design.md)

## Context

ADR-0018 creates each client's security group from the repo template's one client-specific group, and creates it empty: "Members are never copied or passed." People who need access to the client's repo, CI and release are then added by hand in Azure DevOps. Until they are, a required-reviewer branch policy that names the group blocks every pull request into `main`.

The DevOps Engineer wants the plugin to add these people from e-mail addresses they supply, and to remove people only with their explicit approval.

ADR-0022 set the onboarding order: repo → CI → release → groups → permissions → policies → access.

## Decision

- **Members are passed, never copied.** The client's group gets members only from e-mail addresses the user supplies. Nothing is copied from the template's group. Users only: no Entra/AAD groups as members, for now. This replaces "Members are never copied or passed" in ADR-0018 with "Members are never copied; they are passed only as e-mails the user supplies."
- **The target is the client's own group**, the one made from the repo template's single client-specific group. A repo template with zero or several such groups is refused, never guessed.
- **Members are the last onboarding step.** The order is now repo → CI → release → groups → permissions → policies → access → **members** (step 8 of 8).
  - **Why last:** permissions (step 5) give the group repo rights, and branch policies only arrive at step 6. Members added at step 4 could push straight to `main` (CI → CD → PRODUCTION) until the policies apply, and longer if the policy step fails. Last also means people get access only once the client is fully built.
  - **Nothing depends on membership:** policies point at the group, release approvers come from their own e-mails, access needs only the groups.
  - No e-mails supplied: no member step. The group stays empty, as before.
- **One idempotent step per user.** `ensure_group_member` adds one user; `ensure_group_member_removed` removes one. Adding a member = unchanged; removing a non-member = unchanged.
- **Identities are resolved by e-mail at plan time and again at apply.** The user's descriptor at plan time is stored as a stale check; a different user behind the e-mail at apply refuses the step.
- **The plugin never adds anyone to the Azure DevOps organization.** An e-mail that is not a user in the organization refuses the whole plan (in a sheet: that row is an error, so no batch). The refusal names each such e-mail and says to invite them with the appropriate access level first, then plan again. The check runs again right before each write.
- **Removal only in removal-only plans, with explicit approval.**
  - `group_plan_remove_members` makes a plan that holds only removal steps, titled `REMOVE members ...`, naming every user and the group. No other plan, sheet, batch or sync ever contains a removal step.
  - The skill gets the user's explicit approval, in their own words, before it makes a removal plan. Apply then needs the usual typed `"<id> <n>"` (ADR-0020).
- **Tools.** `group_plan_add_members` and `group_plan_remove_members` (plan only); `client_plan_onboard` takes an optional `members` list. Change plans stay release-only: `client_plan_change` takes no members.
- **Spreadsheet.** The Clients tab gets a `members` column, allowed on `onboard` rows and on a new `members` action, whose plan holds only the member steps. A `change` row with members is an error.
- **PAT scopes.** No new scope. Planning uses Identity (Read) and Graph (Read); applying uses Graph (Read & manage), which admin PATs already carry for creating groups.

## Alternatives considered

- **Members at step 4, with the group.** Rejected: members would have repo rights before branch policies protect `main`.
- **One step listing all members.** Rejected: one audit line for many access changes, and one bad user fails the rest.
- **Removal steps in any plan, or a separate removal confirmation format.** Rejected: a removal could hide among other steps; a second format forks ADR-0020 across MCP, CLI and batch apply.
- **Plan the rest and skip a user not in the organization.** Rejected: the approved plan would differ from the request, and a skipped user is easy to miss.
- **Members in change plans.** Rejected by the DevOps Engineer: change plans stay release-only.
- **User Entitlements API for the organization check.** Rejected: it needs a new PAT scope on every PAT.

## Consequences

- ADR-0018 and ADR-0022 stay accepted and are not edited. Read their member line and order as amended here.
- Onboarding plans with members are longer by one step per user. Tool descriptions say "step N of 8".
- `STOPPED_ONBOARDING` names `group_plan_add_members` as the last tool for finishing a stopped onboarding.
- Several Graph and Identities behaviours are UNVERIFIED (whether Identities finds directory users outside the organization; whether Graph Users returns 404 for them; whether Memberships - Add would add a user to the organization). They are on the server README LIVE CHECK list, and the code fails closed until they are confirmed.
- Plugin version 0.10.0.
