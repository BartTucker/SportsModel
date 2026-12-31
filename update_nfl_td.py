#!/usr/bin/env python3
"""NFL anytime touchdown scorer board (nfl-td-v0).

Data (free sources only):
  - SharpAPI free tier: DraftKings + FanDuel "anytime_touchdown_scorer" rows
    (Yes-only prices; the books list no "No" side). Same key handling as
    update_nfl.py: SHARPAPI_KEY from the environment, never printed.
  - ESPN public APIs: scoreboard (DraftKings spread and total for implied team
    points), game summaries (box scores and play-by-play for player usage,
    touchdowns and red-zone usage), team rosters (positions) and injuries.

Model:
  team implied points = total/2 +/- spread/2 (from the home spread)
  team expected offensive TDs = implied points x OFF_TD_PER_POINT
    (OFF_TD_PER_POINT = 0.1061 = 1,163 rushing+receiving TDs / 10,962 points,
    2026 regular season weeks 1-17 on ESPN; defensive/special-teams TDs are
    already excluded because only rushing and receiving TDs are counted)
  player share = TD share blended with opportunity share (carries + targets,
    plus red-zone/goal-line touches), recency-weighted (half-life 5 team games),
    regressed toward a position prior, renormalized after removing players
    ESPN lists Out / Doubtful / Injured Reserve / suspended.
  P(anytime TD) = 1 - exp(-team expected offensive TDs x player share)

Edge = model probability - estimated no-vig market probability, in percentage
points. Only Yes prices exist, so no-vig is estimated as implied / (1 + HOLD),
HOLD = 0.20. Logged at >= 4 pp; held for review above 15 pp; at most
MAX_PLAYS_PER_GAME plays per game (top edge).

SharpAPI budget: the TD download (about 5 pages of 200) runs at most once every
FETCH_INTERVAL_MIN minutes, after waiting for the next clock minute, and pages
are PAGE_PAUSE seconds apart. Between refreshes nfl-td/odds_cache.json is reused.
"""
import json
import math
import os
import re
import statistics
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from picks_log import grade_for, implied_prob, read_rows, write_rows, save_picks

ET = ZoneInfo("America/New_York")
LEAGUE = "nfl-td"
MODEL_VERSION = "nfl-td-v0"
MARKET = "Anytime TD"
MARKET_TYPE = "anytime_touchdown_scorer"
SEASON = 2026

EDGE_CUTOFF = 4.0      # percentage points
REVIEW_LIMIT = 15.0    # percentage points
MAX_PLAYS_PER_GAME = 3
MIN_GAMES = 4
HALF_LIFE = 5.0        # team games
OFF_TD_PER_POINT = 0.1061
HOLD = 0.20            # assumed one-sided hold on Yes-only anytime TD prices
TD_SHARE_WEIGHT = 0.5
RZ_WEIGHT = 1.0        # extra weight per red-zone carry/target in opportunity
GL_WEIGHT = 1.0        # extra weight per inside-5 carry/target in opportunity
PRIOR_GAMES = 4.0      # pseudo team games of the position prior
POSITION_PRIOR = {"RB": 0.16, "FB": 0.04, "WR": 0.09, "TE": 0.07, "QB": 0.06}
OTHER_PRIOR = 0.01
WINDOW_HOURS = 24 * 8

FETCH_INTERVAL_MIN = 45
MAX_PAGES = 8
PAGE_PAUSE = 6

OUT_DIR = Path("nfl-td")
BOARD = OUT_DIR / "board.html"
ODDS_CACHE = OUT_DIR / "odds_cache.json"
STATS_CACHE = OUT_DIR / "stats_cache.json"
KEEP_FIELDS = ("id", "sportsbook", "event_id", "event_start_time", "away_team", "home_team",
               "market_type", "player_name", "selection", "selection_type", "odds_american",
               "is_main_line", "is_live", "deep_link")


def now_utc():
    return datetime.now(timezone.utc)


def parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def stamp(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def norm_name(name):
    t = unicodedata.normalize("NFKD", str(name or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = t.replace(".", "").replace("'", "").replace("\u2019", "").replace("-", " ")
    parts = [p for p in t.split() if p not in ("jr", "sr", "ii", "iii", "iv", "v")]
    return " ".join(parts)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def espn_json(url, timeout=20):
    last = None
    urls = [url]
    if "site.api.espn.com" in url:
        urls.append(url.replace("site.api.espn.com", "site.web.api.espn.com"))
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except Exception as e:
            last = e
    raise RuntimeError(f"ESPN request failed: {type(last).__name__}")


# ---------------------------------------------------------------- SharpAPI
def fetch_td_odds(api_key):
    base = ("https://api.sharpapi.io/api/v1/odds?league=nfl&market=" + MARKET_TYPE +
            "&sportsbook=draftkings,fanduel&is_live=false&limit=200")
    rows, cursor, requests_made, complete = [], None, 0, False
    for page in range(MAX_PAGES):
        url = base + (f"&cursor={urllib.parse.quote(str(cursor), safe='')}" if cursor else "")
        req = urllib.request.Request(url, headers={"X-API-Key": api_key})
        data = None
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.load(resp)
                requests_made += 1
                break
            except urllib.error.HTTPError as e:
                requests_made += 1
                print(f"SharpAPI TD odds HTTP {e.code} on page {page + 1} (attempt {attempt + 1})")
                if e.code == 429 and attempt == 0:
                    time.sleep(20)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                print(f"SharpAPI TD odds request failed: {type(e).__name__}")
                break
        if data is None:
            break
        batch = data.get("data") or []
        rows.extend(batch)
        pag = data.get("pagination") or {}
        if not pag.get("has_more") or not batch:
            complete = True
            break
        nxt = pag.get("next_cursor")
        if not nxt or nxt == cursor:
            print("Warning: SharpAPI TD odds pagination stopped without a new cursor")
            break
        cursor = nxt
        if page < MAX_PAGES - 1:
            time.sleep(PAGE_PAUSE)
    print(f"SharpAPI TD odds: {len(rows)} rows, {requests_made} request(s), complete={complete}")
    return rows, requests_made, complete


def wait_for_next_minute(now=None):
    now = now or now_utc()
    wait = 60 - now.second + 2
    print(f"Waiting {wait}s for the next clock minute before fetching TD odds")
    time.sleep(wait)


def get_td_rows(now):
    cache = load_json(ODDS_CACHE, {})
    fetched = parse_time(cache.get("fetched_at"))
    if fetched is not None and now - fetched < timedelta(minutes=FETCH_INTERVAL_MIN):
        print(f"TD odds: using cache from {cache.get('fetched_at')}")
        return cache.get("rows") or []
    key = os.environ.get("SHARPAPI_KEY", "")
    if not key:
        print("TD odds: SHARPAPI_KEY missing; using cache")
        return cache.get("rows") or []
    wait_for_next_minute()
    rows, _, complete = fetch_td_odds(key)
    if not rows or not complete:
        print("TD odds: download failed or incomplete; keeping previous cache")
        return cache.get("rows") or []
    slim = [{k: r.get(k) for k in KEEP_FIELDS} for r in rows if r.get("market_type") == MARKET_TYPE]
    save_json(ODDS_CACHE, {"fetched_at": stamp(now_utc()), "rows": slim})
    return slim


# ---------------------------------------------------------------- ESPN season stats
RUSH_TYPES = {"Rush", "Rushing Touchdown"}
TARGET_TYPES = {"Pass Reception", "Passing Touchdown", "Pass Incompletion"}
_INITIAL_LAST = re.compile(r"(?<![A-Za-z.'\-])([A-Z])\.\s?((?:[A-Z][a-z]{0,3}\.\s?)?[A-Z][A-Za-z'\-]+(?:\s(?:Jr\.|Sr\.|II|III|IV))?)")


def play_player_keys(play):
    """Abbreviated 'F.Last' names in a play, as (initial, normalized last name)."""
    text = str(play.get("text") or "")
    out = []
    for m in _INITIAL_LAST.finditer(text):
        last = norm_name(m.group(2)).split()
        if last:
            out.append((m.group(1).lower(), last[-1]))
    return out


def short_key(display_name):
    parts = norm_name(display_name).split()
    if len(parts) < 2:
        return None
    # Last token only: play text writes "A.St. Brown" for "Amon-Ra St. Brown".
    return (parts[0][0], parts[-1])


def parse_game(summary):
    """Per-team player lines for one finished game.

    Returns {team_id: {"name":..., "players": {pid: {...}}}}.
    """
    teams = {}
    names = {}  # team_id -> {(initial, last): [pid]}
    ids_by_team = {}
    for t in (summary.get("boxscore") or {}).get("players") or []:
        team = t.get("team") or {}
        tid = str(team.get("id"))
        info = teams.setdefault(tid, {"name": team.get("displayName") or "", "players": {}})
        ids_by_team[tid] = info
        for st in t.get("statistics") or []:
            labels = st.get("labels") or st.get("names") or []
            cat = st.get("name")
            for a in st.get("athletes") or []:
                ath = a.get("athlete") or {}
                pid = str(ath.get("id"))
                stats = a.get("stats") or []
                p = info["players"].setdefault(pid, {
                    "name": ath.get("displayName") or "", "car": 0, "tgt": 0, "rec": 0,
                    "rush_td": 0, "rec_td": 0, "ret_td": 0, "rz": 0, "gl": 0, "offense": False})
                k = short_key(ath.get("displayName"))
                if k:
                    names.setdefault(tid, {}).setdefault(k, set()).add(pid)

                def val(label):
                    if label in labels and labels.index(label) < len(stats):
                        return num(stats[labels.index(label)]) or 0
                    return 0
                if cat == "rushing":
                    p["car"] += int(val("CAR"))
                    p["rush_td"] += int(val("TD"))
                    p["offense"] = True
                elif cat == "receiving":
                    p["tgt"] += int(val("TGTS"))
                    p["rec"] += int(val("REC"))
                    p["rec_td"] += int(val("TD"))
                    p["offense"] = True
                elif cat in ("kickReturns", "puntReturns"):
                    p["ret_td"] += int(val("TD"))
    # Red-zone usage from play-by-play (start within 20 yards of the end zone).
    for dr in (summary.get("drives") or {}).get("previous") or []:
        for play in dr.get("plays") or []:
            ptype = (play.get("type") or {}).get("text")
            start = play.get("start") or {}
            yte = num(start.get("yardsToEndzone"))
            tid = str((start.get("team") or {}).get("id") or "")
            if yte is None or yte > 20 or tid not in teams:
                continue
            text = str(play.get("text") or "")
            if ptype in RUSH_TYPES:
                if "kneel" in text.lower():
                    continue
                keys = play_player_keys(play)[:1]
                field = "rz"
            elif ptype in TARGET_TYPES:
                keys = play_player_keys(play)
                # the receiver is the name after " to "
                m = re.search(r"\bto\s+([A-Z])\.\s?((?:[A-Z][a-z]{0,3}\.\s?)?[A-Z][A-Za-z'\-]+(?:\s(?:Jr\.|Sr\.|II|III|IV))?)", text)
                last = norm_name(m.group(2)).split() if m else []
                keys = [(m.group(1).lower(), last[-1])] if last else []
                field = "rz"
            else:
                continue
            for k in keys:
                pids = names.get(tid, {}).get(k) or set()
                if len(pids) == 1:
                    p = teams[tid]["players"][next(iter(pids))]
                    p[field] += 1
                    if yte <= 5:
                        p["gl"] += 1
    return teams


def load_season_stats(now):
    """Team game logs for the season, cached; only new finished games are downloaded."""
    cache = load_json(STATS_CACHE, {})
    games = cache.get("games") or {}
    event_ids = []
    for week in range(1, 19):
        try:
            sb = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/"
                           f"scoreboard?dates={SEASON}&seasontype=2&week={week}")
        except Exception as e:
            print(f"Warning: NFL scoreboard week {week} unavailable: {e}")
            continue
        for e in sb.get("events") or []:
            st = ((e.get("status") or {}).get("type") or {})
            if st.get("name") == "STATUS_FINAL" or st.get("completed") is True:
                event_ids.append((str(e.get("id")), e.get("date") or ""))
        if not any(((e.get("status") or {}).get("type") or {}).get("completed") for e in sb.get("events") or []):
            break
    fetched = 0
    for eid, date in event_ids:
        if eid in games:
            continue
        try:
            summary = espn_json(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={eid}")
            games[eid] = {"date": date, "teams": parse_game(summary)}
            fetched += 1
        except Exception as ex:
            print(f"Warning: NFL summary {eid} unavailable: {ex}")
        time.sleep(0.1)
    if fetched or not STATS_CACHE.exists():
        save_json(STATS_CACHE, {"updated_at": stamp(now), "games": games})
    print(f"ESPN NFL stats: {len(event_ids)} final games, {fetched} newly downloaded")
    return games


def team_games(games):
    """team display name -> list of (date, team_id, players dict), oldest first."""
    out = defaultdict(list)
    for eid, g in games.items():
        for tid, info in (g.get("teams") or {}).items():
            out[info.get("name") or tid].append((g.get("date") or "", tid, info.get("players") or {}))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return out


def load_positions():
    """(team display name, normalized player) -> position.

    Also records roster injury designations (IR players are often missing from
    the injuries endpoint) in load_positions.roster_status.
    """
    pos = {}
    load_positions.roster_status = {}
    try:
        teams = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams")
        team_list = teams["sports"][0]["leagues"][0]["teams"]
    except Exception as e:
        print(f"Warning: NFL teams unavailable: {e}")
        return pos
    for t in team_list:
        team = t["team"]
        try:
            roster = espn_json(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{team['id']}/roster")
        except Exception as e:
            print(f"Warning: roster unavailable for {team.get('displayName')}: {e}")
            continue
        for grp in roster.get("athletes") or []:
            for a in grp.get("items") or []:
                pos[(team.get("displayName"), norm_name(a.get("displayName")))] = \
                    ((a.get("position") or {}).get("abbreviation") or "").upper()
                for inj in a.get("injuries") or []:
                    st = str(inj.get("status") or "")
                    if st:
                        load_positions.roster_status[(team.get("displayName"), norm_name(a.get("displayName")))] = st
        time.sleep(0.05)
    return pos


def load_injuries():
    """(team display name, normalized player) -> status."""
    out = {}
    try:
        data = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries")
    except Exception as e:
        print(f"Warning: ESPN NFL injuries unavailable ({e}); no injury exclusions")
        return out
    for t in data.get("injuries") or []:
        team = t.get("displayName") or ""
        for i in t.get("injuries") or []:
            ath = i.get("athlete") or {}
            name = ath.get("displayName")
            if name:
                out[(team, norm_name(name))] = str(i.get("status") or "")
    return out


def unavailable(status):
    s = str(status or "").strip().lower()
    return s in ("out", "doubtful", "injured reserve", "suspension", "suspended")


# ---------------------------------------------------------------- model
def implied_team_points(total, home_spread):
    """(away implied points, home implied points) from the total and home spread."""
    return (total + home_spread) / 2.0, (total - home_spread) / 2.0


def expected_tds(points):
    return max(0.0, points) * OFF_TD_PER_POINT


def anytime_prob(lam):
    return 1.0 - math.exp(-max(0.0, lam))


def novig_from_yes(odds, hold=HOLD):
    p = implied_prob(odds)
    if p is None:
        return None
    return min(0.99, p / (1.0 + hold))


def player_shares(tgames, team, positions, injuries):
    """Player anytime-TD shares for one team.

    tgames: list of (date, team_id, players) oldest first.
    Returns {pid: {...}} including unavailable players flagged, shares summing
    to 1 over available players.
    """
    n = len(tgames)
    if n == 0:
        return {}
    decay = 0.5 ** (1.0 / HALF_LIFE)
    agg = {}
    team_td_w = 0.0
    team_opp_w = 0.0
    for i, (_, _, players) in enumerate(tgames):
        w = decay ** (n - 1 - i)
        team_td_w += w * sum(p["rush_td"] + p["rec_td"] for p in players.values())
        team_opp_w += w * sum(p["car"] + p["tgt"] + RZ_WEIGHT * p.get("rz", 0) + GL_WEIGHT * p.get("gl", 0)
                              for p in players.values())
        for pid, p in players.items():
            a = agg.setdefault(pid, {"name": p["name"], "games": 0, "off_games": 0, "td": 0.0, "opp": 0.0,
                                     "td_raw": 0, "car": 0, "tgt": 0, "rz": 0, "gl": 0, "recent_td": 0,
                                     "ret_td": 0})
            a["name"] = p["name"] or a["name"]
            a["games"] += 1
            if p.get("offense"):
                a["off_games"] += 1
            a["td"] += w * (p["rush_td"] + p["rec_td"])
            a["opp"] += w * (p["car"] + p["tgt"] + RZ_WEIGHT * p.get("rz", 0) + GL_WEIGHT * p.get("gl", 0))
            a["td_raw"] += p["rush_td"] + p["rec_td"]
            a["ret_td"] += p.get("ret_td", 0)
            a["car"] += p["car"]
            a["tgt"] += p["tgt"]
            a["rz"] += p.get("rz", 0)
            a["gl"] += p.get("gl", 0)
            if i >= n - 5:
                a["recent_td"] += p["rush_td"] + p["rec_td"]
    out = {}
    for pid, a in agg.items():
        key = (team, norm_name(a["name"]))
        pos = positions.get(key, "")
        status = injuries.get(key, "")
        td_share = a["td"] / team_td_w if team_td_w > 0 else 0.0
        opp_share = a["opp"] / team_opp_w if team_opp_w > 0 else 0.0
        blend = TD_SHARE_WEIGHT * td_share + (1.0 - TD_SHARE_WEIGHT) * opp_share
        # Not on the team's current roster (traded/released): treat as unavailable.
        gone = bool(positions) and key not in positions
        out[pid] = dict(a, pos=pos, status=status or ("not on roster" if gone else ""),
                        td_share=td_share, opp_share=opp_share,
                        blend=blend, out=unavailable(status) or gone)
    # Position priors become a distribution over the players seen for this team.
    prior_total = sum(POSITION_PRIOR.get(p["pos"], OTHER_PRIOR) for p in out.values())
    for p in out.values():
        p["prior"] = POSITION_PRIOR.get(p["pos"], OTHER_PRIOR) / prior_total if prior_total > 0 else 0.0
        k = PRIOR_GAMES / (p["games"] + PRIOR_GAMES)
        p["share_raw"] = (1.0 - k) * p["blend"] + k * p["prior"]
    # Renormalize over available players, which redistributes excluded players' share.
    avail = [p for p in out.values() if not p["out"]]
    total = sum(p["share_raw"] for p in avail)
    for p in out.values():
        p["share"] = (p["share_raw"] / total) if (total > 0 and not p["out"]) else 0.0
    return out


# ---------------------------------------------------------------- market
def group_offers(rows, now):
    """(event_id, normalized player) -> best Yes offer, plus event meta."""
    offers = {}
    events = {}
    for r in rows:
        if r.get("market_type") != MARKET_TYPE or r.get("is_live"):
            continue
        book = str(r.get("sportsbook") or "").lower()
        if book not in ("draftkings", "fanduel"):
            continue
        if str(r.get("selection_type") or "").lower() in ("home", "away"):
            continue  # team D/ST
        player = str(r.get("player_name") or r.get("selection") or "").strip()
        if not player or player.upper().endswith("D/ST"):
            continue
        odds = num(r.get("odds_american"))
        start = parse_time(r.get("event_start_time"))
        if odds is None or start is None or start <= now or start > now + timedelta(hours=WINDOW_HOURS):
            continue
        eid = str(r.get("event_id") or "")
        events[eid] = {"away": r.get("away_team") or "", "home": r.get("home_team") or "",
                       "start": r.get("event_start_time") or ""}
        key = (eid, norm_name(player))
        cur = offers.get(key)
        if cur is None or odds > cur["odds"]:
            offers[key] = {"player": player, "odds": odds, "book": book, "id": r.get("id") or "",
                           "deep_link": r.get("deep_link") or ""}
    return offers, events


def load_espn_lines(now):
    """Upcoming ESPN games: (away name, home name, ET date) -> lines and ids."""
    out = {}
    try:
        sb = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard")
    except Exception as e:
        print(f"Warning: NFL scoreboard unavailable: {e}")
        return out
    for e in sb.get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if "home" not in sides or "away" not in sides:
            continue
        odds = (comp.get("odds") or [{}])[0] or {}
        total = num(odds.get("overUnder"))
        spread = num(odds.get("spread"))  # home spread
        start = parse_time(e.get("date"))
        out[(sides["away"]["team"].get("displayName"), sides["home"]["team"].get("displayName"))] = {
            "id": str(e.get("id")), "start": start, "total": total, "home_spread": spread,
            "details": odds.get("details") or "",
        }
    return out


def fmt_odds(o):
    o = int(round(float(o)))
    return f"+{o}" if o > 0 else str(o)


def build(rows, now, games, positions, injuries, lines):
    offers, events = group_offers(rows, now)
    tgames = team_games(games)
    shares_cache = {}
    by_game = {}
    skipped = defaultdict(int)
    for eid, meta in events.items():
        away, home = meta["away"], meta["home"]
        line = lines.get((away, home))
        g = {"event_id": eid, "away": away, "home": home, "start": meta["start"],
             "game": f"{away} @ {home}", "candidates": [], "note": ""}
        by_game[eid] = g
        if not line or line["total"] is None or line["home_spread"] is None:
            g["note"] = "No ESPN spread/total for this game"
            continue
        a_pts, h_pts = implied_team_points(line["total"], line["home_spread"])
        g["lines"] = f"{line['details']}, O/U {line['total']:g}"
        g["implied"] = {away: a_pts, home: h_pts}
        g["exp_td"] = {away: expected_tds(a_pts), home: expected_tds(h_pts)}
    for (eid, pkey), off in offers.items():
        g = by_game.get(eid)
        if not g or "exp_td" not in g:
            skipped["game without lines"] += 1
            continue
        found = None
        for team in (g["away"], g["home"]):
            if team not in shares_cache:
                shares_cache[team] = player_shares(tgames.get(team, []), team, positions, injuries)
            for pid, p in shares_cache[team].items():
                if norm_name(p["name"]) == pkey:
                    found = (team, pid, p)
                    break
            if found:
                break
        if not found:
            skipped["player not matched to ESPN stats"] += 1
            continue
        team, pid, p = found
        if p["out"]:
            skipped["out/doubtful/IR"] += 1
            continue
        if p["games"] < MIN_GAMES:
            skipped["fewer than 4 games"] += 1
            continue
        lam = g["exp_td"][team] * p["share"]
        model_p = anytime_prob(lam)
        market_p = novig_from_yes(off["odds"])
        if market_p is None:
            continue
        edge = (model_p - market_p) * 100.0
        why = (f"{team} implied {g['implied'][team]:.1f} pts -> {g['exp_td'][team]:.2f} expected offensive TDs. "
               f"{p['name']} ({p['pos'] or '?'}) share {p['share'] * 100:.1f}%: TD share {p['td_share'] * 100:.1f}% "
               f"({p['td_raw']} rush+rec TD in {p['games']} games, {p['recent_td']} in last 5), opportunity share "
               f"{p['opp_share'] * 100:.1f}% ({p['car']} carries, {p['tgt']} targets, {p['rz']} red-zone touches, "
               f"{p['gl']} inside the 5). Expected TDs {lam:.2f}. Model {model_p * 100:.0f}% vs "
               f"{market_p * 100:.0f}% est. no-vig ({fmt_odds(off['odds'])} Yes, {int(HOLD * 100)}% assumed hold)."
               + (f" ESPN status: {p['status']}." if p["status"] and p["status"].lower() != "active" else ""))
        rec = {
            "game": g["game"], "market": MARKET, "pick": f"{off['player']} Anytime TD",
            "side": f"{off['player']} Anytime TD", "line": "", "odds": int(round(off["odds"])),
            "book": off["book"], "edge": round(edge, 1), "model_p": model_p, "market_p": market_p,
            "lam": lam, "team": team, "player": off["player"], "why": why, "note": why,
            "id": off["id"], "deep_link": off["deep_link"], "event_id": eid,
            "event_start_time": g["start"], "share": p["share"],
        }
        g["candidates"].append(rec)
    for g in by_game.values():
        g["candidates"].sort(key=lambda r: -r["edge"])
    for k, v in sorted(skipped.items()):
        print(f"TD skipped ({k}): {v}")
    return by_game


def select_plays(by_game, logged=None):
    """Select plays, keeping the per-game cap across runs by counting logged picks."""
    plays, review, capped = [], [], []
    for g in by_game.values():
        previous = set()
        for p in logged or []:
            if p.get("league") == LEAGUE and not (p.get("flag") or "").strip():
                if (p.get("event_id") and p.get("event_id") == g.get("event_id")) or p.get("game") == g.get("game"):
                    previous.add(p.get("pick", ""))
        n = len(previous)
        for r in g["candidates"]:
            if r["edge"] < EDGE_CUTOFF:
                continue
            if r["edge"] > REVIEW_LIMIT:
                review.append(r)
                continue
            if r.get("pick") in previous:
                plays.append(r)
                continue
            if n >= MAX_PLAYS_PER_GAME:
                capped.append(r)
                continue
            plays.append(r)
            n += 1
    key = lambda r: (r["event_start_time"], -r["edge"])
    return sorted(plays, key=key), sorted(review, key=key), sorted(capped, key=key)


# ---------------------------------------------------------------- closing lines
def td_clv(taken_odds, close_odds):
    a, b = implied_prob(taken_odds), implied_prob(close_odds)
    if a is None or b is None:
        return ""
    return f"{(b - a) * 100:+.2f}"


def update_td_closing(rows, now):
    """Snapshot current Yes prices for open nfl-td picks; freeze at kickoff (pregame only)."""
    picks = read_rows()
    if not picks:
        return
    index = defaultdict(list)
    for r in rows:
        if r.get("market_type") != MARKET_TYPE or r.get("is_live"):
            continue
        if str(r.get("selection_type") or "").lower() in ("home", "away"):
            continue
        start = parse_time(r.get("event_start_time"))
        if start is not None and start <= now:
            continue
        index[(str(r.get("event_id") or ""), norm_name(r.get("player_name") or r.get("selection")))].append(r)
    changed = False
    for p in picks:
        if p.get("league") != LEAGUE or p.get("close_odds"):
            continue
        start = parse_time(p.get("event_start_time"))
        if start is not None and now >= start:
            snap_at = parse_time(p.get("snap_captured_at"))
            if p.get("snap_odds") not in (None, "") and (snap_at is None or snap_at < start):
                p["close_odds"] = p.get("snap_odds", "")
                p["close_captured_at"] = p.get("snap_captured_at", "")
                p["close_book"] = p.get("snap_book", "")
                p["clv"] = td_clv(p.get("odds"), p["close_odds"])
                changed = True
            continue
        player = re.sub(r"\s+Anytime TD$", "", p.get("pick", "")).strip()
        cands = index.get((p.get("event_id", ""), norm_name(player)), [])
        if not cands:
            continue
        book = (p.get("book") or "").lower()
        same = [r for r in cands if str(r.get("sportsbook") or "").lower() == book]
        pool = same or [r for r in cands if str(r.get("sportsbook") or "").lower() in ("draftkings", "fanduel")]
        if not pool:
            continue
        r = max(pool, key=lambda x: num(x.get("odds_american")) or -1e9)
        if num(r.get("odds_american")) is None:
            continue
        p["snap_odds"] = str(int(round(float(r["odds_american"]))))
        p["snap_captured_at"] = stamp(now)
        p["snap_book"] = str(r.get("sportsbook") or "").lower()
        changed = True
    if changed:
        write_rows(picks)
        print("Updated nfl-td closing-price snapshots")


# ---------------------------------------------------------------- board
def start_label(value):
    dt = parse_time(value)
    if dt is None:
        return ""
    dt = dt.astimezone(ET)
    hour = dt.hour % 12 or 12
    return f"{dt.strftime('%a %b')} {dt.day} · {hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'} ET"


def link_for(r):
    link = r.get("deep_link") or ""
    if not link or not str(link).startswith("http"):
        return f"https://api.sharpapi.io/api/v1/deeplink/{r['id']}?state=pa" if r.get("id") else "#"
    if "state=" not in link:
        link += ("&" if "?" in link else "?") + "state=pa"
    return link


def card(r, kind):
    grade = grade_for(MARKET, LEAGUE, r["edge"])
    body = (f'<div class="pick">{escape(r["pick"])} ({fmt_odds(r["odds"])}) @{escape(r["book"])} '
            f'<span class="grade">{escape(grade or "—")}</span></div>'
            f'<div class="game">{escape(r["game"])} · {escape(start_label(r["event_start_time"]))}</div>'
            f'<div class="details">{MARKET} · Model {r["model_p"] * 100:.0f}% vs market {r["market_p"] * 100:.0f}% '
            f'· Edge ~{r["edge"]} pp</div>'
            f'<div class="why">{escape(r["why"])}</div>')
    if kind == "play":
        return f'<a class="play" href="{escape(str(link_for(r)))}" target="_blank" rel="noopener">{body}</a>'
    label = "REVIEW · " if kind == "review" else "Not logged (max 3 per game) · "
    return f'<div class="play review"><div class="pick">{label}</div>{body}</div>'


def write_board(by_game, plays, review, capped, fetched_at, median_edge):
    updated = now_utc().strftime("%Y-%m-%d %H:%M UTC")
    play_ids = {id(r) for r in plays}
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>NFL Anytime Touchdown Scorers</title>
  <style>
    :root { --bg:#0f1115; --card:#1a1d24; --border:#2a2e38; --text:#e8eaed; --muted:#9aa0a6; --green:#34d399; --amber:#fbbf24; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; padding:14px; max-width:640px; margin:0 auto; }
    header { margin-bottom:16px; }
    h1 { font-size:1.25rem; font-weight:600; }
    h2.game-title { font-size:1rem; margin:18px 0 4px; }
    .meta { color:var(--muted); font-size:0.78rem; margin-top:3px; }
    .play { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; margin-bottom:12px; display:block; text-decoration:none; color:inherit; }
    .play:active { opacity:0.85; }
    .pick { font-size:1.15rem; font-weight:700; color:var(--green); margin-bottom:4px; }
    .game { font-size:0.9rem; color:var(--muted); margin-bottom:6px; }
    .details { font-size:0.85rem; }
    .why { font-size:0.78rem; color:var(--muted); margin-top:6px; overflow-wrap:anywhere; }
    .grade { display:inline-block; vertical-align:middle; margin-left:6px; padding:1px 7px; border:1px solid var(--border); border-radius:6px; font-size:0.8rem; font-weight:700; line-height:1.3; color:var(--text); white-space:nowrap; }
    .review .grade { color:var(--amber); }
    .review { border:1px dashed var(--amber); }
    .review .pick { color:var(--amber); }
    .review-title { color:var(--amber); font-size:0.9rem; margin:16px 0 8px; }
    .empty { text-align:center; color:var(--muted); padding:30px 10px; }
    table.cand { width:100%; border-collapse:collapse; font-size:0.8rem; margin:6px 0 10px; }
    table.cand th, table.cand td { text-align:left; padding:4px 5px; border-bottom:1px solid var(--border); }
    table.cand td.num, table.cand th.num { text-align:right; }
    tr.is-play td { color:var(--green); font-weight:600; }
    footer { margin-top:18px; font-size:0.72rem; color:var(--muted); text-align:center; }
    a { color:var(--muted); }
  </style>
</head>
<body>
  <header>
    <h1>NFL Anytime Touchdown Scorers</h1>
    <div class="meta">Updated """ + updated + """ · TD odds refreshed """ + escape(str(fetched_at or "n/a")) + """ · Tap a play to open the book</div>
    <div class="meta">Experimental nfl-td-v0. Edge = model probability minus estimated no-vig market probability (Yes-only prices, 20% assumed hold). Plays from 4 pp; over 15 pp held for review; at most 3 plays per game. Grade = edge vs. the 4 pp cutoff.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a> · <a href="../nfl/board.html">NFL game lines</a> · <a href="../record.html">Model record</a></p>
"""
    html += f'<h2 class="game-title">Plays ({len(plays)})</h2>'
    if median_edge is not None:
        html += f'<div class="meta">Median edge of logged-quality plays: {median_edge:+.1f} pp</div>'
    if not plays:
        html += '<div class="empty">No anytime TD edges of 4+ points right now.</div>'
    for r in plays:
        html += card(r, "play")
    if review:
        html += '<div class="review-title">Held for review · edge over 15 pp · not logged</div>'
        for r in review:
            html += card(r, "review")
    if capped:
        html += '<div class="review-title">Qualified but not logged · at most 3 plays per game</div>'
        for r in capped:
            html += card(r, "capped")

    html += '<h2 class="game-title">Every game · top candidates</h2>'
    games = sorted(by_game.values(), key=lambda g: g["start"])
    for g in games:
        html += f'<h2 class="game-title">{escape(g["game"])}</h2>'
        meta = start_label(g["start"])
        if "exp_td" in g:
            meta += (f' · {g["lines"]} · implied {g["away"]} {g["implied"][g["away"]]:.1f} '
                     f'({g["exp_td"][g["away"]]:.2f} TD), {g["home"]} {g["implied"][g["home"]]:.1f} '
                     f'({g["exp_td"][g["home"]]:.2f} TD)')
        elif g.get("note"):
            meta += " · " + g["note"]
        html += f'<div class="meta">{escape(meta)}</div>'
        if not g["candidates"]:
            html += '<div class="meta">No priced candidates matched.</div>'
            continue
        html += ('<table class="cand"><tr><th>Player</th><th>Team</th><th class="num">Odds</th>'
                 '<th class="num">Model</th><th class="num">Market</th><th class="num">Edge</th><th>Grade</th></tr>')
        for r in g["candidates"][:5]:
            cls = ' class="is-play"' if id(r) in play_ids else ""
            grade = grade_for(MARKET, LEAGUE, r["edge"]) if r["edge"] >= EDGE_CUTOFF else ""
            if r["edge"] >= EDGE_CUTOFF and id(r) not in play_ids and r["edge"] <= REVIEW_LIMIT:
                grade = "cap"
            html += (f'<tr{cls}><td>{escape(r["player"])}</td><td>{escape(r["team"])}</td>'
                     f'<td class="num">{fmt_odds(r["odds"])}</td><td class="num">{r["model_p"] * 100:.0f}%</td>'
                     f'<td class="num">{r["market_p"] * 100:.0f}%</td><td class="num">{r["edge"]:+.1f}</td>'
                     f'<td>{escape(grade)}</td></tr>')
        html += "</table>"
    from final_section import final_section_html
    html += "\n  " + final_section_html(LEAGUE)
    html += """  <footer>
    Tap a play to open the sportsbook with this bet pre-loaded in your bet slip (when the book supports it).<br>
    Projections use the market spread and total (via ESPN), ESPN box scores, play-by-play red-zone usage and injury reports. TD odds refresh about once an hour.
  </footer>
</body>
</html>
"""
    OUT_DIR.mkdir(exist_ok=True)
    BOARD.write_text(html, encoding="utf-8")
    print(f"Wrote {BOARD} with {len(plays)} plays, {len(review)} held for review, {len(capped)} capped")


def main():
    now = now_utc()
    rows = get_td_rows(now)
    cache = load_json(ODDS_CACHE, {})
    upcoming = [r for r in rows if (parse_time(r.get("event_start_time")) or now) > now]
    by_game = {}
    if upcoming:
        games = load_season_stats(now)
        positions = load_positions()
        injuries = load_injuries()
        for k, st in getattr(load_positions, "roster_status", {}).items():
            if unavailable(st) and not unavailable(injuries.get(k)):
                injuries[k] = st
        lines = load_espn_lines(now)
        by_game = build(rows, now, games, positions, injuries, lines)
    else:
        print("No upcoming NFL anytime TD rows")
    plays, review, capped = select_plays(by_game, read_rows())
    edges = [r["edge"] for g in by_game.values() for r in g["candidates"]]
    median_all = statistics.median(edges) if edges else None
    median_plays = statistics.median([r["edge"] for r in plays]) if plays else None
    if median_all is not None:
        print(f"TD candidates: {len(edges)}, median edge {median_all:+.1f} pp; "
              f"plays median edge {median_plays if median_plays is None else format(median_plays, '+.1f')} pp")
    for r in review:
        print(f"REVIEW: {r['game']} | {r['pick']} | edge {r['edge']} pp; not logged")
    for r in capped:
        print(f"CAPPED: {r['game']} | {r['pick']} | edge {r['edge']} pp; not logged")
    write_board(by_game, plays, review, capped, cache.get("fetched_at"), median_plays)
    save_picks(LEAGUE, MODEL_VERSION, plays)
    update_td_closing(rows, now_utc())
    for r in plays:
        print(f"TD {r['game']} | {r['pick']} | {fmt_odds(r['odds'])} {r['book']} | model {r['model_p'] * 100:.1f}% | "
              f"market {r['market_p'] * 100:.1f}% | edge {r['edge']} pp | {grade_for(MARKET, LEAGUE, r['edge'])} | "
              f"{r['event_start_time']}")


if __name__ == "__main__":
    main()
