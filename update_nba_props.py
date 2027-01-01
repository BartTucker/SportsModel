#!/usr/bin/env python3
"""NBA player props board (props-v1): points, rebounds and assists over/unders.

Data (free sources only):
  - SharpAPI free tier: DraftKings + FanDuel NBA player_points / player_rebounds /
    player_assists rows (same key handling as update_nba.py).
  - ESPN public APIs: team rosters (player -> team, athlete id), athlete game logs
    (minutes, points, rebounds, assists per game), injuries, game summaries.
  - nba/ratings.json: opponent-adjusted team defense and pace.

Projection per player and stat:
  recency-weighted per-minute rate (half-life 10 games) x projected minutes
  (recency-weighted minutes blended with the last-5 average), times small
  opponent pace and defense factors and a shrunk home/away factor.
  Players with fewer than MIN_GAMES games of 5+ minutes, or listed Out / Doubtful
  (or ruled out) on ESPN, are skipped.

Edge = model probability for the side minus the no-vig market probability, in
percentage points. Logged at >= 10.0 pp; held for review above 15 pp.
Highest edges first: at most 1 per player per slate day, 3 per game and 20 per
slate day (ET), counting picks already logged by earlier runs.

SharpAPI budget: the props download (about 3 pages with is_main_line=true, up to
MAX_PAGES) runs at most once every FETCH_INTERVAL_MIN minutes and only in the
first HALF_HOUR_CUTOFF_MIN minutes of the hour, so it never shares a clock
minute with the once-a-day ratings builds at :37. Before fetching it waits out
the rest of the current minute, so the other boards' ~11 requests from this
iteration have left the 12-per-minute window. Between refreshes the cached
download in nba-props/odds_cache.json is reused.
"""
import json
import math
import os
import re
import sys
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

from nba_team_names import canonical_nba_team
from picks_log import grade_for, implied_prob, novig_prob, read_rows, write_rows, save_picks, flag_pending_props_v0, _keys

ET = ZoneInfo("America/New_York")
LEAGUE = "nba-props"
MODEL_VERSION = "props-v1"
MARKETS = {"player_points": "Points", "player_rebounds": "Rebounds", "player_assists": "Assists"}
STAT_INDEX = {"Points": 13, "Rebounds": 7, "Assists": 8}  # ESPN gamelog stat positions
BOX_LABEL = {"Points": "PTS", "Rebounds": "REB", "Assists": "AST"}
MIN_INDEX = 0

EDGE_CUTOFF = 10.0    # percentage points
REVIEW_LIMIT = 15.0   # percentage points
MAX_PER_PLAYER = 1
MAX_PER_GAME = 3
MAX_PER_DAY = 20
MIN_GAMES = 8
MIN_MINUTES_GAME = 5.0
HALF_LIFE = 10.0
SEASON = 2027
WINDOW_HOURS = 48

FETCH_INTERVAL_MIN = 50
HALF_HOUR_CUTOFF_MIN = 30
MAX_PAGES = 8
PAGE_PAUSE = 6

OUT_DIR = Path("nba-props")
BOARD = OUT_DIR / "board.html"
ODDS_CACHE = OUT_DIR / "odds_cache.json"
LOGS_CACHE = OUT_DIR / "player_logs.json"
KEEP_FIELDS = ("id", "sportsbook", "event_id", "event_start_time", "away_team", "home_team",
               "market_type", "player_name", "player_id", "selection", "selection_type",
               "line", "odds_american", "is_main_line", "is_alternate_line", "is_live",
               "deep_link")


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


# ---------------------------------------------------------------- HTTP helpers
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
        except Exception as e:  # try the alternate host
            last = e
    raise RuntimeError(f"ESPN request failed: {type(last).__name__}")


