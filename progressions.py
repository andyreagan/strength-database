#!/usr/bin/env python3
"""What to do next for every movement in progressions.yaml.

    python3 progressions.py          # print the next session per movement
    python3 progressions.py html     # write index.html

Reads strength.db (run `strength_db.py build` first) and progressions.yaml.
The rules are described at the top of progressions.yaml.
"""
import json
import sqlite3
import sys
from datetime import date
from html import escape
from pathlib import Path

import yaml

HERE = Path(__file__).parent
DB = HERE / "strength.db"
CONFIG = HERE / "progressions.yaml"
LB_PER_KG = 2.20462


def round_to(x: float, step: float) -> float:
    return step * round(x / step) if step else x


def weeks_since(d: str, today: date) -> float:
    return (today - date.fromisoformat(d)).days / 7


def layoff_factor(weeks_off: float, cfg: dict) -> float:
    lay = cfg["layoff"]
    over = weeks_off - lay["grace_weeks"]
    if over <= 0:
        return 1.0
    return max(lay["floor_pct"] / 100, 1 - lay["pct_per_week"] / 100 * over)


def ago(weeks: float) -> str:
    days = round(weeks * 7)
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    return f"{weeks:.0f} weeks ago" if weeks < 104 else f"{weeks / 52:.1f} years ago"


# ── Barbell: linear ────────────────────────────────────────────────────────
def barbell_sessions(con, name: str, reps: int) -> list[dict]:
    """One dict per day: the working load (heaviest weight lifted for at least
    `reps` reps) and how many sets made it.  Days with only lighter-rep work,
    such as a max single, are not program sessions and are left out."""
    days: dict[str, list] = {}
    for d, r, w in con.execute(
        "SELECT w.date, s.reps, s.weight_lb FROM sets s "
        "JOIN lifts l ON l.workout_id = s.workout_id AND l.seq = s.seq "
        "JOIN workouts w ON w.id = s.workout_id WHERE l.exercise = ? ORDER BY w.date", (name,)
    ):
        days.setdefault(d, []).append((r, w))
    out = []
    for d, sets in days.items():
        full = [w for r, w in sets if r >= reps]
        if not full:
            continue
        load = max(full)
        out.append({"date": d, "load": load, "made": sum(1 for r, w in sets if w == load and r >= reps),
                    "tried": sum(1 for r, w in sets if w == load)})
    return out


def warmup(load: float, cfg: dict, bar: float = 45) -> str:
    seen, parts = [], []
    for pct, reps in cfg["warmup"]:
        w = max(bar, round_to(load * pct / 100, cfg["round_to_lb"]))
        if w >= load or (pct and w <= bar):
            continue
        if seen and seen[-1][0] == w:
            seen[-1][1].append(reps)
        else:
            seen.append((w, [reps]))
    for w, reps in seen:
        r = f"{len(reps)}x{reps[0]}" if len(reps) > 1 else f"{reps[0]}"
        parts.append(f"{r} @ {w:g}")
    return ", ".join(parts)


def next_linear(m: dict, con, cfg: dict, today: date) -> dict:
    sessions = barbell_sessions(con, m["name"], m["reps"])
    scheme = f'{m["sets"]}x{m["reps"]}'
    if not sessions:
        return {"next": f"{scheme} @ 45", "why": "No history. Start with the bar.", "last": None}
    last = sessions[-1]
    wk = weeks_since(last["date"], today)
    made = last["made"] >= m["sets"]
    misses = 0
    for s in reversed(sessions):
        if s["load"] == last["load"] and s["made"] < m["sets"]:
            misses += 1
        else:
            break
    f = layoff_factor(wk, cfg)
    if f < 1:
        load = round_to(last["load"] * f, cfg["round_to_lb"])
        why = f"{wk:.0f} weeks off: {(1 - f) * 100:.0f}% under the last load."
    elif misses >= 3:
        load = round_to(last["load"] * 0.9, cfg["round_to_lb"])
        why = f"Missed {last['load']:g} three sessions running: 10% off."
    elif made:
        load = last["load"] + m["increment"]
        why = f"Made all {scheme} at {last['load']:g}: add {m['increment']}."
    else:
        load = last["load"]
        why = f"{last['made']} of {m['sets']} sets at {last['load']:g} last time: repeat."
    best = max(s["load"] for s in sessions if s["made"] >= m["sets"]) if any(
        s["made"] >= m["sets"] for s in sessions) else None
    return {
        "next": f"{scheme} @ {load:g}", "load": load, "why": why, "warmup": warmup(load, cfg, m.get("warmup_from", 45)),
        "last": {"date": last["date"], "text": f'{last["made"]}x{m["reps"]} @ {last["load"]:g}'},
        "best": f"{scheme} @ {best:g}" if best else None,
        "series": [(s["date"], s["load"]) for s in sessions],
    }


