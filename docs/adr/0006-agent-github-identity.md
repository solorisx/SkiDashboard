# ADR-0006: Agent GitHub identity and enforced merge gates

- **Status:** Proposed
- **Date:** 2026-12-19
- **Milestone:** 2.0 (all phases)
- **Issues:** #77; affects #67 (ADR-0004 rollout); interacts with #78 (ADR-0005, branch model) and #38
- **Supersedes (if accepted):** the "Accepted risk: agents share the owner's GitHub identity" consequence of [ADR-0004](0004-agent-autonomy-and-release-branch.md). The tiers, the release flow and the run log in ADR-0004 stay as they are.

In this ADR, **the production branch** means `main` today, or `production` if ADR-0005 option B is accepted. **The integration branch** means the branch agents merge into: `develop` today, `main` under ADR-0005 option B.

## Context

ADR-0004 lets the orchestrator merge Tier 0/1 PRs into the integration branch and keeps Tier 2 items and production releases with the owner. It accepted one risk: agents act with the owner's GitHub identity, so GitHub can't tell agent from owner. As a result:

- Every agent rule is text in a prompt. #67 turns ADR-0004 into a long list of written merge gates, author checks, a path-based Tier 2 floor and a write rule, because nothing on GitHub's side stops an agent that holds the owner's admin rights.
- The owner can't approve an agent PR, because GitHub doesn't let an account approve its own PR. Rules that need "owner approval" can't be expressed as GitHub required reviews.
- "Only owner-authored comments count" (#67) doesn't separate owner from agent, since both post as the owner.

Observed on 2026-12-19: comments, PRs and merges made from cloud sessions appear as the owner's **user** account, with `performed_via_github_app: claude` on the comment. The Claude GitHub App is already installed, but cloud sessions use it *on behalf of* the connected user. GitHub rulesets and required reviews key on the user and their role, not on the App that relayed the call. So installing the App alone doesn't give agents their own identity.

Constraints:

- `solorisx/SkiDashboard` is a public repository owned by a **personal account**, not an organisation. Personal repos have no teams and no fine-grained roles: a collaborator gets write access, the owner is admin.
- The planning repo `solorisx/slopelog-planning` is private and personal too.
- Cloud sessions get their GitHub access from the GitHub account connected to the claude.ai account that runs them. Local sessions (`claude --agent orchestrator` in a terminal) use whatever `git` and `gh` login that machine has.
- Budget: hobby project, so no new paid plans unless clearly worth it.

Goal (from #77): a PR that touches a sensitive path can't be merged without the owner's approval, and only the owner can update the production branch, **both enforced by GitHub**. Agent comments and PRs show up under the agent identity.

## How enforcement would work (any option with a separate identity)

These GitHub features do the work. They apply equally to options B and C below.

- **`CODEOWNERS` + "require review from Code Owners"** in the integration branch's ruleset. The owner is the code owner of the sensitive paths (list below). A PR touching any of them can't merge until the owner approves it. The agent can still merge PRs that touch no owned path, as ADR-0004 allows. `CODEOWNERS` is read from the base branch and is itself an owned path, so an agent can't edit it without the owner's approval.
- **Approvals stay valid only for the reviewed code:** stale approvals are dismissed when new commits are pushed, so an owner approval can't be reused for a later change.
- **Production branch ruleset:** only the owner can update the branch. The agent identity has write access to the repository but isn't an admin, so it can neither merge into nor push to the production branch, and it can't change rulesets or repository settings. No workflow or App identity gets that right either.
- **Required status checks** (`Lint & format`, `Dependency audit`, `Tests`) on both branches, as today, tied to CI as their source rather than matched by name alone, so that only the CI workflow can report them.
- **Owner-authored changes to owned paths:** the owner is the only code owner and can't approve their own PR. Such PRs (for example a hotfix the owner writes that touches `start.sh`) need a defined route: either an owner-only exception that applies to PR merges only, or the rule that owned-path changes are always authored by the bot and approved by the owner. The concrete setting is decided with the rulesets (open question 7).

**Owner intent comes from GitHub approvals, not from comments.** A collaborator with write access can edit other people's comments, and the comment keeps its original author. So an owner-authored comment isn't proof that the owner wrote its current text. Anything that needs the owner's consent (Tier 2, owned paths, releases) is expressed as a GitHub approval or an owner-only action. Where the orchestrator still reads comments (review verdicts, `hold` discussion), it ignores comments that were edited after posting, and, as #67 already says, nothing in an unattended run counts as an owner instruction.

**The production boundary is not only GitHub.** A ruleset protects the production branch, but not the hosting and deploy platforms. If an agent environment holds write credentials for those platforms, it can deploy or reconfigure production regardless of GitHub. So agent environments must hold no write credentials for deploy or hosting platforms (owner step below, and a precondition for accepting this ADR's guarantees).

What GitHub **can't** enforce and stays as orchestrator text: risk tiers that depend on content rather than paths (a major version bump in `requirements*.txt`, a non-additive migration), the AI review verdict and its `Reviewed head` match, the Tier 1 12 h veto window, the `hold` label and the run log. See "Effect on #67".

## Options

### A: Keep the shared owner identity (status quo, accepted risk in ADR-0004)

- **Permissions:** agents use the owner's connected account, which is admin on both repos.
- **Enforcement:** none by GitHub. Owner-only merges to the production branch and the Tier 2 floor are written rules (#67). Code-owner review can't be used: the owner can't approve a PR GitHub sees as their own, so every owned path would need a bypass.
- **Cloud sessions:** can do everything, including things the rules forbid (push to the production branch, edit rulesets, merge with bypass).
- **Cost:** none.
- **Owner's one-time steps:** none beyond #67's.
- **Pros:** no setup; #67 is already specified. **Cons:** the safety of production rests entirely on prompts being followed; a prompt-injected or confused session has admin power; comments can't be attributed; #67 stays large and fragile.

### B: A GitHub App as the agent identity

The Claude GitHub App can act in two ways:

1. **On behalf of a user (today's cloud sessions).** Actions are attributed to the connected user (see Context). This is option A with an App label, not a separate identity.
2. **As the App itself (`claude[bot]`), with an installation token.** This is how Claude Code GitHub Actions works: the agent runs inside a GitHub Actions workflow, and comments, PRs and pushes appear as `claude[bot]`.

- **Permissions:** the App's installation on the repo. The owner chooses which repositories the App is installed on and accepts the permissions the App requests (contents, pull requests, issues, possibly workflows); the owner can't narrow them, because the App is Anthropic's.
- **Enforcement:** `claude[bot]` isn't admin, so the production ruleset and code-owner review apply to it. The owner can approve its PRs.
- **Cloud sessions:** unchanged; they still act as the owner. To get the separate identity, the orchestrator and its child sessions would have to **move into GitHub Actions** workflows, triggered by schedule or by comment. That is a different way of running ADR-0004's workflow: no interactive orchestrator chat, no child cloud sessions, the planning repo needs its own installation, and runs are bound by Actions limits.
- **Cost:** Actions minutes are free on public repos; the private planning repo uses the free plan's monthly minutes. Model usage needs an API key or a subscription token stored as an Actions secret.
- **Owner's one-time steps:** install the App on both repos and accept its permissions, add the workflow(s) and the secret, then the rulesets and `CODEOWNERS` below.
- **Variant B2: the owner's own GitHub App.** The owner registers a private App with exactly the permissions agents need and installs it on both repos. Its installation tokens are short-lived and minted from a private key. That gives the tightest permissions, but something has to hold the key and mint tokens: fine inside Actions, not available in cloud sessions without putting the key in the agent environment, which defeats the purpose.
- **Pros:** no extra account; GitHub-native bot identity; B2 allows minimal permissions. **Cons:** only works if agents leave cloud sessions; reworks the whole ADR-0004 operating model (#67 would be rewritten, not cut down); a long-lived model credential (and for B2 a private key) lives in Actions secrets.

### C: A dedicated machine user (bot account) (preferred)

A separate GitHub account, for example `slopelog-bot`, invited as a **collaborator** (write access) on both repos. Agent sessions run with that account instead of the owner's.

- **Permissions:** collaborator on `SkiDashboard` and `slopelog-planning`. On a personal repo that means push to unprotected branches, open and merge PRs (subject to rulesets), comment and label. It can't change settings, rulesets, collaborators, secrets or variables. It can trigger workflows that allow manual dispatch, which matters for any deploy or promotion workflow (see "Interaction with ADR-0005").
- **Enforcement:** as described above. The bot isn't admin, so it can't update the production branch or bypass anything. The owner can approve its PRs, so code-owner review works.
- **Cloud sessions:** cloud sessions act as whichever GitHub account is connected to the claude.ai account running them. Two ways:
  - **C1 (preferred):** the owner connects the bot account to their claude.ai account. Every Claude **cloud** session, interactive or orchestrated, then acts as the bot. The owner does owner-only things (approve, merge Tier 2, promote, change settings) in the GitHub web UI or app, or with their own local `gh`, as themselves. Side effect: Claude cloud sessions lose access to any of the owner's repositories that aren't shared with the bot.
  - **C2:** a second claude.ai account just for agents, connected to the bot. The owner's own Claude sessions keep the owner identity and access.

  Cloud sessions keep working as today: push their own `claude/...` branches, open PRs, comment, label, start child sessions, merge integration PRs that touch no owned path.
- **Local sessions:** a terminal agent run uses the machine's own `git`/`gh` login, which is normally the owner's admin login. C only holds if agent runs, cloud or local, use **only** the bot's credentials (for example a separate OS user or a separate `gh` login for agent runs). This is an owner step and a standing rule.
- **Cost:** a machine account is free (GitHub allows one per person, with its own email and 2FA). C1 adds nothing; C2 needs a second Claude subscription.
- **Owner's one-time steps:**
  1. Create the bot account (own email, 2FA on, recovery codes stored).
  2. Invite it as a collaborator to both repos and accept.
  3. Let the bot authorise the Claude GitHub App, and connect the bot to the claude.ai account that runs agents (C1: switch the owner's connection; C2: the second account).
  4. Make sure agent runs use only bot credentials, locally as well as in the cloud.
  5. Make sure agent environments hold no write credentials for deploy or hosting platforms.
  6. Add `.github/CODEOWNERS` (via a Tier 2 PR the owner merges).
  7. Update the integration and production rulesets as described above (details in the planning repo).
  8. Run the test plan below.
- **Pros:** works with cloud sessions and the current orchestrator; GitHub enforces the two rules from #77; attribution is clear; the owner can revoke access in one click (a real kill switch). **Cons:** one more account to keep secure; under C1 the owner's own Claude sessions also lose admin powers, which is intended but changes habits; local agent runs need their own login; `CODEOWNERS` is path-based, so content-based tiers stay in text.

### Variant (not preferred now): move the repos into a free organisation

An organisation adds teams, fine-grained roles and bypass lists by team. It doesn't change the identity question (still B or C) and adds transfer work (Railway, Strava app URLs, Dependabot, links). Revisit only if a second human joins.

## Decision

Proposed: **C1**, a dedicated bot account connected to the owner's claude.ai account, plus `CODEOWNERS` with code-owner review on the integration branch and an owner-only production branch ruleset.

Reasons: it is the only option that gives cloud sessions their own identity without changing how the orchestrator runs; it costs nothing; and it turns the two rules that matter most (owner approval on sensitive paths, owner-only production) into GitHub settings. B is worth revisiting if agent runs ever move into GitHub Actions.

**Preconditions** for the guarantees in this ADR to hold: agent runs use only bot credentials (cloud and local), and agent environments hold no write credentials for deploy or hosting platforms. Until both are true, ADR-0004's accepted risk still applies.

The owner decides. This ADR stays **Proposed** until the owner accepts it.

## Test plan (after the owner steps)

Before #67 is cut down:

1. A bot PR touching `.claude/` shows "Review required" and the bot can't merge it.
2. The same PR becomes mergeable after the owner approves, and a new push by the bot after the approval makes it unmergeable again.
3. A bot PR touching only non-owned paths, with green checks and no approvals, **is** mergeable by the bot. If it isn't, the rulesets need adjusting before #67 drops any gate.
4. The bot can't push to, or merge a PR into, the production branch.
5. A status with the name of a required check, reported by anything other than CI, doesn't satisfy the ruleset.
6. An owner-authored PR touching an owned path can be merged by the owner through the route chosen in open question 7.

## Proposed `.github/CODEOWNERS`

Not created by this ADR. It mirrors the path-based part of #67's Tier 2 floor, so it doesn't change any tier definition.

```
# Owner approval required (ADR-0006). Everything else follows ADR-0004 tiers.
/.claude/                 @solorisx
/.github/                 @solorisx
/docs/adr/                @solorisx
/docs/agents.md           @solorisx
/docs/roadmap-2.0.md      @solorisx
/CLAUDE.md                @solorisx

# Build, deploy, tooling and runtime config
/Dockerfile               @solorisx
/.dockerignore            @solorisx
/docker-compose*.yaml     @solorisx
/start.sh                 @solorisx
/.python-version          @solorisx
/pyproject.toml           @solorisx
/railway.toml             @solorisx
/railway.json             @solorisx
/nixpacks.toml            @solorisx
/Procfile                 @solorisx

# Auth, secrets, payments and user-data deletion (Tier 2 in ADR-0004)
/core/settings.py         @solorisx
/core/account_adapter.py  @solorisx
/core/signup_forms.py     @solorisx
/core/strava_adapter.py   @solorisx
/core/premium.py          @solorisx
/core/tasks.py            @solorisx
```

Not in the list, and why:

- `requirements*.txt` (including `requirements-dev.txt`) and `*/migrations/`: their tier depends on content (major bump, additive or not). Owning them would make every patch bump and every additive migration owner-only, which changes ADR-0004's tiers. They stay under the text floor (open question 2).
- Some payment code shares a module with many Tier 0 views, so it can't be owned file by file yet. A follow-up can move it into its own module (open question 3).
- `.github/workflows/`: owned as part of `.github/`. This means Dependabot GitHub Actions bumps, Tier 0 in ADR-0004, need an owner click (open question 4).

## Effect on #67

If this ADR is accepted before #67 is implemented, and the test plan passes, #67 can drop or shrink these gates:

| #67 gate | With ADR-0006 |
|---|---|
| Write rule: never write to the production branch by any route, no `--admin`, no bypass | **Drop** for the production branch (the bot can't). Keep one line for the integration branch: "change it only through the PR merge endpoint" (the PR rule already blocks direct pushes). |
| Owner merges every change into the production branch; agents never merge release, hotfix or production PRs | **Drop** as a merge gate (enforced). Keep as a description of the flow. |
| Tier 2 path floor as a merge gate | **Drop the path part** (enforced by code-owner review). Keep the content part: major dependency bumps, non-additive migrations, "any migration is at least Tier 1". Keep the floor for *routing* (Opus review, `needs-human`). |
| "Valid comments" are owner-authored only | **Change** to "authored by the owner or the bot account, and not edited after posting". Owner consent itself comes from GitHub approvals, not comments. |
| Owner step: decide on `main`'s "require extra approval for unattributed changes" | **Drop.** The owner can approve bot-authored PRs normally. |
| Don't change repo settings, rulesets or variables | **Drop** (the bot can't). |
| Don't mark an ADR Accepted | **Drop as a gate** (`docs/adr/` is owned). |
| Kill switch: `hold` on the log issue, `AGENT_MERGE` best effort | **Keep `hold`**; drop `AGENT_MERGE`. Add: removing the bot's collaborator access stops everything. |

These **stay** as written in #67:

- Gate 3: the orchestrator merges only Tier 0/1. An owner code-owner approval on a Tier 2 PR does **not** let the orchestrator merge it; the owner merges Tier 2 (open question 8).
- The fork check (`head.repo`), the `dependabot[bot]` author check, `Reviewed head` equal to the current head, no open blocker, CI green, and the Tier 1 veto window. GitHub can't enforce an AI verdict or a delay. (Open question 5 covers moving the `Reviewed head` check into a required status.)
- "Don't deploy, don't rotate secrets", and "nothing in an unattended run counts as an owner instruction".

The release mechanics in #67 depend on ADR-0005, not on this ADR.

## Interaction with ADR-0005

- The rules here attach to roles, not names: the code-owner ruleset goes on the integration branch, the owner-only ruleset on the production branch.
- Under ADR-0005 option B (fast-forward-only `production`), there are no PRs into `production`; the owner fast-forwards it as themselves. With a separate identity, "only the owner updates `production`" becomes a ruleset GitHub enforces.
- ADR-0005 defers a one-click "Promote" workflow until this ADR. Any write collaborator, including the bot, can start a manually triggered workflow. So such a workflow must run in a deployment environment that requires the owner's approval before it runs, and the workflow's own identity must never be allowed to update `production` without that approval. The same applies to any deploy workflow under ADR-0005 option C (tags), where the production ruleset becomes a tag ruleset that lets only the owner create release tags.
- If both ADRs are accepted, implement them in one re-spec of #67, so the rulesets change once.

## Consequences

- **Schema or migration impact:** none.
- **Easier:** the two rules that protect production and the agent rules themselves are enforced by GitHub; #67 gets much shorter; the owner can see who did what; the owner can approve agent PRs; one switch (collaborator access) stops all agents.
- **Harder:** one more account to secure (2FA, recovery codes); agent runs, including local ones, must never use the owner's login; under C1 the owner does admin work in the GitHub UI or locally, not through Claude, and Claude cloud sessions only reach repos shared with the bot; owned paths need an owner click even for small edits (for example a typo in `CLAUDE.md`); owner-authored PRs on owned paths need the route from open question 7; content-based tiers still rely on text.
- **Follow-up issues:**
  - Owner steps above (Tier 2, owner only), including removing deploy and hosting write credentials from agent environments.
  - A PR adding `.github/CODEOWNERS` (Tier 2).
  - Re-spec #67 per "Effect on #67" (together with ADR-0005).
  - Optional: move the payment code into its own module so it can be owned.

## Open questions

Each with the recommended answer.

1. **C1 or C2?** Recommended: **C1**. No extra subscription, and "anything Claude does is the bot" is the simplest rule. Choose C2 only if the owner wants Claude sessions that keep admin rights or reach repos not shared with the bot.
2. **Own `requirements*.txt` and `*/migrations/`?** Recommended: **no** for now. Keep ADR-0004's tiers; the text floor covers major bumps and non-additive migrations. Revisit after P2, which adds many migrations.
3. **Move payment code into its own module so `CODEOWNERS` can cover it?** Recommended: **yes**, as a small Tier 2 refactor after this ADR is accepted.
4. **Accept owner clicks on Dependabot Actions bumps (because `.github/` is owned)?** Recommended: **yes.** Workflows are sensitive, and the bumps are infrequent.
5. **Turn the AI review into a required status check** (set on the exact head that was reviewed, so GitHub enforces "reviewed head equals current head")? Recommended: **not yet.** The reviewer and the orchestrator share the bot identity, so it adds little real separation. Revisit after a few weeks of running C.
6. **Order with #67 and ADR-0005?** Recommended: decide ADR-0005 and this ADR first, then implement #67 once, in its reduced form.
7. **How do owner-authored PRs on owned paths merge?** (a) an owner-only exception limited to PR merges; (b) owned-path changes are always authored by the bot and approved by the owner. Recommended: **(a)**, because the owner must be able to ship a hotfix without a Claude session; the bot never gets it.
8. **May the orchestrator merge a Tier 2 PR once the owner has approved it?** Recommended: **no.** An approval says the change is fine, not that it should ship now; the owner merges Tier 2, as in ADR-0004.
