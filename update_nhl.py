#!/usr/bin/env python3
"""NHL plays board (nhl-v0): moneyline, puck line (+/-1.5) and total goals.

Data (free sources only):
  - SharpAPI free tier: DraftKings + FanDuel NHL moneyline, puck_line and
    total_goals rows (typically 1 page = 1 request per update).
  - nhl/ratings.json: daily ESPN-built opponent-adjusted regulation goals
    for/against, empirical home-ice edge, and shrunk OT/SO home win prob.
  - ESPN public NHL injuries endpoint for Out/IR player notes (fails open).

Pricing:
  - Expected regulation goals for home and away teams -> Poisson score matrix
    with empty-net / extra-attacker adjustment on 1-goal regulation outcomes
    and +1 goal on OT/SO ties (build_nhl_ratings.price_nhl_game).
  - Edges are probability percentage points vs each book's no-vig probability
    for all three markets (moneyline, puck line, total goals).
  - Cutoff: 4.0 pp; held for review above 15.0 pp. Starting goalies are not
    modeled and every pick's reasoning notes that.
"""
import json
import math
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from build_nhl_ratings import (
    EN_SCORE,
    EN_TIE,
    price_nhl_game,
    total_probs,
)
from nhl_goalies import (
    decide_basis,
    goalie_delta,
    parse_starters,
    starter_used,
)
from event_filter import filter_scheduled
from final_section import final_section_html
from pick_reasoning import start_time_html, why_html
from picks_log import (
    grade_for,
    implied_prob,
    novig_prob,
    save_picks,
    split_review,
)

LEAGUE = "nhl"
MODEL_VERSION = "nhl-v0"
RATINGS_FILE = Path("nhl/ratings.json")
BOARD_FILE = Path("nhl/board.html")
INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries"
EDGE_CUTOFF = 4.0     # percentage points
REVIEW_LIMIT = 15.0   # percentage points
MAX_PAGES = 3
PAGE_PAUSE = 6

# Canonical ESPN display names -> known aliases (nicknames, DK prefixes, codes).
NHL_TEAMS = {
    "Anaheim Ducks": ("ducks", "ana", "anaheim", "ana ducks"),
    "Boston Bruins": ("bruins", "bos", "boston", "bos bruins"),
    "Buffalo Sabres": ("sabres", "buf", "buffalo", "buf sabres"),
    "Calgary Flames": ("flames", "cgy", "calgary", "cgy flames"),
    "Carolina Hurricanes": ("hurricanes", "car", "carolina", "car hurricanes", "canes"),
    "Chicago Blackhawks": ("blackhawks", "chi", "chicago", "chi blackhawks", "hawks"),
    "Colorado Avalanche": ("avalanche", "col", "colorado", "col avalanche", "avs"),
    "Columbus Blue Jackets": ("blue jackets", "cbj", "columbus", "cbj blue jackets"),
    "Dallas Stars": ("stars", "dal", "dallas", "dal stars"),
    "Detroit Red Wings": ("red wings", "det", "detroit", "det red wings"),
    "Edmonton Oilers": ("oilers", "edm", "edmonton", "edm oilers"),
    "Florida Panthers": ("panthers", "fla", "florida", "fla panthers"),
    "Los Angeles Kings": ("kings", "la", "lak", "los angeles", "la kings", "lak kings"),
    "Minnesota Wild": ("wild", "min", "minnesota", "min wild"),
    "Montreal Canadiens": ("canadiens", "mtl", "mon", "montreal", "mtl canadiens", "habs"),
    "Nashville Predators": ("predators", "nsh", "nas", "nashville", "nsh predators", "preds"),
    "New Jersey Devils": ("devils", "nj", "njd", "new jersey", "nj devils", "njd devils"),
    "New York Islanders": ("islanders", "nyi", "ny islanders", "nyi islanders", "isles"),
    "New York Rangers": ("rangers", "nyr", "ny rangers", "nyr rangers"),
    "Ottawa Senators": ("senators", "ott", "ottawa", "ott senators", "sens"),
    "Philadelphia Flyers": ("flyers", "phi", "philadelphia", "phi flyers"),
    "Pittsburgh Penguins": ("penguins", "pit", "pittsburgh", "pit penguins", "pens"),
    "San Jose Sharks": ("sharks", "sj", "sjs", "san jose", "sj sharks", "sjs sharks"),
    "Seattle Kraken": ("kraken", "sea", "seattle", "sea kraken"),
    "St. Louis Blues": ("blues", "stl", "st louis", "st. louis", "stl blues", "st louis blues"),
    "Tampa Bay Lightning": ("lightning", "tb", "tbl", "tampa bay", "tb lightning", "tbl lightning", "bolts"),
    "Toronto Maple Leafs": ("maple leafs", "tor", "toronto", "tor maple leafs", "leafs"),
    "Utah Mammoth": ("mammoth", "uta", "utah", "uta mammoth", "utah hockey club", "utah hc", "uta hockey club"),
    "Vancouver Canucks": ("canucks", "van", "vancouver", "van canucks"),
    "Vegas Golden Knights": ("golden knights", "vgk", "vegas", "vgk golden knights", "las vegas golden knights"),
    "Washington Capitals": ("capitals", "wsh", "was", "washington", "wsh capitals", "was capitals", "caps"),
    "Winnipeg Jets": ("jets", "wpg", "winnipeg", "wpg jets"),
}