# ---------------------------------------------------------------- SharpAPI
def fetch_props(api_key):
    base = ("https://api.sharpapi.io/api/v1/odds?league=nba"
            "&market=player_points,player_rebounds,player_assists&is_main_line=true"
            "&sportsbook=draftkings,fanduel&is_live=false&limit=200")
    rows = []
    cursor = None
    requests_made = 0
    complete = False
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
                print(f"SharpAPI props HTTP {e.code} on page {page + 1} (attempt {attempt + 1})")
                if e.code == 429 and attempt == 0:
                    time.sleep(20)
                    continue
                break
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                print(f"SharpAPI props request failed: {type(e).__name__}")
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
            print("Warning: SharpAPI props pagination stopped without a new cursor")
            break
        cursor = nxt
        if page < MAX_PAGES - 1:
            time.sleep(PAGE_PAUSE)
    print(f"SharpAPI props: {len(rows)} rows, {requests_made} request(s), complete={complete}")
    return rows, requests_made, complete


def should_fetch(cache, now):
    fetched = parse_time((cache or {}).get("fetched_at"))
    if fetched is not None and now - fetched < timedelta(minutes=FETCH_INTERVAL_MIN):
        return False, "cache is fresh"
    if fetched is not None and now.minute >= HALF_HOUR_CUTOFF_MIN:
        return False, "outside the first half hour (avoid the :37 ratings builds)"
    return True, "due"


def wait_for_next_minute(now=None):
    now = now or now_utc()
    wait = 60 - now.second + 2
    print(f"Waiting {wait}s for the next clock minute before fetching props")
    time.sleep(wait)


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


def get_prop_rows(now):
    cache = load_json(ODDS_CACHE, {})
    due, why = should_fetch(cache, now)
    if not due:
        print(f"Props odds: using cache from {cache.get('fetched_at')} ({why})")
        return cache.get("rows") or [], False
    key = os.environ.get("SHARPAPI_KEY", "")
    if not key:
        print("Props odds: SHARPAPI_KEY missing; using cache")
        return cache.get("rows") or [], False
    wait_for_next_minute()
    rows, n, complete = fetch_props(key)
    if not rows or not complete:
        print("Props odds: download failed or incomplete; keeping previous cache")
        return cache.get("rows") or [], True
    slim = [{k: r.get(k) for k in KEEP_FIELDS} for r in rows
            if r.get("market_type") in MARKETS]
    save_json(ODDS_CACHE, {"fetched_at": stamp(now_utc()), "rows": slim})
    return slim, True


# ---------------------------------------------------------------- ESPN data
def load_rosters():
    """normalized player name -> {id, name, team (ESPN display name), team_id}."""
    teams = espn_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams")
    out = {}
    dupes = set()
    for t in teams["sports"][0]["leagues"][0]["teams"]:
        team = t["team"]
        try:
            roster = espn_json(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team['id']}/roster")
        except Exception as e:
            print(f"Warning: roster unavailable for {team.get('displayName')}: {e}")
            continue
        for a in roster.get("athletes", []):
            k = norm_name(a.get("displayName"))
            if not k:
                continue
            if k in out and out[k]["id"] != a.get("id"):
                dupes.add(k)
            out[k] = {"id": str(a.get("id")), "name": a.get("displayName"),
                      "team": team.get("displayName"), "team_id": str(team.get("id"))}
    for k in dupes:
        out.pop(k, None)
    return out


def load_injuries():
    """normalized player name -> (status, short comment) for unavailable players."""
    out = {}
    try:
        data = espn_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries")
    except Exception as e:
        print(f"Warning: ESPN injuries unavailable ({e}); no injury exclusions")
        return out
    for t in data.get("injuries", []):
        for i in t.get("injuries", []):
            name = (i.get("athlete") or {}).get("displayName")
            status = str(i.get("status") or "")
            comment = str(i.get("shortComment") or "")
            if name:
                out[norm_name(name)] = (status, comment)
    return out


def unavailable(injury):
    if not injury:
        return False
    status, comment = injury
    s = status.strip().lower()
    if s in ("out", "doubtful", "suspension", "suspended"):
        return True
    return bool(re.search(r"\b(ruled out|will not play|won't play|doubtful)\b", comment, re.I))


