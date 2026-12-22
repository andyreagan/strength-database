#!/usr/bin/env python3
"""Build strength.db, one SQLite file of every lifting session, from the raw
sources kept in sources/.

    python3 strength_db.py build      # rebuild strength.db from sources/
    python3 strength_db.py stats      # best and recent e1RM per lift
    python3 strength_db.py monthly    # monthly best e1RM per lift, as JSON

Sources
  sources/stronglifts/*.csv   StrongLifts app export (Settings -> Export).
                              The newest file wins; each export is complete.
  sources/log.yaml            Hand log of movements StrongLifts does not track
                              (ATG work, dumbbells, core).
  sources/strava/notes.json   Descriptions of Strava WeightTraining / Workout /
                              Crossfit activities (fetch_strava_notes.py),
                              parsed for "lift sets x reps @ weight" lines by
                              strava_notes.py.

The database is rebuilt from scratch every time, so there are no migrations:
change the schema here and run build.

Estimated 1RM is Epley, weight * (1 + reps / 30), and the weight itself for a
single.  Only sets of 10 reps or fewer count toward an e1RM.  StrongLifts
reports its own, higher, estimate; that is kept in lifts.e1rm_app_lb.
"""
import csv
import json
import re
import sqlite3
import sys
from pathlib import Path

import yaml

import strava_notes

HERE = Path(__file__).parent
DB = HERE / "strength.db"
STRONGLIFTS_DIR = HERE / "sources/stronglifts"
STRAVA_NOTES = HERE / "sources/strava/notes.json"
LOG = HERE / "sources/log.yaml"

E1RM_MAX_REPS = 10

SCHEMA = """
CREATE TABLE workouts (
    id            TEXT PRIMARY KEY,   -- "<source>:<source id>"
    source        TEXT NOT NULL,      -- stronglifts | strava
    date          TEXT NOT NULL,      -- YYYY-MM-DD, local
    start_time    TEXT,               -- HH:MM local, 24h
    duration_s    INTEGER,
    name          TEXT,               -- "Workout A", or the Strava title
    program       TEXT,               -- "Stronglifts 5x5"; Strava sport type
    bodyweight_lb REAL,
    notes         TEXT                -- free text as written
);
-- One row per exercise per workout.
CREATE TABLE lifts (
    workout_id    TEXT NOT NULL REFERENCES workouts(id),
    seq           INTEGER NOT NULL,   -- order within the workout
    exercise      TEXT NOT NULL,      -- canonical name, see strava_notes.LIFTS
    skipped       INTEGER NOT NULL DEFAULT 0,
    top_reps      INTEGER,
    top_weight_lb REAL,
    e1rm_lb       REAL,               -- Epley, best set of <= 10 reps
    e1rm_app_lb   REAL,               -- StrongLifts' own number
    volume_lb     REAL,               -- working sets only
    warmup_volume_lb REAL,            -- warm-up sets: as written, else warmup_ladder()
    raw           TEXT,               -- the source text this row came from
    PRIMARY KEY (workout_id, seq)
);
CREATE TABLE sets (
    workout_id    TEXT NOT NULL,
    seq           INTEGER NOT NULL,   -- lifts.seq
    set_no        INTEGER NOT NULL,
    reps          INTEGER NOT NULL,
    weight_lb     REAL NOT NULL,
    warmup        INTEGER NOT NULL DEFAULT 0,  -- 1 = warm-up set (written or assumed), set_no < 0
    PRIMARY KEY (workout_id, seq, set_no)
);
-- Hand log of everything else (ATG work, dumbbells, core): sources/log.yaml.
CREATE TABLE log (
    date          TEXT NOT NULL,
    exercise      TEXT NOT NULL,      -- a name from progressions.yaml
    sets          INTEGER,
    reps          INTEGER,            -- weakest set; NULL if not counted
    load_lb       REAL,               -- added load, per hand for dumbbells
    seconds       INTEGER,            -- holds
    level         TEXT,               -- a name from the movement's levels
    note          TEXT,
    strava_id     INTEGER
);
CREATE INDEX lifts_exercise ON lifts(exercise);
"""


def epley(weight: float, reps: int) -> float | None:
    if reps < 1 or reps > E1RM_MAX_REPS or weight <= 0:
        return None
    return weight if reps == 1 else weight * (1 + reps / 30)


def _clock_24h(s: str) -> str:
    """'9:20 PM' -> '21:20'"""
    hm, ampm = s.split()
    h, m = (int(x) for x in hm.split(":"))
    h = h % 12 + (12 if ampm == "PM" else 0)
    return f"{h:02d}:{m:02d}"


