# ADR-0015: Countries and regions of ski areas

- **Status:** Proposed
- **Date:** 2026-12-25
- **Milestone:** 2.0
- **Issues:** slopelog-planning #543 (this decision and the spec), #282 (badges)

## Context

Badges such as "half of Graubünden" or "every area in Valais" need the country and region of every ski area. Counted on a copy of the current map:

- 29 of 5,968 areas have a country, looked up one by one at an outside service for areas with days. One of the 29 is clearly wrong. There is no field for a region.
- 4,149 areas are covered (named, with an outline). 3,237 of them have a lift, 1,895 have three or more, not counting magic carpets and rope tows.
- 1,505 areas have no outline. They aren't covered, but can have days, whose price depends on the country.
- Ski areas often lie on a ridge that is the border, and some cross it (Ischgl-Samnaun, Zermatt-Cervinia).

Memory is the largest hosting cost, so the app processes must not hold outlines.

## Options

### Source
- **A: OpenStreetMap outlines, read at each map import.** Exact and always current. But the file we import holds only ski data, without these outlines, so every import would need a second, large download that can fail.
- **B: OpenStreetMap outlines, extracted once into a file in the repository.** Fits the ski areas, which come from the same map. No outside request when running. Someone has to make the file, and again when a border changes, which is rare. Licence: ODbL, as for the ski data.
- **C: Natural Earth (1:10 million), as a file in the repository.** Public domain and ready to use. Drawn for overview maps, where 1 mm is 10 km: too coarse for areas on a border. What counts as a region differs by country and would need regrouping.
- **D: today's lookup, for every area.** No outlines to store. Up to three requests per area to free services that ask not to be used in bulk, again for each new area, and an answer for one point of the area only.
- **E: entered by staff.** No source needed, but 4,149 areas by hand, and every new one. Good for corrections.

### Areas across a border
- **F: one region per area**, the one with the largest share of its outline. Totals are simple and match the country used for prices. Zermatt-Cervinia counts for one side only.
- **G: several regions per area.** Closer to the terrain, but "every area in Graubünden" would then need areas that lie mostly in Tyrol, and a second table.

### Level of a region
- **H: the same administrative level everywhere.** Simple, but French régions are too large (one has about 100 areas with three lifts, from the Alps to the Massif Central), and South Tyrol and Trentino become one.
- **I: a level per country**, the one skiers use.

## Decision

**B, with E for corrections, F and I.**

**`Region`** (new table), one row per country and per region:
- `code` (unique: ISO 3166-1 for a country, 3166-2 for a region), `country`, name in the local language, English, German and French, `geom`.
- Filled from the file by a migration. Country names on screen keep coming from the libraries in use.
- Outlines are simplified to about 100 m, and neighbours keep a common border. The file stays under 5 MB; if it can't, regions are left out, not accuracy.

**Regions at first:** Switzerland (cantons), Austria and Germany (Länder), Italy (regions, with South Tyrol and Trentino apart), France (départements). Other countries have a country only. Adding regions later is a change of the file, not of this decision.

**`SkiArea`** gets `region` (optional) and `place_fixed` (off by default). `country` stays.
- The database works out both after each import of areas, in one statement, and writes only what changed. An area without an outline takes the place of one of its pistes. One outside every outline takes the nearest within 1 km, else stays empty.
- `place_fixed` is for staff corrections: the import leaves such an area alone.
- Countries stored today are worked out again too, because looked-up and entered ones can't be told apart.
- The outside lookup is removed once this runs.

**What counts for a badge:**
- Areas that are covered and have at least three lifts, the same for all users. They count once **visited**, as for pass networks.
- Steps: a quarter, half and all, for regions and countries with at least three such areas.
- A badge, once earned, isn't lost when the map, an outline or an area's region changes.

By a rough estimate (nearest known town, not outlines) this gives Graubünden about 30 areas, Valais 35, Tyrol 70 and Bavaria 45, and Switzerland about 145. About 35 to 40 regions would have a badge if France were counted by régions.

## Consequences

- **Schema:** one additive, reversible migration with one table and two fields, then a data migration that loads the file and queues the first run. The previous release ignores them.
- **Cost:** a trial with 3.6 million outline points, far more than planned, took 51 MB in the database and under 1 second for all areas with an outline. The real table should take about 5 MB. App processes load no outlines, except briefly while the migration reads the file, one row at a time.
- **Prices:** days without a ticket price follow the country, so some stored costs change once. They are recalculated for the users concerned.
- **Privacy:** no location is sent anywhere, and the new data is map data only.
- **Easier:** the list of covered areas can be grouped by country and region.
- **Harder:** the file has to be made with a script kept in the repository, and its source and licence stated beside it.
- **Overlaps:** 226 areas lie almost wholly inside a larger one. Both count, as for pass networks: a ride in the inner one visits both.

## Open questions

- The size of the file at 100 m is not measured. The first build step does that and stops if it is over the limit.
- Which regions follow next (states, provinces and prefectures in North America and Japan are the obvious ones).
