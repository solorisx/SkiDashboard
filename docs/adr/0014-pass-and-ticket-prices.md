# ADR-0014: Listed prices, and the areas of a pass by period

- **Status:** Accepted
- **Date:** 2026-12-25
- **Milestone:** 2.0
- **Issues:** slopelog-planning #86 (decision, prices), #549 (periods), #507 (showing ranges)

## Context

Users enter what they paid for a pass (`SeasonPass`) and a day ticket (`TicketPrice` with a user). Listed data, which applies to everyone, has gaps:

- **Passes:** no listed price per season. `SkiAreaNetwork.season_pass_price` is one amount without dates, and no page or calculation reads it.
- **Areas of a pass:** `SkiAreaNetworkMember` has dates and a limit of days, but only one row per network and area. An area that leaves and comes back can't be stored without rewriting the past; nor can a new limit.
- **Day tickets:** a `TicketPrice` without a user is an area's listed price for a range of dates. It holds one amount, but many areas change the price from day to day.
- **Currencies** are never converted, so passes in CHF and EUR can't be compared.

One person maintains this, for a small number of passes and areas.

## Options

**Where prices are kept**
- **A: in the database, entered in the Django admin.** Corrections apply at once, with form checks. No history beyond the admin log.
- **B: a file in the repository.** Reviewed and versioned, but each correction needs a release.

**Day tickets**
- **C: lowest and highest price per area and season.** Two figures to look up; doesn't say what a given day cost.
- **D: a price per weekday, holiday or day.** More exact, far more to enter, soon out of date.

**Currencies**
- **E: one rate per currency and season, entered by hand.** Stable results; differs a little from the rate of the day.
- **F: daily rates from an outside service.** A new dependency, and results change without a new price.
- **G: no rate.** Passes in different currencies stay incomparable.

**Areas of a pass**
- **H: several periods per area.** Only changes are entered; an area that stays needs no new row.
- **I: a full list of areas per season.** Easy to read, but every area is entered again each year.

## Decision

**A, C, E** (owner, 2026-12-25, on #86) and **H** (proposed). Accepting this ADR confirms H and the schema below. Prices are adult list prices, and screens say so.

**`PassOffer`** (new): what a pass costs in one season.
- `skiarea` or `skiarea_network`, `price` with currency, `valid_from`, `valid_until`, optional `presale_price` (same currency), `presale_until` and `source_url`.
- Constraints: exactly one of area and network; end not before start; prices not negative; pre-sale price and date both or neither; pre-sale price not above `price`; one row per target and start date. The form also refuses overlapping dates.
- Deleted with its area or network, like users' passes.

**`TicketPrice.price_high`** (new, optional): the highest price, in the currency of `price`, which is then the lowest. Empty means a fixed price.
- Constraints: not below `price`; only without a user. What a user paid is exact.

**`ComparisonRate`** (new): `currency`, `valid_from`, `chf` (value of one unit).
- A comparison uses one rate per currency: the latest that started on or before the last day of its season, or today if that is earlier.
- Constraints: greater than 0; never for CHF; one row per currency and start date.
- Only for comparing listed offers. Stored amounts and verdicts are not converted.

**`SkiAreaNetworkMember`**: an area may have several periods in a network, each with its own `max_days`.
- The unique pair of network and area is replaced by a constraint that periods of the same pair don't overlap. Both dates count as included; an empty one is open. No database extension is needed.
- A day is covered by the period that holds it, and that period's limit applies. Days are counted over the whole pass.

Constraints are in the database and the forms. Staff edit all of this in the admin, which stays in Django (ADR-0012).

## Consequences

- **Schema:** two reversible migrations, one for periods and one for prices. No row changes.
- **Existing results** stay the same: one period per area and prices without `price_high` work as before. A user's own price still comes first.
- **Later entries:** verdicts follow at once, the stored cost of a day at its next recalculation. Until #507, the lowest price of a range counts as exact.
- **Rolling back the code** needs no database change. With two periods the old code still finds the right covered days, but may apply the other period's limit and count an area twice in the list of networks. It reads the lowest price. The database refuses its admin three edits: deleting an area or network with offers, raising a lowest price above the highest, giving a range to a user. A changed currency silently applies to the hidden highest price too.
- **Reversing the migrations** deletes offers, highest prices and rates, and fails while an area has two periods in a network.
- **Personal data:** none added.
- **Harder:** prices go out of date unless entered each season. The admin lists areas whose price is missing or old.

**Left out:** prices for children, youths and seniors; half-day and multi-day tickets; more than one pre-sale step; prices by weekday or holiday; fetching prices or rates; editing by users; removing `season_pass_price`; the prices themselves, which are not in the repository.

## Open questions

- None that block the build. Day prices by date would need a new ADR.