def parse_gamelog(data):
    """Regular-season games, most recent first: [{date, home, opp, min, Points, Rebounds, Assists}]."""
    events = data.get("events") or {}
    games = []
    for st in data.get("seasonTypes") or []:
        if "regular" not in str(st.get("displayName") or "").lower():
            continue
        for cat in st.get("categories") or []:
            for e in cat.get("events") or []:
                stats = e.get("stats") or []
                ev = events.get(str(e.get("eventId"))) or {}
                if len(stats) <= max(STAT_INDEX.values()):
                    continue
                mins = num(str(stats[MIN_INDEX]).split(":")[0])
                if mins is None or mins <= 0:
                    continue
                g = {"date": ev.get("gameDate") or "", "home": ev.get("atVs") == "vs",
                     "opp": (ev.get("opponent") or {}).get("abbreviation") or "", "min": mins}
                ok = True
                for stat, idx in STAT_INDEX.items():
                    v = num(stats[idx])
                    if v is None:
                        ok = False
                    g[stat] = v
                if ok:
                    games.append(g)
    games.sort(key=lambda g: g["date"], reverse=True)
    return games


def load_gamelogs(players, now):
    """players: list of roster entries. Cached per ET day in LOGS_CACHE."""
    today = now.astimezone(ET).date().isoformat()
    cache = load_json(LOGS_CACHE, {})
    logs = cache.get("players", {}) if cache.get("day") == today else {}
    fetched = 0
    for p in players:
        pid = p["id"]
        if pid in logs:
            continue
        try:
            data = espn_json("https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/"
                             f"athletes/{pid}/gamelog?season={SEASON}")
            logs[pid] = parse_gamelog(data)
            fetched += 1
        except Exception as e:
            print(f"Warning: gamelog unavailable for {p.get('name')}: {e}")
        time.sleep(0.15)
    # Drop players no longer needed only when the day rolls over (cache rebuilt).
    save_json(LOGS_CACHE, {"day": today, "players": logs})
    print(f"ESPN gamelogs: {fetched} fetched, {len(logs)} cached for {today}")
    return logs


def load_team_ratings():
    data = load_json("nba/ratings.json", {})
    teams = data.get("teams") or {}
    by_name = {}
    abbr = {}
    for key, v in teams.items():
        by_name[canonical_nba_team(v.get("name")).lower()] = v
    return data, by_name


# ---------------------------------------------------------------- projection
def _weights(n):
    decay = 0.5 ** (1.0 / HALF_LIFE)
    return [decay ** i for i in range(n)]


def project_stat(games, stat, is_home, opp_rating, team_rating, league_pace, league_eff, scale=2.0):
    """Return projection details or None if the sample is too small."""
    gs = [g for g in games if g["min"] >= MIN_MINUTES_GAME]
    if len(gs) < MIN_GAMES:
        return None
    w = _weights(len(gs))
    sw = sum(w)
    rate = sum(wi * g[stat] / g["min"] for wi, g in zip(w, gs)) / sw
    wmin = sum(wi * g["min"] for wi, g in zip(w, gs)) / sw
    last5 = sum(g["min"] for g in gs[:5]) / min(5, len(gs))
    proj_min = 0.5 * wmin + 0.5 * last5
    base = rate * proj_min

    pace_factor = 1.0
    def_factor = 1.0
    if opp_rating and team_rating and league_pace:
        pace_factor = ((team_rating["pace"] + opp_rating["pace"]) / 2.0) / league_pace
        if stat == "Points" and league_eff:
            opp_def = league_eff + (opp_rating["def"] - league_eff) / scale
            def_factor = opp_def / league_eff
    pace_factor = min(1.08, max(0.92, pace_factor))
    def_factor = min(1.08, max(0.92, def_factor))

    # Home/away: shrunk ratio of per-minute rates at this venue vs overall.
    venue = [g for g in gs if bool(g["home"]) == bool(is_home)]
    ha_factor = 1.0
    if len(venue) >= 3:
        vm = sum(g["min"] for g in venue)
        am = sum(g["min"] for g in gs)
        if vm > 0 and am > 0:
            vr = sum(g[stat] for g in venue) / vm
            ar = sum(g[stat] for g in gs) / am
            if ar > 0:
                shrink = len(venue) / (len(venue) + 10.0)
                ha_factor = 1.0 + shrink * (vr / ar - 1.0)
                ha_factor = min(1.06, max(0.94, ha_factor))

    proj = base * pace_factor * def_factor * ha_factor
    vals = [g[stat] for g in gs]
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / max(1, len(vals) - 1)
    recent = gs[:5]
    recent_avg = sum(g[stat] for g in recent) / len(recent)
    recent_min = sum(g["min"] for g in recent) / len(recent)
    return {"proj": proj, "rate": rate, "proj_min": proj_min, "games": len(gs),
            "sd_games": math.sqrt(var), "pace_factor": pace_factor, "def_factor": def_factor,
            "ha_factor": ha_factor, "recent_avg": recent_avg, "recent_min": recent_min}