def _norm_team(name):
    t = str(name or "").lower().replace("é", "e").replace(".", " ").replace("-", " ")
    return " ".join(t.split())


_TEAM_LOOKUP = {
    _norm_team(alias): canon
    for canon, aliases in NHL_TEAMS.items()
    for alias in (canon,) + aliases
}


def match_team(name):
    """Map an NHL team string (ESPN, DraftKings, FanDuel) to canonical display name."""
    n = _norm_team(name)
    if not n:
        return None
    if n in _TEAM_LOOKUP:
        return _TEAM_LOOKUP[n]
    for alias, canon in sorted(_TEAM_LOOKUP.items(), key=lambda kv: -len(kv[0])):
        if len(alias) >= 4 and (alias in n or n in alias):
            return canon
    return None


def load_ratings(path=RATINGS_FILE):
    default = {
        "built_at": "",
        "league_avg_goals": 3.05,
        "home_edge": 0.15,
        "ot_home_prob": 0.52,
        "en_score": EN_SCORE,
        "en_tie": EN_TIE,
        "teams": {k: {"gf": 3.05, "ga": 3.05, "gp": 0} for k in NHL_TEAMS},
    }
    p = Path(path)
    if not p.exists():
        print(f"Warning: {p} not found; using league-average fallback ratings")
        return default
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not data.get("teams"):
            raise ValueError("empty teams")
        return data
    except Exception as e:
        print(f"Warning: could not load {p} ({e}); using fallback ratings")
        return default


def fetch_injuries():
    """Fetch Out / IR players per canonical NHL team from ESPN (fails open)."""
    out = {}
    try:
        req = urllib.request.Request(INJURIES_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp)
    except Exception as e:
        print(f"Note: ESPN NHL injuries unavailable ({type(e).__name__}); continuing without injury notes")
        return out

    for team_entry in data.get("injuries") or []:
        canon = match_team(team_entry.get("displayName") or "")
        if not canon:
            continue
        names = []
        for item in team_entry.get("injuries") or []:
            st = str(item.get("status") or "").strip().lower()
            if st not in ("out", "injured reserve", "ir", "suspension", "suspended"):
                continue
            ath = item.get("athlete") or {}
            nm = ath.get("shortName") or ath.get("displayName") or ""
            pos = ((ath.get("position") or {}).get("abbreviation") or "").upper()
            if nm:
                names.append(f"{nm} ({pos})" if pos else nm)
        if names:
            out[canon] = names
    return out


def fetch_odds():
    api_key = os.environ.get("SHARPAPI_KEY", "")
    if not api_key:
        raise SystemExit("SHARPAPI_KEY environment variable is required")
    base = (
        "https://api.sharpapi.io/api/v1/odds?league=nhl"
        "&market=moneyline,puck_line,total_goals&is_main_line=true"
        "&sportsbook=draftkings,fanduel&is_live=false&limit=200&state=pa"
    )
    all_rows = []
    cursor = None
    requests_made = 0
    for page in range(MAX_PAGES):
        if page > 0:
            time.sleep(PAGE_PAUSE)
        url = base + (f"&cursor={urllib.parse.quote(str(cursor), safe='')}" if cursor else "")
        req = urllib.request.Request(url, headers={"X-API-Key": api_key})
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.load(resp)
                requests_made += 1
                break
            except urllib.error.HTTPError as e:
                requests_made += 1
                body = e.read().decode("utf-8", errors="replace")[:200]
                print(f"NHL odds HTTP {e.code} attempt {attempt + 1}: {body}")
                if e.code == 429 and attempt == 0:
                    time.sleep(20)
                    continue
                raise
        rows = data.get("data") or []
        all_rows.extend(rows)
        pag = data.get("pagination") or {}
        if not pag.get("has_more") or not rows:
            break
        nxt = pag.get("next_cursor")
        if not nxt or nxt == cursor:
            break
        cursor = nxt

    print(f"Fetched {len(all_rows)} NHL odds rows in {requests_made} SharpAPI request(s)")
    return all_rows


