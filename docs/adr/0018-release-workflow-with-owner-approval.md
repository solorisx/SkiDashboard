# ADR-0018: Release workflow that waits for the owner's approval

- **Status:** Proposed
- **Date:** 2026-12-26
- **Milestone:** 2.0 (all phases)
- **Issues:** planning #635 (spec, set-up, tests of the first release)
- **Amends:** [ADR-0005](0005-main-integration-and-fast-forward-production-branch.md) "Promotion": how `production` is moved. Its conditions, hotfix and rollback rules stay.

## Context

A release moves `production` forward to a tested commit on `main`. GitHub has no button for a fast-forward, so the owner needs Git or the API at a computer. The owner wants to release from a phone.

What must stay: the exact tested commit goes live, only the owner decides, a commit with failed checks can't get to `production`, and there are no pull requests into it. ADR-0006 already allows a promotion workflow if the owner approves before its identity can update the branch.

Facts that shape the design:

- Railway's "Wait for CI" waits for **every** Actions run on the commit, and skips the deployment if one of them failed. A run started by hand belongs to the newest commit of `main`, which is often the one being released.
- GitHub counts a rejected approval as a failed run.

## Options

### A: A workflow that waits for the owner's approval (chosen)
Checks the commit, shows what ships, waits for the owner in GitHub, then does the fast-forward. Needs a one-time set-up and an identity of its own for the push: the token built into Actions can't be let through without letting every workflow through.

### B: A shortcut on the phone that calls the API
Nothing to build, but a token with write access lies on the phone and nothing checks the commit.

### C: Pull requests from `main` to `production`
Work in the app, but GitHub makes new commits. `production` leaves `main`'s history and untested commits go live, which ADR-0005 ended.

### D: Deploy by hand at Railway, without a `production` branch
Every service is started on its own, and they can end up on different versions.

### E: An agent promotes after a comment by the owner
Easy on the phone, but an agent would need the right to update `production`. Contradicts ADR-0006.

## Decision

**A**, a workflow named "Release" with two jobs.

1. **Start.** The orchestrator starts it for an open release issue, or the owner does in the browser. Input: the full commit SHA and the number of the release issue. Starting it changes nothing.
2. **Check, before the owner is asked.** The commit is on `main` and ahead of `production`; its CI run and all required checks are green; no other Actions run on it is unfinished or failed. If something is missing, nobody is asked. The run then says why and doesn't end as failed, because a failed run would block a later release of that commit.
3. **Ask.** The second job waits for the owner, the only one who can approve. Its name carries the short SHA and the number of commits and migrations, so the essentials show even where the summary doesn't.
4. **Check again, after the approval.** `production` is still where the summary assumed, and everything in step 2 still holds. Otherwise nothing moves and the run fails. So an approval may come days later; GitHub ends the wait after 30 days.
5. **Push** exactly that commit as a fast-forward, never forced. The branch rules for `production` keep applying to it. The run then ends at once: it never waits for the deployment, because the deployment waits for the run.

**One request at a time.** A newer run cancels the one that is waiting.

**Summary.** The run page lists the commits, the migrations, whether the parser changed, and the number of the release issue. It is public, so it holds only what this repo already shows. The full text and the steps before a release stay in the private release issue, which the owner reads in the same app.

**Who may do what.** Agents may start or cancel a release run. They never approve one, and never change its settings.

**Not now** means leaving the run or cancelling it, not rejecting it. After a rejected or failed run, run that same run again: its new result replaces the old one.

**Identity.** The push uses a key that works for this repo only and is available only after the approval. It is replaced once a year, and removed at once on suspicion (planning #635).

**Rollback** doesn't use the workflow, since `production` never goes backwards. The owner rolls back each service at Railway, which works in the phone's browser. The fix then ships as a normal release.

**Fallback.** The owner's fast-forward with Git or the API stays, for when the workflow or Actions is down. Cancel a waiting release run first, or Railway waits for it.

## Consequences

- No change to the schema or the app. New: one workflow and its script, both owner-reviewed, and a one-time set-up.
- A release takes the owner one tap, after the steps in the release issue. A release that changes the parser still needs the computer first, for the baseline check.
- A green release run doesn't mean the app is live. The orchestrator checks `production` and the deployments afterwards.
- Any failed Actions run on a commit blocks its deployment, not only CI. The check in step 2 shows this before the owner is asked.
- One more long-lived key exists.
- `docs/agents.md`, `CLAUDE.md` and the orchestrator's rules change with the workflow.

## Open questions

The first release answers these, with the owner at the computer and the fallback at hand:

- Does Railway go on by itself when the release run on the same commit ends? Its documentation says so, and a deployment of 2026-12-20 started 5 seconds after the CI run it had waited for. A release run hasn't been tried.
- Does a push by the workflow's own identity start the deployment as the owner's does?
- What does the GitHub app show before the approval? If the name of the job isn't enough, the release issue is the place to read.
