# Automation Operator Checklist

Source publication does not configure GitHub. Verify the exact repository,
resolved action revision, callers, permissions and hosted state before enabling
an effect. Source on protected main is active at merge. Product deployment and hosted settings retain their own authority.

## Human Merge Boundary

- Require pull requests, current-base checks and `CI` on protected branches. Require exact
  current-head human approval and stale-approval dismissal outside Renovate's eligible
  PRs into `dev` under REQ-024. Keep scanning and merge-shape protections independent.
- Preserve personal human merges for all branch promotions, including separate security
  projections to main, exceptional CI overrides and changes to review or merge authority.
  This includes its protections, requester, proof producer, caller and enrollment.
  Keep merge queues disabled.
- Inventory consumer workflows before merging changed action interfaces.
  Reconcile callers, queued runs and credentials of removed merge automation.
  Remove unused merge credentials only after verifying their consumers; retain
  separately authorized proposal, tag and deployment identities.
- For a repository missing CODEOWNERS, the human reviews the bootstrap's exact
  head and performs the merge, then verifies the merged file and ruleset.
  GitHub reads CODEOWNERS from the base branch; a new file cannot enforce itself.
- Keep private keys in their scoped secret source and protected environment.
  Agents receive no operator SSH key, personal token or human credential.

### Team review for repository-owned CI

The shared policy action reads the [central enrollment](../actions/ci-alphaapps-policy/team-review-repositories.json)
from its own release. This list selects the ownership check in repository-owned CI.
The [organization baseline catalog](../actions/ci-org-baseline/enrollment.json)
separately selects centrally produced CI. Each ownership entry has a canonical
`repository`, its numeric `repository_id` and the destination `branches`
(`dev`, `staging` or `main`). Unlisted repositories and branches use the existing
CODEOWNERS check. Consider disclosure before adding a private repository to this public list.