SD_FLOOR = {"Points": 3.0, "Rebounds": 1.5, "Assists": 1.2}


def stat_sd(stat, proj, sd_games):
    sd = max(sd_games, SD_FLOOR[stat])
    if stat != "Points":
        sd = max(sd, math.sqrt(max(proj, 0.5)))  # count stats: at least Poisson spread
    return sd


def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def side_probabilities(proj, sd, line):
    """(P(over), P(under)) conditional on no push, continuity-corrected."""
    if abs(line - round(line)) < 1e-9:
        p_over = 1.0 - norm_cdf((line + 0.5 - proj) / sd)
        p_under = norm_cdf((line - 0.5 - proj) / sd)
    else:
        p_over = 1.0 - norm_cdf((line - proj) / sd)
        p_under = 1.0 - p_over
    total = p_over + p_under
    if total <= 0:
        return None
    return p_over / total, p_under / total


# ---------------------------------------------------------------- markets
def group_lines(rows, now):
    """Main-line prop offers keyed by (event, player, market, book)."""
    groups = defaultdict(dict)
    meta = {}
    for r in rows:
        mt = r.get("market_type")
        if mt not in MARKETS or r.get("is_live"):
            continue
        if r.get("is_main_line") is False:
            continue
        start = parse_time(r.get("event_start_time"))
        if start is None or start <= now or start > now + timedelta(hours=WINDOW_HOURS):
            continue
        side = str(r.get("selection_type") or r.get("selection") or "").strip().lower()
        if side not in ("over", "under"):
            continue
        line = num(r.get("line"))
        odds = num(r.get("odds_american"))
        player = str(r.get("player_name") or "").strip()
        if line is None or odds is None or not player:
            continue
        book = str(r.get("sportsbook") or "").lower()
        if book not in ("draftkings", "fanduel"):
            continue
        key = (str(r.get("event_id") or ""), norm_name(player), MARKETS[mt], book)
        cur = groups[key].get(side)
        if cur is None or odds > cur["odds"]:
            groups[key][side] = {"line": line, "odds": odds, "id": r.get("id"),
                                 "deep_link": r.get("deep_link")}
        meta[key] = {"away": canonical_nba_team(r.get("away_team")), "home": canonical_nba_team(r.get("home_team")),
                     "start": r.get("event_start_time") or "", "player": player,
                     "event_id": str(r.get("event_id") or "")}
    return groups, meta


def fmt_odds(o):
    o = int(round(float(o)))
    return f"+{o}" if o > 0 else str(o)


