# ADR-0007: Lean agent workflow

- **Status:** Proposed
- **Date:** 2026-12-20
- **Milestone:** 2.0 (all phases)
- **Issues:** planning #73 (decision), #74 (rollout)
- **Amends:** [ADR-0004](0004-agent-autonomy-and-release-branch.md) §2 (tier table, veto window) and §4 (child sessions); [ADR-0006](0006-agent-github-identity.md) "Consequences" (veto window)

## Context

A tier 1 item took 6–10 agent sessions: 2 spec reviews, 3 code reviews and 2 fix rounds, with 20–37 kB of planning text. Each session also loaded 30–90 kB of process text, including a 28 kB `CLAUDE.md`. Round-2 spec reviews only confirmed fixes already folded in. The real bugs were caught by first-round spec reviews, first-round code reviews and Copilot's first review; later rounds found almost nothing.

## Options

- **A: Keep ADR-0004 as is.** Safest, but about 2× the cost (estimate).
- **B: Drop all spec reviews.** Rejected: first-round spec reviews caught 4 real blockers.
- **C: Make the code repo private and drop the public/private split.** Removes relays, but costs public visibility and Actions minutes. Rejected by the owner.
- **D: Keep the safety nets, cut the repeated rounds and the text (chosen).**

## Decision

1. **Spec review:** one round, no round 2; the architect folds findings in and the orchestrator checks the diff. Required only for tier 2 and for specs that touch schema or auth. A tier 1 spec ends with a ≤10-line architect self-check (risks, framework semantics, concurrency).
2. **Code review:** one full review per PR, after Copilot's first review, with Copilot's findings as input. All fixes happen in **one** fix round, followed by one delta check: Sonnet for tier 0–1, Opus for tier 2 or after a blocker, none for tier 0. A blocker still open after that goes to the owner.
3. **No re-review** for base-only updates or fixes that touch only tests or docs. The orchestrator checks CI and the diff paths.
4. **Copilot** reviews once, when the PR opens. Automatic re-review on every push is off (owner-only repository setting).
5. **Models:** Opus for full tier 1–2 reviews and all spec work; Sonnet for tier 0 reviews and delta checks; Haiku does no reviews.
6. **Length budgets:** spec ≤4 kB (link `file:line`, ≤10 acceptance criteria); review ≤2 kB, findings only; run log ≤1.5 kB; ADR ≤6 kB; `CLAUDE.md` ≤10 kB (setup, deploy and profiling reference lives in `docs/dev-guide.md`).
7. **Sessions:** a child session only when a push is needed, which means implementation. Specs and reviews run as in-session subagents. A child prompt names the issue and the `CLAUDE.md` sections to read.
8. **Tiers** follow from the files changed, using the path list in ADR-0006 ("Integration"). The orchestrator may lower a tier once, with a stated reason.

| Tier | Is | Spec review | Code review | Merge |
|---|---|---|---|---|
| 0 | Everything not below: bug fixes, tests, docs, frontend assets, log hygiene, patch/minor deps | none | Sonnet | Orchestrator |
| 1 | Permission/ownership checks, webhook handling, additive migrations, code that stores, exports or deletes personal data | none (self-check) | Opus, 1 round | Orchestrator, no veto window |
| 2 | Auth, payments, destructive migrations, infra/CI/secrets, external accounts, policy, ADR acceptance | Opus, 1 round | Opus | Owner |

   The owner gate for tier 1 is the release PR, which replaces the 12 h veto window.
9. **Public/private:** kept. The policy is one 5-line block in `CLAUDE.md`; role files link to it and prompts need not restate it. The public verdict is one line: `Review: approve @sha (tier N)`.
10. **Owner interaction:** one "Owner decisions" block per run, ≤5 items of ≤3 lines (question, recommendation, default), answered in one line like `1A 2B`. A reversible item takes its default at the next run if unanswered; tier 2 never defaults. Per issue, only the `needs-human` label and a one-line pointer.

## Owner decisions (2026-12-20)

1. The tier table is accepted, including dropping the tier 1 veto window.
2. The public/private split stays, with the reduced overhead.
3. Copilot's automatic re-review on every push goes off (owner-only setting).
4. Safe defaults apply at the next run, for reversible items only. Tier 2 never defaults.

## Consequences

- Estimated: about half the tokens and 40 % fewer sessions per tier 1 item (about 700k → 350k tokens; Opus share about 65 % → 45 %). These are estimates, not measurements.
- Risk: fewer rounds can let more bugs through. The release PR and metric 5 catch that; if it rises, restore round 2 for tier 1.
- Metrics, recorded weekly in the run log (`docs/agents.md` → "Metrics"): tokens per merged PR; review rounds per PR; planning text per item; owner decisions per run and `needs-human` wait; escaped defects (hotfixes or reverts after a release).
- Rollout: planning #74. The owner marks this ADR Accepted after it merges.
