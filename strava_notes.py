"""Pull barbell lifts out of free-text Strava workout notes.

The notes are prose, not a log format, so this is deliberately conservative:
a lift is recorded only when a clause names one of the lifts in LIFTS and
carries a plausible barbell weight.  Anything else stays in workouts.notes
as text and is not guessed at.

Forms that are understood (weight in lb, 45-600; reps 1-20; sets 1-10):

    5x5 @ 190 bench          sets x reps @ weight
    3*5*155 bench            sets x reps x weight
    5x355 deadlift           reps x weight
    5x5 265lb for the squat  sets x reps weight
    squat to 185 for 5       weight for reps
    Deadlift 5 275           reps weight
    Hit 200 bench            bare weight = a single
    5x115, 145, 155          a bare weight after a set repeats its reps
    Bench / 5x5 @ 180        a lift named in the title covers the note
    205x4, 225 for squats    sets written before the lift on the same line
    310 squat, 375 DL        one lift per clause
    dl to 225 for 5, 275 for one     a clause with no lift continues the last

A clause that says the lift was missed ("failed 210", "bailed on 375x5") is
skipped, and so is a plan rather than a result ("goal 200", "205-210 x 1 if
200 moved fast").

A session written out lift by lift is also understood.  The `Work:` line is
what was lifted, so it replaces the summary on the lift's own line, and the
`Warmup:` line is kept apart from the working sets (see warmups()):

    Bench Press: 5x5, 170 lb top weight
    Warmup: 2x5 @ 45 (empty bar), 5 @ 95, 5 @ 135
    Work: 170 x 5, 5, 5, then 165 x 5 and 160 x 5

    python3 strava_notes.py            # show what parses from notes.json
"""
import json
import re
from pathlib import Path

# canonical name -> regex of the ways it is written
LIFTS = {
    "Squat": r"(?<!split )(?<!slant )(?<!reverse )(?<!rev )(?<!goblet )(?<!air )(?<!front )(?<!overhead )(?<!atg )(?<!deep )squats?",
    "Front Squat": r"front squats?",
    "Bench Press": r"bench(?: press)?",
    "Deadlift": r"dead ?lifts?|dl",
    "Overhead Press": r"overhead press|ohp|strict press|shoulder press",
    "Barbell Row": r"barbell rows?|bent over rows?|^rows?",
    "Clean": r"(?:power |squat )?cleans?(?! (?:and|&) jerk)",
    "Clean & Jerk": r"clean (?:and|&) jerks?|c&j",
    "Snatch": r"(?:power |squat )?snatch(?:es)?",
    "Thruster": r"thrusters?",
}
_LIFT_RE = re.compile(
    "|".join(f"(?P<L{i}>\\b(?:{rx})\\b)" for i, rx in enumerate(LIFTS.values())), re.I
)
_NAMES = list(LIFTS)

# Things that share a clause with a lift word but are not that lift, or are
# done with dumbbells / kettlebells / machines.
_NOT_BARBELL = re.compile(
    r"\b(db|dbs|dumbbells?|kb|kbs|kettlebells?|machine|cable|band|single[- ]leg|"
    r"bulg\w*|split squats?|slant|goblet|incline|decline|\d+s for|"
    r"tires?|flips?|sled|yoke|sandbag|carry|carries|vest|yds|yards)\b", re.I
)
_MISSED = re.compile(r"\b(fail\w*|bail\w*|miss\w*|couldn'?t|could not|didn'?t get|off the floor|too much|too heavy)\b", re.I)
# "5x5 at 85%" and E1RM summaries are not sets that were lifted.
_NOT_A_SET = re.compile(
    r"\d\s*%|\d\+\d|\bpr\b.*\bcombined\b|\btotal of\b|"
    # "bumped the squat 50 pounds", "room for another 100": a change, not a load
    r"\b(bump\w*|another|more|deload\w*)\b|"
    # "Bench (goal 200)", "310-315 x 1 if it was clean": the plan, not the result
    r"\bgoal\b|\bif\b", re.I)