def build_recs(rows, now, rosters, injuries, logs, ratings):
    groups, meta = group_lines(rows, now)
    by_name = ratings[1]
    rdata = ratings[0]
    league_pace = num(rdata.get("league_pace"))
    league_eff = num(rdata.get("league_eff"))
    scale = num(rdata.get("formula_scale")) or 2.0
    recs = []
    skipped = defaultdict(int)
    # Best offer per (event, player, stat): evaluate each book, keep best edge.
    best = {}
    for key, sides in groups.items():
        event_id, pkey, market, book = key
        m = meta[key]
        over, under = sides.get("over"), sides.get("under")
        ref = over or under
        if over and under and abs(over["line"] - under["line"]) > 1e-9:
            skipped["line mismatch"] += 1
            continue
        roster = rosters.get(pkey)
        if not roster:
            skipped["player not matched to ESPN roster"] += 1
            continue
        if unavailable(injuries.get(pkey)):
            skipped["out/doubtful"] += 1
            continue
        games = logs.get(roster["id"]) or []
        team = canonical_nba_team(roster.get("team")).lower()
        away = canonical_nba_team(m["away"]).lower()
        home = canonical_nba_team(m["home"]).lower()
        if team == home:
            is_home, opp_name = True, away
        elif team == away:
            is_home, opp_name = False, home
        else:
            skipped["player team not in game"] += 1
            continue
        opp_rating = by_name.get(opp_name)
        team_rating = by_name.get(team)
        det = project_stat(games, market, is_home, opp_rating, team_rating, league_pace, league_eff, scale)
        if det is None:
            skipped["fewer than 8 games"] += 1
            continue
        line = ref["line"]
        sd = stat_sd(market, det["proj"], det["sd_games"])
        probs = side_probabilities(det["proj"], sd, line)
        if probs is None:
            continue
        p_over, p_under = probs
        if over and under:
            m_over = novig_prob(over["odds"], under["odds"])
            vig_note = "no-vig"
        else:
            m_over = None
        cands = []
        for side, offer, p_model in (("Over", over, p_over), ("Under", under, p_under)):
            if not offer:
                continue
            if m_over is not None:
                m_side = m_over if side == "Over" else 1.0 - m_over
                label = "no-vig"
            else:
                m_side = implied_prob(offer["odds"])
                label = "implied, vig included"
            if m_side is None:
                continue
            edge = (p_model - m_side) * 100.0
            cands.append((edge, side, offer, p_model, m_side, label))
        if not cands:
            continue
        edge, side, offer, p_model, m_side, label = max(cands, key=lambda c: c[0])
        if edge < EDGE_CUTOFF:
            continue
        opp_disp = m["home"] if not is_home else m["away"]
        inj = injuries.get(pkey)
        inj_note = ""
        if inj and inj[0]:
            inj_note = f" ESPN status: {inj[0]}."
        why = (f"Recent avg {det['recent_avg']:.1f} {market.lower()} in {det['recent_min']:.1f} min (last 5); "
               f"projected {det['proj_min']:.1f} min at {det['rate']:.3f}/min over {det['games']} games; "
               f"opponent {opp_disp} factor pace x{det['pace_factor']:.3f}"
               + (f", defense x{det['def_factor']:.3f}" if market == "Points" else "")
               + f"; {'home' if is_home else 'away'} x{det['ha_factor']:.3f}. "
               f"Projection {det['proj']:.1f} vs line {line:g} ({det['proj'] - line:+.1f}). "
               f"Model {p_model * 100:.0f}% vs {m_side * 100:.0f}% {label}.{inj_note}")
        rec = {
            "game": f"{m['away']} @ {m['home']}",
            "market": market,
            "pick": f"{m['player']} {side} {line:g}",
            "side": f"{m['player']} {side}",
            "line": line,
            "odds": int(round(offer["odds"])),
            "book": book,
            "edge": round(edge, 1),
            "stat_edge": round(det["proj"] - line, 1),
            "proj": round(det["proj"], 1),
            "model_p": p_model,
            "market_p": m_side,
            "note": why,
            "why": why,
            "id": offer.get("id") or "",
            "deep_link": offer.get("deep_link") or "",
            "event_id": event_id,
            "event_start_time": m["start"],
            "player": m["player"],
        }
        bkey = (event_id, pkey, market)
        if bkey not in best or rec["edge"] > best[bkey]["edge"]:
            best[bkey] = rec
    recs = sorted(best.values(), key=lambda r: (r["event_start_time"], -r["edge"]))
    for k, v in sorted(skipped.items()):
        print(f"Props skipped ({k}): {v} offer group(s)")
    return recs


