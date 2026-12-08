# Strength database

Every lifting session in one SQLite file, `strength.db`, rebuilt from the raw
sources in `sources/`.

```bash
python3 strength_db.py build     # rebuild strength.db
python3 strength_db.py stats     # best and recent e1RM per lift
python3 strava_notes.py          # show what parses out of the Strava notes
```

No dependencies beyond the standard library.

## Sources

| Source | File | Coverage |
|--------|------|----------|
| StrongLifts | `sources/stronglifts/*.csv` (app export; newest file wins) | Nov 2023 on, every set |
| Strava | `sources/strava/notes.json` | 2011 on: descriptions of WeightTraining, Workout and Crossfit activities |

To update StrongLifts: export from the app, drop the CSV in
`sources/stronglifts/`, run `build`.

To update Strava notes (needs the tokens in the strava-database repo; one API
request per new activity):

```bash
uv run --project ~/projects/2026/03-strava-database python fetch_strava_notes.py
```

## Tables

- `workouts`: one row per session. Strava rows keep the note text in `notes`
  whether or not anything was parsed from it.
- `lifts`: one row per exercise per session, with top set, Epley e1RM, and
  StrongLifts' own e1RM.
- `sets`: reps and weight per set.

## Strava notes parser

`strava_notes.py` reads prose like "Hit 200 bench, 310 squat, 375 DL" or
"5x5 @ 190 bench". It only records a barbell lift it can name with a
plausible weight, and skips clauses that say the lift was missed. The forms
it understands are listed at the top of the file. It will miss things and
occasionally misread one; `lifts.raw` keeps the text each row came from.

When StrongLifts and Strava both have a session on the same day, the Strava
lift is kept only if it was heavier than what StrongLifts logged for that
lift.

## e1RM

Epley: weight x (1 + reps / 30), the weight itself for a single, sets of 10
reps or fewer only. StrongLifts' number runs about 6% higher and is kept in
`lifts.e1rm_app_lb`.