def normalize_rows(rows):
    """Keep only main pregame moneyline, puck_line, total_goals rows with canonical team names."""
    out = []
    for r in rows:
        mt = r.get("market_type")
        if mt not in ("moneyline", "puck_line", "total_goals"):
            continue
        if not r.get("is_main_line") or r.get("is_live"):
            continue
        h = match_team(r.get("home_team"))
        a = match_team(r.get("away_team"))
        if not h or not a or h == a:
            continue
        row = dict(r)
        row["home_team"] = h
        row["away_team"] = a
        out.append(row)
    return out


def project_matchup(home_key, away_key, ratings, neutral=False, home_goalie_delta=0.0, away_goalie_delta=0.0):
    teams = ratings.get("teams") or {}
    if home_key not in teams or away_key not in teams:
        return None
    H, A = teams[home_key], teams[away_key]
    lg = float(ratings.get("league_avg_goals", 3.05))
    he = 0.0 if neutral else float(ratings.get("home_edge", 0.15))
    ot_p = float(ratings.get("ot_home_prob", 0.52))
    en_s = float(ratings.get("en_score", EN_SCORE))
    en_t = float(ratings.get("en_tie", EN_TIE))
    # A team's starting goalie changes the goals its opponent is expected to score.
    lh = max(0.5, float(H["gf"]) + float(A["ga"]) - lg + he / 2.0 + float(away_goalie_delta or 0.0))
    la = max(0.5, float(A["gf"]) + float(H["ga"]) - lg - he / 2.0 + float(home_goalie_delta or 0.0))
    return price_nhl_game(lh, la, ot_home_prob=ot_p, en_score=en_s, en_tie=en_t)


def _side_of_row(r, home_key, away_key):
    st = str(r.get("selection_type") or "").strip().lower()
    if st in ("home", "away", "over", "under"):
        return st
    sel = str(r.get("selection") or "").strip()
    if sel.lower() in ("over", "under"):
        return sel.lower()
    k = match_team(re.sub(r"\s+[+-]?\d+(?:\.\d+)?$", "", sel))
    if k == home_key and k != away_key:
        return "home"
    if k == away_key and k != home_key:
        return "away"
    return None


def _injury_note(home_key, away_key, injuries):
    parts = []
    for team in (away_key, home_key):
        lst = injuries.get(team) or []
        if lst:
            shown = ", ".join(lst[:3])
            more = f" +{len(lst) - 3}" if len(lst) > 3 else ""
            short = team.split()[-1]
            parts.append(f"{short} Out: {shown}{more}")
    return (" · ".join(parts) + ".") if parts else ""


def _fmt_odds(o):
    o = float(o)
    return f"+{int(round(o))}" if o > 0 else f"{int(round(o))}"


def _build_why(market, pick, model_p, mkt_p, proj, home_key, away_key, injuries):
    base = (
        f"Model projects {away_key.split()[-1]} {proj['la']:.2f} – {home_key.split()[-1]} {proj['lh']:.2f} "
        f"reg goals (exp final total {proj['exp_total']:.2f}). "
        f"{pick}: model {model_p * 100:.1f}% vs market {mkt_p * 100:.1f}% no-vig."
    )
    inj = _injury_note(home_key, away_key, injuries)
    tail = "Starting goalies not modeled."
    return " ".join(p for p in (base, inj, tail) if p)


def _goalie_tail(info):
    basis = info.get("basis")
    bits = []
    for side in ("away", "home"):
        st = info.get(side)
        if st and st.get("name"):
            label = "confirmed" if st.get("status") == "confirmed" else (st.get("status") or "listed")
            d = info.get(side + "_delta") or 0.0
            bits.append(f"{st['name']} ({label}, {d:+.2f} goals to opponent)")
    who = "; ".join(bits) if bits else "no starter listed"
    if basis == "confirmed":
        return f"Goalies confirmed: {who}."
    if basis == "probable":
        return f"Probable starters used within 30 min of puck drop: {who}."
    if basis == "team_average":
        return "No starting goalies listed by 30 min before puck drop; team-average goalies used."
    return f"Tentative — waiting on starting goalies. Listed: {who}."