# ── Logged movements: double progression and holds ─────────────────────────
def log_entries(con, name: str) -> list[dict]:
    cur = con.execute("SELECT date, sets, reps, load_lb, seconds, level, note FROM log "
                      "WHERE exercise = ? ORDER BY date, rowid", (name,))
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur]


def load_text(load: float, m: dict) -> str:
    if not load:
        return "body weight"
    return f"{load:g} lb" + (" per hand" if m.get("per") == "hand" else "")


def entry_text(e: dict, m: dict) -> str:
    if m["rule"] == "hold":
        return f'{e["sets"] or 1}x{e["seconds"]}s'
    reps = "?" if e["reps"] is None else e["reps"]
    bits = [f'{e["sets"] or 1}x{reps}', load_text(e["load_lb"], m)]
    if e["level"]:
        bits.append(e["level"])
    return ", ".join(bits)


def next_double(m: dict, con, cfg: dict, today: date) -> dict:
    lo, hi = m["reps"]
    levels = m.get("levels") or []
    entries = log_entries(con, m["name"])
    if not entries:
        loaded = "pct_bw" in m.get("goal", {}) and not levels
        start = [f'{m["sets"]}x{lo}', "a light load" if loaded else "body weight"] + levels[:1]
        return {"next": ", ".join(start), "why": "Not logged yet. Start easy.", "last": None}
    e = entries[-1]
    wk = weeks_since(e["date"], today)
    load = e["load_lb"] or 0
    level = e["level"] if e["level"] in levels else (levels[0] if levels else None)
    reps = e["reps"]
    stale = layoff_factor(wk, cfg) < 1
    if reps is None:
        target, why = lo, "Reps were not written down last time: same setup, count them."
    elif stale:
        target = max(lo, min(reps, hi) - 2) if reps >= lo else lo
        why = f"{wk:.0f} weeks off: same setup, a couple of reps under last time."
        if reps < lo and levels and levels.index(level) > 0:
            level = levels[levels.index(level) - 1]
            why = f"{wk:.0f} weeks off and under {lo} reps last time: back one level."
    elif reps >= hi:
        target = lo
        if levels and levels.index(level) < len(levels) - 1 and not load:
            level = levels[levels.index(level) + 1]
            why = f"Reached {hi} reps: next level."
        elif m["increment"]:
            load += m["increment"]
            why = f"Reached {hi} reps: add {m['increment']} lb, back to {lo} reps."
        else:
            target, why = hi, f"At the top: hold {hi} reps."
    elif reps < lo and levels and levels.index(level) > 0:
        level, target = levels[levels.index(level) - 1], lo
        why = f"Under {lo} reps: back one level."
    else:
        target = min(hi, max(lo, reps + 1))
        why = f"Same setup, {target} reps (top of the range is {hi})."
    bits = [f'{m["sets"]}x{target}', load_text(load, m)] + ([level] if level else [])
    return {"next": ", ".join(bits), "why": why,
            "last": {"date": e["date"], "text": entry_text(e, m), "note": e["note"]},
            "state": {"load": load, "level": level, "reps": reps}}


def next_hold(m: dict, con, cfg: dict, today: date) -> dict:
    entries = [e for e in log_entries(con, m["name"]) if e["seconds"]]
    per = " per side" if m.get("per") == "side" else ""
    if not entries:
        return {"next": f'{m["sets"]}x as long as is clean{per}', "why": "Not logged yet. Time the first one.", "last": None}
    e = entries[-1]
    wk = weeks_since(e["date"], today)
    goal = m["goal"]["seconds"]
    if layoff_factor(wk, cfg) < 1:
        sec, why = e["seconds"], f"{wk:.0f} weeks off: match the last hold."
    elif e["seconds"] >= goal:
        sec, why = goal, "At the goal: hold it there."
    else:
        sec = min(goal, e["seconds"] + m["step"])
        why = f'Add {m["step"]} s.'
    return {"next": f'{m["sets"]}x{sec}s{per}', "why": why,
            "last": {"date": e["date"], "text": entry_text(e, m), "note": e["note"]},
            "state": {"seconds": e["seconds"]}}


