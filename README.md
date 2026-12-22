# Strength database

Every lifting session in one SQLite file, `strength.db`, rebuilt from the raw
sources in `sources/`.

Live at [strength.andyreagan.com](https://strength.andyreagan.com): what to
do next for each movement.

```bash
make            # rebuild strength.db and index.html
make next       # print what to do next for each movement
uv run --no-project --with pyyaml python3 strength_db.py stats   # best and recent e1RM per lift
python3 strava_notes.py          # show what parses out of the Strava notes
```

The only dependency is PyYAML, which `uv` supplies.

## Progressions

`progressions.yaml` lists every movement with a rule for moving it forward,
and `progressions.py` applies the rule to the history to say what the next
session is.

| Rule | Used for | How it moves |
|------|----------|--------------|
| `linear` | Squat, bench, deadlift, row, overhead press | Make every set: add weight. Miss: repeat. Three misses running: 10% off. |
| `double` | ATG split squat, Nordic, tib raise, dumbbell presses, ... | Add reps to the top of the range, then go up a level or add load and start again at the bottom. |
| `hold` | Planks, dead hang, L-sit | Add seconds until the goal. |

After two weeks without a movement the next load comes down 2.5% for each
further week, to no less than 65% of the last load. All of these numbers are
in `progressions.yaml`.

Goals for the ATG movements are Ben Patrick's standards as a share of body
weight. Barbell goals are placeholders.

To log a session of anything StrongLifts does not track, add a line per
movement to `sources/log.yaml` and run `make`.

### Not modelled

- Which movements go together in a session, and how often.

## Sources

| Source | File | Coverage |
|--------|------|----------|
| StrongLifts | `sources/stronglifts/*.csv` (app export; newest file wins) | Nov 2023 on, every set |
| Hand log | `sources/log.yaml` | ATG work, dumbbells, core; seeded from Strava notes, Sep 2025 on |
| Strava | `sources/strava/notes.json` | 2011 on: descriptions of WeightTraining, Workout and Crossfit activities |

To update StrongLifts: export from the app, drop the CSV in
`sources/stronglifts/`, run `build`.

To update Strava notes (needs the tokens in the strava-database repo; one API
request per new activity):

```bash
uv run --project ~/projects/2026/03-strava-database python fetch_strava_notes.py
```

Only activities not cached yet are fetched. If a description was edited on
Strava after it was cached, add `--refetch <activity id> ...` to fetch those
again.

## Tables

- `workouts`: one row per session. Strava rows keep the note text in `notes`
  whether or not anything was parsed from it.
- `lifts`: one row per exercise per session, with top set, Epley e1RM, and
  StrongLifts' own e1RM.
- `sets`: reps and weight per set.
- `log`: the hand log, one row per movement per session.

## Warm-ups

StrongLifts does not record warm-up sets and most Strava notes do not either.
A Strava note that has a `Warmup:` line under a lift (see the parser below)
gets those sets as written. Every other barbell lift is given an assumed
ladder up to its lightest logged set: 45, 95, 135, 185, 225, 275 ... to 90% of
the working weight, plus one set halfway when the last step is 50 lb or more
short (275 gets 135, 185, 225, 250). Deadlifts start at 135; the rest start
with two sets on the empty bar. Reps are a guess: 5 a set, then 3 and 2 on the
last two loaded sets. These rows have `sets.warmup = 1` and are totalled in
`lifts.warmup_volume_lb`; `lifts.volume_lb` and the e1RM use working sets
only.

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