_NUM_WORDS = {"one": 1, "a single": 1, "single": 1, "two": 2, "double": 2, "three": 3, "triple": 3}
_X = r"\s*[x×*]\s*"
_W = r"(?P<w>\d{2,3}(?:\.5)?)\s*(?:lbs?|#|pounds)?"
_PATTERNS = [
    # 3*5*155, 3x5x155
    re.compile(rf"(?P<s>\d{{1,2}}){_X}(?P<r>\d{{1,2}}){_X}{_W}\b", re.I),
    # 5x5 @ 190, 5x5 at 190, 5x5 265lb, 3x3-5 (reps range -> low end)
    re.compile(rf"(?P<s>\d{{1,2}}){_X}(?P<r>\d{{1,2}})(?:-\d{{1,2}})?(?:\s*(?:@|at|of|with)\s*|\s+){_W}\b", re.I),
    # 165 3x3-5, 185 5x5
    re.compile(rf"{_W}\s+(?P<s>\d{{1,2}}){_X}(?P<r>\d{{1,2}})(?:-\d{{1,2}})?\b", re.I),
    # 5x355, 5 @ 225, 5 at 225
    re.compile(rf"(?P<r>\d{{1,2}})(?:{_X}|\s*@\s*|\s+at\s+){_W}\b", re.I),
    # 185 for 5, 275 for one, 325 x 1
    re.compile(rf"{_W}\s*(?:for|x|×)\s*(?P<r>\d{{1,2}}|one|a single|single|two|double|three|triple)\b", re.I),
    # single at 325, a single @ 325
    re.compile(rf"(?P<r>single|double|triple)\s*(?:@|at)\s*{_W}\b", re.I),
    # Deadlift 5 275
    re.compile(rf"(?<![\d.:x×*@>-])(?P<r>\d{{1,2}})\s+{_W}\b", re.I),
    # bare weight
    re.compile(rf"(?<![\d.:x×*@>-]){_W}(?![\d:%x×*-]|\s*(?:s\b|sec|min|cal|m\b|ft|deg|in\b|kg))", re.I),
]


# "Work: 170 × 5, 5, 5, then 165 × 5": a weight, then the reps of each set at it
_WORK_LINE = re.compile(r"\s*work\s*:", re.I)
_WARMUP_LINE = re.compile(r"\s*warm-?up\s*:", re.I)
_WORK_SETS = re.compile(
    rf"{_W}{_X}(?P<reps>\d{{1,2}}(?!\d)(?:\s*,\s*\d{{1,2}}(?!\d|{_X}))*)", re.I)


def _work_sets(line: str) -> list[tuple[int, float]]:
    return [(int(r), float(m["w"])) for m in _WORK_SETS.finditer(line)
            for r in re.split(r"\s*,\s*", m["reps"])
            if 45 <= float(m["w"]) <= 600 and 1 <= int(r) <= 20]


def _reps(tok: str) -> int:
    return _NUM_WORDS.get(tok.lower()) or int(tok)


def _sets_in(clause: str) -> list[tuple[int, float]]:
    """All (reps, weight) sets written in one clause, left to right."""
    found: list[tuple[int, int, list]] = []  # (start, end, sets)
    taken: list[tuple[int, int]] = []
    for pat in _PATTERNS:
        for m in pat.finditer(clause):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            g = m.groupdict()
            w = float(g["w"])
            r = _reps(g["r"]) if g.get("r") else 1
            s = int(g["s"]) if g.get("s") else 1
            if not (45 <= w <= 600 and 1 <= r <= 20 and 1 <= s <= 10):
                continue
            taken.append((m.start(), m.end()))
            found.append((m.start(), m.end(), [(r, w)] * s))
    return [x for _, _, sets in sorted(found) for x in sets]


def _lifts_in(text: str) -> list[str]:
    return [_NAMES[int(k[1:])] for m in _LIFT_RE.finditer(text)
            for k, v in m.groupdict().items() if v]


def parse(name: str, text: str) -> list[tuple[str, list[tuple[int, float]], str]]:
    """-> [(exercise, [(reps, weight_lb), ...], source clause), ...]"""
    return _parse(name, text)[0]


