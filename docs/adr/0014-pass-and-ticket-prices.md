# ADR-0014: Listed prices of passes and day tickets

- **Status:** Proposed
- **Date:** 2026-12-25
- **Milestone:** 2.0
- **Issues:** slopelog-planning #86 (this decision and the spec), #507 (showing ranges)

## Context

Users enter what they paid for a pass (`SeasonPass`) and for a day ticket (`TicketPrice` with a user). Listed prices, which apply to everyone, have gaps:

- **Passes:** there is no listed price per season. `SkiAreaNetwork.season_pass_price` holds one amount without dates, and no page or calculation reads it.
- **Day tickets:** a `TicketPrice` without a user is the listed price of an area for a range of dates. It holds one amount, but many areas change the price from day to day.
- **Currencies:** amounts are never converted, so a pass in CHF and one in EUR can't be compared.

One person maintains the prices, for a small number of passes and areas.

## Options

### Where prices are kept
- **A: in the database, entered in the Django admin.** Corrections apply at once, with form checks and a search for areas. No history of changes beyond the admin log; the backup is the database's.
- **B: a file in the repository.** Reviewed and versioned, but each correction needs a release, and areas have to be named by id.

### Day tickets
- **C: lowest and highest price per area and season.** Two figures to look up; true for areas with changing prices, but doesn't say what a given day cost.
- **D: a price per weekday, holiday or day.** More exact, but far more to enter, and out of date quickly.

### Currencies
- **E: one rate per currency and season, entered by hand.** The same comparison gives the same result all season, and the rate can be shown with it. It differs a little from the rate of the day.
- **F: daily rates from an outside service.** Closer to the market, but a new dependency, and results change without a price having changed.
- **G: no rate.** Nothing to maintain; passes in different currencies stay incomparable.

## Decision

**A, C and E** (owner, 2026-12-25, on #86). Accepting this ADR confirms the schema below. Prices are the list prices for adults, and screens that show them say so.

**`PassOffer`** (new): what a pass costs in one season.
- `skiarea` or `skiarea_network`, `price` with currency, `valid_from`, `valid_until`, `presale_price` and `presale_until` (both optional), `source_url` (optional). `presale_price` is in the currency of `price`.
- Constraints: exactly one of area and network; the end not before the start; prices not negative; pre-sale price and date both or neither; pre-sale price not above `price`; one row per area or network and start date.
- The form also refuses offers for the same area or network whose dates overlap, as it does for ticket prices today.
- Deleted with its area or network, like users' passes.

**`TicketPrice.price_high`** (new field, optional): the highest price, in the currency of `price`, which is then the lowest. Empty means one fixed price.
- Constraints: not below `price`; only on rows without a user. What a user paid is exact.

**`ComparisonRate`** (new): `currency`, `valid_from`, `chf` (the value of one unit in CHF).
- A comparison uses one rate per currency: the latest that started on or before the last day of its season, or today if that is earlier.
- Constraints: greater than 0; never for CHF; one row per currency and start date.
- Used only to compare listed offers. Stored amounts and the verdict on a user's pass are not converted.

The constraints are in the database as well as in the forms. All three are edited by staff in the admin, which stays in Django (ADR-0012). The admin lists only ticket prices without a user.

## Consequences

- **Schema:** one additive, reversible migration with two tables and one field. No data migration, and no existing row changes.
- **Existing prices and verdicts:** unchanged by the migration. A listed price without `price_high` works as before. A user's own price still comes before the listed one.
- **Prices entered later** work as listed prices do today: the verdict reads them at once, and the stored cost of a day follows at its next recalculation. Until #507, the verdict uses the lowest price of a range as if it were exact.
- **Rolling back the code** needs no database change: the previous release ignores the new tables and the field, and reads the lowest price. Until the new code is back, the database refuses three edits in its admin: deleting an area or network that has offers, raising a lowest price above the highest, and giving a price with a range to a user. Changing the currency of such a price is accepted, and the hidden highest price then counts in the new currency too.
- **Reversing the migration** deletes the offers, highest prices and rates. It is only for before prices are entered, or after a backup.
- **Known gap, day limits:** a pass can limit the days in an area, and that limit is stored once per network and area, not per season. If it changes from 4 to 5 days for the next season, editing it also changes comparisons and users' verdicts for the last one. Limits per season would need a second migration.
- **Personal data:** none in the new tables and field, so the data export and account deletion don't change.
- **Harder:** prices go out of date unless someone enters them each season. The admin gets a list of areas whose price is missing or old.
- The premium payments ledger (ADR-0010) is separate: it records payments to the app, not prices of ski passes.

**Left out:** prices for children, youths and seniors; half-day and multi-day tickets; more than one pre-sale step; prices by weekday or holiday; fetching prices or rates; editing by users; removing `season_pass_price`; the prices themselves, which are not part of the repository.

## Open questions

- Is the gap in day limits acceptable for now? Recommended: yes. Accepting this ADR accepts it; otherwise limits per season are added before the build.
- If day prices by date are needed later, a new ADR decides on them.
