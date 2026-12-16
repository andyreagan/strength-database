#!/usr/bin/env python3
"""Download the photos attached to one Strava activity, so a StrongLifts
summary screenshot posted there can be read.

    uv run --project ~/projects/2026/03-strava-database python fetch_strava_photos.py <activity id> <out dir>

What the screenshot says goes into that activity's `photo_text` in
sources/strava/notes.json, one lift per line as `5x5 @ 105 Split Squat` (exercise named as in progressions.yaml),
which strength_db.py reads on the next build.  One API request.
"""
import sys
import urllib.request
from pathlib import Path

STRAVA_REPO = Path.home() / "projects/2026/03-strava-database"
sys.path.insert(0, str(STRAVA_REPO))

from dotenv import load_dotenv  # noqa: E402
import strava_db  # noqa: E402


def main() -> None:
    activity, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    load_dotenv(STRAVA_REPO / ".env")
    client = strava_db.make_client(STRAVA_REPO / ".env")
    photos = client._get(f"/activities/{activity}/photos", {"size": 2048, "photo_sources": "true"})
    for i, p in enumerate(photos):
        path = out / f"{activity}_{i}.jpg"
        urllib.request.urlretrieve(next(iter(p["urls"].values())), path)
        print(path)
    print(f"{len(photos)} photos")


if __name__ == "__main__":
    main()