def warmups(name: str, text: str) -> dict[str, list[tuple[int, float]]]:
    """-> {exercise: [(reps, weight_lb), ...]} for lifts with a `Warmup:` line"""
    return _parse(name, text)[1]


def _parse(name: str, text: str):
    out: dict[str, tuple[list, list]] = {}
    warm: dict[str, list[tuple[int, float]]] = {}
    in_title = set(_lifts_in(name))
    title_lift = in_title.pop() if len(in_title) == 1 else None
    # The lift a "Work:" line belongs to: the one named on the last line that
    # named a lift, with how many sets and clauses that line recorded for it.
    section, n_sets, n_raw = None, 0, 0
    for line in [name] + text.splitlines():
        if re.search(r"e1rm", line, re.I):      # a summary, not sets lifted
            continue
        if _WARMUP_LINE.match(line):
            sets = [x for c in re.split(r"[,;()]", line.split(":", 1)[1]) for x in _sets_in(c)]
            if section and sets:
                warm[section] = sets
            continue
        if _WORK_LINE.match(line):
            sets = _work_sets(line)
            if section and sets:
                acc = out.setdefault(section, ([], []))
                del acc[0][len(acc[0]) - n_sets:], acc[1][len(acc[1]) - n_raw:]
                acc[0].extend(sets)
                acc[1].append(line.strip())
                section = None
            continue
        named = set(_lifts_in(line))
        if named:
            section = next(iter(named)) if len(named) == 1 else None
            before = tuple(map(len, out.get(section, ([], []))))
        # "(failed 210)" is its own clause; sentence and list punctuation split too
        clauses = [c.strip() for c in
                   re.split(r"[,;()!?\n…]|[.:](?!\d)|\s+and\s+|\s+then\s+|\s+but\s+", line)]
        per_clause = [_lifts_in(c) for c in clauses]
        # Until the line names a lift: the first lift named later on the
        # line, else the lift in the title.
        first = next((ls[0] for ls in per_clause if len(set(ls)) == 1), None)
        current = first if any(per_clause) else title_lift
        last_reps = None
        for clause, lifts in zip(clauses, per_clause):
            if not clause:
                continue
            if lifts:
                # "410/320/220 for DL/Squat/Bench" and friends: too ambiguous
                current = lifts[0] if len(set(lifts)) == 1 else None
                last_reps = None
            if not current or _NOT_A_SET.search(clause) or _MISSED.search(clause):
                continue
            if _NOT_BARBELL.search(clause):
                current = None
                continue
            sets = _sets_in(_LIFT_RE.sub(" ", clause))
            if re.fullmatch(r"\d{2,3}", clause) and sets and last_reps:
                sets = [(last_reps, sets[0][1])]
            if sets:
                last_reps = sets[-1][0]
                acc = out.setdefault(current, ([], []))
                acc[0].extend(sets)
                acc[1].append(clause)
        if named and section:
            n_sets, n_raw = (len(x) - b for x, b in zip(out.get(section, ([], [])), before))
    return ([(ex, sets, " | ".join(raw)) for ex, (sets, raw) in out.items()],
            {ex: sets for ex, sets in warm.items() if ex in out})


if __name__ == "__main__":
    notes = json.loads((Path(__file__).parent / "sources/strava/notes.json").read_text())
    for a in sorted(notes.values(), key=lambda a: a["start_date_local"]):
        text = "\n".join(t for t in (a["description"], a["private_note"]) if t.strip())
        got = parse(a["name"], text)
        if got:
            print(f"\n{a['start_date_local'][:10]}  {a['name']}")
            for ex, sets, raw in got:
                top = max(sets, key=lambda rw: rw[1])
                print(f"    {ex:<15} {len(sets)} set(s), top {top[0]}x{top[1]:g}   <- {raw}")
            for ex, sets in warmups(a["name"], text).items():
                print(f"    {ex:<15} warm-up: " + ", ".join(f"{r}x{w:g}" for r, w in sets))
