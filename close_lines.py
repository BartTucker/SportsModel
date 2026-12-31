"""Closing-line capture and CLV for logged picks.

Uses only the free SharpAPI /api/v1/odds snapshot that each board update already
downloads (DraftKings + FanDuel, pregame). No closing-line endpoint is used:
SharpAPI's /odds/closing needs Pro+ and /historical/odds/closing is Enterprise.

Each run, for every logged pick in this league whose game has not started:
  * fill event_id / event_start_time if the odds rows identify the game, and
  * save the current main line and odds at the SAME book the pick was logged at
    into snap_line / snap_odds / snap_captured_at. If that book has no main line,
    use another free-tier book. snap_book / close_book record the source book.
Once event_start_time has passed, the last pregame snapshot is frozen into
close_line / close_odds / close_captured_at and clv is computed in points
(positive = we beat the close):
  spreads: line taken - closing line (for the side picked)
  totals:  Over  -> closing total - total taken
           Under -> total taken - closing total
  moneylines: (closing no-vig implied probability - taken no-vig implied
           probability) x 100, in percentage points.
    Moneyline rows store the American odds taken in line and odds. The other
    side's odds at the same book when logged are saved in ml_opp_odds, and the
    taken price is de-vigged against them. If ml_opp_odds is missing, the raw
    implied probability of the taken price is used.
    Snapshots store the picked team's current ML odds in snap_line and the
    other side's ML odds at the same book in snap_odds; these freeze into
    close_line / close_odds at the start time. The closing price is de-vigged
    against close_odds, or used raw if the other side was not captured.

Because the workflow runs every 10 minutes and free-tier data is delayed about
60 seconds, the frozen close can be up to roughly 10 minutes before tip.

TODO: home_score, away_score and result are left blank. SharpAPI's free-tier
/events?status=final lists finished games but carries no scores, and scores are
only on /gamestate, which needs a paid add-on.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from picks_log import read_rows, write_rows, side_of, PICKS_FILE, implied_prob, novig_prob

MARKET_TYPES = {"Spread": "point_spread", "Total": "total_points", "Moneyline": "moneyline"}
MARKET_TYPE_ALIASES = {
    "Spread": ("point_spread", "puck_line"),
    "Total": ("total_points", "total_goals"),
    "Moneyline": ("moneyline",),
}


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


def _norm(s):
    return " ".join(str(s or "").strip().lower().split())


def _spread_side(r, pick, side):
    """Whether this spread row is for the picked team, regardless of the line."""
    parts = (pick.get("game") or "").split(" @ ")
    teams = [_norm(p) for p in parts] if len(parts) == 2 else []
    wanted = _norm(side)
    target = None
    if len(teams) == 2:
        if wanted == teams[0]:
            target = "away"
        elif wanted == teams[1]:
            target = "home"

    # SharpAPI's stable home/away side does not depend on the book's team label.
    st = _norm(r.get("selection_type"))
    if target and st in ("home", "away"):
        return st == target

    sel = str(r.get("selection") or "").strip()
    if sel == side or (side and side.lower() in sel.lower()):
        # Preserve existing matching for rows without selection_type.
        return True
    if pick.get("odds_id") and r.get("id") is not None and str(r.get("id")) == str(pick.get("odds_id")):
        return True

    # Books may use only the nickname ("Ravens") or city ("Baltimore"),
    # with or without the spread appended to the selection.
    def aliases(team):
        names = {team}
        words = team.split()
        if pick.get("league") in ("nfl", "nba", "nhl") and len(words) > 1:
            names.add(words[-1])
            names.add(" ".join(words[:-1]))
        return names

    base = re.sub(r"\s+[+-]?\d+(?:\.\d+)?$", "", _norm(sel)).strip()
    matches = [t for t in teams if base and base in aliases(t)]
    return len(matches) == 1 and matches[0] == wanted


_CLOSING_NOW = None

def _is_live_flag(value):
    return value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in ("true", "1", "yes"))


def _pregame_odds_row(r, now):
    """True only for odds that are not live and whose event has not started."""
    if _is_live_flag(r.get("is_live")):
        return False
    start = _parse_time(r.get("event_start_time"))
    if start is not None and now is not None and start <= now:
        return False
    return True


def _unusable_ml_price(value):
    """Placeholder or off-board American prices such as -10000 are not a close."""
    n = _num(value)
    return n is not None and abs(n) >= 5000

def _find_price(rows, pick):
    """Current main line/odds for this pick's side, preferring the pick's book."""
    mts = MARKET_TYPE_ALIASES.get(pick.get("market"), ())
    side = side_of(pick.get("market", ""), pick.get("pick", ""))
    book = (pick.get("book") or "").lower()
    best = None
    fallback = None
    for r in _game_rows(rows, pick.get("game", "")):
        if not r.get("is_main_line") or not _pregame_odds_row(r, _CLOSING_NOW):
            continue
        if r.get("market_type") not in mts or r.get("line") is None:
            continue
        rbook = (r.get("sportsbook") or "").lower()
        is_same = rbook == book
        # Fallbacks use only the sportsbooks included in the free tier.
        if not is_same and rbook not in ("draftkings", "fanduel"):
            continue
        sel = (r.get("selection") or "").strip()
        if pick.get("market") == "Total":
            if sel.lower() != side.lower():
                st = _norm(r.get("selection_type"))
                if st not in ("over", "under") or st != side.lower():
                    continue
        elif not _spread_side(r, pick, side):
            continue
        if is_same:
            best = r
        elif fallback is None or (fallback.get("sportsbook") or "").lower() == rbook:
            fallback = r
    return best if best is not None else fallback


def _fetch_event_odds(event_id, market, league=None):
    """Get one event's pregame odds when the capped league download missed them."""
    key = os.environ.get("SHARPAPI_KEY", "")
    if not key or not event_id or market not in MARKET_TYPES:
        return []
    query = urllib.parse.urlencode({
        "sportsbook": "draftkings,fanduel",
        "market": ("puck_line" if league == "nhl" and market == "Spread" else "total_goals" if league == "nhl" and market == "Total" else MARKET_TYPES[market]),
        "is_live": "false",
    })
    url = ("https://api.sharpapi.io/api/v1/events/"
           + urllib.parse.quote(str(event_id), safe="") + "/odds?" + query)
    req = urllib.request.Request(url, headers={"X-API-Key": key})
    for attempt in range(2):
        time.sleep(6)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.load(resp)
            rows = [
                r for r in data.get("data", [])
                if str(r.get("event_id") or "") == str(event_id)
                and (r.get("sportsbook") or "").lower() in ("draftkings", "fanduel")
                and _pregame_odds_row(r, _CLOSING_NOW)
            ]
            print(f"Fetched {len(rows)} event odds rows for closing-line snapshot | {event_id} | {market}")
            return rows
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 429 and attempt == 0:
                print("Rate limited, waiting 20s...")
                time.sleep(20)
                continue
            print(f"Could not fetch event odds for closing-line snapshot | {event_id} | {market}: {type(e).__name__}")
            return []
    return []


