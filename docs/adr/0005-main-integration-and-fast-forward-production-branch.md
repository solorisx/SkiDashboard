# ADR-0005: `main` as integration branch and a fast-forward-only `production` branch

- **Status:** Accepted (2026-12-20)
- **Date:** 2026-12-19
- **Milestone:** 2.0 · P1 (applies to all phases)
- **Planning issues:** #78 (decision), #67 (rollout), #68 (staging), #38 (CI)
- **Supersedes:** [ADR-0004](0004-agent-autonomy-and-release-branch.md) §1 and its branch setup and naming decisions.

## Context

Rebase-merging releases duplicated commits across `develop` and `main`. Releases then needed a branch for reconciliation, and production hotfixes needed back-ports. Using the default branch for integration puts cloud sessions, Dependabot and issue-closing keywords on the branch where changes are merged.

## Decision

| Branch | Who updates it | Gate | Railway |
|---|---|---|---|
| `main` (default) | Orchestrator or owner | Squash-merged PR, required CI and ADR-0004 §2 | Staging (#68) |
| `production` | Owner | Fast-forward to a promotable commit on `main` | All production services, with “Wait for CI” |

- All agent and Dependabot PRs target `main`. Repository PR merges use squash only. Both protected branches block deletion and force pushes. `production` has no PRs and stays on `main`’s history.
- CI runs on PRs and pushes to `main`. Cancel superseded PR runs only. Add a push trigger for `production` if Railway requires a new run to deploy an already checked SHA. Both branches require `Lint & format`, `Dependency audit` and `Tests`.
- Staging auto-deploys `main` with the Strava constraints from ADR-0004. Production deploys the exact promoted SHA. [ADR-0006](0006-agent-github-identity.md) makes the owner-only production rule enforceable.

### Promotion

A commit on `main` is promotable when all four conditions hold.

1. Completed green CI exists for that exact SHA.
2. Staging has run that SHA. Until staging exists, the owner checks that SHA locally or uses its green CI run. The release issue records the check.
3. Every migration in `production..<sha>` is compatible with the code currently in production. Use expand/contract. A new non-null column needs a database default, and a drop or rename waits until the code that stopped using it is in production.
4. Unfinished features in the range are behind disabled setting flags.

At the end of each milestone and weekly while `main` is ahead of `production`, the orchestrator opens a planning issue with `needs-human`, the candidate SHA, its checks, the staging URL when available and the promotion command. The issue includes the ADR-0004 §3 release summary for `production..<sha>`. The owner fast-forwards the branch with Git or the refs API. The orchestrator logs the promoted SHA. Routine promotions use the recorded SHA without release tags.

### Hotfix and rollback

- Land hotfixes on `main`. If the range through the hotfix is promotable, promote it. Otherwise revert the unready changes on `main` first. Before reverting a migration already applied on staging, reverse it there while its file is still available. Rebuild the staging database if the migration is irreversible.
- For immediate rollback, redeploy the last good SHA to every production service. Record the live SHA and the `production` SHA in the run log. Ship the fix or revert through `main` and promote it. An owner-only non-fast-forward reset is reserved for emergencies and must be logged.

## Consequences

- Promotions deploy an exact, tested commit. Anything earlier in its history ships with it, so `main` must stay promotable. Railway runs migrations at deploy time and redeploying old code leaves the schema in place.
- ADR-0004 §2–§5 continue to govern tiers, accountability, child sessions and scheduling. ADR-0006 supersedes its shared-identity risk.

### Effect on #67

Update the rollout for `main`-targeted PRs and planning-issue releases. #68 puts staging on `main`. #38 covers the required checks on `production` and Railway’s “Wait for CI”. Apply ADR-0006 in the same rollout.

## Original migration proposal

### Migration path from today's diverged `develop`

Done by the owner in one sitting, with agent merging paused. The exact repository settings to change and restore are in an owner checklist in the planning repo, not here. Names used below: **`B`** is the commit on `develop` whose tree equals `main`'s tip (on 2026-12-19 that was `bd49517`), and **`T`** is the tip of `origin/develop` when the migration starts. Neither is hard-coded: both are read at migration time.

1. **Pause:** add `hold` to the orchestrator log issue (ADR-0004 §3). Merge nothing into `main` or `develop`, including Dependabot PRs, until step 9.
2. **Find `B` and `T`, and check the precondition:**
   - `git fetch origin`; `T = git rev-parse origin/develop`.
   - `B` is the **newest** commit in `git log --format='%H %T' origin/develop` whose tree equals `git rev-parse origin/main^{tree}`. If no such commit exists, stop: `main` has something `develop` lacks, and the migration must be re-planned.
   - `git diff --stat B T` shows what reaches `main` but not production. Expected: docs, agent rules and anything merged into `develop` since. Application code there is fine for the invariant, but it is unreleased work and goes into the first release summary.
3. **Create `production` at `B`** (not at `main`'s tip): same tree as what is live, and on `develop`'s history, which becomes `main` in step 6. Tag `main`'s current tip as `pre-adr-0005-main` for the record. Add the `production` ruleset.
4. **Get green checks on `B`:** commits on `develop` have no CI runs. Run CI on `production` with `workflow_dispatch` (for example `gh workflow run ci.yml --ref production`) and wait until all 3 checks are green. This also settles whether Railway's "Wait for CI" accepts these checks or needs a push-triggered run: if it doesn't accept them, the follow-up PR (step 10) adds `production` to `on.push.branches`, and the first deploy from `production` is triggered by hand (identical tree, so nothing changes).
5. **Switch Railway production:** change the branch of **every** Railway service that deploys from `main` today to `production`, with "Wait for CI" on, and check each one shows `production` at `B`. Do this **before** step 6; otherwise step 6 auto-deploys `main`. Leaving one service on `main` would run different code in web and the Celery services.
6. **Move `main` to `T`:** re-check that `origin/develop` is still `T`, then update `main` to `T`. This is a one-time non-fast-forward update of `main` that drops its duplicate commits; nothing is lost, because their content is in `develop`'s history and the old tip is tagged. It needs a temporary, owner-only exception to `main`'s branch rules, restored straight afterwards. Then give `main` the settings `develop` has today. Alternatives are under open question 4.
7. **Retarget every open PR whose base is `develop`** to `main`, **before** deleting `develop` (deleting a base branch closes its open PRs). List them at migration time with `gh api 'repos/{owner}/{repo}/pulls?state=open&base=develop'`; on 2026-12-19 these were #73, #74, #85 and #86.
8. **Refresh PRs that were based on the old `main`:** open Dependabot PRs (on 2026-12-19, #62 and #66) were cut from the old `main`, so after step 6 their diffs would also show the duplicate commits. Ask Dependabot to rebase each one (or recreate it). Agent PRs retargeted in step 7 get update-branch as usual.
9. **Retire `develop`:** remove `develop`'s ruleset first (it blocks deletion), then delete the branch. Remove `hold`. Staging tracks `main` from the day #68 is set up; until then the interim rule under option B applies.
10. **Follow-up PR (Tier 2, owner merges):** update docs and agent rules (see "Effect on #67"), change `cancel-in-progress` in `ci.yml` to pull requests only, and add `production` to `on.push.branches` if step 4 showed it's needed. No change to `.github/dependabot.yml`.

After step 9, `git merge-base --is-ancestor origin/production origin/main` must succeed, and it must keep succeeding for every promotion.