1. Keep CODEOWNERS in place. The settings owner requires the independent
   [review workflow](../.github/workflows/verify-team-review.yml) from this
   repository's protected main on each selected destination. The verifier also
   supports existing reusable callers. Its PR branch filter suppresses ordinary
   source PR runs from a proposed ref. GitHub ignores that filter for ruleset runs.
   [GitHub ruleset workflow event handling](https://docs.github.com/en/enterprise-cloud@latest/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/troubleshooting-rules#supported-ruleset-workflow-events)
   Verify the effective organization workflow rule reports its exact repository ID, path and
   `refs/heads/main` with no fixed SHA. If GitHub returns another representation,
   retain the existing check until the binding is qualified.
2. Qualify a real PR with the product CI and the required workflow. Verify the
   intended human team, write access, all-file coverage and bypass settings. Verify that an
   eligible approval satisfies the review rule on the current head. With an identity subject
   to that rule, verify that missing or ineligible approval blocks the merge. Repeat after
   a changed commit, an empty commit, a base merge and an
   identical-tree rebase. Each new head must require fresh approval. Hold enrollment
   if any case fails. Verify removing or replacing the product caller cannot satisfy
   the independently required workflow. Check the existing job token can read
   contents, PR metadata and effective branch rules. Retarget an open PR between
   protected branches and verify the newly targeted base requires current evidence.
3. Enroll only the qualified branches via a human-reviewed change here. Verify a
   current PR and protected-branch push, then remove the consumer file in its own PR.
   Inventory the consumer's workflow triggers. Only PRs targeting selected branches
   and pushes to those branches use team review. Feature pushes and PRs targeting
   unselected branches still need the file. Unsupported events on a selected branch
   refuse verification. If the head, base or push tip moves, qualify the new
   integration or current push. Replaying an obsolete event cannot refresh it.
   The product action verifies configuration in the caller's job. The separate
   required workflow binds its own source commit. Before Leo merges to `main` or `staging`,
   verify exact-head `human-approvers` approval, including when he acts as an administrator.
4. To reverse enrollment, restore and verify the canonical CODEOWNERS file and its
   enforcement first, remove the central entry second, and retire the required
   workflow rule last. Keep the published verifier available at its qualified path
   until every rule requiring it has been retired or migrated.

### Native auto-merge

At cutover, disable GitHub native auto-merge (`allow_auto_merge`) in every repository
and reconcile previously armed requests. Keep merge queues disabled. Renovate merges
its own eligible dependency PRs into `dev` through the PR merge API. Every change to `main`
requires a PR that Leo reviews and merges.

For historical native merges, the read-only observer reconciles an existing receipt
with the actual PR and merge commit.

```bash
python3 -I -B actions/native-auto-merge/observe.py OWNER/REPO PR_NUMBER MERGE_COMMIT
```

### Emergency route to main

Use this procedure for a production emergency on any adopted direct or staged route.
After Leo merges `.github` PR #149, he creates the live organization branch ruleset as part of
the `dev` twins rollout. Target `hotfix/**/*` and `revert/**/*` across all repositories.
Enable **Restrict creations** and **Restrict updates**. Grant **Always allow** only to
`@ForgingAlpha/human-approvers`. Verify the ruleset is active for both single-level and nested
branch names before using the route. It grants no bypass on `main`.

Check the effective rules for the target with `GET /repos/ForgingAlpha/<repo>/rules/branches/main`.
Inspect `parameters.require_last_push_approval` on every `pull_request` rule, including inherited rules.
For Leo's approval alone to count after he pushes the branch,
**Require approval of the most recent reviewable push** must be off in every applicable ruleset.
If it is on, another eligible human must
approve the latest push, even when the App opens the PR. To use the single-approver procedure,
Leo must turn off that option in each enforcing ruleset and verify the effective rules again.
Keep exact-head team approval and the other `main` protections in force. On December 10, 2026,
the App saw this option on in `main-quality-github` (`25796088`) on `.github/main` and off on
all four repositories assigned a direct release route.

1. On sites that deploy every push to `main` through Cloudflare Workers Builds, Leo rolls back
   the deployment first. Merge the revert or hotfix before anything else lands on `main`.
2. Leo declares the emergency by pushing one small fix or revert to a same-repository
   `hotfix/<slug>` or `revert/<slug>` branch. For a revert, use the slash form. GitHub's
   **Revert** button creates `revert-<n>-<branch>`, which the emergency check rejects.
   The `forgingalpha-agent-credential` GitHub App opens the PR from Leo's branch to `main`.
   Leo reviews the exact head and personally merges with team approval, strict current-base `CI`,
   CodeQL, Copilot review, resolved threads and a merge commit. Agents never push to `main`.
3. Immediately after the merge, the App cuts `backmerge/<slug>` from current `dev`, applies only the
   reviewed fix or revert (for example, `git cherry-pick -m 1 <emergency-merge-sha>`), and opens a catch-up PR to `dev`.
   Resolve any conflicts on that branch and verify the PR diff contains only the emergency change.
   Land the catch-up PR before the next promotion.

## Shared Checks, Main Source And Recovery

- Require complete exact-head CI, coherent candidate and affected-consumer checks,
  and authorized human review before the protected source merge. Main membership
  makes the shared source active. Keep post-merge failures visible; there is no
  tag promotion, recurring source repin or post-merge source acceptance.
- Preserve all external Action SHA pins, license/vulnerability checks and exact
  runtime catalogs and locks. Internal callers use canonical
  `ForgingAlpha/.github` spelling with literal `@main`. Inventory and migrate thin
  consumer references through their own reviewed PRs; local inventory does not
  prove hosted organization coverage or completed migration.
- Retain defining workflow SHA or native per-job Action acquisition SHA, consumer
  revision, source fingerprints and outcome. A latest-main provenance lookup is
  dependency-source evidence, not an executed-source receipt. Qualify actual
  dependency-review main record shape and deployed runner/cache behavior before
  claiming universal composite coherence. Do not validate a local/SHA candidate
  parent against nested live-main helpers as if they were the same candidate.
- Confirm dependency graph, dependency review and the required Code Security
  entitlement in private consumers. Qualify actual PR dependency output before
  requiring the gate. Unknown records and API failures refuse without tag fallback.
- Recover shared source with a checked corrective or revert PR, exact-head human
  approval and protected merge into main under REQ-024. Retain before/after commits, affected runs
  and outcomes. A whole-policy revert can restore withdrawn catalog approvals;
  disclose that effect and choose a forward fix when withdrawal must persist.
- Retired v1 promotion/rollback workflows do not write tags or select fallback
  source. Preserve historical refs and evidence; source retirement grants no tag
  deletion/movement, credential change or protection write authority.
- Verify the repository ID and its adopted route under [REQ-027](../README.md#req-027---uniform-proposal-admission).
  Exercise task-to-dev and the exact website dev-to-main release. For a paid
  production app qualify the release claim, frozen dev snapshot, staging task,
  current staged candidate, isolated environment and staging-to-main release.
  Pending launch, keep ordinary development on dev. Shared tooling retains its
  main-only task path. Check refusal for an unknown identity, an undeclared
  target and an attempted paid-release shortcut. Preserve push/security/check
  consumers, exact human review and applicable protected merge controls when qualifying a route.

## Security Classification And Projection

- Check the repository default and the adopted release route. On a dev-first route with a `main` default, verify the fix lands in `dev` before promotion and the original Dependabot PR stays unmerged. With a `dev` default, verify the deployed dependency version after promotion even if the alert has closed. For an urgent fix, verify Leo's emergency merge and the catch-up PR into `dev` under REQ-027.
- Resolve the protected security source target under REQ-013 and qualify its
  actual caller, proof and observation path before enrollment. The governing
  direct-main path does not establish an implemented or qualified direct-source
  wrapper/observer; unavailable prerequisites stop the affected security flow.
- Install the security App whose public ID is pinned by the released policy.
  Consumers cannot select a different trust identity. Give it no branch merge
  bypass. Keep its key out of general agent launchers and unrelated workflows.
- Install the default-branch caller for `security-patch-classification`. Its
  unprivileged preflight binds the exact trusted CI workflow/run/repository and
  Dependabot PR/base/head. It receives read access only, with no environment,
  secret, checkout, cache or PR artifact. Preflight is not full GHSA classification.
- In the separate branch-restricted security environment, grant classification
  only the required metadata, Actions, content, PR and alert reads plus check
  writes. Re-prove the complete official GHSA set and exact allowed patch before
  writing. Serialize by repository and source head without cancellation.
  Require classification before the protected source merge; an identical retry
  preserves its completion time and cannot manufacture pre-merge evidence.
- Before Leo merges a Dependabot security source PR, verify classification, passing CI and
  successful trusted aggregate CodeQL on the exact source head. Accept a neutral CodeQL
  result only when classification proves a lockfile-only patch and the trusted check's output
  and sole PR pointer match the specified no-configurations-found condition. [REQ-013](../README.md#req-013---immediate-security-updates)
- For a `dev` source, verify designated human review of the exact head before Leo personally
  merges the PR. On a main-only route, Leo reviews and merges the `main` source. Verify the source merge has ordered
  parents `[classified base, head]` and the classified head tree. Record the actual merge actor
  and time. Later unrelated `dev` movement is allowed for a separate-dev source.

### Separate-dev source and production projection

These additional steps apply only when the classified source merges into dev. The current legacy
projection observer recognizes a human source merge or a qualified historical native merge.

- Enroll `security-patch-projection` with only the nonpersistent-branch, check and
  draft-PR writes it needs. Serialize by repository, target and lock path.
  Verify exact source preimages, approved manifest/lock paths, complete file
  enumeration, fixed-App attestation and sole-lock ownership.
- Exercise lost-response retries for ref, check and draft-PR creation. Only
  exact existing state may be adopted. Wrong or missing objects, moved bases,
  duplicate/conflicting checks, tombstoned PRs and competing lock proposals
  must fail without update, deletion or duplicate creation.
- Run `security-patch-verification` with a read-only security token. Require
  fresh strict target CI, trusted CodeQL, complete provenance, the expected
  tree and exact synthetic merge parents. Reject armed native auto-merge.
  Draft creation precedes these review gates; it does not need approval or
  checks that exist only after creation.
- An applicable authorized human approves and merges the exact production
  proposal. A read-only push observer calls `verify-post-merge` with its PR and
  actual merge SHA, deriving expected parents/tree from the trusted attestation.
  Where the product requires deployment, verify that the independently triggered
  deployment reports that same revision;
  post-merge observation is not a gate on a concurrently starting deployment.

### Direct-main source observation

- On a main-only route, the eligible default-main security source is the production proposal. Verify
  its source classification, exact-patch proof, strict current-base CI/CodeQL,
  exact human approval and an attributed source merge under REQ-024. Do not create a second source merge,
  projection PR or projection attestation.
- Qualify a read-only observer that binds the actual main push, merged source PR
  and current main ref, then re-proves the source classification and its time,
  classified base/head, actual merge actor, ordered parents, source-head tree and official
  advisory association. Do not manufacture missing classification after merge or
  call the projection-only observer with invented attestation evidence.
- Where the product requires deployment, verify its exact main merge revision
  and tree. Deployment may start concurrently with observation; observation adds
  no shared-source activation gate.

### Failure handling for both paths

- On conflicting preimages, incomplete evidence, failed checks or deployment
  failure, stop the affected operation visibly. Do not promote unrelated `dev`
  work, regenerate locks in a privileged job, or silently roll back to a
  vulnerable revision.

## Dependency Proposal Enrollment

**Organization-wide Renovate setup.** Reconcile every non-archived ForgingAlpha repository with the Mend installation on **All repositories**, including forks, new repositories, transfers and unarchives. Investigate every missing or silent job. Dependency CI requires a root `renovate.json` that extends an approved preset until hosted inheritance is verified.

1. Publish the [inherited configuration](../templates/renovate/org-inherited-config.json) on the default branch of `ForgingAlpha/renovate-config` as `org-inherited-config.json`. The template extends the shared weekly preset and sets `onboarding: false` and `requireConfig: "optional"`. Keep existing wrappers through cutover. [Mend inherited config](https://docs.renovatebot.com/mend-hosted/hosted-apps-config/#inherited-config) · [Renovate configuration modes](https://docs.renovatebot.com/self-hosted-configuration/#requireconfig)
2. At the organization level, enable **Automated PRs** and **Disable Repo-level Override**. Turn off **Silent mode**, **Require config file** and **Create onboarding PRs**. Verify effective settings on existing repositories. [Mend portal configuration](https://docs.mend.io/integrations/latest/configure-github-cloud-for-sca)
3. Before releasing CI that accepts a missing weekly wrapper, verify a hosted run on a non-fork with no config. Confirm Mend loaded the weekly preset, processed the default branch interactively and kept automerge off. Verify an active fork with `"forkProcessing": "enabled"` in root `renovate.json` and verify a qualified `renovate-dev` repository separately. Check new repositories against the same policy even when they have no dependencies yet. [Mend fork processing](https://docs.renovatebot.com/mend-hosted/hosted-apps-config/#fork-processing)

**One-time organization ruleset cutover (Leo).**

1. Turn off `allow_auto_merge` in every repository where it is enabled, including main-only
   repositories. Reconcile armed native auto-merge requests, read back each setting and keep
   merge queues disabled. As an organization admin, export originals `25795345` and `25795380`
   with `GET /orgs/ForgingAlpha/rulesets/{ruleset_id}`. Keep the full `bypass_actors` array in each export.
   Check that the `OrganizationAdmin` row is `pull_request` on `25795345` and `exempt` on `25795380`.
   Save effective rules on one repository with `dev` and one without it, including existing
   `main` and `staging` branches.
2. Create the active organization branch ruleset `renovate-branch-integrity` for all
   repositories (`~ALL`, no exclusions) and only `refs/heads/renovate/**/*`. Restrict
   creations and updates. Grant **Always allow** only to Mend Renovate (Integration `2740`)
   and organization admins. Record its ID and verify coverage on single-level and nested branches.
3. Leo merges control-plane PR #618, which amends ASR-AUTH-005 and ASR-AUTH-006.
4. Create two active organization branch rulesets targeting all repositories (`~ALL`) and
   only `refs/heads/dev`, with both exclusion lists empty. Copy the complete pull request
   rule from `25795345` into `dev-human-review` and the update restriction from `25795380`
   into `dev-update-authority`. Configure the complete bypass lists as follows.

   | Actor type | Actor ID | `dev-human-review` | `dev-update-authority` |
   | --- | --- | --- | --- |
   | `OrganizationAdmin` | `null` | `pull_request` | `exempt` |
   | `Integration` (Mend Renovate) | `2740` | `pull_request` | `pull_request` |
   | `Integration` (Dependabot) | `29110` | `pull_request` | `pull_request` |

5. Export each twin with the same admin API request. From the reviewed #149 checkout, use jq 1.7 or later to run
   `jq -es -f actions/ci-org-baseline/scripts/compare_dev_ruleset.jq ORIGINAL.json TWIN.json`
   on each pair. Both comparisons must return `true`. They check the name, target, enforcement,
   complete selectors, rules and all three actor tuples. Record both IDs and exports.
   A read-only API response can omit actors.
6. Verify overlap on both samples. On the repository with `dev`, verify both originals
   and both twins apply to `dev`, with team `20299307` required for all files. On the other
   repository, neither twin may apply to an existing branch. Compare existing `main` and
   `staging` protections with the exports and check selectors for absent branches.
   On every existing `dev` branch, check that rules independent of the twins require thread resolution
   and CI (`18680561`). Verify neither App can bypass these controls, scanning or deletion and force-push
   protection (`14931744`). Before enabling Renovate merges, also verify strict CI, the required workflow
   and merge commits (`29025418` where applicable).
7. Leo merges `.github` PR #149, then creates the branch ruleset in [Emergency route to main](#emergency-route-to-main).
   Record one passing required `verify-team-review` run on
   an `alpha-platform` PR targeting `dev` under ruleset `28114805`, using the merged verifier.
   Keep the originals on `dev` throughout the pilot. The pre-#149 verifier requires `25795345`
   and the merged verifier requires the new review twin.
8. After that run passes, confirm the independent controls in step 6 still cover every existing `dev`
   branch, then remove only `refs/heads/dev` from `25795345` and `25795380`.
   Repeat the effective-rule checks. Confirm the twins supply review and update authority on
   `dev` and the originals retain the saved rules and actors on `main` and `staging`.

To roll back, restore both originals from the exports and verify overlap. Retire the twins
only once the verifier on `main` and its callers support `25795345` alone on `dev` again.
Verify the restored effective rules.

**Per-repository preset and merge checks.**

- When an active repository with protected default branch `dev` adopts `renovate-dev`, use the one-line
  root wrapper `{ "extends": ["local>ForgingAlpha/.github:renovate-dev"] }`.
  Before enrollment, verify that workflows defined on `dev`, including default-branch event handlers,
  cannot read deployment or production secrets and that production environments are restricted to `main`.
  Keep any runtime profile assignment in `.github/update-policy.json` and verify its
  ordinary base is `dev`. Both coverage and ownership require this default for the dev wrapper.
  Keep the dependency graph and alerts enabled. Retain a security-only Dependabot YAML when
  security updates need private `registries` or other settings. Each update block must set
  `open-pull-requests-limit: 0` and omit `target-branch`. Keep Dependabot security updates enabled until a hosted run shows Renovate
  opening a lockfile-only PR for a transitive npm alert. Verify Mend can read the alerts
  and opens a security PR without a release age.
- Confirm `allow_auto_merge` is off in repository settings and merge commits are available.
  Main-only shared repositories stay on the weekly policy.
- On an adopted direct or staged route, have Leo push a same-repository `hotfix/check-<date>`
  branch and have the App open the test PR from that branch into `main`. Record the passing CI merge-flow
  step and close the PR unmerged. Check that `revert/<slug>` uses the same route
  and that `backmerge/<slug>` starts from current `dev` and carries only the reviewed fix back into `dev`.
- Before enabling merges, reconcile any manual or agent commits on existing Renovate branches.
  Verify `renovate-branch-integrity` permits only Renovate and organization
  admins to create or update refs matching `refs/heads/renovate/**/*`. Resolve a broken bump through a
  separate human-reviewed fix PR into `dev`, then let Renovate rebase. Check a
  Renovate-authored PR from its guarded branch can merge only as a merge commit
  on a current base with resolved threads, green `CI` and every required workflow.
  Confirm no bypass on quality, scanning or branch-safety rules.
- Verify Tuesday batch creation and that each eligible major automerges into `dev` in a separate PR after 30 days. Check that
  GitHub Actions minor and patch updates automerge after 3 days. Confirm each GitHub Actions
  `pin`, `pinDigest` or `digest` update opens in a separate PR without a release-age wait
  and awaits human review, including SHA changes caused by a moving `# v4` tag.
  Check that each package replacement also opens a separate PR for human review.
  Open dev PRs may rebase after the window.
  Revalidate the release batch if a Renovate merge advances `dev` during a hold. To freeze
  production, hold the promotion PR for the adopted release route. Review the dependency changes
  on each required promotion PR. On direct-release sites, verify CodeQL, Copilot review and the
  release browser matrix on the `dev` to `main` PR. Renovate PRs into `dev` for routine updates
  and `vulnerabilityAlerts` security fixes defer required CodeQL until that promotion. For each
  Dependabot security PR into `dev`, including during updater overlap, verify the REQ-013 CodeQL
  result on its exact source head before Leo merges it. Workers Builds deploys only `main`.

For repositories on the weekly policy, verify the following.

- Confirm the ordinary updater target against REQ-027, the current default/update
  coupling and the separate security target. Reconcile conflicts through the
  owning qualified transition; this checklist chooses no new default branch.
  Confirm required exact human review and protected merge gates. Verify that the
  organization's Mend Renovate App installation can access the repository.
- Check the hosted job's resolved preset, managers and default branch. Check the
  required root wrapper against the [consumer examples](../README.md#dependency-and-security-flow).
  Existing consumers may retain the
  `renovate-weekly` alias, an explicit matching base, and reviewed package splits.
  Keep the local update-policy file for an assigned runtime profile. Reconcile
  existing updater PRs at cutover so each dependency has one ordinary updater.
- After the shared preset reaches protected `main`, inspect the effective config
  and run history in Mend. Verify both preset names resolve to the same weekly
  policy. Record the target, run times, pending-age decisions, batch branch and PRs
  across two separate weekly windows on the rollout pilot. Compare the observed
  behavior with [REQ-012](../README.md#req-012---normal-update-cooldown).
  Verify eligible updates join the open batch during Tuesday 00:00–06:00 in
  `America/New_York` and automatic batch updates wait outside that window.
  Review the batch after 06:00. Merging earlier can lead to a second batch PR.
  Check that majors and initial pins stay outside the group. Confirm proposal
  limits, runtime and first-party Action exclusions, and disabled Renovate
  `automerge` and `platformAutomerge`.
- At setup and cutover, verify the dependency graph and Dependabot alerts are
  enabled. For `renovate-dev`, verify any Dependabot YAML is security-only and its private registry settings
  are preserved. Keep Dependabot security updates enabled until the [hosted pilot meets REQ-013](../README.md#req-013---immediate-security-updates).
  Confirm required CI detects exactly one update owner for every dependency surface.
- Outside `renovate-dev`, verify that Dependabot security updates are enabled. An organization security
  configuration can apply these settings to selected existing repositories.
  Setting a default for newly created repositories is a separate administrator
  decision. Check supported manifests on the protected default branch, the
  security PR target and the production route. Each local Dependabot block
  must set `open-pull-requests-limit: 0` and omit `target-branch`. Verify
  coverage for each ecosystem and directory, including documented exceptions.
- Outside `renovate-dev`, when a new repository gains a package, image or externally versioned Action,
  use the [enrollment templates](../templates/dependabot/README.md) to configure its ecosystems and manifest paths.
- Runtime profile enrollment validates the exact central assignment and locked
  consumer projection. Do not claim automatic runtime projection writes until
  the constrained resolver, writer and rollout gates are qualified. Record
  temporary exceptions with scope, owner, approval revision and expiry.

Agents prepare reviewable source and commands. Humans retain exact PR approval, personal merges for the manual lanes,
credential and ruleset changes, and consumer settings transitions. Source recovery follows REQ-007.

## Organization-Required Documentation Pilot

The source implementation does not save settings. Use the authorized protected
operator path; an agent must not borrow a human browser session or credential to
perform reserved protection writes. Preserve the existing status, scanning, review,
update, deletion and non-fast-forward requirements throughout.

### Retiring a documentation bootstrap branch in favor of a product producer

1. Before changing protection, the protection operator records every rule in force on the branch,
   including review, code scanning where required, status checks, updates,
   deletion and non-fast-forward updates. List the organization's and repository's rulesets in every
   enforcement state (active, evaluate, disabled), and inspect consumer workflows for any
   local CI trigger. Record each ruleset's
   repository and branch targets and bypass actors. Confirm the product producer
   is enrolled for the branch and trace its triggers. If the effective branch
   rules do not show which rule dispatches the product workflow, identify that
   rule from the full list. Before saving any change, qualify the product producer
   for equivalent coverage and inventory all consumers of the `CI` result.
   Reconcile or retire any evaluate-mode or duplicate trigger so exactly one
   active required workflow produces `CI` after the handover.
2. Keep a required workflow on the branch throughout the handover. If the
   bootstrap ruleset targets only this consumer branch, replace its required
   workflow with the product workflow in one save. Keep strict `CI` bound to
   the same integration.

   If the ruleset has other targets or a single save is impossible, hold merges
   to the branch. If the product producer's ruleset targets only this consumer,
   add the branch there. Otherwise, use a consumer-scoped product ruleset.
   Ensure the product ruleset requires strict `CI` bound to the same integration
   and grants no extra bypass actors.
   If the bootstrap ruleset also covers other branches of this consumer, split it
   first so those branches keep their own bootstrap rule. Once the product
   workflow is required, immediately remove the consumer from the bootstrap
   ruleset scoped to the retired branch alone.
   Requiring both workflows during this brief overlap fails closed.
3. Read back the effective rules for every branch of this consumer. Confirm
   each other branch of this consumer still requires its previously required
   workflow (the bootstrap only where it was required). On
   the handed-over branch, confirm the product workflow is the only required
   workflow that produces `CI` and strict `CI` still requires the expected integration.
   Verify every other rule recorded in step 1 remains in force (code scanning applies
   only where it was required before). Read back each changed ruleset and verify its intended enforcement
   state (active where it must enforce; retired triggers disabled or removed), the intended repository and branch targets for each, and unchanged
   bypass actors. Confirm the product ruleset grants no bypass actors beyond
   those already authorized for the branch.
4. Observe a fresh pull request run targeting the branch. Trigger it with a new
   head commit or by closing and reopening the pull request. A job re-run reuses
   the original workflow SHA. Confirm the product workflow ran exactly once as
   the required workflow at its protected source ref and produced the single
   `CI` check. Verify the bootstrap did not run and no other producer reported
   `CI`. On any mismatch in the readback or the run, restore the rules recorded
   in step 1 and do not merge.
5. Only after the ruleset readback and fresh run confirm the handover may the
   enrollment change retiring the bootstrap entry merge. After this merge, recovery needs
   a reviewed revert of the enrollment change; restoring the ruleset alone is not sufficient.

### Documentation bootstrap qualification

1. Verify the exact current protected `.github/main` source and pre-merge check/
   review evidence. For the one authorized selector transition, capture and compare
   the complete current rule against expected-old state. Replace only its shared
   workflow source selector with `main`, preserving workflow path, repository and
   branch selectors, CI App binding, strictness, bypasses, creation flags and all
   inherited controls. Stop on stale or unknown state; read back an outcome-unknown
   save before any retry. Verify the full saved rule and effective dev/main rules.
   Future protected main merges do not require selector repins or source activation.
2. Select only repositories and branches covered by both the approved source
   enrollment and the operator task’s authorized target scope.
   Before adopting a new documentation enrollment, retain existing enforcement and run a separately
   authorized, nonenforcing evaluation pinned to the exact checker and catalog
   commit. A workflow already following shared `main` uses the new enrollment at
   the protected merge. For a first documentation-only promotion, verify the
   site's exact converted `dev`, empty sole-root `main`, approved dual-branch
   README scopes and direct route. Verify the reviewed enrollment on protected
   shared `main` before relying on it. Qualify the effective team review on target `main`,
   current-base CI, scanning and the required workflow producer. Qualify a personal
   merge method that preserves the reviewed tree and permits the next ordinary
   release. A merge with the empty `main` and reviewed `dev` as its two ordered
   parents preserves both tree and ancestry. Record the permitted method, and
   verify the actual parents and tree after the human merge. Other repositories
   and branches need their own approved enrollment and qualification. Exclude the
   defining `.github` repository. Its skipped non-consumer
   job is not a pilot pass; all-skipped required-workflow semantics are unqualified.
   Distinguish workflow names from check-run names: the source workflow is named
   `Organization Baseline`, while its currently skipped check retains the
   unevaluated naming expression and supplies no `CI` result.
   Keep separate product `CI` requirements when an application profile is proposed.
3. Qualify the actual read-only Actions token's effective-rules read and the job
   identity fields. The defining source comes from `toJSON(job)` at step scope.
   Missing fields fail. The public context documentation contains inconsistent
   availability wording; local expression/parser tests are not runtime proof.
4. Read back actual selectors, expected CI producer bindings, strict current-base
   policy, team eligibility and bypass actors. The sampled team configuration
   matches Team `20299307`, one approval, stale dismissal and literal `*`; the
   string alone proves no complete-change coverage. Demonstrate review requirements
   on root and nested documentation paths. A coverage failure returns to preparation
   for a Material revision rather than silently changing the admitted pattern.
5. Observe an already-open PR and an App-created PR executing this exact source
   and consumer head. Newly adding a rule does not trigger an existing PR: use an
   authorized update/reopen. Record check identity and mergeability without an
   agent merge attempt. Confirm the enrolled target's executed job actually reports
   `CI` and satisfies the selected required workflow. The skipped source run does
   not establish target job-name evaluation. Exercise valid pass, deliberate invalid block and repair
   pass, including attempted consumer skip, executable config and application input.
6. Qualify source recovery through a checked human-reviewed corrective or revert
   PR and protected merge into main, recording the new exact commit and affected valid
   pass and known-invalid block outcomes. If restoring a checker that lacks the
   first-promotion guard, restore dev-only enrollment before or in the same
   protected merge. Verify that the recovered checker and catalog together admit
   valid development documents and refuse the legacy first promotion. Failed, cancelled, skipped or unexecuted
   runs are not recovery. Keep main as the active selector; do not repin a historical
   source or move a tag. If the initial consumer settings transition fails, restore
   its exact captured pre-transition configuration through the separately authorized
   human path. Compare expected-old state, reconcile an outcome-unknown save before
   retrying, and read back every original protection. Settings restoration is separate
   from shared source recovery and cannot waive existing required checks.
7. Retain exact saved configurations, source/consumer SHAs, API/check identities,
   findings and recovery records. Bind qualification to the profile and shared
   behavior exercised. Before additional enrollment, verify that profile's
   complete required pilot case set from steps 3–6 and its shared dependencies,
   including App-created/already-open triggers, attempted skip/configuration/
   application-input refusal and observed valid-pass/invalid-block source restoration;
   then qualify the new target's identity, current head/base, token access, result
   producers and protections. Do not treat a previous branch's content evidence as
   the new branch's required check result.
8. Review the impact of changes to shared checking sources, selection, permissions,
   runner assumptions and other common inputs; qualify all affected profiles. Retain
   the assessment in the existing task or proposal record, with independent verification
   of Material affected-scope, unrelatedness, no-change and scope-exclusion judgments.
   Bind complete consumer candidate/base inputs and checking-source before/after revisions.
   Unknown impact requires conservative validation or blocks the affected rollout.
   Retire consumer common calls only after independent verification that the central
   gate covers their complete obligations. The actual hosted Rust target remains
   required for Rust and shared behavior affecting it; documents cannot substitute
   for that evidence. One target does not complete the whole pilot, while missing
   unrelated-profile evidence does not block an otherwise qualified profile.
   Transitioning this documentation repository to application code still needs an
   explicit product profile and its meaningful checks; the documentation gate
   intentionally refuses that code until the transition.

The profile admits JSON only at `docs/governing-source-bindings.json`,
`docs/changes/site-foundation/production-preparation/governing-source.json`, and
`docs/changes/site-foundation/production-preparation/retained-inputs.json`. These
are parsed data, not grants or instructions to retrieve their referenced material.
The legacy layout requires the standalone governing trio, tracked `PROJECT.md`
and the two root instruction links to `PROJECT.md`. Both links must point
literally to that tracked regular file. The converted layout requires the four-section root README, its
source manifest and both native instruction entries. The regular `AGENTS.md`
must contain the approved README pointer. `CLAUDE.md` may contain that same
pointer or link literally to `AGENTS.md`. Competing `PROJECT.md`, other links and
executable modes fail admission for the converted layout. Every input must match
the selected Git blob, and untracked inputs, including ignored files, fail.

## Full Application Profile Entry and Recovery

Use the [owner contract](../actions/ci-org-baseline/README.md) for exact schema and
interfaces. Source qualification alone does not authorize a hosted change.

1. Retain complete consumer tree/base, product-owned required static/test obligations
   (including an attributable explicit no-tests decision when applicable), actual
   runtime assignment and complete current release-route declaration.
   Confirm all tracked Markdown meets the central rules and byte limits; retain any
   additional product rules as selected static checks. Unsupported workspaces, missing
   inputs or unknown scope block that consumer rather than select bootstrap.
2. Inventory actual consumers of CI: security paths/wake events, push requirements,
   CodeQL, release controls, existing result producers and protection. Consumers whose
   local-CI security or required push contracts cannot be preserved retain their caller.
   Do not treat a fixture or a matching team ID as hosted qualification.
   Reusable-workflow jobs, unresolved dynamic names and any independent literal `CI`
   producer (including manual-only workflows) are admission exclusions. Organizational
   probe wrappers must be reconciled before activation rather than silently skipped.
3. Qualify the stable repository/branch and exact legacy workflow path/job/blob under
   the distinct qualification result. Observe valid, invalid and repaired revisions,
   App-created and already-open heads, moving current bases and controlled source
   restoration without weakening existing required CI or human review.
4. Before central-product cutover, capture the exact selectors, old/new producer,
   current retirement head/base and recoverable caller source. Preserve a separately
   required common baseline that refuses stale dual-producer heads, even if either CI
   passes. Keep strict current-base protection and required product CI throughout.
5. Before retirement, recovery restores the captured qualified configuration. After
   retirement, restoring the caller additionally requires its reviewed and merged
   source change and observed valid-pass/invalid-block behavior. A settings revert or
   failed/cancelled/skipped/missing restored run is not recovery. Reconcile unknown
   effects before retrying.

Runtime assignments retain their current catalog. Actual Rust backend/lock/tool selection,
consumer route/review scope and hosted results still need their own evidence.
The release-owner evidence needed for paid staging and the numeric-tool update-coverage gap remain explicit.

The historical retained Q6 source B was adopted `97a8a94c884f43c039278d117d0d9313d1465ec9`:
its baseline job produces bootstrap `CI`. This candidate moves `CI` to the final
result job and names the common job `Organization Baseline`. The one authorized consumer selector transition must reconcile
that topology with required checks and restoration expectations, then qualify both
check identities on the exact target. Source on main is already active after human
merge; consumer settings qualification is a separate obligation. Existing Q6 results cannot
prove the candidate topology.

Before any application enrollment, execute the actual pinned mise setup, owned locked
install, fresh clean-tree admission and full Astro static/test sequence on an eligible
locked fixture. Record installation side effects and repair any unsupported output;
mocked command success is insufficient. `MISE_TRUSTED_CONFIG_PATHS` is exported as the
workspace root, while setup executes in the trusted source directory. Runtime version
and projection validation are separate from runtime-owner binary/backend provenance.
Consumer actionlint ignore configuration remains inherited behavior; the independent
Python safety checker still applies in full.

The candidate's trusted baseline metadata job alone declares `checks: read` for the
existing canonical security verifier; product jobs retain their narrower read scope.
Source qualification does not activate a consumer security pipeline or change its
credentials, installation, protections or bindings. Required hosted source CI,
including `shellcheck -S style` for all extracted helpers, remains pending. Bash syntax
and actionlint with ShellCheck disabled do not waive that mandatory gate.