def warmup_ladder(work_lb: float, exercise: str = "") -> list[tuple[int, float]]:
    """The warm-up sets assumed before a barbell working weight, as
    [(reps, weight_lb), ...].  Neither source records warm-ups, so every
    barbell lift is given this ladder up to its lightest logged set.

    Weights follow the StrongLifts warm-up calculator's plate-friendly steps:
    45, 95, 135, 185, 225, 275, 315 ... up to 90% of the working weight, with
    one more set halfway when the last step is 50 lb or more short (so 275
    gets 135, 185, 225, 250).  Deadlifts start at 135, everything else with
    two sets on the empty bar.  Reps are an assumption: 5 a set, then 3 and 2
    on the last two loaded sets.
    """
    deadlift = exercise == "Deadlift"
    steps, w, jump = [], 45.0, 50
    while w <= 0.9 * work_lb:
        if not (deadlift and w < 135):
            steps.append(w)
        w, jump = w + jump, 90 - jump
    if steps and work_lb - steps[-1] >= 50:
        steps.append(5 * round((steps[-1] + work_lb) / 2 / 5))
    out = []
    for i, w in enumerate(steps):
        left = len(steps) - 1 - i
        if w == 45:
            out += [(5, w), (5, w)]
        else:
            out.append((2 if left == 0 else 3 if left == 1 else 5, w))
    return out


def add_lift(con, workout_id, seq, exercise, sets, *, skipped=0, e1rm_app=None, raw=None,
             warm=None):
    """sets: [(reps, weight_lb), ...]; warm: the warm-up sets if they were
    written down, else the assumed ladder is used."""
    if warm is None:
        warm = warmup_ladder(min(w for _, w in sets), exercise) if sets else []
    best = max((epley(w, r) or 0 for r, w in sets), default=0) or None
    top = max(sets, key=lambda rw: (rw[1], rw[0]), default=None)
    con.execute(
        "INSERT INTO lifts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (workout_id, seq, exercise, skipped,
         top[0] if top else None, top[1] if top else None,
         round(best, 1) if best else None, e1rm_app,
         sum(r * w for r, w in sets) if sets else None,
         sum(r * w for r, w in warm) if sets else None, raw),
    )
    con.executemany(
        "INSERT INTO sets VALUES (?,?,?,?,?,?)",
        [(workout_id, seq, i, r, w, 0) for i, (r, w) in enumerate(sets, 1)]
        + [(workout_id, seq, i - len(warm), r, w, 1) for i, (r, w) in enumerate(warm)],
    )


def load_stronglifts(con) -> int:
    path = sorted(STRONGLIFTS_DIR.glob("*.csv"))[-1]
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    seqs: dict[str, int] = {}
    for r in rows:
        wid = f"stronglifts:{int(r['Workout'])}"
        if wid not in seqs:
            seqs[wid] = 0
            con.execute(
                "INSERT INTO workouts VALUES (?,?,?,?,?,?,?,?,?)",
                (wid, "stronglifts", r["Date (yyyy/mm/dd)"].replace("/", "-"),
                 _clock_24h(r["Start Time (h:mm)"]),
                 round(float(r["Duration (hours)"]) * 3600),
                 r["Workout Name"], r["Program Name"].replace("×", "x"),
                 float(r["Body Weight (LB)"]), r["Notes"] or None),
            )
        seqs[wid] += 1
        sets = [
            (int(r[f"Set {i} (Reps)"]), float(r[f"Set {i} (LB)"]))
            for i in range(1, 7)
            if r[f"Set {i} (Reps)"] and int(r[f"Set {i} (Reps)"]) > 0
        ]
        skipped = int(r["Sets×Reps"] == "Skipped")
        assert bool(sets) != bool(skipped), (wid, r["Exercise"], r["Sets×Reps"])
        add_lift(con, wid, seqs[wid], r["Exercise"], sets, skipped=skipped,
                 e1rm_app=float(r["e1RM (LB)"]) if sets else None,
                 raw=r["Sets×Reps"].replace("×", "x"))
    return len(seqs)


PHOTO_LINE = re.compile(r"(\d+)x(\d+) @ (\d+(?:\.\d+)?) (.+)")


def photo_lifts(text: str, known: set) -> list[tuple[str, list[tuple[int, float]], str]]:
    """Lifts transcribed from a StrongLifts summary screenshot attached to a
    Strava activity.  Unlike the prose notes this is a fixed format, one lift
    per line: `5x5 @ 105 Split Squat`, with the exercise named as in
    progressions.yaml.  Anything else is an error, not a guess."""
    out = []
    for line in text.splitlines():
        m = PHOTO_LINE.fullmatch(line.strip())
        assert m and m[4] in known, f"photo_text line not understood: {line!r}"
        out.append((m[4], [(int(m[2]), float(m[3]))] * int(m[1]), line.strip()))
    return out