# ── Goals ──────────────────────────────────────────────────────────────────
def goal(m: dict, res: dict, bodyweight: float, cfg: dict) -> tuple[str, float | None]:
    """-> (goal as text, fraction of the way there or None if it can't be told)"""
    g = m.get("goal")
    if not g:
        return "", None
    st = res.get("state") or {}
    if "seconds" in g:
        return f'{g["seconds"]} s', min(1, st["seconds"] / g["seconds"]) if st else None
    if "level" in g:
        levels = m["levels"]
        frac = None
        if st.get("level") in levels:
            i = levels.index(st["level"])
            frac = (i + min(1, (st.get("reps") or 0) / g["reps"])) / len(levels)
        return f'{g["reps"]} reps, {g["level"]}', frac
    if "pct_bw" in g:
        target = bodyweight * g["pct_bw"] / 100
        per = " per hand" if m.get("per") == "hand" else ""
        frac = min(1, (st.get("load") or 0) / target) if st and st.get("reps") is not None else None
        return f'{g["reps"]} reps @ {target:.0f} lb{per} ({g["pct_bw"]:g}% of body weight)', frac
    if "load_lb" in g:
        frac = min(1, res["load"] / g["load_lb"]) if res.get("load") else None
        return f'{m.get("sets", 1)}x{g["reps"]} @ {g["load_lb"]}', frac
    frac = min(1, (st.get("reps") or 0) / g["reps"]) if st else None
    return f'{g["reps"]} reps', frac


RULES = {"linear": next_linear, "double": next_double, "hold": next_hold}


def plan(today: date | None = None) -> dict:
    today = today or date.today()
    cfg = yaml.safe_load(CONFIG.read_text())
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    bw, bw_date = con.execute("SELECT bodyweight_lb, date FROM workouts WHERE bodyweight_lb IS NOT NULL "
                              "ORDER BY date DESC LIMIT 1").fetchone()
    rows = []
    for m in cfg["movements"]:
        res = RULES[m["rule"]](m, con, cfg, today)
        res["goal"], res["progress"] = goal(m, res, bw, cfg)
        res["weeks"] = weeks_since(res["last"]["date"], today) if res["last"] else None
        rows.append({"name": m["name"], "group": m["group"], "rule": m["rule"], **res})
    return {"today": today.isoformat(), "bodyweight": bw, "bodyweight_date": bw_date, "rows": rows, "cfg": cfg}


def show(p: dict) -> None:
    group = None
    for r in p["rows"]:
        if r["group"] != group:
            group = r["group"]
            print(f"\n{group}")
        last = f'{r["last"]["text"]} ({ago(r["weeks"])})' if r["last"] else "never"
        print(f'  {r["name"]:<22} {r["next"]}')
        print(f'  {"":<22}   {r["why"]}  Last: {last}.')
        if r.get("warmup"):
            print(f'  {"":<22}   Warm-up: {r["warmup"]}')


# ── HTML ───────────────────────────────────────────────────────────────────
def html(p: dict) -> str:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    charts, sections = [], []
    groups: dict[str, list] = {}
    for r in p["rows"]:
        groups.setdefault(r["group"], []).append(r)
    for g, rows in groups.items():
        cards = []
        for r in rows:
            last = (f'Last: {escape(r["last"]["text"])}, {escape(r["last"]["date"])} ({ago(r["weeks"])}).'
                    if r["last"] else "Not logged yet.")
            extra = ""
            if r.get("warmup"):
                extra += f'<div class="metric-card-sub">Warm-up: {escape(r["warmup"])}</div>'
            if r["goal"]:
                pct = "" if r["progress"] is None else f' <span class="badge {"good" if r["progress"] >= 1 else ""}">{r["progress"] * 100:.0f}%</span>'
                extra += f'<div class="metric-card-sub">Goal: {escape(r["goal"])}{pct}</div>'
            chart = ""
            if r.get("series") and len(r["series"]) > 1:
                cid = f"c{len(charts)}"
                charts.append({"id": cid, "x": [d for d, _ in r["series"]], "y": [v for _, v in r["series"]]})
                chart = f'<div class="chart-area" id="{cid}"></div>'
            cards.append(
                f'<div class="metric-card"><div class="metric-card-header"><div class="metric-card-title">{escape(r["name"])}</div></div>'
                f'<div class="metric-card-val next">{escape(r["next"])}</div>'
                f'<div class="metric-card-sub">{escape(r["why"])}</div>'
                f'<div class="metric-card-sub">{last}</div>{extra}{chart}</div>')
        sections.append(f'<h2 class="section-heading">{escape(g)}</h2>\n<div class="metric-grid four">' + "\n".join(cards) + "</div>")

    # Best and recent e1RM, and the sessions themselves
    e1 = "\n".join(
        f"<tr><td>{escape(ex)}</td><td>{n}</td><td>{best:.0f}</td><td>{recent or 0:.0f}</td><td>{last}</td></tr>"
        for ex, n, best, recent, last in con.execute(
            "SELECT l.exercise, count(*), max(l.e1rm_lb), "
            " max(CASE WHEN w.date >= date('now', '-90 day') THEN l.e1rm_lb END), max(w.date) "
            "FROM lifts l JOIN workouts w ON w.id = l.workout_id WHERE l.e1rm_lb IS NOT NULL "
            "GROUP BY 1 ORDER BY 2 DESC"))
    recent = "\n".join(
        f"<tr><td>{d}</td><td>{escape(src)}</td><td>{escape(name or '')}</td><td>{escape(lifts or '')}</td></tr>"
        for d, src, name, lifts in con.execute(
            "SELECT w.date, w.source, w.name, (SELECT group_concat(l.exercise || ' ' || coalesce(l.top_reps || 'x' || "
            " cast(l.top_weight_lb AS INTEGER), 'skipped'), ', ') FROM lifts l WHERE l.workout_id = w.id) "
            "FROM workouts w ORDER BY w.date DESC LIMIT 40"))
    n_w, first = con.execute("SELECT count(*), min(date) FROM workouts").fetchone()
    lay = p["cfg"]["layoff"]
    return PAGE.format(
        generated=p["today"], body="\n".join(sections), e1=e1, recent=recent, n_w=n_w, first=first,
        bw=f'{p["bodyweight"]:g}', bw_date=p["bodyweight_date"], charts=json.dumps(charts),
        grace=lay["grace_weeks"], per_week=lay["pct_per_week"], floor=lay["floor_pct"])


