# ADR-0010: Premium payments ledger

- **Status:** Accepted (owner, 2026-12-22)
- **Date:** 2026-12-22
- **Milestone:** 2.0 · Business
- **Issues:** slopelog-planning #176 (this decision), #236, #235, #83 (later subscriptions), #80 (pricing)

## Context

Premium is granted from Buy Me a Coffee (BMC) payment webhooks, and BMC stays the payment path for the beta (owner decision, 2026-12-22, on #176). Today a grant sets the expiry to "now + plan length", so renewing early loses the remaining days. Nothing records which payments were processed; today a grant that would not extend access is refused. Extending from the current expiry needs de-duplication by payment id instead.

Payments that can't be matched to exactly one account (unknown or ambiguous email) are only logged. The payer can't get premium without the owner granting it by hand.

`UserProfile` holds the current membership only (plan, expiry, source). There is no record per payment.

## Options

### A: `PremiumPayment` ledger table
One row per provider payment, unique on the provider's payment id. Makes extension idempotent, keeps unmatched payments until they are claimed, gives refunds a row to mark, and is the natural place for subscription payments later (#83). One additive, reversible migration. Stores personal data (amount, and the payer email for unmatched rows), so it needs a retention rule.

### B: de-duplication through the cache
`cache.add` on a key per payment id with a long TTL. No schema. A cache clear or cull lets a redelivery extend twice, and there is nowhere to keep unmatched payments, so no self-service claim.

### C: no extension until subscriptions (#80, #83)
No work. Early renewal keeps losing days, and unmatched payments stay manual.

## Decision

**A** (owner decision, 2026-12-22, on #176).

**What is stored.** `PremiumPayment` in `core`: provider (`buymeacoffee` now, more later), provider payment id (string, so other providers' ids fit), user (nullable), amount and currency, plan granted, status, payer email (unmatched rows only), received and updated times, and the expiry the payment produced. Constraint: `unique(provider, payment_id)`. Amounts use `djmoney` like the other money fields, with the currency taken from the provider (BMC: USD).

**Which payments.** Live, eligible payments that reach a plan threshold. Test events, ineligible and below-threshold payments are logged as today and not stored.

**Statuses.** `granted` (matched on arrival), `unmatched` (no single account), `claimed` (unmatched, later attached to an account), `refunded`, `expired` (unclaimed past retention). Transitions only go forward. A refund marks the row; revoking premium stays an owner decision, as today. A refund for a payment not yet seen is stored as a `refunded` row, so that payment grants nothing later.

**De-duplication.** The row is written before premium is changed, in the same transaction. A second delivery of the same payment id finds the row and changes nothing. Concurrent deliveries are resolved by the unique constraint.

**Extension.** A payment extends from the later of now and the current expiry by the plan length, and the plan becomes the plan of that payment. A member without an expiry keeps it; the row is still recorded. Staff grants on `/manage/membership/` keep the current "set from now" behaviour and create no row.

**Claims.** An unmatched payment is claimed by proving control of the payer email: when a user verifies that address, or from the premium page for addresses already verified, and only if exactly one active account holds it verified. Claiming extends premium exactly as a matched payment would. Staff can also assign an unmatched payment. Security notes: planning #176.

**Retention.** The payer email is kept only on unmatched rows. Once a row is granted, claimed or refunded the email is cleared. An unclaimed row is set to `expired` after 90 days (setting, default 90) and its email is cleared; the row stays so a late redelivery is still de-duplicated. Rows linked to a user are deleted with the account, are included in the data export and are described on the privacy page.

**Owned code.** The ledger lives in the payment modules under `CODEOWNERS` (ADR-0006), after the move in #235.

## Consequences

- Schema: one new table, one additive, reversible migration, no data migration (Opus review, owner merge). Existing memberships are unchanged and have no rows; their next payment extends from their current expiry.
- The "already covered" refusal goes away: every new payment extends. The owner alert for that reason (#236) goes with it.
- Payment history per user becomes queryable, so refund review and later stats are possible.
- Subscriptions (#83) add a provider and statuses rather than a new table. If #83 needs more than that, a new ADR supersedes this one.
- Follow-ups in the planning repo: ledger, extension and idempotency; self-service claim and renew button; retention, export and privacy page.

## Open questions

- Retention window for unclaimed payments: 90 days is the default.
- Should a refund revoke premium automatically? Not for now: the owner reviews each one.
- Should staff grants also be recorded as ledger rows (provider `manual`)? Not for now. Revisit with #83.
