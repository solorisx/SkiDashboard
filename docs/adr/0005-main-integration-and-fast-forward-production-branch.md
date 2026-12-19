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

   `origin/main` (`c4cff0e`) and `origin/develop~1` (`bd49517`) have the **same tree** (`cb3ef0b`). The only real difference is #84, which touches docs and agent rules, not application code. `develop` requires linear history, so it can never take in `main`'s two duplicate commits.

2. **#67 works around this**, and the workarounds are the bulk of its complexity: every release goes through a `claude/release-<date>` branch with `origin/main` merged in, `main` must allow merge commits (linear history off), update-branch is banned on `main`/`develop` heads, release PRs are replaced rather than refreshed, conflict resolutions on release branches need their own Opus review, and hotfixes are squash-merged into `main` and back-ported to `develop` by cherry-pick PRs.

Other facts from the repo that matter here:

- **The default branch is `main`, and it is production.** Cloud sessions check out the default branch, Dependabot reads `.github/dependabot.yml` from it, Dependabot **security** PRs always target it, and closing keywords (`Closes …#N`) fire only on merges into it. Today the agent rules on `main` lag behind `develop` (`.claude/agents/*`, `docs/agents.md` and `CLAUDE.md` on `main` don't have #84 yet), so a session that starts from the default branch reads outdated rules.
- **Open PRs show the split:** #73 and #74 (agent PRs) target `develop`; the Dependabot PRs #62 and #66 target `main`, because `.github/dependabot.yml` has no `target-branch`.
- **CI** (`.github/workflows/ci.yml`) runs on every `pull_request` and on `push` to `main` only, with `concurrency: ci-${{ github.ref }}`. Required checks: `Lint & format`, `Dependency audit`, `Tests`.
- **Deploys:** Railway builds the `Dockerfile`; `start.sh` runs `migrate --noinput` and `collectstatic` on every start, then gunicorn. So **every deploy applies all pending migrations**, and a code rollback never rolls the schema back. Railway settings (which branch each service tracks, "Wait for CI") live in the Railway dashboard, not in the repo; there is no `railway.toml`/`railway.json`. Production runs separate `web`, `worker` and `beat` services, and each one has its own branch setting.
- **Staging (#68)** isn't set up yet. Nothing deploys `develop` today.

Goal: integration and production can't diverge by construction, releases need no merge commits or release branches, and the owner still decides what reaches production.

## Options

All three keep ADR-0004 §2–§5: the tiers, the merge gates, the Tier 1 veto window, the run log and the release summary content, child sessions and scheduling. They differ in which ref is production and how it moves.

### A: Keep ADR-0004 §1 and implement #67 as written

`develop` is integration, `main` is production; releases are owner-merged PRs from a `claude/release-<date>` branch.

- **Railway:** production services (`web`, `worker`, `beat`) track `main`. Staging (#68) tracks `develop`.
- **CI:** `on.push.branches: [main, develop]`. PRs unchanged.
- **Dependabot:** `target-branch: develop` on all 3 ecosystems. Security updates still target the default branch (`main`, i.e. production) and need special handling (#67 gives them `needs-human`). #62 and #66 would need to be recreated against `develop`.
- **Hotfix:** owner writes and squash-merges a PR into `main`; a child session back-ports it to `develop` by cherry-pick PR.
- **Rollback:** Railway "Redeploy" of the last good deployment, then a revert PR, either on `develop` with a release, or on `main` as a hotfix plus back-port.
- **Owner clicks:** turn off "Require linear history" on `main`; decide the `main` approval setting for agent-authored release branches (#67 owner steps); optionally make `develop` the default branch (then Railway production must stay pinned to `main`); set up staging on `develop`.
- **Pros:** already specified, spec-reviewed and ready (#67); familiar GitFlow-like model; releases are visible as PRs with a diff.
- **Cons:** every release is a merge commit and every hotfix a cherry-pick, so `main` and `develop` drift by design and the release branch carries conflict-resolution risk that only the owner sees. The default-branch problem stays: either production is the default branch (stale agent rules, Dependabot security PRs against production, `Closes` doesn't fire on agent merges), or `develop` is the default and Railway must be pinned elsewhere. The existing divergence is carried forever, not fixed.

### B: `main` is integration; `production` is a fast-forward-only branch the owner moves (preferred)

Agents merge into `main` exactly as ADR-0004 lets them merge into `develop` today. Production deploys from a branch `production` that only ever moves **forward** to a commit that is already on `main` and has been checked on staging. Invariant: **`production` is always an ancestor of `main`.**

- **Railway:** every production service (`web`, `worker`, `beat`) tracks `production`, with "Wait for CI" on. The staging environment (#68: `web` and `worker`, no `beat`) tracks `main` and auto-deploys every merge.
- **CI:** `pull_request` stays unfiltered; `push` stays on `main`. Whether `production` also needs a push trigger depends on how Railway's "Wait for CI" treats a fast-forward to a SHA that already has green checks from `main` (open question 5).
- **Dependabot:** no change to `.github/dependabot.yml`. Version and security updates both target the default branch `main`, which is now the integration branch. #62 and #66 are already correctly targeted.
- **Release (promotion):** the orchestrator writes the release summary (ADR-0004 §3 content: merged PRs by tier, migrations and reversibility, env vars, external steps, defaults taken, rollback note) for the range `production..<candidate SHA>`, where the candidate is the SHA staging is running. The owner checks staging, then fast-forwards `production` to that SHA. GitHub has no fast-forward button, and every PR merge method (merge commit, squash, rebase) writes a new commit that is not on `main` and would break the invariant, so **there are no PRs into `production`**. The fast-forward is a ref update, for example:

  ```
  git fetch origin
  git merge-base --is-ancestor <sha> origin/main && git push origin <sha>:refs/heads/production
  ```

  or the equivalent `PATCH /repos/{owner}/{repo}/git/refs/heads/production` with `force=false`. Both refuse a non-fast-forward. A one-click alternative (a manually triggered workflow) is open question 3.
- **Hotfix:** a normal PR to `main` (the owner may write and merge it directly as Tier 2), check on staging, fast-forward `production`. If `main` already holds unreleased work that must not ship yet, revert that work on `main` first (squash revert PR), then promote. The roadmap rule "large changes go in behind a setting flag" is what keeps `main` promotable at any time. No cherry-picks, no back-ports.
- **Rollback:** immediate mitigation is Railway's "Redeploy" of the last good production deployment (no git change). The fix is a revert PR on `main`, checked on staging and promoted. `production` never moves backwards in normal operation.
- **Owner clicks:** see "Migration path" below: create `production`, add its ruleset, switch the Railway production services, move `main` onto `develop`'s history, retarget open PRs, delete `develop`, point staging at `main`.
- **Pros:** integration and production can't diverge: production is always a prefix of `main`. No release branches, merge commits, conflict resolution or back-ports. `main` keeps linear history. The default branch is where agents work, so cloud sessions, Dependabot (including security PRs) and closing keywords all behave as intended. The release diff is exactly `production..<sha>`, and the deployed SHA is the one staging ran. The trust boundary is one ref, which is easy for ADR-0006 to protect.
- **Cons:** no release PR, so the release discussion lives in the planning-repo release summary, not on a GitHub PR. A promotion takes everything on `main` up to the chosen SHA, so unready work must be flagged off or reverted. The fast-forward is a command, not a button (until open question 3). `main` is no longer "production" for anyone used to that, so docs and habits change. The migration needs a one-time rewrite of `main`.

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

Considered and rejected: **production tracks `main` with Railway auto-deploy off**, the owner deploying by hand from the dashboard. That deploys whatever `main` is at click time, not the SHA that was checked on staging, and leaves no record in git of what is live.

## Decision

Proposed: **B**. It removes the cause of the divergence instead of working around it, makes #67 substantially smaller, and fixes the default-branch problems that A carries. C's benefits (named releases, easy rollback) can be added to B later by tagging each promoted SHA, without moving the deploy trigger out of Railway.

If accepted, ADR-0004 §1 is replaced by:

| Branch | Who writes | How | Requires | Deploys to |
|---|---|---|---|---|
| `production` | Owner only | Fast-forward to a SHA on `main` (no PRs, no force pushes) | SHA is on `main`, checks green on that SHA, checked on staging | Production (Railway: `web`, `worker`, `beat`) |
| `main` (default) | Orchestrator, owner | Squash merge of a PR | ADR-0004 §2 gates (as for `develop` today) | Staging (Railway, #68) |
| `claude/...`, `dependabot/...` | Their author | Push | n/a | n/a |

- All agent and Dependabot PRs target `main`.
- The orchestrator never writes to `production`. It prepares the release summary and the candidate SHA; the owner promotes.
- Release cadence is unchanged (ADR-0004 resolved question 3): weekly while `main` is ahead of `production`, and at the end of each milestone.
- Rulesets, at the level ADR-0004 already describes them: `main` takes the role ADR-0004 gave `develop` (PR, the 3 required checks, linear history, no force pushes or deletion). `production` blocks deletion and non-fast-forward updates, requires the 3 checks, and only the owner updates it. Until ADR-0006 lands, "only the owner" is a written rule (the shared-identity risk accepted in ADR-0004 still applies); with a separate agent identity it can be enforced by a ruleset.

### Migration path from today's diverged `develop`

The trees of `origin/main` (`c4cff0e`) and `bd49517` on `develop` are identical, and `develop`'s only extra commit (`e0a3f05`, #84) has no application code. So the migration changes nothing that runs in production. In one sitting, with agent merging paused (`hold` on the log issue, ADR-0004 §3):

1. **Pause:** add `hold` to the orchestrator log issue. Merge nothing into `main` or `develop` until step 7.
2. **Verify:** `git rev-parse origin/main^{tree} bd49517^{tree}` prints the same tree twice. If `main` or `develop` moved since this ADR, stop and re-check.
3. **Create `production` at `bd49517`** (not at `c4cff0e`): same tree as what is live, and it is on `develop`'s history, which becomes `main` in step 5. Add the `production` ruleset.
4. **Switch Railway production:** change the branch of **every** production service (`web`, `worker`, `beat`) to `production`, with "Wait for CI" on. Do this **before** step 5; otherwise step 5 auto-deploys from `main`. Mixing branches across services would run different code in web and worker. A redeploy here is a no-op (identical tree).
5. **Move `main` onto `develop`'s history:** update `main` to `e0a3f05` (`origin/develop`). This is a one-time non-fast-forward update of `main` that drops the two duplicate commits; nothing is lost, because their content is in `develop`'s history. It needs a one-time, owner-only relaxation of `main`'s force-push protection, restored immediately afterwards. Then give `main` the settings `develop` has today. Alternatives are listed under open question 4.
6. **Retarget open PRs:** change the base of #73 and #74 from `develop` to `main` **before** deleting `develop` (deleting a base branch closes its open PRs). #62 and #66 already target `main`.
7. **Retire `develop`:** delete the branch and its ruleset. Point the staging environment (#68) at `main`. Remove `hold`.
8. **Follow-up PR (Tier 2, owner merges):** update docs and agent rules (see "Effect on #67"). No change to `.github/dependabot.yml`; `ci.yml` only if open question 5 says so.

After step 7, `git merge-base --is-ancestor origin/production origin/main` must succeed, and it must keep succeeding for every promotion.

## Effect on #67

If B is accepted, #67 should be re-specced against this ADR before it's implemented.

**#67 can drop:**

- The whole release-branch flow: `claude/release-<date>` branches, `git merge origin/main`, conflict resolution and its Opus review, refresh by replacement, closing superseded release PRs, owner merge commits.
- The owner step "turn off Require linear history on `main`" (linear history stays on), and the owner step about the approval setting for agent-authored release PRs into `main` (there are no release PRs).
- Hotfix squash-merge rules and `claude/backport-<n>` cherry-pick PRs.
- `target-branch: develop` in `.github/dependabot.yml` (the file stays as it is), and the special case "Dependabot PRs based on `main` get `needs-human`" (they are normal PRs now, tiered like any other).
- The optional owner step "make `develop` the default branch".
- `ci.yml` `push: [main, develop]` (unless open question 5 adds `production`).
- The ban on update-branch for PRs whose head is `main` or `develop` becomes unnecessary (no PR ever has those heads), though keeping it is harmless.

**#67 must change:**

- Every `develop` in the merge gates, head-change rules, child-session prompts, implementer and grunt rules becomes `main`: branch from `origin/main`, PRs target `main`, gate 1 checks `base.ref == "main"`.
- The write rule: never write to `production` by any route; the orchestrator's only write to `main` is the gated squash merge; push only your own `claude/...` branch.
- "Releases": the orchestrator opens a release issue in the planning repo (not a PR) with the ADR-0004 §3 summary for `production..<candidate SHA>`, the staging URL, and the exact promotion command; label `needs-human`. After the owner promotes, the orchestrator records the promoted SHA in the run log.
- `CLAUDE.md` "Git Workflow" and "Continuous Integration", `docs/agents.md`, `docs/roadmap-2.0.md` Rules ("`main` stays deployable" becomes "`main` is staging and must stay promotable; `production` changes only by owner fast-forward").

**#67 keeps unchanged:** the tier table, the Tier 2 path floor, the effective-tier rule, valid-comment rules, merge gates 2–8, the Tier 1 veto window, Dependabot command fallbacks, the kill switch, the run log, child sessions and the "Never" list (with `production` added).

**Other issues:** #68 tracks `main` instead of `develop`, and drops its dependency on "`develop` exists". #38 extends to the `production` ruleset and to Railway "Wait for CI" on the production services.

## Consequences

- **Schema or migration impact:** none from this ADR. But promotion is when migrations hit production (`start.sh` runs `migrate` on every deploy), so the release summary must keep listing migrations and whether they're reversible (ADR-0004 §3). A Railway rollback to older code is safe only if that code runs on the newer schema; for example, a new non-null column needs a database default (`db_default`), because a Python-side `default` doesn't help code that doesn't know the column.
- **Easier:** releases are a one-line fast-forward with an exact diff; no merge commits, conflict resolution or back-ports; Dependabot and cloud sessions work on the default branch; production can't drift from `main`.
- **Harder:** `main` must stay promotable at all times (setting flags, quick reverts); the owner needs a terminal (or the workflow from open question 3) to promote; there's no release PR to comment on.
- **Interaction with ADR-0006 (#77, written in parallel):** ADR-0006 gives agents their own GitHub identity and moves gates into rulesets and `CODEOWNERS`. Under B, "only the owner updates `production`" becomes a single ruleset GitHub can enforce once agents no longer act as the owner, and `CODEOWNERS` on `main` can require the owner's approval for Tier 2 paths. Until then, both rely on written rules, as ADR-0004 already accepts. A one-click promotion workflow (open question 3) should wait for ADR-0006, so that agents can't trigger it.
- **Follow-up issues:** re-spec #67 against this ADR; update #68 (staging tracks `main`); extend #38 (`production` ruleset, "Wait for CI" on production services); owner checklist for the migration steps; optional promotion workflow after ADR-0006.

## Open questions

Each has a recommended answer. The owner accepts or overrides when accepting this ADR.

1. **Which option: A, B or C?** Recommended: **B**.
2. **Name of the production branch:** `production`, `prod` or `live`? Recommended: **`production`** (unambiguous, matches the Railway environment name).
3. **How does the owner fast-forward?** (a) a local `git push <sha>:refs/heads/production` or the refs API with `force=false`; (b) a manually triggered "Promote" workflow that checks the SHA is on `main` and green, then moves the ref. Recommended: **(a) now**; consider (b) only after ADR-0006, because until then anything that can trigger it acts as the owner.
4. **How to move `main` onto `develop`'s history (migration step 5)?** (a) one-time non-fast-forward update of `main` to `develop`'s tip; (b) rename branches (`main` → archive, `develop` → `main`), which has the same effect plus ruleset and default-branch side effects; (c) a merge commit joining both histories, which avoids rewriting `main` but adds a merge commit, needs linear history off once, and keeps the duplicate commits forever. Recommended: **(a)**, since the trees are identical and nothing is lost; keep the old tip as a tag (`pre-adr-0005-main`) for the record.
5. **Does CI also run on `push` to `production`?** It depends on whether Railway's "Wait for CI" accepts the green checks the SHA already has from `main`, or waits for a workflow run triggered by the push to `production`. Recommended: **verify during the migration**; if Railway waits for a push-triggered run, add `production` to `on.push.branches` (one duplicate CI run per release is cheap).
6. **Tag each promotion?** Recommended: **not now**. The release summary records the promoted SHA and Railway lists deployments. Revisit if rollbacks to named versions become frequent (that's C's main benefit, without its deploy secret).
7. **What replaces the release PR?** (a) a planning-repo release issue with the summary and the promotion command; (b) a never-merged PR `main` → `production` used only for its diff view. Recommended: **(a)**. A PR into `production` invites a merge that would break the invariant.
8. **Hotfix while `main` has unready work:** revert on `main` first, or ship it if staging is green? Recommended: **ship if staging is green, otherwise revert on `main` first**. Never commit to `production` directly; a non-fast-forward reset of `production` is break-glass only, by the owner, and recorded in the run log.
9. **Restrict the repo to squash merges?** Recommended: **yes**. With no branch-to-branch PRs left, merge commits and rebase merges have no use, and rebase merges are what caused the current divergence.
10. **When to migrate?** Recommended: **before #67 is implemented and before #68 is set up**, while the divergence is docs-only and nothing deploys `develop`.