# ---------------------------------------------------------------- selection
def slate_day(r):
    dt = parse_time(r.get("event_start_time"))
    return dt.astimezone(ET).date() if dt else None


def prop_player(r):
    if r.get("player"):
        return norm_name(r["player"])
    m = re.match(r"^(.*?)\s+(?:Over|Under)\s+[+-]?\d+(?:\.\d+)?$", r.get("pick", ""))
    return norm_name(m.group(1) if m else r.get("pick", ""))


def same_game(a, b):
    if a.get("event_id") and b.get("event_id") and str(a["event_id"]) == str(b["event_id"]):
        return True
    return bool(a.get("game")) and a.get("game") == b.get("game") and slate_day(a) == slate_day(b)


def same_player(a, b):
    player = prop_player(a)
    return bool(player) and player == prop_player(b) and (slate_day(a) == slate_day(b) or same_game(a, b))


def has_room(r, occupied):
    day = slate_day(r)
    if sum(1 for p in occupied if slate_day(p) == day) >= MAX_PER_DAY:
        return False
    if sum(1 for p in occupied if same_game(r, p)) >= MAX_PER_GAME:
        return False
    if sum(1 for p in occupied if same_player(r, p)) >= MAX_PER_PLAYER:
        return False
    return True


def select_props(recs, logged=None):
    """Keep previously logged qualifying plays, then add highest edges within caps."""
    previous = [p for p in (logged or [])
                if p.get("league") == LEAGUE and not (p.get("flag") or "").strip()]
    eligible = []
    for r in recs:
        edge = num(r.get("edge"))
        if edge is not None and EDGE_CUTOFF <= edge <= REVIEW_LIMIT and slate_day(r) is not None:
            eligible.append(r)
    eligible.sort(key=lambda r: -float(r["edge"]))

    previous_keys = [_keys(LEAGUE, p) for p in previous]
    existing, new = [], []
    for r in eligible:
        keys = _keys(LEAGUE, r)
        matches = [i for i, p in enumerate(previous)
                   if keys & previous_keys[i] and same_game(r, p)]
        if matches:
            existing.append((r, matches[0]))
        else:
            new.append(r)

    selected, used = [], set()
    for r, i in existing:
        if i not in used and has_room(r, selected):
            selected.append(r)
            used.add(i)

    occupied = list(previous)
    for r in new:
        if has_room(r, occupied) and has_room(r, selected):
            selected.append(r)
            occupied.append(r)
    return sorted(selected, key=lambda r: (r["event_start_time"], -float(r["edge"])))


