---
name: client-inspect
description: Show the current state of a PHR client in Azure DevOps (repo, CI, branch policies, groups, release pipeline, its difference from the release template and its last runs), read-only. Use when the user asks what a client has, whether it is set up, or how it differs from the template.
---

# phr-fleet client inspect

A read-only overview of one client. Nothing here changes Azure DevOps. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`.

## Steps

1. Call `client_inspect` for the client (`RIL`, `ril` or `PHR-RIL`). It runs the repo, CI, policy, group, release and release-diff checks in one call, adds a last runs line (the latest CI build, the latest release and the client's Onboarding release state: ids and states only), and reports facts, not pass or fail.
2. For more detail, use `repo_show`, `ci_show`, `policy_show`, `group_show`, `release_show` and `release_diff`. For the runs, use the `client-runs` skill (`run_list`, `run_show`, `run_explain`).
3. Explain what is there, what is missing and what differs from the template, in plain words. Secrets are masked; never ask for them.
4. If something is missing or different, suggest the right skill: `client-onboard` for a client that is not set up, `client-change` for a release that drifted, `bulk-change` for many clients. Do not plan or apply from this skill.
