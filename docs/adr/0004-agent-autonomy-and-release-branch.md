# ADR-0004: Agent autonomy, release branch and risk tiers

- **Status:** Proposed
- **Date:** 2026-12-19
- **Milestone:** 2.0 (all phases)
- **Issues:** #13, #16, #17 (the first orchestrator run that showed the problem)

## Context

The first full orchestrator run on P1 produced 3 specs, 3 spec reviews and 7 dependency reviews. Every one of them stopped at the owner:

- The "flag for human review" list in `.claude/agents/orchestrator.md` covers auth, permissions, webhooks, privacy, dependencies and infrastructure. In P1 (Hardening) almost every issue hits one of these, so every spec went to `needs-human`, even though an Opus spec review then found no blockers in any of them.
- Only the owner merges, so every PR waits for the owner. `main` deploys to production on Railway, so a merge can't be cheap.
- A cloud session can push only its own `claude/...` branch. So the orchestrator can implement just one issue per session, and it can't push fixes to Dependabot branches.
- The owner gets a stream of per-item questions instead of one summary they can check.

Goal: the owner decides only what is **major**, approves **production releases**, and sees a **summary** of everything else for accountability.

## Options

### A: Keep today's model and narrow the flag list
Less intervention, but every PR still needs an owner merge to `main`, and `main` is production. It doesn't remove the bottleneck.

### B: Integration branch `develop` that agents merge into; owner releases `develop` → `main` (preferred)
Agents (the orchestrator) merge into `develop` after AI review and green CI. The owner reviews one release PR `develop` → `main` with an orchestrator-written summary. Major items still need the owner before they reach `develop`.

### C: Agents merge straight to `main` with auto-deploy
The fewest steps, but nobody looks before production. Rejected for an app that holds user data and payments.

## Decision (proposed)

**B**, with the following parts.

### 1. Branches

| Branch | Who merges | Requires | Deploys to |
|---|---|---|---|
| `main` | Owner only | Release PR from `develop`, CI green, owner approval | Production (Railway) |
| `develop` | Orchestrator | PR, CI green, AI review verdict "approve", no open blocker, not Tier 2 | Optional staging environment on Railway |
| `claude/...`, `dependabot/...` | n/a | n/a | n/a |

- All agent PRs and Dependabot PRs target `develop` (`target-branch: develop` in `.github/dependabot.yml`).
- Hotfix: a PR straight to `main` is allowed for production incidents, owner-merged, then merged back into `develop`.
- Release cadence: the orchestrator opens a release PR when a milestone, or a useful batch, is done on `develop`, or at least weekly when `develop` is ahead.

### 2. Risk tiers replace the flag list

| Tier | Examples | Spec | Code review | Merge to `develop` |
|---|---|---|---|---|
| **0 Routine** | Bug fixes, tests, docs, refactors in scope, patch/minor deps, Actions bumps | Architect | Sonnet reviewer | Orchestrator |
| **1 Sensitive** | Auth, permissions, CSRF, webhooks, privacy, payments **code**, additive migrations covered by an Accepted ADR | Architect + **Opus spec review** | **Opus** reviewer | Orchestrator, listed first in the release summary |
| **2 Major** | Accepting an ADR; destructive or data-rewriting migrations; deleting user data; infra/CI/deploy/secrets/GitHub/Railway settings; major dependency or Python upgrades; anything that costs money or touches external accounts (Strava/Polar apps, email); product policy (pricing, free tier, data retention); scope outside the milestone | Architect + Opus review, then **owner** | Opus | **Owner approval needed** (`needs-human`) |

- **Product questions with a reversible answer:** the architect states a default, the spec reviewer checks it, and the orchestrator proceeds and records it in the decision log. The owner can override at release review. Only Tier 2 policy questions block.
- **Escalation stays:** a reviewer blocker still open after 2 fix rounds, or an agent failing the same item twice, goes to the owner.
- **Who sets the tier:** the architect sets a `tier:0|1|2` label in the spec, and the spec reviewer confirms or raises it, never lowers it. If in doubt, use the higher tier.

### 3. Accountability: what the owner gets