# ---------------------------------------------------------------- closing lines
def update_prop_closing(rows, now):
    """Snapshot current main-line prop prices for open nba-props picks; freeze at start.

    CLV in stat units: Over = close - taken, Under = taken - close. If the line is
    unchanged, the price change is converted to line-equivalent points at about
    4 cents per 0.1 stat (0.025 per cent), signed toward the pick.
    """
    picks = read_rows()
    if not picks:
        return
    index = defaultdict(list)
    for r in rows:
        if r.get("market_type") in MARKETS and r.get("is_main_line") is not False and not r.get("is_live"):
            side = str(r.get("selection_type") or r.get("selection") or "").lower()
            index[(str(r.get("event_id") or ""), norm_name(r.get("player_name")),
                   MARKETS[r["market_type"]], side)].append(r)
    changed = False
    for p in picks:
        if p.get("league") != LEAGUE or p.get("close_line"):
            continue
        start = parse_time(p.get("event_start_time"))
        if start is not None and now >= start:
            if p.get("snap_line") not in (None, ""):
                for dst, src in (("close_line", "snap_line"), ("close_odds", "snap_odds"),
                                 ("close_captured_at", "snap_captured_at"), ("close_book", "snap_book")):
                    p[dst] = p.get(src, "")
                p["clv"] = prop_clv(p)
                changed = True
            continue
        m = re.match(r"^(.*?)\s+(Over|Under)\s+[+-]?\d+(?:\.\d+)?$", p.get("pick", ""))
        if not m:
            continue
        side = m.group(2).lower()
        cands = index.get((p.get("event_id", ""), norm_name(m.group(1)), p.get("market", ""), side), [])
        if not cands:
            continue
        book = (p.get("book") or "").lower()
        same = [r for r in cands if str(r.get("sportsbook") or "").lower() == book]
        pool = same or cands
        r = max(pool, key=lambda x: num(x.get("odds_american")) or -1e9)
        line = num(r.get("line"))
        if line is None:
            continue
        p["snap_line"] = f"{line:g}"
        p["snap_odds"] = "" if r.get("odds_american") is None else str(int(round(float(r["odds_american"]))))
        p["snap_captured_at"] = stamp(now)
        p["snap_book"] = str(r.get("sportsbook") or "").lower()
        changed = True
    if changed:
        write_rows(picks)
        print("Updated nba-props closing-line snapshots")


def prop_clv(p):
    taken = num(p.get("line"))
    close = num(p.get("close_line"))
    if taken is None or close is None:
        return ""
    over = bool(re.search(r"\bOver\b", p.get("pick", "")))
    if abs(close - taken) > 1e-9:
        clv = close - taken if over else taken - close
    else:
        t_odds, c_odds = num(p.get("odds")), num(p.get("close_odds"))
        t_p, c_p = implied_prob(t_odds), implied_prob(c_odds)
        if t_p is None or c_p is None:
            return "+0"
        # Price shortening (higher implied probability) is positive CLV.
        clv = (c_p - t_p) * 100.0 * 0.025
    return f"{clv:+.2f}".rstrip("0").rstrip(".") if clv else "+0"


# ---------------------------------------------------------------- board
def start_label(value):
    dt = parse_time(value)
    if dt is None:
        return ""
    dt = dt.astimezone(ET)
    hour = dt.hour % 12 or 12
    return f" · {dt.strftime('%a %b')} {dt.day} · {hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'} ET"


