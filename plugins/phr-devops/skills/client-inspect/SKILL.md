---
name: client-inspect
description: Show the current state of a PHR client in Azure DevOps (repo, CI, branch policies, groups, release pipeline and its difference from the release template), read-only. Use when the user asks what a client has, whether it is set up, or how it differs from the template.
---

# phr-devops client inspect

A read-only overview of one client. Nothing here changes Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-devops:setup`.

## Steps

1. Call `client_inspect` for the client (`RIL`, `ril` or `PHR-RIL`). It runs the repo, CI, policy, group, release and release-diff checks in one call and reports facts, not pass or fail.
2. For more detail, use `repo_show`, `ci_show`, `policy_show`, `group_show`, `release_show` and `release_diff`.
3. Explain what is there, what is missing and what differs from the template, in plain words. Secrets are masked; never ask for them.
4. If something is missing or different, suggest the right skill: `client-onboard` for a client that is not set up, `client-change` for a release that drifted, `bulk-change` for many clients. Do not plan or apply from this skill.
