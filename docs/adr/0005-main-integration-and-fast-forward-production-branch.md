# ADR-0005: `main` as integration branch and a fast-forward-only `production` branch

- **Status:** Proposed
- **Date:** 2026-12-19
- **Milestone:** 2.0 · P1 (process; applies to all phases)
- **Issues:** #78; affects #67 (ADR-0004 rollout), #68 (staging), #38 (CI on `main`); interacts with #77 / ADR-0006
- **Supersedes (if accepted):** ADR-0004 §1 "Branches" only, plus the branch-related owner steps under its Consequences and its resolved question 1 (branch name). ADR-0004 §2 (risk tiers), §3 (accountability, run log, release summary), §4 (child sessions) and §5 (scheduling) stay.

## Context

ADR-0004 §1 made `develop` the integration branch (agents merge into it) and kept `main` as production (owner-merged release PRs). Two things have happened since:

1. **The branches have diverged and cannot be reconciled under their current rules.** #72 was released by rebase-merging `develop` into `main`. GitHub's "Rebase and merge" always writes new commits, so the same changes now exist twice under different SHAs. On 2026-12-19:

   ```
   git log --oneline --left-right origin/main...origin/develop
   > e0a3f05 Keep planning, reviews and security work in a private planning repo (#84)
   > bd49517 Trust one proxy hop for allauth client IP (ALLAUTH_TRUSTED_PROXY_COUNT=1) (#71)
   > a23b796 Accept ADR-0004 with the owner's answers to its open questions (#69)
   < c4cff0e Trust one proxy hop for allauth client IP (ALLAUTH_TRUSTED_PROXY_COUNT=1) (#71)
   < cd78b8d Accept ADR-0004 with the owner's answers to its open questions (#69)
   ```

   On that date `origin/main` (`c4cff0e`) and `bd49517` on `develop` have the **same tree**. The only real difference was #84, which touches docs and agent rules, not application code. `develop` requires linear history, so it can never take in `main`'s two duplicate commits.

2. **#67 works around this**, and the workarounds are the bulk of its complexity: every release goes through a `claude/release-<date>` branch with `origin/main` merged in, `main` must allow merge commits (linear history off), release PRs are replaced rather than refreshed, conflict resolutions on release branches need their own review, and hotfixes are squash-merged into `main` and back-ported to `develop` by cherry-pick PRs.

Other facts from the repo that matter here:

