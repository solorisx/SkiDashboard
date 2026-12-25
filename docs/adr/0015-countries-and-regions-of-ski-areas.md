# ADR-0015: Countries and regions of ski areas

- **Status:** Proposed
- **Date:** 2026-12-25
- **Milestone:** 2.0
- **Issues:** slopelog-planning #543 (this decision and the spec), #282 (badges)

## Context

Badges such as "half of Graubünden" need the country and region of every ski area. On a copy of the current map:

- 29 of 5,968 areas have a country, looked up one by one at an outside service; one is clearly wrong. There is no field for a region.
- 4,149 areas are covered (named, with an outline). 108 of them are gone from the map, and some collect other areas (Dolomiti Superski, Ski amadé).
- 1,505 areas have no outline, but can have days, whose price depends on the country.
- Many areas lie on a border ridge, and some cross it.

Memory is the largest hosting cost: app processes must not hold outlines, and the table of all map points may not be searched by area for a page or an award. Reading single points by key is fine.

## Options

**Source**
- **A: OpenStreetMap outlines at each map import.** Always current, but the imported file lacks them: a second, large download each time.
- **B: OpenStreetMap outlines, extracted once into a file in the repository.** Fits the ski areas, no request when running. Has to be made again when a border changes, which is rare.
- **C: Natural Earth (1:10 million).** Public domain, but too coarse on ridges, and regions differ in level.
- **D: today's lookup for every area.** Free services not meant for bulk use, and an answer for one point only.
- **E: entered by staff.** Too much for 4,149 areas, good for corrections.

**Areas across a border**
- **F: one region**, the largest share. Simple totals; the area counts for one side only.
- **G: several regions.** "Every area in Graubünden" would need areas mostly in Tyrol.

**Level of a region**
- **H: the same everywhere.** One French région has about 100 areas; South Tyrol and Trentino are one.
- **I: per country**, as skiers use it.

**Stored costs of past days, where the country changes**
- **J: recalculate them.** Costs and prices agree.
- **K: leave them.** Nothing changes now, but each day would change later, when it is next recalculated.

## Decision

**B, with E for corrections, F, I and J.**

**`Region`** (new table), a row per country and region: `code` (unique, ISO 3166; `XK` for Kosovo), `country`, name in the local language, English, German and French, `geom`. Outlines are simplified to about 100 m, with common borders. File: at most 5 MB compressed; if that fails, regions are left out, not accuracy.

**Regions at first:** Switzerland (cantons), Austria and Germany (Länder), Italy (regions, with South Tyrol and Trentino apart), France (départements). Adding others changes the file, not this decision.

**`SkiArea`** gets four fields, written in the database after each import, once lifts have their stations, and only where something changed:
- `region`: the country with the largest share of the outline first, then the region within it. Without an outline, one of its pistes decides, else another of its ways. Outside all outlines: the nearest within 1 km, else empty. Land in two countries' outlines goes to the smaller country.
- `place_fixed`: set by staff; the import then leaves country and region alone.
- `lift_count`: lifts on the current map, without magic carpets and rope tows.
- `counted_since`: since when the area counts for badges in its region; empty if it doesn't.

Stored countries are worked out again. The outside lookup is removed.

**An area counts** if it is covered, was in the latest import, has at least 3 lifts and isn't a collection: it doesn't contain two or more smaller areas that meet these three conditions. The rule is the same for all users; today it gives about 1,790 areas. By a rough estimate, before leaving out collections: Valais 35, Graubünden 30, Tyrol 70.

**Badges**
- An area is **visited** by a day linked to it, or a ridden lift or piste that meets its outline. Ridden lifts are placed by their stations.
- Steps for regions and countries with at least 3 counted areas: half and all, and a quarter from 8 areas on.
- An earned badge isn't lost when the map, an outline or a region changes. It says "2 new areas since", by comparing `counted_since` with the time of the award. If areas disappear, the rest can complete a badge at the next refresh.

## Consequences

- **For the owner: about 6 of 280 days on the local copy change their stored cost once:** 3 without a country (CHF 75 to EUR 60) and 3 in Zermatt-Cervinia (EUR 60 to CHF 75), which lies mostly in Switzerland by a rough measurement. Passes still cover what they cover.
- **Schema:** an additive, reversible migration, then a data migration that loads the file and queues the first run. The previous release ignores both.
- **Cost:** under 20 MB in the database, read only after an import. The lift count takes 10 to 20 s per import, a user's visited areas 0.4 s for 57,000 piste rides, plus 0.2 s for 406 different lifts.
- **Licence:** the file is a derived database under ODbL 1.0, apart from the code. Beside it: "© OpenStreetMap contributors", a link to the licence, the date and "simplified". The badges page shows the credit.
- **Privacy:** no location is sent anywhere; the new data is map data only.
- **Harder:** the file is made by a script that has to be kept working.

## Open questions

- The file's size is not measured. The first build step does that and stops if it is over the limit.
- Which regions follow next, for example in North America and Japan.
