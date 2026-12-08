---
name: client-members
description: Add users to, or remove users from, one PHR client's security group in Azure DevOps by e-mail address. Use when the user asks to add people to a client's group, give someone access to a client, or remove someone from it.
---

# phr-fleet client members

Add users to ONE client's security group, or remove them, by e-mail address. Only users who are already in the Azure DevOps organization: the plugin never invites anyone. Every target is PRODUCTION Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

The client's group is the one made from the repo template at onboarding (for example `PHR-RIL`). To add members to a client that is not onboarded yet, use `client-onboard`, which takes the e-mails as its last step. To add members to many existing clients, use `bulk-change` (the `members` action).

## Add

1. Ask for the client (`RIL`, `ril` or `PHR-RIL`; never a template) and the e-mail addresses, as a list.
2. Call `group_plan_add_members`. It saves a plan with one step per user and changes nothing. Users who are already members come back `unchanged`. The client repo's `main` must already have an enabled, blocking branch policy, because members get repo rights: if the plan is refused with "branch policies are not on main ... yet: apply policy_plan_apply first", plan and apply `policy_plan_apply` for the client (with the user's own typed confirmation), then ask again. In an onboarding plan the member steps run last and are skipped if any earlier step failed: apply the same plan again once the problem is fixed.
3. Show the plan: each user, the group, and the unchanged users.
4. **If the plan is refused** because an e-mail is not a user in the Azure DevOps organization, say which addresses, and tell the user to invite them with the appropriate access level in Azure DevOps first, then ask again. Nothing was saved. Do not drop the address and plan the rest unless the user asks you to.
5. Ask the user to type `"<plan id> <n>"`: the plan id, a space, and the number of clients it changes (1). **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves.

The first member steps are best run on the test client (`PHR-ZZTEST`) only, until the live check in the server README ("Group members") is done.

## Remove

Removal is a rare, deliberate act. **Never offer removal on your own initiative.** Do not suggest it after an add, an onboarding, a sheet or a template sync, and do not remove anyone to "match" a list.

1. When the user asks, collect the client and every e-mail address.
2. **Before calling `group_plan_remove_members`**, call `group_show` for the client so you can name its group exactly, then write out the client, that group (by name) and every e-mail, and ask the user to approve removing exactly these people from that group. Only an explicit yes in the user's own words counts. Never infer it from an earlier request, a sheet, a sync or a general wish to "clean up". If the user changes the list, ask again for the new list.
3. Only then call `group_plan_remove_members`. It saves a plan that holds only removals, titled `REMOVE members ...`, naming each user and the group. A user who is not a member comes back `unchanged`; if nobody is a member, there is nothing to change.
4. Show the REMOVE plan and check it names the same group and the same people the user approved: compare the group named in the plan with the group you named before asking, as well as every person. If either differs, do not go on.
5. Ask the user to type `"<plan id> <n>"`. **Never fill it in yourself.** Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves.

## After apply

Re-plan with the same tool: every user should come back `unchanged`. Removing a member takes away what the group gave them (repo, CI and release access); it does not remove them from the organization.
