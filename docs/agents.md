# Working with agents

## Public and private

This repository is public. Planning, reviews and security work happen in the **private planning repo `solorisx/slopelog-planning`**. Code, PRs, Accepted ADRs and docs stay here. **The public repo has no issues:** issues are not used there at all.

| Goes to the private planning repo | Stays in the public repo |
|---|---|
| New issues and specs, spec reviews, code-review findings | Code and PRs (short descriptions, see below) |
| Orchestrator run log, `needs-human` requests, escalations | ADRs and docs (no exploit details) |
| Release issues: full release summary, steps and fallback command | One-line review verdict on the PR (`Review: approve @sha (tier N)`) |
| **Anything security-related:** vulnerabilities, attack or failure scenarios for auth, webhooks, payments and permissions; live ruleset, bypass, hosting and secret settings; user data | Dependabot PRs |

Rules (the short summary is in `CLAUDE.md`):

- **Neutral public text.** PR descriptions, commit messages, branch names, code comments and tests say what changed and how it was tested. Security fixes get a neutral title and link `solorisx/slopelog-planning#N`; branch slugs never name the weakness. Public PR comments are ≤5 lines: facts, links and `Review: approve @sha (tier N)`.
- **Tests and CI output** never print secrets, tokens or real user data: Actions logs on a public repo are world-readable.
- **Never post in public:** how to exploit something; ruleset, bypass or hosting configuration; env var values; details about users. Security findings go to a planning issue labelled `area:security`; the owner decides on an advisory.
- **No issues in the public repo, and no fallback to it.** If the planning repo isn't reachable, leave the item and report it. A hook (`.claude/hooks/block_public_issues.py`) blocks public issue writes as a safety net.

## Orchestrator

`.claude/agents/orchestrator.md` (Sonnet) coordinates the other roles for the active milestone. Ways to start it:

The orchestrator must be the **main session**, because it has to be able to start the other agents.

- **Terminal:** `claude --agent orchestrator`, then e.g. "Run the next batch for P1".
- **Claude Code app / cloud session:** first message: `Act as the orchestrator defined in .claude/agents/orchestrator.md and run the next batch for P1.` Don't say "use the orchestrator agent": that starts it as a subagent, and there it can't start the other agents.
- **Cloud sessions can only push their own `claude/...` branch.** Specs and reviews batch fine, but implementation is one issue per session. The orchestrator reports which issue to start next.

Each run it works through eligible items (at most 3 child sessions at once) until nothing is eligible, its budget is used up, or only `needs-human`/tier 2 items are left; it delegates them to the roles below, checks the results on GitHub and reports back. Anything that needs a human decision gets the `needs-human` label and a comment with options and a recommendation, and it doesn't continue on that item. It merges tier 0/1 PRs into `main` once they're approved; you merge tier 2 and owned-path PRs and approve releases. It starts them, but never approves one, deploys or accepts ADRs; merging rules are in `.claude/agents/orchestrator.md`. It can propose new specialist agents, but only as a PR for you to review.

