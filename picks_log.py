import csv
import re
from datetime import datetime, timezone
from pathlib import Path

PICKS_FILE = Path("picks/picks.csv")
HEADERS = [
    "pick_id", "model_version", "league", "game", "market", "pick",
    "line", "odds", "book", "edge", "note", "timestamp_utc", "odds_id",
    "event_id", "event_start_time", "close_line", "close_odds", "close_captured_at",
    "home_score", "away_score", "result", "clv", "flag",
    "snap_line", "snap_odds", "snap_captured_at",
    "snap_book", "close_book", "grade",
]

_LINE_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*$")


def parse_line(pick):
    """Line taken, parsed from the end of the pick text ('Over 141.5', 'Clemson +10.5')."""
    m = _LINE_RE.search(pick or "")
    return m.group(1) if m else ""


def side_of(market, pick):
    """Side of the bet without the line: 'Over'/'Under' for totals, team name for spreads."""
    p = (pick or "").strip()
    if market == "Total":
        return p.split()[0] if p else ""
    return _LINE_RE.sub("", p).strip()


def _fmt_line(v):
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return "" if v is None else str(v)


def make_pick_id(league, r):
    side = r.get("side") or side_of(r["market"], r["pick"])
    key = r.get("event_id") or r["game"]
    return f"{league}|{key}|{r['market']}|{side}"


def _keys(league, row):
    """Identity keys for a logged row: event_id-based and game-based, both without the line."""
    side = side_of(row.get("market", ""), row.get("pick", ""))
    keys = set()
    if row.get("event_id"):
        keys.add((league, row["event_id"], row.get("market", ""), side))
    keys.add((league, row.get("game", ""), row.get("market", ""), side))
    return keys


def read_rows():
    if not PICKS_FILE.exists():
        return []
    with PICKS_FILE.open(newline="") as f:
        return list(csv.DictReader(f))


def write_rows(rows):
    PICKS_FILE.parent.mkdir(exist_ok=True)
    with PICKS_FILE.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in HEADERS})


def save_picks(league, model_version, recs):
    PICKS_FILE.parent.mkdir(exist_ok=True)
    rows = read_rows()
    existing = set()
    used_ids = {row.get("pick_id", "") for row in rows}
    for row in rows:
        if (row.get("flag") or "").strip():
            continue  # flagged rows are excluded; allow the corrected model to log this play again
        existing |= _keys(row.get("league", ""), row)

    new_rows = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in recs:
        if needs_review(r):
            continue  # guardrail: held back for review, never logged as a green play
        side = r.get("side") or side_of(r["market"], r["pick"])
        keys = {(league, r["game"], r["market"], side)}
        if r.get("event_id"):
            keys.add((league, r["event_id"], r["market"], side))
        if keys & existing:
            continue
        existing |= keys
        line = r.get("line")
        if line is None or line == "":
            line = parse_line(r["pick"])
        pick_id = make_pick_id(league, r)
        if pick_id in used_ids:
            base_id = pick_id
            version = 2
            pick_id = f"{base_id}|v{version}"
            while pick_id in used_ids:
                version += 1
                pick_id = f"{base_id}|v{version}"
        used_ids.add(pick_id)
        new_rows.append({
            "pick_id": pick_id,
            "model_version": model_version,
            "league": league,
            "game": r["game"],
            "market": r["market"],
            "pick": r["pick"],
            "line": _fmt_line(line),
            "odds": r.get("odds", ""),
            "book": r.get("book", ""),
            "edge": r.get("edge", ""),
            "note": r.get("why") or r.get("note", ""),
            "timestamp_utc": now,
            "odds_id": r.get("id", ""),
            "event_id": r.get("event_id", "") or "",
            "event_start_time": r.get("event_start_time", "") or "",
            "grade": grade_for(r["market"], league, r.get("edge")),
        })

    if not new_rows:
        # Add newly introduced columns even when this run logs no new picks.
        if PICKS_FILE.exists():
            with PICKS_FILE.open(newline="") as f:
                header = next(csv.reader(f), [])
            if header and header != HEADERS and header == HEADERS[:len(header)]:
                write_rows(rows)
        print(f"No new {league} picks to log")
        return

    write_rows(rows + new_rows)
    print(f"Logged {len(new_rows)} new {league} picks")


# Guardrail: an edge this large is more likely a data or model error than a real edge.
REVIEW_LIMITS = {"Total": 15.0, "Spread": 10.0}


def needs_review(r):
    limit = REVIEW_LIMITS.get(r.get("market"))
    try:
        edge = float(r.get("edge"))
    except (TypeError, ValueError):
        return False
    return limit is not None and edge > limit


def split_review(recs):
    """Return (green plays, held-back review plays)."""
    green = [r for r in recs if not needs_review(r)]
    review = [r for r in recs if needs_review(r)]
    for r in review:
        print(f"REVIEW: {r['game']} | {r['market']} | {r['pick']} | edge {r['edge']} "
              f"exceeds {REVIEW_LIMITS[r['market']]:g} pts; not logged")
    return green, review


# Confidence grades: edge relative to the league/market logging cutoff.
# Recalibrate these cutoffs and buckets here for every board and the pick log.
GRADE_CUTOFFS = {
    "cbb": {"Spread": 2.0, "Total": 3.0},
    "nba": {"Spread": 2.0, "Total": 3.0},
    "nfl": {"Spread": 1.5, "Total": 2.5},
    "cfb": {"Spread": 2.0, "Total": 3.0},
}
# (minimum ratio inclusive, grade), lowest to highest.
GRADE_BUCKETS = (
    (1.00, "C-"),
    (1.35, "C"),
    (1.70, "C+"),
    (2.05, "B-"),
    (2.40, "B"),
    (2.75, "B+"),
    (3.10, "A-"),
    (3.45, "A"),
    (3.80, "A+"),
)


def grade_for(market, league, edge):
    """Return the letter grade, 'review' above the guardrail, or '' below cutoff."""
    cutoff = GRADE_CUTOFFS.get(league, {}).get(market)
    try:
        value = float(edge)
    except (TypeError, ValueError):
        return ""
    if not cutoff or not (float("-inf") < value < float("inf")):
        return ""
    if needs_review({"market": market, "edge": value}):
        return "review"
    ratio = value / cutoff
    grade = ""
    for minimum, letter in GRADE_BUCKETS:
        if ratio + 1e-9 >= minimum:
            grade = letter
        else:
            break
    return grade