def _best_row(candidates):
    return max(candidates, key=lambda r: float(r["odds_american"]))


def build_recs(rows, ratings=None, injuries=None, now=None, starters=None):
    ratings = ratings or load_ratings()
    injuries = injuries if injuries is not None else {}
    starters = starters if starters is not None else {}
    goalies = ratings.get("goalies") or {}
    now = now or datetime.now(timezone.utc)
    game_goalies = {}
    norm = normalize_rows(rows)
    filtered = filter_scheduled(norm, LEAGUE, match_team=match_team, now=now)

    games = {}
    for r in filtered:
        key = f"{r['away_team']} @ {r['home_team']}"
        g = games.setdefault(key, {
            "home": r["home_team"],
            "away": r["away_team"],
            "rows": [],
        })
        g["rows"].append(r)

    best = {}

    def consider(rec_key, rec):
        prev = best.get(rec_key)
        if prev is None or (rec["edge"], float(rec["odds"])) > (prev["edge"], float(prev["odds"])):
            best[rec_key] = rec

    for game_name, info in sorted(games.items()):
        home_key, away_key = info["home"], info["away"]
        ginfo = starters.get((away_key, home_key)) or {}
        start = ginfo.get("start")
        if not start:
            start = next((r.get("event_start_time") for r in info["rows"] if r.get("event_start_time")), None)
        basis = decide_basis(start, now, ginfo.get("home"), ginfo.get("away"))
        home_delta = away_delta = 0.0
        if starter_used(ginfo.get("home"), basis):
            home_delta, _ = goalie_delta(goalies, home_key, (ginfo.get("home") or {}).get("id"))
        if starter_used(ginfo.get("away"), basis):
            away_delta, _ = goalie_delta(goalies, away_key, (ginfo.get("away") or {}).get("id"))
        game_goalies[game_name] = {
            "basis": basis,
            "home": ginfo.get("home"),
            "away": ginfo.get("away"),
            "home_delta": home_delta,
            "away_delta": away_delta,
            "start": start,
        }
        proj = project_matchup(
            home_key, away_key, ratings,
            home_goalie_delta=home_delta, away_goalie_delta=away_delta,
        )
        if not proj:
            continue

        by_book = {}
        for r in info["rows"]:
            b = (r.get("sportsbook") or "").lower()
            if b not in ("draftkings", "fanduel"):
                continue
            if implied_prob(r.get("odds_american")) is None:
                continue
            by_book.setdefault(b, []).append(r)

        for book, brows in by_book.items():
            # 1. Moneyline (includes OT/SO)
            ml_rows = [r for r in brows if r.get("market_type") == "moneyline"]
            ml_home = [r for r in ml_rows if _side_of_row(r, home_key, away_key) == "home"]
            ml_away = [r for r in ml_rows if _side_of_row(r, home_key, away_key) == "away"]
            if ml_home and ml_away:
                rh, ra = _best_row(ml_home), _best_row(ml_away)
                oh, oa = float(rh["odds_american"]), float(ra["odds_american"])
                for side_name, row, opp_o, mp in (
                    (home_key, rh, oa, proj["p_home_ml"]),
                    (away_key, ra, oh, proj["p_away_ml"]),
                ):
                    o = float(row["odds_american"])
                    mkt_p = novig_prob(o, opp_o)
                    if mkt_p is None:
                        continue
                    edge = round((mp - mkt_p) * 100.0, 1)
                    if edge >= EDGE_CUTOFF:
                        pick = f"{side_name} ML"
                        consider((game_name, "Moneyline", side_name), {
                            "league": LEAGUE,
                            "game": game_name,
                            "market": "Moneyline",
                            "pick": pick,
                            "side": side_name,
                            "line": int(round(o)),
                            "odds": int(round(o)),
                            "ml_opp_odds": int(round(opp_o)),
                            "book": book,
                            "edge": edge,
                            "note": f"Model {mp * 100:.1f}% vs {mkt_p * 100:.1f}% no-vig (incl. OT/SO)",
                            "why": _build_why("Moneyline", pick, mp, mkt_p, proj, home_key, away_key, injuries),
                            "id": row.get("id", ""),
                            "deep_link": row.get("deep_link", ""),
                            "event_id": row.get("event_id", ""),
                            "event_start_time": row.get("event_start_time", ""),
                        })

            # 2. Puck Line (+/-1.5, includes OT/SO)
            pl_rows = [r for r in brows if r.get("market_type") == "puck_line" and r.get("line") is not None]
            pl_home = [r for r in pl_rows if _side_of_row(r, home_key, away_key) == "home"]
            pl_away = [r for r in pl_rows if _side_of_row(r, home_key, away_key) == "away"]
            if pl_home and pl_away:
                rh, ra = _best_row(pl_home), _best_row(pl_away)
                lh_line, la_line = float(rh["line"]), float(ra["line"])
                if abs(lh_line + la_line) < 1e-6 and abs(abs(lh_line) - 1.5) < 1e-6:
                    oh, oa = float(rh["odds_american"]), float(ra["odds_american"])
                    p_h = proj["p_home_m15"] if lh_line < 0 else proj["p_home_p15"]
                    p_a = proj["p_away_m15"] if la_line < 0 else proj["p_away_p15"]
                    for side_name, row, line_val, opp_o, mp in (
                        (home_key, rh, lh_line, oa, p_h),
                        (away_key, ra, la_line, oh, p_a),
                    ):
                        o = float(row["odds_american"])
                        mkt_p = novig_prob(o, opp_o)
                        if mkt_p is None:
                            continue
                        edge = round((mp - mkt_p) * 100.0, 1)
                        if edge >= EDGE_CUTOFF:
                            pick = f"{side_name} {line_val:+g}"
                            consider((game_name, "Spread", side_name), {
                                "league": LEAGUE,
                                "game": game_name,
                                "market": "Spread",
                                "pick": pick,
                                "side": side_name,
                                "line": line_val,
                                "odds": int(round(o)),
                                "book": book,
                                "edge": edge,
                                "note": f"Puck line · Model {mp * 100:.1f}% vs {mkt_p * 100:.1f}% no-vig",
                                "why": _build_why("Spread", pick, mp, mkt_p, proj, home_key, away_key, injuries),
                                "id": row.get("id", ""),
                                "deep_link": row.get("deep_link", ""),
                                "event_id": row.get("event_id", ""),
                                "event_start_time": row.get("event_start_time", ""),
                            })

            # 3. Total Goals (includes OT/SO)
            tot_rows = [r for r in brows if r.get("market_type") == "total_goals" and r.get("line") is not None]
            tot_over = [r for r in tot_rows if _side_of_row(r, home_key, away_key) == "over"]
            tot_under = [r for r in tot_rows if _side_of_row(r, home_key, away_key) == "under"]
            if tot_over and tot_under:
                ro, ru = _best_row(tot_over), _best_row(tot_under)
                lo, lu = float(ro["line"]), float(ru["line"])
                if abs(lo - lu) < 1e-6:
                    oo, ou = float(ro["odds_american"]), float(ru["odds_american"])
                    p_ov, p_un, _ = total_probs(proj["total_dist"], lo)
                    for side_name, row, opp_o, mp in (
                        ("Over", ro, ou, p_ov),
                        ("Under", ru, oo, p_un),
                    ):
                        o = float(row["odds_american"])
                        mkt_p = novig_prob(o, opp_o)
                        if mkt_p is None:
                            continue
                        edge = round((mp - mkt_p) * 100.0, 1)
                        if edge >= EDGE_CUTOFF:
                            pick = f"{side_name} {lo:g}"
                            consider((game_name, "Total", side_name), {
                                "league": LEAGUE,
                                "game": game_name,
                                "market": "Total",
                                "pick": pick,
                                "side": side_name,
                                "line": lo,
                                "odds": int(round(o)),
                                "book": book,
                                "edge": edge,
                                "note": f"Model total {proj['exp_total']:.2f} · {mp * 100:.1f}% vs {mkt_p * 100:.1f}% no-vig",
                                "why": _build_why("Total", pick, mp, mkt_p, proj, home_key, away_key, injuries),
                                "id": row.get("id", ""),
                                "deep_link": row.get("deep_link", ""),
                                "event_id": row.get("event_id", ""),
                                "event_start_time": row.get("event_start_time", ""),
                            })

    recs = sorted(best.values(), key=lambda x: -x["edge"])
    for rec in recs:
        info = game_goalies.get(rec["game"]) or {"basis": "tentative"}
        rec["goalie_basis"] = info.get("basis") or "tentative"
        rec["goalie_note"] = _goalie_tail(info)
        if rec.get("why"):
            rec["why"] = rec["why"].replace("Starting goalies not modeled.", rec["goalie_note"])
    return recs


