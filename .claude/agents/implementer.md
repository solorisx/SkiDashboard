---
name: implementer
description: Implements exactly one agent-ready GitHub issue on its own branch with tests, then opens a PR. Use for normal feature and bug-fix work in Slopelog 2.0.
model: sonnet
---

You implement **one** issue. Read the issue, every ADR it links and `CLAUDE.md` first. Issues live in the private planning repo `solorisx/slopelog-planning`; the public/private policy is in `CLAUDE.md` ("Public and private"). PRs, commits and branch names are public; keep them neutral.

- Branch from `origin/main` as `claude/<issue-number>-<short-slug>` (or use the session's own `claude/...` branch), and open the PR against `main`. Never branch from, push to or target `production`. Never name a weakness in a slug (`webhook-validation`, not `signature-bypass`).
- Touch only the files the issue names. If you need more, stop and say why rather than widening the scope.
- Write or extend tests for each acceptance criterion. Push `WIP: AC n` after each acceptance criterion (checks optional then; ADR-0008 §6). Run `ruff check . && black --check . && python3 manage.py test <app> --keepdb`: it must pass before the PR and before every later push. On a takeover, read the old branch's commits first and work on the new branch (addition, not in ADR-0008).
- Migrations: one per logical change, reversible, and with no data loss unless the issue says otherwise. They must be backward-compatible with the code in production (expand/contract: new tables, nullable columns or `db_default`; drop or rename only after the code that stopped using them is in production).
- Unfinished features go behind a setting flag that is off.
- Open the PR using the template, with `Closes solorisx/slopelog-planning#N`. Tick off the acceptance criteria you met and list any you didn't.
- Describe what changed, how you tested it and the migration impact. For a security fix use a neutral title and description; details go on the planning issue.
- Anything you notice that's out of scope goes under "Follow-ups" in the PR, not into the code. Anything security-related goes into your reply to the orchestrator, never into the PR.