def load_strava(con) -> tuple[int, int]:
    if not STRAVA_NOTES.exists():
        return 0, 0
    notes = json.loads(STRAVA_NOTES.read_text())
    known = {m["name"] for m in yaml.safe_load((HERE / "progressions.yaml").read_text())["movements"]}
    n_parsed = 0
    for a in notes.values():
        wid = f"strava:{a['id']}"
        text = "\n".join(t for t in (a["description"], a["private_note"]) if t.strip())
        start = a["start_date_local"]
        con.execute(
            "INSERT INTO workouts VALUES (?,?,?,?,?,?,?,?,?)",
            (wid, "strava", start[:10], start[11:16], a["elapsed_time_s"],
             a["name"], a["sport_type"], None, text or None),
        )
        written = strava_notes.parse(a["name"], text)
        warm = strava_notes.warmups(a["name"], text)
        parsed = written + photo_lifts(a["photo_text"], known)
        for seq, (exercise, sets, raw) in enumerate(parsed, 1):
            add_lift(con, wid, seq, exercise, sets, raw=raw,
                     warm=warm.get(exercise) if seq <= len(written) else None)
        n_parsed += bool(parsed)
    return len(notes), n_parsed


def load_log(con) -> int:
    entries = yaml.safe_load(LOG.read_text()) or []
    known = {m["name"] for m in yaml.safe_load((HERE / "progressions.yaml").read_text())["movements"]}
    for e in entries:
        assert e["exercise"] in known, f"{e['exercise']!r} is not in progressions.yaml"
        con.execute("INSERT INTO log VALUES (?,?,?,?,?,?,?,?,?)", tuple(
            e.get(k) for k in ("date", "exercise", "sets", "reps", "load_lb", "seconds", "level", "note", "strava_id")))
    return len(entries)


def build() -> None:
    DB.unlink(missing_ok=True)
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    n_sl = load_stronglifts(con)
    n_st, n_parsed = load_strava(con)
    n_log = load_log(con)
    # A session logged in StrongLifts and also recorded on Strava is one
    # session.  StrongLifts has the sets, so a Strava lift on the same day is
    # dropped unless it went heavier than anything StrongLifts logged for
    # that lift (a max single after the programmed sets, say).
    dup = con.execute(
        "DELETE FROM lifts WHERE rowid IN (SELECT sl.rowid FROM lifts sl "
        "JOIN workouts s ON s.id = sl.workout_id AND s.source = 'strava' "
        "JOIN workouts l ON l.date = s.date AND l.source = 'stronglifts' "
        "WHERE sl.top_weight_lb <= coalesce((SELECT max(x.top_weight_lb) FROM lifts x "
        "  WHERE x.workout_id = l.id AND x.exercise = sl.exercise), 0))"
    ).rowcount
    con.execute("DELETE FROM sets WHERE (workout_id, seq) NOT IN (SELECT workout_id, seq FROM lifts)")
    con.commit()
    con.execute("VACUUM")
    print(f"stronglifts: {n_sl} workouts")
    print(f"strava:      {n_st} activities, {n_parsed} with parsed lifts "
          f"({dup} lift rows dropped as StrongLifts duplicates)")
    print(f"log:         {n_log} entries")
    print(f"wrote {DB}")


def monthly(con) -> dict:
    """{exercise: [{date: 'YYYY-MM-01', value: best e1RM that month}, ...]}"""
    out: dict[str, list] = {}
    for ex, month, v in con.execute(
        "SELECT l.exercise, substr(w.date, 1, 7), max(l.e1rm_lb) FROM lifts l "
        "JOIN workouts w ON w.id = l.workout_id WHERE l.e1rm_lb IS NOT NULL "
        "GROUP BY 1, 2 ORDER BY 1, 2"
    ):
        out.setdefault(ex, []).append({"date": f"{month}-01", "value": v})
    return out


def stats(con) -> None:
    print(f"{'lift':<16}{'n':>4}  {'best e1RM':>9}  {'on':<10}  {'last 90d':>8}  {'last':<10}")
    for ex, n, best, last in con.execute(
        "SELECT l.exercise, count(*), max(l.e1rm_lb), max(w.date) FROM lifts l "
        "JOIN workouts w ON w.id = l.workout_id WHERE l.e1rm_lb IS NOT NULL "
        "GROUP BY 1 ORDER BY 2 DESC"
    ):
        on = con.execute(
            "SELECT w.date FROM lifts l JOIN workouts w ON w.id = l.workout_id "
            "WHERE l.exercise = ? AND l.e1rm_lb = ? ORDER BY w.date LIMIT 1", (ex, best)
        ).fetchone()[0]
        recent = con.execute(
            "SELECT max(l.e1rm_lb) FROM lifts l JOIN workouts w ON w.id = l.workout_id "
            "WHERE l.exercise = ? AND w.date >= date(?, '-90 day')", (ex, last)
        ).fetchone()[0]
        print(f"{ex:<16}{n:>4}  {best:>9.0f}  {on:<10}  {recent or 0:>8.0f}  {last:<10}")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        build()
    elif cmd == "stats":
        stats(sqlite3.connect(DB))
    elif cmd == "monthly":
        json.dump(monthly(sqlite3.connect(DB)), sys.stdout, indent=1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