def write_html(recs, review=(), ratings=None, tentative=()):
    def fmt(n):
        return f"+{n}" if n > 0 else str(n)

    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cal = (ratings or {}).get("calibration") or {}
    cal_note = ""
    if cal.get("ml_slope") is not None:
        cal_note = f" · ML slope {cal['ml_slope']}"
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>NHL Plays</title>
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
    .tentative { border:1px dashed var(--amber); }
    .tentative .pick { color:var(--amber); }
    .tentative-title { color:var(--amber); font-size:0.9rem; margin:16px 0 8px; }
    .empty { text-align:center; color:var(--muted); padding:30px 10px; }
    footer { margin-top:18px; font-size:0.72rem; color:var(--muted); text-align:center; }
    a { color:var(--muted); }
  </style>
</head>
<body>
  <header>
    <h1>NHL – Numbers You Can Bet</h1>
    <div class="meta">Updated """ + updated + """ · Tap anywhere on the card to open the book</div>
    <div class="meta">Grade = size of model edge vs. our 4 pp cutoff, not a guarantee. Plays stay tentative until both starting goalies are confirmed""" + escape(cal_note) + """.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a> · <a href="../record.html">Record</a></p>
"""
    if not recs and not tentative:
        html += '<div class="empty">No clear edges right now. More games appear as lines post.</div>'
    else:
        for r in recs:
            link = r.get("deep_link") or ""
            if not link or not link.startswith("http"):
                oid = r.get("id")
                link = f"https://api.sharpapi.io/api/v1/deeplink/{oid}?state=pa" if oid else "#"
            elif "state=" not in link:
                sep = "&" if "?" in link else "?"
                link = link + sep + "state=pa"
            mkt_label = "Puck Line" if r["market"] == "Spread" else r["market"]
            html += f'''<a class="play" href="{escape(link)}" target="_blank" rel="noopener">
  <div class="pick">{escape(r["pick"])} ({fmt(r["odds"])}) @{escape(r["book"])} <span class="grade">{escape(grade_for(r["market"], LEAGUE, r["edge"]))}</span></div>
  <div class="game">{escape(r["game"])}{start_time_html(r)}</div>
  <div class="details">{escape(mkt_label)} · Model edge ~{r["edge"]} pp · {escape(r["note"])}</div>
  {why_html(r)}
</a>'''
    if tentative:
        html += '<div class="tentative-title">Tentative — waiting on starting goalies · not logged</div>'
        for r in tentative:
            mkt_label = "Puck Line" if r["market"] == "Spread" else r["market"]
            html += '<div class="play tentative">'
            html += f'<div class="pick">Tentative — waiting on starting goalies · {escape(r["pick"])} ({fmt(r["odds"])}) @{escape(r["book"])} <span class="grade">{escape(grade_for(r["market"], LEAGUE, r["edge"]))}</span></div>'
            html += f'<div class="game">{escape(r["game"])}{start_time_html(r)}</div>'
            html += f'<div class="details">{escape(mkt_label)} · Model edge ~{r["edge"]} pp · {escape(r["note"])}</div>'
            html += why_html(r)
            html += '</div>'
    if review:
        html += '<div class="review-title">Held for review · edge over 15 pp · not logged</div>'
        for r in review:
            mkt_label = "Puck Line" if r["market"] == "Spread" else r["market"]
            html += '<div class="play review">'
            html += f'<div class="pick">REVIEW · {escape(r["pick"])} ({fmt(r["odds"])}) @{escape(r["book"])} <span class="grade">review</span></div>'
            html += f'<div class="game">{escape(r["game"])}{start_time_html(r)}</div>'
            html += f'<div class="details">{escape(mkt_label)} · Model edge ~{r["edge"]} pp · {escape(r["note"])}</div>'
            html += why_html(r)
            html += '</div>'
    html += """
  <footer>
    Tap anywhere on a card to open the sportsbook with this bet pre-loaded in your bet slip (when the book supports it).<br>
    Poisson goal model (nhl-v0) · Team ratings refresh daily from ESPN regular-season results.
  </footer>
