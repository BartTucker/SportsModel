import csv
from datetime import datetime, timezone
from pathlib import Path

PICKS_FILE = Path("picks/picks.csv")
HEADERS = [
    "pick_id", "model_version", "league", "game", "market", "pick",
    "line", "odds", "book", "edge", "note", "timestamp_utc", "odds_id"
]

def save_picks(league, model_version, recs):
    PICKS_FILE.parent.mkdir(exist_ok=True)
    existing = set()
    if PICKS_FILE.exists():
        with PICKS_FILE.open() as f:
            reader = csv.DictReader(f)
            for row in reader:
                existing.add(row.get("pick_id", ""))

    new_rows = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in recs:
        pid = f"{league}|{r['game']}|{r['market']}|{r['pick']}"
        if pid in existing:
            continue
        new_rows.append({
            "pick_id": pid,
            "model_version": model_version,
            "league": league,
            "game": r["game"],
            "market": r["market"],
            "pick": r["pick"],
            "line": r.get("edge", ""),
            "odds": r.get("odds", ""),
            "book": r.get("book", ""),
            "edge": r.get("edge", ""),
            "note": r.get("note", ""),
            "timestamp_utc": now,
            "odds_id": r.get("id", ""),
        })

    if not new_rows:
        print(f"No new {league} picks to log")
        return

    write_header = not PICKS_FILE.exists()
    with PICKS_FILE.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS)
        if write_header:
            writer.writeheader()
        writer.writerows(new_rows)
    print(f"Logged {len(new_rows)} new {league} picks")
