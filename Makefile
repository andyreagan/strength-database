# uv supplies pyyaml so the build does not depend on which python3 is on PATH.
PYTHON ?= uv run --no-project --with pyyaml python3

index.html: strength.db progressions.py progressions.yaml ar.css ar.js
	$(PYTHON) progressions.py html

strength.db: strength_db.py strava_notes.py progressions.yaml sources/log.yaml \
             sources/strava/notes.json $(wildcard sources/stronglifts/*.csv)
	$(PYTHON) strength_db.py build

.PHONY: next
next: strength.db
	@$(PYTHON) progressions.py