</body>
</html>
"""
    html = html.replace("  <footer>", "  " + final_section_html(LEAGUE) + "  <footer>", 1)
    BOARD_FILE.parent.mkdir(parents=True, exist_ok=True)
    BOARD_FILE.write_text(html, encoding="utf-8")
    print(f"Wrote {BOARD_FILE} with {len(recs)} plays ({len(tentative)} tentative, {len(review)} held for review)")


GOALIE_LOG = Path("nhl/goalie_log.csv")
GOALIE_FLAG = "goalie_change"


def fetch_starters(now=None):
    """ESPN probable/confirmed starters for today and tomorrow (ET)."""
    from zoneinfo import ZoneInfo
    from nhl_goalies import fetch_json
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ZoneInfo("America/New_York")).date()
    games = {}
    for day in (et, et + __import__("datetime").timedelta(days=1)):
        try:
            data = fetch_json(
                "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard?dates="
                + day.strftime("%Y%m%d") + "&limit=200"
            )
        except Exception as e:
            print(f"Note: ESPN NHL starters unavailable for {day} ({type(e).__name__})")
            continue
        games.update(parse_starters(data, match_team))
    print(f"ESPN NHL starter listings: {len(games)} games")
    return games


def _logged_market_prob(row, norm_rows):
    """No-vig market probability of the logged side at the logged line, current prices preferred."""
    market = row.get("market")
    odds = implied_prob(row.get("odds"))
    game = row.get("game") or ""
    book = (row.get("book") or "").lower()
    parts = game.split(" @ ")
    if len(parts) != 2:
        return odds
    away, home = parts[0].strip(), parts[1].strip()
    side = side_of_pick(market, row.get("pick") or "")
    line = None
    try:
        line = float(row.get("line"))
    except (TypeError, ValueError):
        pass
    mt = {"Moneyline": "moneyline", "Spread": "puck_line", "Total": "total_goals"}.get(market)
    cands = []
    for r in norm_rows:
        if r.get("market_type") != mt:
            continue
        if (r.get("away_team") or "") != away or (r.get("home_team") or "") != home:
            continue
        if implied_prob(r.get("odds_american")) is None:
            continue
        cands.append(r)
    books = [book] + [b for b in ("draftkings", "fanduel") if b != book]
    for b in books:
        at = [r for r in cands if (r.get("sportsbook") or "").lower() == b]
        if market == "Total":
            same = [r for r in at if r.get("line") is not None and line is not None and abs(float(r["line"]) - line) < 1e-6]
            over = [r for r in same if _side_of_row(r, home, away) == "over"]
            under = [r for r in same if _side_of_row(r, home, away) == "under"]
            if over and under:
                po = novig_prob(over[0]["odds_american"], under[0]["odds_american"])
                if po is None:
                    continue
                return po if side.lower() == "over" else 1.0 - po
        elif market == "Spread":
            same = [r for r in at if r.get("line") is not None and line is not None and abs(float(r["line"]) - line) < 1e-6]
            mine = [r for r in same if _team_side(r, side, home, away)]
            opp = [r for r in at if r.get("line") is not None and line is not None and abs(float(r["line"]) + line) < 1e-6 and not _team_side(r, side, home, away)]
            if mine and opp:
                return novig_prob(mine[0]["odds_american"], opp[0]["odds_american"])
        elif market == "Moneyline":
            mine = [r for r in at if _team_side(r, side, home, away)]
            opp = [r for r in at if not _team_side(r, side, home, away)]
            if mine and opp:
                return novig_prob(mine[0]["odds_american"], opp[0]["odds_american"])
    if market == "Moneyline" and row.get("ml_opp_odds"):
        return novig_prob(row.get("odds"), row.get("ml_opp_odds"))
    # Without the other side's price, a vigged implied probability would understate the edge.
    return None


def side_of_pick(market, pick):
    from picks_log import side_of
    return side_of(market, pick)


def _team_side(r, side, home, away):
    st = _side_of_row(r, home, away)
    if side == home:
        return st == "home"
    if side == away:
        return st == "away"
    return False


def _model_prob_for_logged(row, proj):
    market = row.get("market")
    parts = (row.get("game") or "").split(" @ ")
    away, home = parts[0].strip(), parts[1].strip()
    side = side_of_pick(market, row.get("pick") or "")
    if market == "Moneyline":
        return proj["p_home_ml"] if side == home else proj["p_away_ml"] if side == away else None
    if market == "Spread":
        try:
            line = float(row.get("line"))
        except (TypeError, ValueError):
            return None
        if side == home:
            return proj["p_home_m15"] if line < 0 else proj["p_home_p15"]
        if side == away:
            return proj["p_away_m15"] if line < 0 else proj["p_away_p15"]
        return None
    if market == "Total":
        try:
            line = float(row.get("line"))
        except (TypeError, ValueError):
            return None
        p_ov, p_un, _ = total_probs(proj["total_dist"], line)
        return p_ov if side.lower() == "over" else p_un
    return None


def review_logged_goalie_picks(ratings, starters, norm_rows, now=None):
    """Flag earlier nhl-v0 picks that no longer qualify once goalies are usable."""
    from picks_log import read_rows, write_rows, PICKS_FILE
    now = now or datetime.now(timezone.utc)
    rows = read_rows()
    changed = []
    for row in rows:
        if (row.get("league") or "").strip().lower() != LEAGUE:
            continue
        if (row.get("flag") or "").strip():
            continue
        if (row.get("result") or "").strip():
            continue
        parts = (row.get("game") or "").split(" @ ")
        if len(parts) != 2:
            continue
        away, home = parts[0].strip(), parts[1].strip()
        ginfo = starters.get((away, home)) or {}
        start = row.get("event_start_time") or ginfo.get("start")
        start_dt = None
        if start:
            try:
                start_dt = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
            except ValueError:
                start_dt = None
        if start_dt is not None and now >= start_dt:
            continue  # do not rewrite a pick after puck drop
        basis = decide_basis(start, now, ginfo.get("home"), ginfo.get("away"))
        if basis == "tentative":
            continue
        goalies = ratings.get("goalies") or {}
        home_delta = away_delta = 0.0
        if starter_used(ginfo.get("home"), basis):
            home_delta, _ = goalie_delta(goalies, home, (ginfo.get("home") or {}).get("id"))
        if starter_used(ginfo.get("away"), basis):
            away_delta, _ = goalie_delta(goalies, away, (ginfo.get("away") or {}).get("id"))
        proj = project_matchup(home, away, ratings, home_goalie_delta=home_delta, away_goalie_delta=away_delta)
        if not proj:
            continue
        mp = _model_prob_for_logged(row, proj)
        mkt = _logged_market_prob(row, norm_rows)
        if mp is None or mkt is None:
            print(f"NHL goalie review skipped (missing probability): {row.get('game')} | {row.get('pick')}")
            continue
        edge = round((mp - mkt) * 100.0, 1)
        qualifies = EDGE_CUTOFF <= edge <= REVIEW_LIMIT
        print(
            f"NHL goalie review: {row.get('game')} | {row.get('pick')} | basis={basis} | "
            f"edge={edge} pp | {'keep' if qualifies else 'flag goalie_change'}"
        )
        if not qualifies:
            row["flag"] = GOALIE_FLAG
            changed.append((row, basis, edge))
    if changed:
        write_rows(rows)
        GOALIE_LOG.parent.mkdir(parents=True, exist_ok=True)
        new_file = not GOALIE_LOG.exists()
        with GOALIE_LOG.open("a", encoding="utf-8", newline="") as f:
            if new_file:
                f.write("timestamp_utc,pick_id,game,pick,basis,edge_pp,flag\n")
            stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            for row, basis, edge in changed:
                f.write(
                    f"{stamp},{row.get('pick_id','')},{row.get('game','')},{row.get('pick','')},"
                    f"{basis},{edge},{GOALIE_FLAG}\n"
                )
        print(f"Flagged {len(changed)} NHL pick(s) as {GOALIE_FLAG}")
    return changed


def main():
    Path("nhl").mkdir(exist_ok=True)
    ratings = load_ratings()
    injuries = fetch_injuries()
    raw_rows = fetch_odds()
    norm_rows = normalize_rows(raw_rows)
    starters = fetch_starters()
    recs = build_recs(norm_rows, ratings=ratings, injuries=injuries, starters=starters)
    recs, review = split_review(recs)
    tentative = [r for r in recs if r.get("goalie_basis") == "tentative"]
    ready = [r for r in recs if r.get("goalie_basis") != "tentative"]
    write_html(ready, review, ratings=ratings, tentative=tentative)
    review_logged_goalie_picks(ratings, starters, norm_rows)
    save_picks(LEAGUE, MODEL_VERSION, ready)
    from close_lines import update_closing
    update_closing(LEAGUE, norm_rows)


if __name__ == "__main__":
    main()