- **Per item (already the case):** spec, spec review, code review and merge note as comments on the issue or PR, with links.
- **Per run:** the orchestrator posts one summary comment on a pinned "Orchestrator log" issue: what moved, the decisions it took with defaults, what is waiting on whom, and links. The owner's to-do list is at the top, Tier 2 only.
- **Per release:** the release PR body lists every merged PR grouped by tier, migrations and their reversibility, new env vars and external steps (for example "re-subscribe the Strava webhook"), the decisions taken by default, and a rollback note.
- **Kill switch:** a repository variable `AGENT_MERGE=off`, or the `hold` label on an item, stops the orchestrator from merging.

### 4. Parallel implementation in the cloud

The orchestrator starts one **child cloud session per `agent-ready` issue** (up to 3 per run) instead of running implementers in its own session. Each child pushes its own `claude/...` branch and opens a PR to `develop`. The orchestrator then reviews and merges. This removes the "one implementation per session" limit. For Dependabot PRs that need a change, the orchestrator comments `@dependabot recreate` after the fix lands on `develop`, or a child session opens a replacement PR.

### 5. Scheduling

Optional: a scheduled task runs the orchestrator (for example nightly), so the owner's loop becomes "read the log, handle Tier 2, approve the release PR".

## Consequences

- **The owner does once:**
  - Create `develop` from `main`.
  - Add rulesets: `main` requires a PR, owner approval and the CI checks, and only the owner can merge. `develop` requires a PR and the CI checks, with no human approval.
  - The `develop` ruleset must **not** turn on "require extra approval for unattributed changes". The `main` ruleset has it on, and that is what blocks agent-pushed PRs today; on `develop` it would block every agent merge.
  - Put the CI checks (`Lint & format`, `Dependency audit`, `Tests`) in the required status checks of both rulesets. The current `main` ruleset requires checks but lists none (see #38).
  - Make CI run on PRs to `develop`.
  - Optionally add a Railway staging service that deploys `develop`. This costs money.
- **Accepted risk: agents share the owner's GitHub identity.** Agents act with the owner's token, so GitHub can't tell agent from owner. Owner-only merges to `main` are therefore enforced by the orchestrator's rules, not by GitHub. The owner accepted this risk on 2026-12-19 (review of #65). Revisit it if agents ever get broader access; the fix is a separate identity (a bot account or the Claude GitHub App) and a `main` ruleset that only the owner can merge under.
- **Files to update once accepted** (one Tier 2 follow-up issue):
  - Rewrite `.claude/agents/orchestrator.md` with the tier table, merge rules, log and release summary, and child sessions.
  - Update `docs/agents.md`, the "Slopelog 2.0 Workflow" and "Git Workflow" sections of `CLAUDE.md`, the roadmap rule "Every PR ... passes CI", `.github/dependabot.yml` (`target-branch`) and `.github/workflows/ci.yml` (run on `develop`).
  - Add `tier:0`, `tier:1`, `tier:2` and `hold` labels.
- **Easier:** about 80–90 % of items need no owner action; the owner's review moves to one release PR, with a staging check if there is one.
- **Harder:** `develop` can drift from `main`, so release often. A wrong AI merge reaches `develop`, but only reaches production after owner review, and reverting on `develop` is cheap.

## Open questions

1. Branch name: `develop` (recommended) or `release`?
2. Staging environment on Railway: yes (recommended, small cost) or no (owner tests from the release PR only)?
3. Release cadence: per milestone, weekly, or both (recommended: weekly while `develop` is ahead, plus at milestone end)?
4. **Tier 1 visibility (must be settled before Accepted).** Payments, auth and webhook code in Tier 1 reaches `develop` before the owner sees it, and it is easy to miss in a large release PR. Options:
   - (a) Move **payments and auth** (login, sessions, permissions model) to Tier 2. Webhooks, CSRF and per-view ownership checks stay in Tier 1.
   - (b) Keep them in Tier 1, but give every Tier 1 merge a default **12 h veto window**. The orchestrator posts the PR link and the Opus review in the run log and merges after 12 h unless the owner adds `hold`.
   - (c) Both.
   - Recommendation: **(c)**. Payments and auth changes are rare, so Tier 2 costs little there. The veto window covers the more frequent webhook and ownership fixes without the owner having to act.
