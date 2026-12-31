# Architecture Decision Records

An ADR records one decision: the context, the options considered, the choice and its consequences. Copy `0000-template.md`, take the next number and open a PR. Keep it to ≤6 kB and record the decision only (see "ADRs" in `docs/agents.md`).

Status: `Proposed` → `Accepted` (merged and agreed) → possibly `Superseded by ADR-XXXX`. Accepted ADRs aren't edited. Write a new one that supersedes them instead.

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-source-agnostic-activity-model.md) | Source-agnostic activity model | Accepted |
| [0002](0002-live-tracking-lite.md) | Live tracking lite | Accepted |
| [0003](0003-ui-design-direction.md) | UI design direction | Superseded by [ADR-0012](0012-frontend-rebuild.md) |
| [0004](0004-agent-autonomy-and-release-branch.md) | Agent autonomy, release branch and risk tiers | Accepted, §1 superseded by ADR-0005; shared-identity risk superseded by ADR-0006 |
| [0005](0005-main-integration-and-fast-forward-production-branch.md) | `main` as integration branch and a fast-forward-only `production` branch | Accepted |
| [0006](0006-agent-github-identity.md) | Agent GitHub identity and enforced merge gates | Accepted |
| [0007](0007-lean-agent-workflow.md) | Lean agent workflow | Accepted |
| [0008](0008-unattended-orchestrator-runs.md) | Unattended orchestrator runs and owner notifications | Accepted |
| [0009](0009-remember-deleted-imports.md) | Remember deleted imports | Accepted |
| [0010](0010-premium-payments.md) | Premium payments ledger | Accepted |
| [0011](0011-correction-log.md) | Correction log for parser analysis | Accepted |
| [0012](0012-frontend-rebuild.md) | Rebuild the logged-in app as a typed client on a JSON API | Accepted |
| [0013](0013-bulk-file-import.md) | Bulk import of activity files | Accepted |
| [0014](0014-pass-and-ticket-prices.md) | Listed prices, and the areas of a pass by period | Accepted |
| [0015](0015-countries-and-regions-of-ski-areas.md) | Countries and regions of ski areas | Accepted |
| [0016](0016-private-strava-activities.md) | Private Strava activities, only if switched on | Accepted |
| [0017](0017-prepared-data-download.md) | Prepare the data download in the background | Accepted|
| [0018](0018-release-workflow-with-owner-approval.md) | Releases by version tag, with the owner's approval | Accepted |
| [0019](0019-polar-as-a-provider.md) | Polar as the next provider | Accepted |
| [0020](0020-delete-days-of-a-source-at-disconnecting.md) | Delete the days of a source at disconnecting | Accepted |
| [0021](0021-staff-second-factor.md) | A second factor for staff, with django-allauth | Accepted |
| [0022](0022-read-only-status-address.md) | A read-only status address for agents | Acxepted |