PAGE = """<!DOCTYPE html>
<html lang="en" data-site="strength">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="ar-repo" content="strength-database">
<meta name="ar-generated" content="{generated}">
<title>Andy's strength progressions</title>
<link rel="stylesheet" href="ar.css">
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="ar.js"></script>
<style>
  .section-heading {{ margin-top: 28px; border-bottom: 1px solid var(--border); padding-bottom: 6px; }}
  .section-heading .more {{ font-weight: 400; font-size: .78rem; color: var(--muted); margin-left: 8px; }}
  .metric-card-val.next {{ font-size: 1.1rem; line-height: 1.3; }}
  .metric-card-val .badge, .metric-card-sub .badge {{ font-size: .72rem; margin-left: 6px; vertical-align: middle; }}
  .metric-card-sub {{ line-height: 1.45; }}
  .note p {{ margin: 0 0 8px; max-width: 760px; }}
  table {{ max-width: 900px; }}
</style>
</head>
<body class="no-sidebar">
<div class="main">
  <div class="topbar"><div><h1>Strength</h1>
    <div class="subtitle">What to do next for each movement, worked out from the lifting log. Body weight {bw} lb ({bw_date}). Generated {generated}.</div></div></div>
  <div class="content">
{body}
<h2 class="section-heading">Estimated 1RM</h2>
<div class="table-wrap"><table><thead><tr><th>Lift</th><th>Sessions</th><th>Best e1RM (lb)</th><th>Last 90 days</th><th>Last lifted</th></tr></thead><tbody>
{e1}
</tbody></table></div>
<h2 class="section-heading">Recent sessions <span class="more">{n_w} since {first}</span></h2>
<div class="table-wrap"><table><thead><tr><th>Date</th><th>Source</th><th>Session</th><th>Top sets</th></tr></thead><tbody>
{recent}
</tbody></table></div>
<h2 class="section-heading">How this works</h2>
<div class="note">
<p><b>Barbell lifts</b> (linear): make every set at a load and the next session adds weight; miss and it repeats; miss three times running and it drops 10%. Sessions come from the StrongLifts export and from Strava workout notes. The StrongLifts export has no warm-up sets, so warm-ups are not in the history; the warm-up shown is a suggestion.</p>
<p><b>ATG and dumbbell work</b> (double progression): keep the load and add reps to the top of the range, then move up a level or add load and start again at the bottom of the range. Goals are Ben Patrick's ATG standards as a share of body weight.</p>
<p><b>Holds</b>: add time until the goal.</p>
<p><b>Layoffs</b>: after {grace} weeks without a movement, the next load is {per_week}% lower for each further week, to no less than {floor}% of the last load.</p>
<p>Estimated 1RM is Epley: weight x (1 + reps / 30), sets of 10 reps or fewer.</p>
</div>
  </div>
</div>
<script>
const CHARTS = {charts};
for (const c of CHARTS) AR.lineChart('#' + c.id, {{x: c.x, y: c.y, height: 110, yTicks: 3}});
</script>
</body>
</html>
"""


if __name__ == "__main__":
    p = plan()
    if len(sys.argv) > 1 and sys.argv[1] == "html":
        out = HERE / "index.html"
        out.write_text(html(p))
        print(f"wrote {out}")
    else:
        show(p)