def _ml_rows(rows, pick):
    game = [r for r in _game_rows(rows, pick.get("game", ""))
            if r.get("market_type") == "moneyline" and _pregame_odds_row(r, _CLOSING_NOW)
            and r.get("is_main_line")
            and (r.get("sportsbook") or "").lower() in ("draftkings", "fanduel")
            and implied_prob(r.get("odds_american")) is not None]
    return game


def _find_ml_price(rows, pick):
    """(picked side row, other side row or None) for a Moneyline pick.

    Prefers the book the pick was logged at; otherwise the other free-tier book.
    Both sides always come from the same book so the close can be de-vigged.
    """
    side = side_of("Moneyline", pick.get("pick", ""))
    book = (pick.get("book") or "").lower()
    game = _ml_rows(rows, pick)
    books = [book] + [b for b in ("draftkings", "fanduel") if b != book]
    for b in books:
        at_book = [r for r in game if (r.get("sportsbook") or "").lower() == b]
        mine = [r for r in at_book if _spread_side(r, pick, side)]
        if not mine:
            continue
        picked = max(mine, key=lambda r: float(r["odds_american"]))
        others = [r for r in at_book if r is not picked and not _spread_side(r, pick, side)]
        return picked, (others[0] if others else None)
    return None


def _fallback_total(rows, pick):
    """NBA total closest to even odds when no pregame main total is marked."""
    if pick.get("league") != "nba" or pick.get("market") != "Total":
        return None
    game = [r for r in _game_rows(rows, pick.get("game", ""))
            if r.get("market_type") == "total_points" and _pregame_odds_row(r, _CLOSING_NOW)]
    if any(r.get("is_main_line") for r in game):
        return None
    side = side_of("Total", pick.get("pick", "")).lower()
    book = (pick.get("book") or "").lower()
    choices = []
    for r in game:
        rbook = (r.get("sportsbook") or "").lower()
        if rbook not in ("draftkings", "fanduel"):
            continue
        sel = _norm(r.get("selection"))
        if sel != side and _norm(r.get("selection_type")) != side:
            continue
        line = _num(r.get("line"))
        odds = _num(r.get("odds_american"))
        if line is None or odds is None or not (float("-inf") < line < float("inf")):
            continue
        if not (float("-inf") < odds < float("inf")) or odds == 0:
            continue
        prob = 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)
        choices.append(((rbook != book, abs(prob - 0.5), line, rbook), r))
    return min(choices, key=lambda x: x[0])[1] if choices else None


