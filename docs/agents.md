# Working with agents

## Public and private

This repository is public. Planning, reviews and security work happen in the **private planning repo `solorisx/slopelog-planning`**. Code, PRs, Accepted ADRs and docs stay here. **The public repo has no issues:** issues are not used there at all.

| Goes to the private planning repo | Stays in the public repo |
|---|---|
| New issues and specs, spec reviews, code-review findings | Code and PRs (short descriptions, see below) |
| Orchestrator run log, `needs-human` requests, escalations | ADRs and docs (no exploit details) |
| Release issues: full release summary and promotion command | Review verdict block on the PR (`Tier`, `Verdict`, `Reviewed head`) |
| **Anything security-related:** vulnerabilities, attack or failure scenarios for auth, webhooks, payments and permissions; live ruleset, bypass, hosting and secret settings; user data | Dependabot PRs |

Rules for anything posted in the public repo:

- **PR descriptions** say what changed for the user, how it was tested and the migration impact. Security fixes get a neutral title and description, for example "Validate Strava webhook requests". Don't describe the attack or say what was exploitable before the fix. Link the planning issue for details: `Closes solorisx/slopelog-planning#N`.
- **Comments** (on PRs only) are at most 5 lines: facts, links and the verdict block. Findings, options and reasoning go to the planning repo, with a link back.
- **Commit messages and branch names** are public too. Use the issue number and a neutral slug, for example `claude/41-webhook-validation`, never one that names the weakness, for example `...-signature-bypass`.
- **Code comments, tests and CI output** stay neutral: no "this endpoint used to trust any request" comments, and tests don't print secrets, tokens or real user data. Actions logs on a public repo can be read by anyone.
- **Never post in public:** how to exploit something, which gates or checks an agent relies on, ruleset or bypass configuration, env var values, or details about users.
- **Security findings** go to a planning issue labelled `area:security`. Never put them in a public issue, PR or comment. The owner decides whether to open a GitHub security advisory.
- **Planning repo not reachable** (not attached to the session, or a 403/404): don't fall back to the public repo. Leave the item where it is and report it in the session reply.
- **No issues in the public repo.** Never create an issue there, or comment on, label or edit one. PR comments and labels are fine. Open public issues are being transferred to the planning repo, after which Issues is turned off. Until then, leave the remaining public issues alone and work from the planning repo.
- **Enforced by a hook:** `.claude/hooks/block_public_issues.py` (wired in `.claude/settings.json`) blocks Bash calls that create or write to issues in the public repo. It's a safety net, not a replacement for the rules above.

## Orchestrator

`.claude/agents/orchestrator.md` (Opus) coordinates the other roles for the active milestone. Ways to start it:

The orchestrator must be the **main session**, because it has to be able to start the other agents.

- **Terminal:** `claude --agent orchestrator`, then e.g. "Run the next batch for P1".
- **Claude Code app / cloud session:** first message: `Act as the orchestrator defined in .claude/agents/orchestrator.md and run the next batch for P1.` Don't say "use the orchestrator agent": that starts it as a subagent, and there it can't start the other agents.
- **Cloud sessions can only push their own `claude/...` branch.** Specs and reviews batch fine, but implementation is one issue per session. The orchestrator reports which issue to start next.

Each run it plans up to 3 items, delegates them to the roles below, checks the results on GitHub and reports back. Anything that needs a human decision gets the `needs-human` label and a comment with options and a recommendation, and it doesn't continue on that item. It never updates `production`, deploys or accepts ADRs; merging rules are in `.claude/agents/orchestrator.md`. It can propose new specialist agents, but only as a PR for you to review.

Your loop with it: run the orchestrator → work through `needs-human` in the planning repo → merge → promote when a release issue is open → run it again.

Cloud sessions need the planning repo attached with push access: ask in the first message, e.g. "attach solorisx/slopelog-planning".

## ADRs

An ADR records one decision, not how to carry it out. Keep it to about 60 lines: context, real options, the decision and its consequences.

- Owner setup steps, file lists and task checklists go in planning issues. They go stale once they're done.
- How an agent carries out a decision (merge mechanics, commands) goes in `.claude/agents/`.
- Security mechanisms and accepted risks get one line in the ADR, with the details in a planning issue it links to.

## Branches and releases

Decided in [ADR-0005](adr/0005-main-integration-and-fast-forward-production-branch.md):

| Branch | Who writes | How | Requires | Deploys to |
|---|---|---|---|---|
| `production` | Owner only | Fast-forward to a SHA on `main` (no PRs, no force pushes) | The SHA is promotable (ADR-0005, "Promotion") | Every service in the Railway production environment |
| `main` (default) | Whoever merges PRs (merging rules: `.claude/agents/orchestrator.md`) | Squash merge of a PR | The 3 CI checks, ADR-0004 tier rules | Staging, once it exists (solorisx/slopelog-planning#53) |
| `claude/...`, `dependabot/...` | Their author | Push | n/a | n/a |

- `production` is always an ancestor of `main`.
- A release is the owner fast-forwarding `production` to the SHA named in a release issue in the planning repo.
- Agents act as `solorisx-agent` and can't update `production`.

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

Issues, labels and milestones below live in the planning repo (see "Public and private").

1. **Architect** picks up `needs-spec` issues in the current milestone, fills in the template, adds `role:` / `model:` labels and moves the issue to `agent-ready`.
2. **Implementer** starts a *fresh session* per issue: `Implement #N. Read the issue, the ADRs it links and CLAUDE.md first.`
3. **Reviewer** starts a fresh session: `Review PR #M against issue #N and the linked ADRs.` Schema, migration, auth and webhook changes always get an Opus review. The full findings go to the planning issue; only the verdict block goes on the public PR.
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
- Tier: `tier:0`, `tier:1`, `tier:2` (risk tiers, ADR-0004)
- `hold`: the owner pauses an item; agents don't remove it
- `orchestrator-log`: the planning issue that holds the orchestrator's run log
