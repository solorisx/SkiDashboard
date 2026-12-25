# Outlines of countries and regions

`regions.jsonl.gz` is a database derived from OpenStreetMap, **© OpenStreetMap contributors**, and is itself available
under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/), apart from the code of
this repository. It is **simplified**: borders to about 100 m, coordinates rounded to about 10 m.

The date of the map data is in the first line of the file (`date`).

It holds one row per country, and rows for the regions of Switzerland (cantons), Austria and Germany (Länder), Italy
(regions, South Tyrol and Trentino apart) and France (départements). Format: see `load.py`. It is made by
`make_boundaries.py`; decision and reasons: `docs/adr/0015-countries-and-regions-of-ski-areas.md`.

A place that shows countries or regions taken from it has to show the credit "© OpenStreetMap contributors".