- **The default branch is `main`, and it is production.** Cloud sessions check out the default branch, Dependabot reads `.github/dependabot.yml` from it, Dependabot **security** PRs always target it, and closing keywords (`Closes …#N`) fire only on merges into it. Today the agent rules on `main` lag behind `develop` (`.claude/agents/*`, `docs/agents.md` and `CLAUDE.md` on `main` don't have #84 yet), so a session that starts from the default branch reads outdated rules.
- **Open PRs show the split:** agent PRs target `develop`; Dependabot PRs (#62, #66) target `main`, because `.github/dependabot.yml` has no `target-branch`.
- **CI** (`.github/workflows/ci.yml`) runs on every `pull_request` and on `push` to `main` only, with `concurrency: ci-${{ github.ref }}` and `cancel-in-progress: true`. So when two pushes land on `main` in quick succession, the run for the earlier SHA is cancelled and that SHA never gets green checks. Pushes to `develop` run no CI at all, so commits on `develop` have no check runs of their own. Required checks: `Lint & format`, `Dependency audit`, `Tests`.
- **Deploys:** Railway builds the `Dockerfile`; `start.sh` runs `migrate --noinput` and `collectstatic` on every start, then gunicorn. So **every deploy applies all pending migrations**, and a code rollback never rolls the schema back. Railway settings (which branch each service tracks, "Wait for CI") live in the Railway dashboard, not in the repo; there is no `railway.toml`/`railway.json`. Production runs several services (web and the Celery services), and each one has its own branch setting.
- **Staging (#68)** isn't set up yet. Nothing deploys `develop` today.

Goal: integration and production can't diverge by construction, releases need no merge commits or release branches, and the owner still decides what reaches production.

## Options

All options keep ADR-0004 §2–§5: the tiers and merge rules, the Tier 1 veto window, the run log and the release summary content, child sessions and scheduling. They differ in which ref is production and how it moves.

### A: Keep ADR-0004 §1 and implement #67 as written

`develop` is integration, `main` is production; releases are owner-merged PRs from a `claude/release-<date>` branch.

- **Railway:** every production service tracks `main`. Staging (#68) tracks `develop`.
- **CI:** `on.push.branches: [main, develop]`. PRs unchanged.
- **Dependabot:** `target-branch: develop` on all 3 ecosystems. Security updates still target the default branch (`main`, i.e. production) and need special handling. #62 and #66 would need to be recreated against `develop`.
- **Hotfix:** owner writes and squash-merges a PR into `main`; a child session back-ports it to `develop` by cherry-pick PR.
- **Rollback:** Railway "Redeploy" of the last good deployment, then a revert PR, either on `develop` with a release, or on `main` as a hotfix plus back-port.
- **Owner clicks:** allow merge commits on `main` (linear history off); adjust `main`'s approval settings so release branches can be merged (#67 owner steps); optionally make `develop` the default branch (then Railway production must stay pinned to `main`); set up staging on `develop`.
- **Pros:** already specified and spec-reviewed (#67); familiar GitFlow-like model; releases are visible as PRs with a diff.
- **Cons:** every release is a merge commit and every hotfix a cherry-pick, so `main` and `develop` drift by design and the release branch carries conflict-resolution risk that only the owner sees. The default-branch problem stays: either production is the default branch (stale agent rules, Dependabot security PRs against production, `Closes` doesn't fire on agent merges), or `develop` is the default and Railway must be pinned elsewhere. The existing divergence is carried forever, not fixed.

### B: `main` is integration; `production` is a fast-forward-only branch the owner moves (preferred)

Agents merge into `main` exactly as ADR-0004 lets them merge into `develop` today. Production deploys from a branch `production` that only ever moves **forward** to a commit that is already on `main` and is promotable (defined below). Invariant: **`production` is always an ancestor of `main`.**

- **Railway:** every service in the production environment tracks `production`, with "Wait for CI" on. The staging environment (#68: no `beat`) tracks `main` and auto-deploys every merge.
- **CI:** `pull_request` stays unfiltered; `push` stays on `main`. Change `cancel-in-progress` so it applies to pull requests only (for example `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`), so that every SHA pushed to `main` gets a completed run. Whether pushes to `production` also need a trigger is settled during the migration (step 4).
- **Dependabot:** no change to `.github/dependabot.yml`. Version and security updates both target the default branch `main`, which is now the integration branch.
- **Promotable SHA:** a commit on `main` may be promoted only if all of these hold:
  1. a completed (not cancelled) green CI run exists for that exact SHA;
  2. staging has run that SHA (until staging exists, see "Before staging exists" below);
  3. every migration in `production..<sha>` is backward-compatible with the code currently in production (expand/contract: add tables, nullable columns or columns with a database default via `db_default`; drop or rename only after the code that stopped using them is already in production), so a Railway rollback to the previous deployment stays safe;
  4. unfinished features in the range are behind a setting flag that is off (roadmap rule).
- **Before staging exists (interim rule):** until the #68 staging environment is set up, condition 2 is replaced by an owner check of the candidate SHA: a local run of that SHA, or, at minimum, the green CI run from condition 1. The release issue records which check was done. Conditions 1, 3 and 4 apply unchanged.
- **Release (promotion):** the orchestrator writes the release summary (ADR-0004 §3 content: merged PRs by tier, migrations and reversibility, env vars, external steps, defaults taken, rollback note) for the range `production..<candidate SHA>`, where the candidate is the SHA staging is running. The owner checks staging, then fast-forwards `production` to that SHA. GitHub has no fast-forward button, and every PR merge method (merge commit, squash, rebase) writes a new commit that is not on `main` and would break the invariant, so **there are no PRs into `production`**. The fast-forward is a ref update, for example:

  ```
  git fetch origin
  git merge-base --is-ancestor <sha> origin/main && git push origin <sha>:refs/heads/production
  ```

  or the equivalent `PATCH /repos/{owner}/{repo}/git/refs/heads/production` with `force=false`. Both refuse a non-fast-forward. A one-click alternative (a manually triggered workflow) is open question 3.
- **Hotfix:** a normal PR to `main` (the owner may write and merge it directly as Tier 2), checked on staging, then promoted. A promotion always takes everything on `main` up to the hotfix SHA, so the rule is:
  - if everything in `production..<hotfix sha>` is promotable, promote it all;
  - otherwise, first revert the unpromotable work on `main` (squash revert PR), then promote.

  A **hotfix behind an unreleased migration** is the hard case: if that migration is backward-compatible, it ships with the hotfix. If it isn't, it has to come out of `main`, and the order matters: staging auto-deploys `main` and `start.sh` migrates on every start, so once the revert is deployed the migration file is gone and staging can no longer reverse it. So migrate staging's database back (`migrate <app> <previous>`) **while the file still exists**, that is before the revert PR is merged (or with staging's deploy of it held), then merge the revert and let staging check the hotfix. This only works for a reversible migration; if it isn't reversible, rebuild the staging database instead, which is acceptable because staging uses a fresh database, never a copy of production (#68). No cherry-picks, no back-ports, no commits made directly on `production`.
- **Rollback:** immediate mitigation is Railway's "Redeploy" of the last good deployment, done for **every** production service at the same commit, so web and the Celery services never run different code. While rolled back, the `production` ref is ahead of what is live; the run log records that, with both SHAs, until the fix is promoted. The fix is a revert PR on `main`, checked on staging and promoted. `production` never moves backwards in normal operation.
- **Owner clicks:** see "Migration path" below.
- **Pros:** integration and production can't diverge: production is always a prefix of `main`. No release branches, merge commits, conflict resolution or back-ports. `main` keeps linear history. The default branch is where agents work, so cloud sessions, Dependabot (including security PRs) and closing keywords all behave as intended. The release diff is exactly `production..<sha>`, and the deployed SHA is the one staging ran. The trust boundary is one ref, which is easy for ADR-0006 to protect.
- **Cons:** no release PR, so the release discussion lives in the planning-repo release summary, not on a GitHub PR. A promotion takes everything on `main` up to the chosen SHA, so unready work must be flagged off or reverted, and migrations must follow expand/contract. The fast-forward is a command, not a button (until open question 3). `main` is no longer "production" for anyone used to that, so docs and habits change. The migration needs a one-time rewrite of `main`.

### C: Production deploys from tags

Like B, `main` is integration and staging tracks `main`. Production deploys whatever the owner tags (for example `prod-2026-12-20`).

- **Railway:** as far as we know, Railway's GitHub auto-deploy follows a branch, not tags (to be verified). So C needs either a GitHub Actions workflow on tag push that triggers the Railway deploy (a Railway deploy token stored as a GitHub secret, and production services with auto-deploy off), or an Actions step that moves a `production` branch to the tag, which is B with an extra step.
- **CI:** an extra deploy workflow on `push: tags`, with a deploy secret. Railway's "Wait for CI" no longer applies; the workflow must check the checks itself.
- **Dependabot:** as B.
- **Hotfix:** as B, then tag.
- **Rollback:** re-deploy an older tag, which is the cleanest rollback of the three.
- **Owner clicks:** a tag ruleset (tags are otherwise movable and deletable), a Railway token in GitHub secrets, auto-deploy off on the production services, plus B's migration steps.
- **Pros:** immutable, named releases; easy rollback to a named version; GitHub Releases can carry the notes.
- **Cons:** the most moving parts: a new deploy workflow (Tier 2 infra), a long-lived deploy secret in CI, and deploys that bypass Railway's own GitHub integration. More to get wrong for a one-owner project.

### Considered and rejected

- **Keep the names: `develop` as integration, `main` as the fast-forward-only production branch.** Same mechanics as B and no rewrite of `main`'s name in docs or habits. But `main` stays the default branch, so cloud sessions, Dependabot security PRs and closing keywords keep landing on production, and making `develop` the default instead means every tool and habit that assumes "PRs go to the default branch, production is `main`" points the wrong way. `main` would also need its rules changed from "PR required" to "fast-forward only", which is the same amount of owner work as B. B fixes the default-branch problem; this variant doesn't.
- **Production tracks `main` with Railway auto-deploy off**, the owner deploying by hand from the dashboard. That deploys whatever `main` is at click time, not the SHA that was checked on staging, and leaves no record in git of what is live.

## Decision

Proposed: **B**. It removes the cause of the divergence instead of working around it, makes #67 substantially smaller, and fixes the default-branch problems that A carries. C's benefits (named releases, easy rollback) can be added to B later by tagging each promoted SHA, without moving the deploy trigger out of Railway.

If accepted, ADR-0004 §1 is replaced by:

| Branch | Who writes | How | Requires | Deploys to |
|---|---|---|---|---|
| `production` | Owner only | Fast-forward to a SHA on `main` (no PRs, no force pushes) | The SHA is promotable (see option B) | Every service in the Railway production environment |
| `main` (default) | Orchestrator, owner | Squash merge of a PR | ADR-0004 §2 rules, as for `develop` today | Staging (Railway, #68) |
| `claude/...`, `dependabot/...` | Their author | Push | n/a | n/a |

- All agent and Dependabot PRs target `main`.
- The orchestrator never writes to `production`. It prepares the release summary and the candidate SHA; the owner promotes.
- Release cadence is unchanged (ADR-0004 resolved question 3): weekly while `main` is ahead of `production`, and at the end of each milestone.
- Rulesets, at the level ADR-0004 already describes them: `main` takes the role ADR-0004 gave `develop` (PR, the 3 required checks, linear history, no force pushes or deletion). `production` blocks deletion and non-fast-forward updates, requires the 3 checks, and only the owner updates it. Until ADR-0006 lands, "only the owner" is a written rule (the shared-identity risk accepted in ADR-0004 still applies); with a separate agent identity it can be enforced by a ruleset.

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

## Effect on #67

If B is accepted, #67 is re-specced against this ADR before it's implemented. The details of the agent merge rules belong to the planning-repo re-spec of #67; at the level of this ADR:

**#67 can drop:**

- The whole release-branch flow: `claude/release-<date>` branches, merging `main` into them, conflict resolution and its review, refresh by replacement, owner merge commits.
- The owner steps that relax `main` for release PRs (linear history stays on; there are no release PRs).
- Hotfix squash-merge rules and cherry-pick back-port PRs.
- `target-branch: develop` in `.github/dependabot.yml` (the file stays as it is), and the special handling of Dependabot PRs based on `main` (they are normal PRs now, tiered like any other).
- The optional owner step "make `develop` the default branch".
- `ci.yml` `push: [main, develop]`.

**#67 must change:**

- Wherever the agent rules and prompts say `develop`, they say `main`: branch from `origin/main`, open PRs against `main`, merge into `main`.
- No agent writes to `production`, by any route.
- "Releases": the orchestrator opens a release issue in the planning repo (not a PR) with the ADR-0004 §3 summary for `production..<candidate SHA>`, a check of the promotable conditions, the staging URL and the promotion command; label `needs-human`. After the owner promotes, the orchestrator records the promoted SHA in the run log.
- `CLAUDE.md` "Git Workflow" and "Continuous Integration", `docs/agents.md`, `docs/roadmap-2.0.md` Rules ("`main` stays deployable" becomes "`main` is staging and must stay promotable; `production` changes only by owner fast-forward").

**#67 keeps everything else:** the tiers, the merge rules for the integration branch, the Tier 1 veto window, the kill switch, the run log and child sessions.

**Other issues:** #68 tracks `main` instead of `develop`, and drops its dependency on "`develop` exists". #38 extends to the `production` ruleset and to Railway "Wait for CI" on the production services.

## Consequences

- **ADR-0004** becomes partly superseded: when this ADR is accepted, its row in `docs/adr/README.md` reads "Accepted, §1 superseded by ADR-0005". ADR-0004 itself isn't edited.
- **Schema or migration impact:** none from this ADR. But promotion is when migrations hit production (`start.sh` runs `migrate` on every deploy), so migrations must follow expand/contract (see "Promotable SHA"), and the release summary keeps listing migrations and whether they're reversible (ADR-0004 §3). A new non-null column needs a database default (`db_default`), because a Python-side `default` doesn't help older code that doesn't know the column.
- **Easier:** releases are a one-line fast-forward with an exact diff; no merge commits, conflict resolution or back-ports; Dependabot and cloud sessions work on the default branch; production can't drift from `main`.
- **Harder:** `main` must stay promotable at all times (setting flags, expand/contract migrations, quick reverts); the owner needs a terminal (or the workflow from open question 3) to promote; there's no release PR to comment on.
- **Interaction with ADR-0006 (#77, written in parallel):** ADR-0006 gives agents their own GitHub identity and moves gates into rulesets and `CODEOWNERS`. Under B, "only the owner updates `production`" becomes a single ruleset GitHub can enforce once agents no longer act as the owner, and `CODEOWNERS` on `main` can require the owner's approval for Tier 2 paths. Until then, both rely on written rules, as ADR-0004 already accepts. A one-click promotion workflow (open question 3) should wait for ADR-0006, so that agents can't trigger it.
- **Follow-up issues:** re-spec #67 against this ADR; update #68 (staging tracks `main`); extend #38 (`production` ruleset, "Wait for CI" on production services); the follow-up PR from migration step 10; optional promotion workflow after ADR-0006.

## Open questions

Each has a recommended answer. The owner accepts or overrides when accepting this ADR.

1. **Which option: A, B or C?** Recommended: **B**.
2. **Name of the production branch:** `production`, `prod` or `live`? Recommended: **`production`** (unambiguous, matches the Railway environment name).
3. **How does the owner fast-forward?** (a) a local `git push <sha>:refs/heads/production` or the refs API with `force=false`; (b) a manually triggered "Promote" workflow that checks the SHA is on `main` and promotable, then moves the ref. Recommended: **(a) now**; consider (b) only after ADR-0006, because until then anything that can trigger it acts as the owner.
4. **How to move `main` onto `develop`'s history (migration step 6)?** (a) one-time non-fast-forward update of `main` to `develop`'s tip; (b) rename branches (`main` → archive, `develop` → `main`), which has the same effect plus ruleset and default-branch side effects; (c) a merge commit joining both histories, which avoids rewriting `main` but adds a merge commit, needs linear history off once, and keeps the duplicate commits forever. Recommended: **(a)**, since the trees are identical and nothing is lost; the old tip is kept as the tag `pre-adr-0005-main`.
5. **Does CI also run on `push` to `production`?** Recommended: **decide from migration step 4**. If Railway's "Wait for CI" accepts the checks a SHA already has, no; if it waits for a run triggered by the push, add `production` to `on.push.branches` (one duplicate CI run per release is cheap).
6. **Tag each promotion?** Recommended: **not now**. The release summary records the promoted SHA and Railway lists deployments. Revisit if rollbacks to named versions become frequent (that's C's main benefit, without its deploy secret).
7. **What replaces the release PR?** (a) a planning-repo release issue with the summary and the promotion command; (b) a never-merged PR `main` → `production` used only for its diff view. Recommended: **(a)**. A PR into `production` invites a merge that would break the invariant.
8. **Hotfix while `main` has work that isn't ready?** Recommended: **the rule under option B "Hotfix"**: promote everything up to the hotfix if all of it is promotable; otherwise revert the unpromotable work on `main` first. Never commit to `production` directly; a non-fast-forward reset of `production` is break-glass only, by the owner, and recorded in the run log.
9. **Restrict the repo to squash merges?** Recommended: **yes**. With no branch-to-branch PRs left, merge commits and rebase merges have no use, and rebase merges are what caused the current divergence.
10. **When to migrate?** Recommended: **before #67 is implemented and before #68 is set up**, while the divergence is small and nothing deploys `develop`. Promotions before #68 exists follow the interim rule under option B.
