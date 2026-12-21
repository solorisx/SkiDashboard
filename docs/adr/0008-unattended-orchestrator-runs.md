# ADR-0008: Unattended orchestrator runs and owner notifications

- **Status:** Accepted
- **Date:** 2026-12-21
- **Milestone:** 2.0 (all phases)
- **Issues:** planning #71 (merge rules), planning #106 (rollout)
- **Builds on:** [ADR-0005](0005-main-integration-and-fast-forward-production-branch.md), [ADR-0006](0006-agent-github-identity.md), [ADR-0007](0007-lean-agent-workflow.md)

## Context

ADR-0006 and ADR-0007 let the orchestrator merge tier 0 and tier 1 PRs into `main`, but the merge rules (planning #71) never landed. On 2026-12-21 the owner started 5 orchestrator runs by hand, and each one ended with "Owner: merge PR #N". Runs stop after 3 items. When a session hits a usage limit, the work waits until the owner notices and restarts it.

The goal: the owner hears only about major things (tier 2, escalations, releases) and work continues without the owner restarting it.

`main` stays the only integration branch. Code-owner review already protects the owned paths, and `production` is the gate to users (ADR-0005), so no intermediate branch is needed.

## Options

- **A: Keep manual runs and owner merges.** Safe, but the owner is the bottleneck for every PR.
- **B: Bring back an agent-only integration branch.** Rejected: ADR-0005 removed `develop` because of drift and sync merges, and code owners already gate the sensitive paths on `main`.
- **C: Scheduled runs that the agent can merge from, with resumable runs and one owner inbox (chosen).**
- **D: Run the orchestrator in GitHub Actions with an API key.** Rejected for now: costs per token, needs a new secret, and Actions logs on this repo are public.

## Decision

1. **Merging.** The orchestrator merges tier 0/1 PRs that don't touch owned paths. It does this with GitHub auto-merge (squash) on the head SHA the reviewer approved, after the gates in planning #71 pass. The reviewer approves only once all other checks pass, so the merge follows at once. A push after that can still merge without a new review; the owner accepts this risk (planning #71). The owner merges tier 2 PRs and any PR that touches an owned path. There is no veto window (ADR-0007).
2. **Runs.** A scheduled task starts the orchestrator about every 6 hours. A run keeps working until nothing is eligible, its budget is used up, or only `needs-human`/tier 2 items are left. At most 3 child sessions run at once.
3. **Milestone approval.** The owner approves a milestone's scope once: its issue list and tiers. After that, tier 0/1 items go from spec to merge without the owner. Work outside the milestone still needs the owner.
4. **Owner inbox.** One planning issue, labelled `owner-inbox`, holds everything the owner has to act on: tier 2 decisions, escalations, and the open release. Items keep their `needs-human` label; the inbox links to them.
5. **Notifications.** The orchestrator @mentions the owner only in the owner inbox, and only when an item is added or a run has been stuck for more than 12 h. The run log never mentions the owner. Everything else is silent.
6. **Resumable runs.** When work on an item starts, a claim comment records the item, the session and the time. A claim older than 6 h is stale, and the next run takes the item over on its existing branch. Implementers push work in progress at least after each acceptance criterion. Each run writes a "planned" log entry at the start and completes it at the end, so a stopped run is visible.
7. **Models.** The orchestrator runs on Sonnet; it coordinates and doesn't design. Opus stays for specs and for tier 1–2 reviews (ADR-0007).
8. **Unattended runs** never carry owner instructions (ADR-0006). Only reversible defaults that aren't tier 2 apply on their own (ADR-0007).
9. **Kill switch.** `hold` on the orchestrator-log issue stops all merges and all new work. Removing the machine account's access stops everything (ADR-0006).

## Consequences

- The owner's routine: answer the owner inbox, approve each milestone once, and promote one release a week.
- A wrong agent merge reaches `main` and, once staging exists, staging, but not `production` without the owner. It's reverted on `main`.
- Runs with nothing to do spend a little usage on their status check. Keep that check short.
- A stuck run is caught by the next scheduled run, or at the latest by the 12 h inbox mention.
- Metrics (ADR-0007) add: merges without the owner per week, stale claims taken over per week.
- Owner setup (rollout issue): turn on auto-merge and automatic deletion of head branches; create the scheduled task; create the `owner-inbox` issue and label.
- Follow-up issues: planning #71 (merge rules); planning #106 (items 2–7 in `.claude/agents/`, `docs/agents.md` and `CLAUDE.md`).

## Open questions

- After four weeks, should tier 1 PRs that touch webhooks keep agent merging, or go to the owner? Decide from metric 5 (escaped defects).
