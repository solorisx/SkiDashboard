# ADR-0006: Agent GitHub identity and enforced merge gates

- **Status:** Accepted (2026-12-20)
- **Date:** 2026-12-19
- **Milestone:** 2.0 (all phases)
- **Planning issues:** #77 (decision), #67 (rollout), #38 (CI)
- **Supersedes:** The shared GitHub identity risk accepted in [ADR-0004](0004-agent-autonomy-and-release-branch.md).

## Context

Claude cloud sessions act as the connected GitHub user. When agents and the owner share that identity, GitHub attributes their activity to the same account and treats owner reviews of agent PRs as self-reviews.

## Decision

Connect a dedicated GitHub machine account to the owner’s Claude account. Grant it collaborator access to SkiDashboard and the private planning repo. Every cloud and local agent run uses only the machine account’s credentials. Agent environments hold no write credentials for hosting or deploy platforms. The enforcement guarantees depend on both credential requirements.

- **Integration (`main`).** Require owner review through `CODEOWNERS` on `.github/` (including `CODEOWNERS` itself), agent rules, ADRs, build and runtime configuration, and dedicated modules for auth, payments and user-data deletion. Dismiss stale approvals when new commits are pushed. An owner-authored PR on an owned path uses an owner-only exception limited to PR merges.
- **Production (`production`).** Only the owner can fast-forward the branch under [ADR-0005](0005-main-integration-and-fast-forward-production-branch.md). The machine account cannot update it or change the rulesets. Any future manual promotion workflow requires owner approval before its identity can update the branch.
- **CI.** Require `Lint & format`, `Dependency audit` and `Tests` from the trusted CI source on both branches.
- **Owner consent.** Use GitHub reviews for approvals and owner-only actions for releases. The orchestrator uses unedited comments from the owner or machine account for review and coordination. Unattended runs cannot supply owner instructions.

## Consequences

- The owner merges Tier 2 PRs even after code-owner approval. The orchestrator merges eligible Tier 0 and Tier 1 PRs. Keep ADR-0004’s Tier 1 veto window, `hold` and the run log, along with the fork and Dependabot author checks, approval from the AI reviewer for the current PR head and zero open blockers. Revisit a required AI review status after the workflow has run for a few weeks.
- Classify dependency files and migrations by the contents of each change. Revisit blanket ownership after P2. Workflow ownership means Dependabot Actions bumps require owner review. Move shared payment code into a dedicated module so code-owner review can cover it.
- The owner uses their own GitHub account for administrative work and production promotions. Cloud sessions can access repositories shared with the machine account. Revoking its collaborator access replaces `AGENT_MERGE` as the repository-wide kill switch.

## Rollout

Implement the identity and ruleset changes with ADR-0005 in #67. Verify owned-path approval and dismissal, the owner’s PR-merge exception, routine agent merges, production update restrictions and CI check provenance before removing the duplicate written gates.
