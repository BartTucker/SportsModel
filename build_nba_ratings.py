#!/usr/bin/env python3
"""Build opponent-adjusted NBA team ratings from ESPN's free public data.

Sources (no API key):
  - ESPN NBA team list and scoreboards for every day of the current regular season
  - ESPN game summaries (box scores) for completed games

Uses the same method as build_cbb_ratings.py:
  - offense / defense = points per 100 possessions, pace = possessions per game
  - possessions = FGA - OREB + total turnovers + 0.475 * FTA (average of both teams)
  - only completed regular-season games (season type 2) between NBA teams
  - iterative opponent adjustment, with the 2.8-point home edge removed
  - light regression toward the league average (REGRESS_GAMES pseudo-games)
  - offense and defense stored on the scale the unchanged projection formula
    expects: league average + 2 x (additive rating - league average)

A daily calibration guard compares ESPN market spreads for today and tomorrow
with the model spreads and keeps the previous ratings if the slope is below 0.8.

Writes nba/ratings.json. Team keys are the nicknames used by update_nba.py
("Celtics", "Sixers", ...).
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import build_cbb_ratings as cbb

OUT_FILE = Path("nba/ratings.json")
SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
MIN_GAMES = 5
REGRESS_GAMES = 3.0
HOME_EDGE = 2.8
MIN_SLOPE = 0.8
MIN_SLOPE_GAMES = 6
REGULAR_SEASON = 2


def team_key(team):
    name = team.get("name") or team.get("displayName")
    return "Sixers" if name == "76ers" else name


def season_start(today):
    # NBA regular season starts in late October; collect from Oct 1 and keep type 2.
    year = today.year if today.month >= 8 else today.year - 1
    return datetime(year, 10, 1, tzinfo=timezone.utc).date()


def collect_games(start, end):
    from concurrent.futures import ThreadPoolExecutor
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)

    def day_events(day):
        return cbb.fetch_json(f"{SITE}/scoreboard?dates={day}&limit=200").get("events") or []

    with ThreadPoolExecutor(8) as ex:
        boards = list(ex.map(day_events, days))
    events = {}
    for evs in boards:
        for e in evs:
            if (e.get("season") or {}).get("type") == REGULAR_SEASON:
                events[e["id"]] = e
    done = [e for e in events.values() if ((e.get("status") or {}).get("type") or {}).get("completed")]

    def summary(e):
        try:
            data = cbb.fetch_json(f"{SITE}/summary?event={e['id']}")
        except Exception:
            return e["id"], None
        teams = []
        for t in (data.get("boxscore") or {}).get("teams") or []:
            teams.append({"id": str((t.get("team") or {}).get("id")),
                          "stats": {s.get("name"): s.get("displayValue") for s in t.get("statistics") or []}})
        return e["id"], {"teams": teams}

    with ThreadPoolExecutor(12) as ex:
        boxes = dict(ex.map(summary, done))
    return events, done, boxes


def projected_home_margin(h, a, neutral, off, de, pace):
    """Home margin from the unchanged NBA formula, home edge 2.8 unless neutral."""
    poss = (pace[h] + pace[a]) / 2
    hp = poss * ((off[h] + de[a]) / 2) / 100
    ap = poss * ((off[a] + de[h]) / 2) / 100
    return hp - ap + (0.0 if neutral else HOME_EDGE)


def market_pairs(days, off, de, pace, gp, ids):
    pairs = []
    seen = set()
    for day in days:
        data = cbb.fetch_json(f"{SITE}/scoreboard?dates={day}&limit=200")
        for e in data.get("events") or []:
            if e["id"] in seen or (e.get("season") or {}).get("type") != REGULAR_SEASON:
                continue
            seen.add(e["id"])
            comp = (e.get("competitions") or [{}])[0]
            odds = comp.get("odds") or []
            if not odds or odds[0].get("spread") is None:
                continue
            sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            if "home" not in sides or "away" not in sides:
                continue
            h = str(sides["home"]["team"]["id"])
            a = str(sides["away"]["team"]["id"])
            if h not in ids or a not in ids or gp.get(h, 0) < MIN_GAMES or gp.get(a, 0) < MIN_GAMES:
                continue
            try:
                market_home = -float(odds[0]["spread"])
            except (TypeError, ValueError):
                continue
            pairs.append((projected_home_margin(h, a, bool(comp.get("neutralSite")), off, de, pace), market_home))
    return pairs


def main():
    now = datetime.now(timezone.utc)
    teams_data = cbb.fetch_json(f"{SITE}/teams?limit=50")
    teams = {str(t["team"]["id"]): t["team"] for t in teams_data["sports"][0]["leagues"][0]["teams"]}
    if len(teams) != 30:
        raise SystemExit(f"ESPN NBA team list looks wrong ({len(teams)} teams); keeping previous ratings")
    events, done, boxes = collect_games(season_start(now.date()), now.date())
    rows, skipped = cbb.game_rows(done, boxes, set(teams))
    if len(rows) < 30:
        raise SystemExit(f"Only {len(rows)} usable regular-season games; keeping previous ratings")
    cbb.REGRESS_GAMES = REGRESS_GAMES
    cbb.HOME_EDGE = HOME_EDGE
    off, de, pace, gp, lg_eff, lg_pace = cbb.compute_ratings(rows, set(teams))

    slope = None
    pairs = []
    try:
        days = [now.strftime("%Y%m%d"), (now + timedelta(days=1)).strftime("%Y%m%d")]
        pairs = market_pairs(days, off, de, pace, gp, set(teams))
        slope = cbb.spread_slope(pairs)
        if slope is not None:
            print(f"Calibration: market spread vs model spread slope {slope:.3f} over {len(pairs)} games")
    except Exception as e:
        print(f"Calibration check skipped: {e}")
    if slope is not None and len(pairs) >= MIN_SLOPE_GAMES and slope < MIN_SLOPE:
        raise SystemExit(f"Spread slope {slope:.3f} is below {MIN_SLOPE}; keeping previous ratings")

    out_teams = {}
    for t in teams:
        if gp[t] < MIN_GAMES:
            continue
        out_teams[team_key(teams[t])] = {
            "id": t, "off": round(off[t], 1), "def": round(de[t], 1), "pace": round(pace[t], 1),
            "games": gp[t], "name": teams[t].get("displayName"),
        }
    if len(out_teams) != 30:
        raise SystemExit(f"Only {len(out_teams)} teams rated; keeping previous ratings")
    payload = {
        "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": now.year + 1 if now.month >= 8 else now.year,
        "source": "ESPN public NBA scoreboards and game box scores, regular season only",
        "games_used": len(rows),
        "games_skipped": skipped,
        "min_games": MIN_GAMES,
        "regress_games": REGRESS_GAMES,
        "formula_scale": cbb.FORMULA_SCALE,
        "spread_slope": None if slope is None else round(slope, 3),
        "spread_slope_games": len(pairs),
        "league_eff": round(lg_eff, 2),
        "league_pace": round(lg_pace, 2),
        "teams": dict(sorted(out_teams.items())),
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT_FILE)
    print(f"Wrote {OUT_FILE}: {len(out_teams)} teams rated from {len(rows)} regular-season games "
          f"(league eff {lg_eff:.2f}, pace {lg_pace:.2f})")
    for i, k in enumerate(sorted(out_teams, key=lambda k: -(out_teams[k]["off"] - out_teams[k]["def"])), 1):
        r = out_teams[k]
        print(f"  {i:2d}. {k:14s} off {r['off']:6.1f} def {r['def']:6.1f} pace {r['pace']:5.1f} gp {r['games']}")


if __name__ == "__main__":
    sys.exit(main())
