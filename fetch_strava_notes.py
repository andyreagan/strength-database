#!/usr/bin/env python3
"""Fetch the description (and private note) of every strength-type Strava
activity and cache them in sources/strava/notes.json.

strava.db only holds summary metadata, so the free-text notes have to come
from the detail endpoint, one request per activity.  The Strava client, its
rate limiter and the tokens are the ones in the strava-database repo:

    uv run --project ~/projects/2026/03-strava-database python fetch_strava_notes.py

Re-running only fetches activities that are not in the cache yet.  To pick up
a description edited on Strava after it was cached, name the activity ids:

    ... python fetch_strava_notes.py --refetch 20753709290

which fetches those again (keeping their photo_text) along with anything new.
"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

STRAVA_REPO = Path.home() / "projects/2026/03-strava-database"
sys.path.insert(0, str(STRAVA_REPO))

from dotenv import load_dotenv  # noqa: E402
import strava_db  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "sources/strava/notes.json"
SPORT_TYPES = ("WeightTraining", "Workout", "Crossfit")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--refetch", nargs="+", type=int, default=[], metavar="ID",
                    help="activity ids to fetch again even though they are cached")
    args = ap.parse_args()
    load_dotenv(STRAVA_REPO / ".env")
    client = strava_db.make_client(STRAVA_REPO / ".env")
    con = sqlite3.connect(STRAVA_REPO / "strava.db")
    marks = ",".join("?" * len(SPORT_TYPES))
    rows = con.execute(
        f"SELECT id, name, sport_type, start_date_local, elapsed_time_s, "
        f"moving_time_s, average_heartrate, calories FROM activities "
        f"WHERE sport_type IN ({marks}) ORDER BY start_date_local DESC",
        SPORT_TYPES,
    ).fetchall()
    cache = json.loads(OUT.read_text()) if OUT.exists() else {}
    unknown = set(args.refetch) - {r[0] for r in rows}
    if unknown:
        sys.exit(f"not strength-type activities in strava.db: {sorted(unknown)}")
    todo = [r for r in rows if str(r[0]) not in cache or r[0] in args.refetch]
    print(f"{len(rows)} strength-type activities, {len(todo)} to fetch", flush=True)
    for i, (aid, name, sport, start, elapsed, moving, hr, cal) in enumerate(todo, 1):
        d = client._get(f"/activities/{aid}")
        cache[str(aid)] = {
            "id": aid,
            "name": d.get("name", name),
            "sport_type": d.get("sport_type", sport),
            "start_date_local": d.get("start_date_local", start),
            "elapsed_time_s": d.get("elapsed_time", elapsed),
            "moving_time_s": d.get("moving_time", moving),
            "average_heartrate": d.get("average_heartrate", hr),
            "calories": d.get("calories", cal),
            "description": d.get("description") or "",
            "private_note": d.get("private_note") or "",
            # Lifts read off photos attached to the activity (a StrongLifts
            # summary screenshot), one per line as `5x5 @ 105 Split Squat`.
            # Filled in by whoever reads the photos; see fetch_strava_photos.py.
            "photo_text": cache.get(str(aid), {}).get("photo_text", ""),
        }
        if i % 10 == 0 or i == len(todo):
            tmp = OUT.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, indent=1, ensure_ascii=False, sort_keys=True))
            os.replace(tmp, OUT)
            print(f"  {i}/{len(todo)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
