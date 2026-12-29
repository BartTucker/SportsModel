"""Closing-line capture and CLV for logged picks.

Uses only the free SharpAPI /api/v1/odds snapshot that each board update already
downloads (DraftKings + FanDuel, pregame). No closing-line endpoint is used:
SharpAPI's /odds/closing needs Pro+ and /historical/odds/closing is Enterprise.

Each run, for every logged pick in this league whose game has not started:
  * fill event_id / event_start_time if the odds rows identify the game, and
  * save the current main line and odds at the SAME book the pick was logged at
    into snap_line / snap_odds / snap_captured_at.
Once event_start_time has passed, the last pregame snapshot is frozen into
close_line / close_odds / close_captured_at and clv is computed in points
(positive = we beat the close):
  spreads: line taken - closing line (for the side picked)
  totals:  Over  -> closing total - total taken
           Under -> total taken - closing total

Because the workflow runs every 10 minutes and free-tier data is delayed about
60 seconds, the frozen close can be up to roughly 10 minutes before tip.

TODO: home_score, away_score and result are left blank. SharpAPI's free-tier
/events?status=final lists finished games but carries no scores, and scores are
only on /gamestate, which needs a paid add-on.
"""
import os
from datetime import datetime, timezone

from picks_log import read_rows, write_rows, side_of, PICKS_FILE

MARKET_TYPES = {"Spread": "point_spread", "Total": "total_points"}


def _parse_time(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _now():
    return datetime.now(timezone.utc)


def _stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _fmt(v):
    return f"{float(v):g}"


def _game_rows(rows, game):
    parts = game.split(" @ ")
    if len(parts) != 2:
        return []
    away, home = parts[0].strip(), parts[1].strip()
    return [r for r in rows if (r.get("away_team") or "").strip() == away
            and (r.get("home_team") or "").strip() == home]


def _find_price(rows, pick):
    """Current main line/odds for this pick's market and side at the pick's book."""
    mt = MARKET_TYPES.get(pick.get("market"))
    side = side_of(pick.get("market", ""), pick.get("pick", ""))
    book = (pick.get("book") or "").lower()
    best = None
    for r in _game_rows(rows, pick.get("game", "")):
        if not r.get("is_main_line") or r.get("is_live"):
            continue
        if r.get("market_type") != mt or r.get("line") is None:
            continue
        if (r.get("sportsbook") or "").lower() != book:
            continue
        sel = (r.get("selection") or "").strip()
        if pick.get("market") == "Total":
            if sel.lower() != side.lower():
                continue
        elif sel != side and side.lower() not in sel.lower():
            continue
        best = r
    return best


def compute_clv(pick):
    taken = _num(pick.get("line"))
    close = _num(pick.get("close_line"))
    if taken is None or close is None:
        return ""
    side = side_of(pick.get("market", ""), pick.get("pick", ""))
    if pick.get("market") == "Total" and side.lower() == "over":
        clv = close - taken
    else:
        clv = taken - close
    return f"{clv:+g}"


def update_closing(league, rows, now=None):
    if not PICKS_FILE.exists():
        return
    now = now or _now()
    picks = read_rows()
    changed = False
    for p in picks:
        if p.get("league") != league or p.get("close_line"):
            continue
        game_rows = _game_rows(rows, p.get("game", ""))
        if not p.get("event_id"):
            ids = {r.get("event_id") for r in game_rows if r.get("event_id")}
            if len(ids) == 1:
                p["event_id"] = ids.pop()
                changed = True
        if not p.get("event_start_time"):
            starts = {r.get("event_start_time") for r in game_rows if r.get("event_start_time")}
            if len(starts) == 1:
                p["event_start_time"] = starts.pop()
                changed = True

        start = _parse_time(p.get("event_start_time"))
        if start is not None and now >= start:
            if p.get("snap_line") not in (None, ""):
                p["close_line"] = p["snap_line"]
                p["close_odds"] = p.get("snap_odds", "")
                p["close_captured_at"] = p.get("snap_captured_at", "")
                p["clv"] = compute_clv(p)
                changed = True
            continue

        price = _find_price(rows, p)
        if price is None:
            continue
        p["snap_line"] = _fmt(price["line"])
        p["snap_odds"] = "" if price.get("odds_american") is None else str(price["odds_american"])
        p["snap_captured_at"] = _stamp(now)
        changed = True

    # TODO: fill home_score, away_score, result once a free score source is wired in.
    if changed:
        write_rows(picks)
        print(f"Updated closing-line snapshots for {league}")


if __name__ == "__main__":
    print("close_lines.update_closing is called from the board update scripts")
    if not os.environ.get("SHARPAPI_KEY"):
        pass