def write_board(recs, review, fetched_at):
    updated = now_utc().strftime("%Y-%m-%d %H:%M UTC")
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>NBA Player Props</title>
  <style>
    :root { --bg:#0f1115; --card:#1a1d24; --border:#2a2e38; --text:#e8eaed; --muted:#9aa0a6; --green:#34d399; --amber:#fbbf24; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; padding:14px; max-width:640px; margin:0 auto; }
    header { margin-bottom:16px; }
    h1 { font-size:1.25rem; font-weight:600; }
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
    footer { margin-top:18px; font-size:0.72rem; color:var(--muted); text-align:center; }
    a { color:var(--muted); }
  </style>
</head>
<body>
  <header>
    <h1>NBA Player Props – Points, Rebounds, Assists</h1>
    <div class="meta">Updated """ + updated + """ · Prop odds refreshed """ + escape(str(fetched_at or "n/a")) + """ · Tap a card to open the book</div>
    <div class="meta">Experimental """ + MODEL_VERSION + """. Edge = model probability minus no-vig market probability. Plays from """ + f"{EDGE_CUTOFF:g}" + """ pp; over """ + f"{REVIEW_LIMIT:g}" + """ pp held for review. Highest edges first: at most 1 prop per player per day, 3 per game and 20 per day (ET), counting previously logged plays. Letter grades use the original props scale (C- starts at 5 pp).</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a> · <a href="../nba/board.html">NBA game lines</a> · <a href="../record.html">Model record</a></p>
"""
    if not recs:
        html += f'<div class="empty">No prop plays with edges of {EDGE_CUTOFF:g}+ points available within the limits right now.</div>'
    for r in recs:
        link = r.get("deep_link") or ""
        if not link or not str(link).startswith("http"):
            link = (f"https://api.sharpapi.io/api/v1/deeplink/{r['id']}?state=pa" if r.get("id") else "#")
        elif "state=" not in link:
            link += ("&" if "?" in link else "?") + "state=pa"
        html += f'''<a class="play" href="{escape(str(link))}" target="_blank" rel="noopener">
  <div class="pick">{escape(r["pick"])} ({fmt_odds(r["odds"])}) @{escape(r["book"])} <span class="grade">{grade_for(r["market"], LEAGUE, r["edge"])}</span></div>
  <div class="game">{escape(r["game"])}{start_label(r["event_start_time"])}</div>
  <div class="details">{escape(r["market"])} · Model edge ~{r["edge"]} pp · Projection {r["proj"]}</div>
  <div class="why">{escape(r["why"])}</div>
</a>'''
    if review:
        html += '<div class="review-title">Held for review · edge over 15 pp · not logged</div>'
        for r in review:
            html += '<div class="play review">'
            html += f'<div class="pick">REVIEW · {escape(r["pick"])} ({fmt_odds(r["odds"])}) @{escape(r["book"])} <span class="grade">review</span></div>'
            html += f'<div class="game">{escape(r["game"])}{start_label(r["event_start_time"])}</div>'
            html += f'<div class="details">{escape(r["market"])} · Model edge ~{r["edge"]} pp · Projection {r["proj"]}</div>'
            html += f'<div class="why">{escape(r["why"])}</div>'
            html += '</div>'
    from final_section import final_section_html
    html += "\n  " + final_section_html(LEAGUE)
    html += """  <footer>
    Tap anywhere on a card to open the sportsbook with this bet pre-loaded in your bet slip (when the book supports it).<br>
    Projections use ESPN game logs, minutes and injury reports plus team pace and defense ratings. Prop lines refresh about once an hour.
  </footer>
</body>
</html>
"""
    OUT_DIR.mkdir(exist_ok=True)
    BOARD.write_text(html, encoding="utf-8")
    print(f"Wrote {BOARD} with {len(recs)} plays and {len(review)} held for review")


def main():
    now = now_utc()
    flag_pending_props_v0(now)
    rows, _ = get_prop_rows(now)
    cache = load_json(ODDS_CACHE, {})
    upcoming = [r for r in rows if (parse_time(r.get("event_start_time")) or now) > now]
    recs = []
    if upcoming:
        groups, meta = group_lines(rows, now)
        names = {k[1] for k in groups}
        rosters = load_rosters()
        injuries = load_injuries()
        players = [rosters[n] for n in names if n in rosters]
        logs = load_gamelogs(players, now)
        recs = build_recs(rows, now, rosters, injuries, logs, load_team_ratings())
    else:
        print("No upcoming NBA prop rows")
    flag_pending_props_v0(now_utc())
    green = select_props(recs, read_rows())
    review = [r for r in recs if r["edge"] > REVIEW_LIMIT]
    for r in review:
        print(f"REVIEW: {r['game']} | {r['market']} | {r['pick']} | edge {r['edge']} pp; not logged")
    write_board(green, review, cache.get("fetched_at"))
    save_picks(LEAGUE, MODEL_VERSION, green)
    update_prop_closing(rows, now_utc())
    for r in green:
        print(f"PROP {r['game']} | {r['pick']} | {fmt_odds(r['odds'])} {r['book']} | proj {r['proj']} | "
              f"edge {r['edge']} pp | {grade_for(r['market'], LEAGUE, r['edge'])} | {r['event_start_time']}")


if __name__ == "__main__":
    main()