def compute_clv(pick):
    taken = _num(pick.get("line"))
    close = _num(pick.get("close_line"))
    if taken is None or close is None:
        return ""
    if pick.get("market") == "Moneyline":
        taken_p = novig_prob(taken, pick.get("ml_opp_odds"))
        if taken_p is None:
            taken_p = implied_prob(taken)
        close_p = novig_prob(close, pick.get("close_odds"))
        if close_p is None:
            close_p = implied_prob(close)
        if taken_p is None or close_p is None:
            return ""
        return f"{(close_p - taken_p) * 100:+.2f}"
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
    global _CLOSING_NOW
    _CLOSING_NOW = now
    picks = read_rows()
    changed = False
    event_cache = {}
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
            snap_at = _parse_time(p.get("snap_captured_at"))
            snap_before_start = snap_at is None or snap_at < start
            bad_ml = p.get("market") == "Moneyline" and (
                _unusable_ml_price(p.get("snap_line")) or _unusable_ml_price(p.get("snap_odds"))
            )
            if p.get("snap_line") not in (None, "") and snap_before_start and not bad_ml:
                p["close_line"] = p["snap_line"]
                p["close_odds"] = p.get("snap_odds", "")
                p["close_captured_at"] = p.get("snap_captured_at", "")
                p["close_book"] = p.get("snap_book") or p.get("book", "")
                p["clv"] = compute_clv(p)
                changed = True
            elif bad_ml:
                print(f"Skipped unusable tennis/moneyline close {league} | {p.get('game')} | {p.get('pick')} | snap {p.get('snap_line')} / {p.get('snap_odds')}")
            continue

        if p.get("market") == "Moneyline":
            found = _find_ml_price(rows, p)
            if found is None and league in ("cfb", "nba") and p.get("event_id"):
                cache_key = (str(p["event_id"]), "Moneyline")
                if cache_key not in event_cache:
                    event_cache[cache_key] = _fetch_event_odds(p["event_id"], "Moneyline")
                if event_cache[cache_key]:
                    found = _find_ml_price(list(rows) + event_cache[cache_key], p)
            if found is None:
                print(f"No snapshot {league} | {p.get('game')} | {p.get('pick')} | book={p.get('book')} | moneyline")
                continue
            picked, other = found
            if _unusable_ml_price(picked.get("odds_american")) or (other is not None and _unusable_ml_price(other.get("odds_american"))):
                print(f"Skipped unusable moneyline snapshot {league} | {p.get('game')} | {p.get('pick')}")
                continue
            p["snap_line"] = _fmt(picked["odds_american"])
            p["snap_odds"] = "" if other is None else _fmt(other["odds_american"])
            p["snap_captured_at"] = _stamp(now)
            p["snap_book"] = (picked.get("sportsbook") or "").lower()
            changed = True
            continue

        pick_rows = rows
        price = _find_price(pick_rows, p)
        # League downloads are capped; look up missing CFB/NBA picks by event.
        if price is None and league in ("cfb", "nba") and p.get("event_id") and p.get("market") in MARKET_TYPES:
            cache_key = (str(p["event_id"]), p["market"])
            if cache_key not in event_cache:
                event_cache[cache_key] = _fetch_event_odds(p["event_id"], p["market"])
            extra = event_cache[cache_key]
            if extra:
                pick_rows = list(rows) + extra
                game_rows = _game_rows(pick_rows, p.get("game", ""))
                price = _find_price(pick_rows, p)

        if price is None:
            price = _fallback_total(pick_rows, p)
        if price is None:
            candidates = [
                {k: r.get(k) for k in ("sportsbook", "selection", "selection_type", "line", "is_main_line", "is_live")}
                for r in game_rows if r.get("market_type") == MARKET_TYPES.get(p.get("market")) and r.get("is_main_line")
            ]
            print(f"No snapshot {league} | {p.get('game')} | {p.get('pick')} | "
                  f"book={p.get('book')} | main-line candidates={candidates}")
            continue
        p["snap_line"] = _fmt(price["line"])
        p["snap_odds"] = "" if price.get("odds_american") is None else str(price["odds_american"])
        p["snap_captured_at"] = _stamp(now)
        p["snap_book"] = (price.get("sportsbook") or "").lower()
        changed = True
        if p.get("market") == "Spread" or p["snap_book"] != (p.get("book") or "").lower():
            print(f"Snapshot {league} | {p.get('game')} | {p.get('pick')} | "
                  f"selection={price.get('selection')!r} selection_type={price.get('selection_type')!r} | "
                  f"book={p['snap_book']} line={p['snap_line']} odds={p['snap_odds']}")

    # TODO: fill home_score, away_score, result once a free score source is wired in.
    if changed:
        write_rows(picks)
        print(f"Updated closing-line snapshots for {league}")


if __name__ == "__main__":
    print("close_lines.update_closing is called from the board update scripts")
    if not os.environ.get("SHARPAPI_KEY"):
        pass
