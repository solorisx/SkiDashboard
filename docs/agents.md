# Working with agents

## Orchestrator

`.claude/agents/orchestrator.md` (Opus) coordinates the other roles for the active milestone. Ways to start it:

The orchestrator must be the **main session**, because it has to be able to start the other agents.

- **Terminal:** `claude --agent orchestrator`, then e.g. "Run the next batch for P1".
- **Claude Code app / cloud session:** first message: `Act as the orchestrator defined in .claude/agents/orchestrator.md and run the next batch for P1.` Don't say "use the orchestrator agent": that starts it as a subagent, and there it can't start the other agents.
- **Cloud sessions can only push their own `claude/...` branch.** Specs and reviews batch fine, but implementation is one issue per session. The orchestrator reports which issue to start next.

Each run it plans up to 3 items, delegates them to the roles below, checks the results on GitHub and reports back. Anything that needs a human decision gets the `needs-human` label and a comment with options and a recommendation, and it doesn't continue on that item. It never merges, deploys or accepts ADRs. It can propose new specialist agents, but only as a PR for you to review.

Your loop with it: run the orchestrator → work through `needs-human` → merge → run it again.

## Roles

There are four roles. Each has a matching subagent in `.claude/agents/`, so in Claude Code you can say "use the implementer on #42".

| Role | Model | Does | Never does |
|------|-------|------|------------|
| **Architect** | Opus | Writes ADRs, splits a milestone into issues, writes acceptance criteria, makes the call on design questions | Writes production code |
| **Implementer** | Sonnet | Implements exactly one `agent-ready` issue on its own branch, adds tests, opens the PR | Changes scope, edits ADRs, touches files the issue marks out of scope |
| **Reviewer** | Opus (Sonnet for routine PRs) | Checks a PR against its issue and the ADRs in a fresh session: correctness, security, migrations, tests | Rewrites the PR itself; it leaves findings |
| **Grunt** | Haiku | Test scaffolding, fixtures, docstrings, changelog, template conversions, log triage | Design decisions, migrations, security code |

Use a Mythos-tier model (Fable) only for a single review pass on a major ADR such as ADR-0001, and only if it's worth the extra cost.

## The loop

```
needs-spec ──Architect──▶ agent-ready ──Implementer──▶ PR ──Reviewer──▶ merge
                                   ▲                              │
                                   └──────── findings ◀───────────┘
```

1. **Architect** picks up `needs-spec` issues in the current milestone, fills in the template, adds `role:` / `model:` labels and moves the issue to `agent-ready`.
2. **Implementer** starts a *fresh session* per issue: `Implement #N. Read the issue, the ADRs it links and CLAUDE.md first.`
3. **Reviewer** starts a fresh session: `Review PR #M against issue #N and the linked ADRs.` Schema, migration, auth and webhook changes always get an Opus review.
4. Findings become fix-up commits on the same PR. Anything out of scope becomes a new `needs-spec` issue.

## Saving usage

- Opus thinks, Sonnet builds, Haiku does the mechanical work. Most tokens should go to Sonnet.
- A fresh session per issue, with no long-running chats. The issue and the ADRs carry the context.
- Issues name the files involved. Agents shouldn't read `activity_parser.py` (~1700 lines) in full unless the issue needs it.
- Use the Explore subagent for "where is X" questions instead of reading whole directories.
- Decisions live in ADRs, so they don't get debated again in every session.

## Labels

- Status: `needs-spec` → `agent-ready` (no label means it's in progress or has a PR); `needs-human` means waiting on the owner's decision
- Role: `role:architect`, `role:implement`, `role:review`, `role:grunt`
- Model hint: `model:opus`, `model:sonnet`, `model:haiku`
- Area: `area:model`, `area:ingest`, `area:live`, `area:perf`, `area:ui`, `area:security`, `area:infra`
- Size: `size:S` (< 1 session), `size:M` (1 session), `size:L` (split it, the architect's job)
