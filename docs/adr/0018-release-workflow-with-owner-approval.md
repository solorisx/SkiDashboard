# ADR-0018: Releases by version tag, with the owner's approval

- **Status:** Accepted
- **Date:** 2026-12-26
- **Milestone:** 2.0 (all phases)
- **Issues:** planning #635 (spec, set-up, first release), #133 (cadence), #145 (content checks)
- **Amends:** [ADR-0005](0005-main-integration-and-fast-forward-production-branch.md) "Promotion": how `production` is moved, how often, and that releases have a number. Its conditions, hotfix and rollback rules stay.

## Context

A release moves `production` forward to a tested commit on `main`. GitHub has no button for a fast-forward, so the owner needs a computer. The owner wants to release from a phone, and releases should have a version number.

What must stay: the exact tested commit goes live, only the owner decides, a commit with failed checks can't get to `production`, no pull requests into it.

Two facts shape the design. Railway waits for **every** Actions run on a commit and skips the deployment if one failed; GitHub counts a rejected approval as a failed run. And a run started by a tag uses the workflow file of the tagged commit, which needn't be reviewed code.

## Options

- **A: A version tag starts it, a workflow on `main` does it after the owner's approval (chosen, the owner's idea).** The tag is the version, the start and the text in one.
- **B: Everything in the workflow that the tag starts.** One file less, but the approval could then free the push for code that isn't on `main`.
- **C: A release pull request with `VERSION` and `CHANGELOG.md`.** The app would know its version. Costs a pull request and a CI run per release.
- **D: A shortcut on the phone that calls the API.** A token with write access lies on the phone, and nothing checks the commit.
- **E: Pull requests from `main` to `production`.** GitHub makes new, untested commits; ADR-0005 ended that.

## Decision

### Versions
- `v1.x.y`: x + 1 for a release, y + 1 if it holds only fixes for the live version. The next one is `v1.1.0`.
- `v2.0.0` is the release with which the owner switches everyone to the new app (planning #277). The switch is a setting, so the number stays when it is turned.
- A version tag is never moved or deleted; only the owner can remove a mistaken one. Each number is higher than all before it.
- A number that wasn't approved can still go live by repeating its run, as long as no newer one exists. After that it is skipped and never used again.
- The text for people is the message of the tag: a few plain, neutral sentences. It can't change between the approval and the publication.

### Flow
1. **Tag.** The orchestrator tags a commit on `main` with green checks. The private release issue, titled with the version, has the full summary, the steps before and after, and the way back.
2. **Start.** The tag's own run does one thing: it starts the workflow "Release" on `main` with the name of the tag. That one runs reviewed code only.
3. **Check.** The number is well-formed and the highest, the tag has a text, its commit is on `main` and ahead of `production`, CI is green, and no other run on it failed. Otherwise nobody is asked. The run says why, without ending as failed, because that would block the commit.
4. **Approve.** The owner approves on the phone. The request reads like "1.1.0: 13 commits, 1 migration"; the public summary adds the text of the tag and the commits.
5. **Push.** The checks run again, then exactly that commit goes to `production`, never forced. If something changed, nothing moves and the run fails.
6. **Publish.** A GitHub release with the text of the tag. If that fails, the run still succeeds and the release is added later. The run never waits for the deployment, because the deployment waits for it.

**Who may do what.** Agents may tag, start, and cancel a run they started, also unattended. They never approve, and repeat a rejected run only if the owner asks. A newer run cancels a waiting one. "Not now" means leaving or cancelling, not rejecting.

**Identity.** The push uses a key that is available only to `main` and only after the approval. It is replaced yearly, and removed at once on suspicion (planning #635). A tag alone deploys nothing.

### Cadence
A release is prepared at 10 merged pull requests or a schema change, weekly at the latest, at most one a day and one open at a time. Fixes for the live version go at once.

### Hotfix, rollback, fallback
- **Hotfix:** fix on `main`, then y + 1. If other work would ship with it, ADR-0005 applies and it is x + 1.
- **Rollback:** the owner rolls back each service at Railway, in the phone's browser too. `production` and the tags stay; the release issue records what is live. The fix gets a new number.
- **Workflow down:** the owner's fast-forward by Git stays, to the same tag.

## Consequences

- No change to the schema or the app. New: two small workflows, one script, a one-time set-up, one more long-lived key.
- The list of GitHub releases is the changelog.
- The app doesn't know its number: the hosting passes on the commit, not the tag. Mails already name the commit, and GitHub shows its tag. Showing the commit in the app is a small separate issue.
- The workflow doesn't judge whether migrations suit the live code. That stays with the release issue; planning #145 can add it to step 3.
- A release that changes the parser still needs the computer first.

## Open questions

- Can an agent's cloud session push a tag? To be tried before the build. If not, the orchestrator starts "Release" with commit, number and text, and that workflow sets the tag; the rest stays.
- The first release shows whether Railway goes on when a release run on the same commit ends, whether it reacts to a push by this identity, and what the GitHub app shows before the approval.

## Note, 2026-12-26

Simpler, at the owner's wish: the orchestrator starts "Release" with number, commit and text, and the push after the approval sets the tag. No tag starts it. A refusal or an error ends red and nothing repairs itself; a newer run waits. If Railway then skips a commit: look, or take a newer one.
