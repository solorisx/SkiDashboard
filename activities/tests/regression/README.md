# Parser regression set

Synthetic ski days run through the parser against a fictional resort, compared with `expected/<scenario>.json`.
Everything is invented: never add recorded tracks, Strava payloads or OSM extracts.

```bash
python3 manage.py test activities.tests.regression                      # compare
REGRESSION_UPDATE=1 python3 manage.py test activities.tests.regression  # rewrite expected/*.json
```

- `resort.py`: lifts, pistes and two ski areas.
- `tracks.py`: each day as a list of `lift`, `run`, `pause` and `gap` legs; one sample every 2 s with seeded noise.
- `test_parser_regression.py`: one test per scenario, and `KNOWN`, the defects each expected file records.

The expected files hold **today's** output, bugs included. A change to the parser that alters a result must
regenerate the files, explain every diff in its PR and update `KNOWN`.

Per lap they record the start and end sample, lift rides and piste rides; per day the totals and the number of
piste segments. Laps and lift rides are in order. Piste rides are sorted by name within a lap, because the order the
parser stores them in is the database's row order.