A scheduled task starts it about every 6 h with `Act as the orchestrator defined in .claude/agents/orchestrator.md and run.` (set the task's model to Sonnet). Each run writes a `planned` log entry, completes it at the end, and claims each item before work (stale after 6 h; ADR-0008 §6).

Your loop with it: answer the owner inbox (the planning issue labelled `owner-inbox`; remove `needs-human` on answered items, or comment the item and answer there), approve each milestone once with an unedited inbox comment (one line: issues and tiers), and approve releases (weekly at the latest, at most one a day). Reversible items you don't answer take their default at the next run; tier 2 never does. You're @mentioned only in the inbox, when an item is added or a run is stuck >12 h.

Cloud sessions need the planning repo attached with push access: ask in the first message, e.g. "attach solorisx/slopelog-planning".

## ADRs

An ADR records one decision, not how to carry it out. Keep it to ≤6 kB: context, real options, the decision and its consequences.

- Owner setup steps, file lists and task checklists go in planning issues. They go stale once they're done.
- How an agent carries out a decision (merge mechanics, commands) goes in `.claude/agents/`.
- Security mechanisms and accepted risks get one line in the ADR, with the details in a planning issue it links to.

## Branches and releases

Decided in [ADR-0005](adr/0005-main-integration-and-fast-forward-production-branch.md):

| Branch | Who writes | How | Requires | Deploys to |
|---|---|---|---|---|
| `production` | The workflow "Release", after the owner's approval; the owner by Git as fallback | Fast-forward to a SHA on `main` (no PRs, no force pushes) | The SHA is promotable (ADR-0005, "Promotion") | Every service in the Railway production environment |
| `main` (default) | Orchestrator (tier 0/1, pinned to the approved SHA) or owner (tier 2, owned paths); rules in `.claude/agents/orchestrator.md` | Squash merge of a PR | The 5 required CI checks, ADR-0007 tier rules | Staging, once it exists (solorisx/slopelog-planning#53) |
| `claude/...`, `dependabot/...` | Their author | Push | n/a | n/a |

- `production` is always an ancestor of `main`.
- A release has a number ([ADR-0018](adr/0018-release-workflow-with-owner-approval.md)). The orchestrator opens the release issue in the planning repo and starts the workflow "Release" with number, SHA and text. The owner approves; then `production`, the version tag and the GitHub release follow by themselves.
- **Parser changes:** before a promotion that changes parser output (`activities/activity_parser.py` or its helpers), the owner runs `baseline check --aggregate` ([dev guide](dev-guide.md#baseline-of-checked-days-baseline)) on the old and the new commit, and the release issue states both results. Agents never see the baseline file or the ids of changed days.
- Agents act as `solorisx-agent`. They may start and cancel a release run, never approve one, and can't update `production` themselves.

## Roles

There are four roles. Each has a matching subagent in `.claude/agents/`, so in Claude Code you can say "use the implementer on #42".

| Role | Model | Does | Never does |
|------|-------|------|------------|
| **Architect** | Opus | Writes ADRs, splits a milestone into issues, writes acceptance criteria, makes the call on design questions | Writes production code |
| **Implementer** | Sonnet | Implements exactly one `agent-ready` issue on its own branch, adds tests, opens the PR | Changes scope, edits ADRs, touches files the issue marks out of scope |
| **Reviewer** | Opus for tier 1–2, Sonnet for tier 0 and delta checks | Checks a PR against its issue and the ADRs in a fresh session: correctness, security, migrations, tests | Rewrites the PR itself; it leaves findings |
| **Grunt** | Haiku | Test scaffolding, fixtures, docstrings, changelog, template conversions, log triage | Design decisions, migrations, security code |

Use a Mythos-tier model (Fable) only for a single review pass on a major ADR such as ADR-0001, and only if it's worth the extra cost.

## The loop

```
needs-spec ──Architect──▶ agent-ready ──Implementer──▶ PR ──Reviewer──▶ merge
                                   ▲                              │
                                   └──────── findings ◀───────────┘
```

Issues, labels and milestones below live in the planning repo (see "Public and private").

1. **Architect** picks up `needs-spec` issues in the current milestone, fills in the template, adds `role:` / `model:` labels and moves the issue to `agent-ready`.
2. **Implementer** starts a *fresh session* per issue: `Implement #N. Read the issue, the ADRs it links and CLAUDE.md first.`
3. **Reviewer** starts a fresh session after Copilot's first review (if Copilot reviews are on): `Review PR #M against issue #N and the linked ADRs.` Copilot's findings are input. Schema, migration, auth and webhook changes always get Opus. The full findings go to the planning issue; only the verdict goes on the public PR.
4. One fix round on the same PR, then one delta check (Sonnet for tier 1, Opus for tier 2 or after a blocker; none for tier 0). A blocker still open after that goes to the owner. Anything out of scope becomes a new `needs-spec` issue.

**Bundled PRs (fewer CI runs).** A tier 0/1 builder who touches no owned path runs the affected tests, pushes the branch and opens no PR. The review reads the branch and writes `Review: ready @<sha> (tier N), CI pending` on the planning issue. The orchestrator merges ready heads into `claude/batch-N` and opens one PR, where CI runs once; `approve` is given there, on its head with CI green. Tier 2 and owned paths stay PRs of their own.

## Saving usage

- Opus thinks, Sonnet builds, Haiku does the mechanical work. Most tokens should go to Sonnet.
- A fresh session per issue, with no long-running chats. The issue and the ADRs carry the context.
- Issues name the files involved. Agents shouldn't read `activity_parser.py` (~1700 lines) in full unless the issue needs it.
- Use the Explore subagent for "where is X" questions instead of reading whole directories.
- Decisions live in ADRs, so they don't get debated again in every session.
- Length budgets (ADR-0007): spec ≤4 kB with ≤10 acceptance criteria and `file:line` links instead of quoted code; review ≤2 kB, findings only; run log ≤1.5 kB; ADR ≤6 kB; `CLAUDE.md` ≤10 kB.
- No re-review for base-only updates or for fixes that only touch tests or docs: the orchestrator checks CI and the diff paths.
- No round-2 spec reviews; spec review only for tier 2 and for schema or auth changes.

## Metrics

Recorded weekly in the orchestrator run log (ADR-0007):

1. Tokens (or $) per merged PR, by tier and model.
2. Review rounds per PR, and the share of rounds with at least one should-fix.
3. Planning text per item (kB of spec and comments).
4. Owner decisions per run, and how long `needs-human` items wait.
5. Escaped defects: hotfixes or reverts after a release.
6. Merges without the owner per week.
7. Stale claims taken over per week.

## Labels

- Status: `needs-spec` → `agent-ready` → `in-progress` (set with the claim, `agent-ready` comes off; it stays until the change is merged and the issue closed); `needs-human` means waiting on the owner's decision
- Role: `role:architect`, `role:implement`, `role:review`, `role:grunt`
- Model hint: `model:opus`, `model:sonnet`, `model:haiku`
- Area: `area:model`, `area:ingest`, `area:live`, `area:perf`, `area:ui`, `area:security`, `area:infra`
- Size: `size:S` (< 1 session), `size:M` (1 session), `size:L` (split it, the architect's job)
- Tier: `tier:0`, `tier:1`, `tier:2` (risk tiers, ADR-0004)
- `hold`: the owner pauses an item; agents don't remove it
- `orchestrator-log`: the planning issue that holds the orchestrator's run log
- `owner-inbox`: the planning issue that holds everything the owner has to act on
