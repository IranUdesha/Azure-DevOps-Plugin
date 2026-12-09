# ADR-0024: Keep the Key Vault and App Configuration names in one shared variable group

- **Status:** Accepted
- **Date:** 2026-12-09
- **Decision owner:** Senior DevOps Engineer
- **Builds on:** ADR-0007 (one App Configuration store, one label per client), ADR-0008 (secrets in Key Vault via references)
- **Design:** PHR-Pipelines `onboarding/docs/specs/2026-12-08-client-initiate-design.md`, §11.6; runbook in `onboarding/README.md`, section 2

## Context

ADR-0007 and ADR-0008 move per-client values into App Configuration and Key Vault. Every release that reads them still needs the names of the two stores: `appconfig_endpoint` (client releases and Client-Initiate) and `vault_name` (Client-Initiate's tool). Client-Initiate's design put both in as release variables, and the release template would get `appconfig_endpoint` the same way (design §5.8).

As release variables, the names would be copied into every client release by the template. Changing a store would then mean editing every release definition, which is the problem ADR-0007 set out to remove.

## Decision

- **One Azure DevOps variable group, `PHR Azure Resources`**, in project `Production-Customizations`, holds `vault_name` (the vault's name, not its URL) and `appconfig_endpoint` (`https://<store>.azconfig.io`). Neither value is secret, and the group is not linked to Key Vault.
- **Linked at release scope** to Client-Initiate and, when the App Configuration read stages are added, to the release template. A template sync takes the template's release-level `variableGroups` (see `toolsets/release/losses.py`), so every synced client release gets the link.
- **No release or stage variable with either name** may remain in a linked definition, because a pipeline variable takes precedence over the group and would silently hide it.
- **Group security:** only the DevOps Engineer is Administrator; everyone else is Reader at most.
- **The group is the last step of a store change, not the whole change.** Key Vault references in App Configuration hold the full vault URI, and the service connections' roles are scoped to the current resources. A store change copies the data, re-points the references and assigns the roles first, then changes the group (runbook in the PHR-Pipelines onboarding README).

## Alternatives considered

- **Release variables in each definition** (the original design). Rejected: one edit per release to change a store.
- **Values only in the template, copied by sync.** Rejected: works only after a sync to every client, and a client that is not synced keeps the old store.
- **A Key Vault-linked variable group.** Rejected: these are names, not secrets; linking adds a dependency and a permission for no gain.

## Consequences

- One edit changes the store names for every linked release.
- **Only new releases see a change.** A classic release copies the group's values when it is created; redeploying an older release still uses the old names.
- A wrong value breaks every linked release at its next creation, so access to the group is restricted to the DevOps Engineer.
- The plugin needs nothing new: it already reads variable groups (PAT scope Variable Groups (Read)) and refuses a sync that would drop a release-level group.
- When the template is changed (design §5.8), existing client releases that carry their own `appconfig_endpoint` release variable must have it removed in the same change.
