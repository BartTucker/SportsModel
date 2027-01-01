#!/usr/bin/env python3
"""
Updates the College Football board with clickable deep links.
Covers D1 games including bowls.
"""
import os
import json
import urllib.request
import time
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from pick_reasoning import explain_pick, why_html, start_time_html
from picks_log import grade_for, moneyline_recs, mark_correlated, needs_review
from event_filter import home_edge_for, filter_scheduled, rejection

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

# Hardcoded fallback ratings, used only if cfb/ratings.json is missing or unreadable.
# Live ratings come from cfb/ratings.json, built daily by build_cfb_ratings.py
# from ESPN FBS games (regular season + bowls).
FALLBACK_RATINGS = {
    "Georgia": (32.5, 14.5), "Ohio State": (34.0, 15.0), "Alabama": (33.0, 16.0),
    "Michigan": (31.0, 15.5), "Texas": (33.5, 17.0), "Oregon": (35.0, 18.0),
    "Penn State": (30.5, 16.5), "Notre Dame": (32.0, 17.5), "Clemson": (29.0, 17.0),
    "LSU": (32.5, 20.0), "Florida State": (30.0, 19.0), "USC": (34.0, 22.0),
    "Oklahoma": (33.0, 21.0), "Tennessee": (35.5, 23.0), "Missouri": (30.0, 18.5),
    "Ole Miss": (36.0, 22.5), "Washington": (31.5, 19.5), "Utah": (28.5, 17.0),
    "Kansas State": (29.0, 18.0), "Iowa": (24.0, 14.0), "Wisconsin": (25.5, 16.0),
    "Michigan State": (26.0, 20.0), "Auburn": (28.0, 21.0), "Florida": (29.5, 22.0),
    "Miami": (31.0, 20.5), "NC State": (27.0, 19.0), "Louisville": (30.0, 21.5),
    "Boise State": (32.0, 19.0), "Liberty": (35.0, 20.0), "Tulane": (30.5, 18.5),
    "Memphis": (33.0, 23.0), "SMU": (34.0, 24.0), "James Madison": (36.0, 21.0),
    "Appalachian State": (29.0, 20.0), "Troy": (28.5, 21.0), "South Alabama": (27.0, 22.0),
    "Army": (30.0, 16.0), "Navy": (28.0, 18.0), "Air Force": (26.0, 17.5),
    "BYU": (29.5, 18.5), "Kansas": (28.0, 22.0), "Iowa State": (27.5, 19.5),
    "TCU": (30.0, 23.5), "Baylor": (29.0, 24.0), "Texas Tech": (33.0, 25.0),
    "Oklahoma State": (28.5, 23.0), "West Virginia": (27.0, 24.5), "Cincinnati": (28.0, 22.5),
    "Houston": (29.0, 23.0), "UCF": (31.0, 24.0), "Arizona": (30.0, 25.0),
    "Arizona State": (29.5, 24.0), "Colorado": (32.0, 26.0), "Utah State": (28.0, 23.5),
    "Fresno State": (30.0, 22.0), "San Diego State": (24.0, 18.0), "UNLV": (33.5, 24.5),
    "Oregon State": (26.0, 22.0), "Washington State": (27.5, 23.0), "Stanford": (22.0, 25.0),
    "California": (26.5, 24.0), "UCLA": (25.0, 23.5), "Duke": (28.0, 21.0),
    "North Carolina": (29.0, 23.0), "Virginia": (26.0, 22.5), "Virginia Tech": (25.5, 21.5),
    "Pittsburgh": (27.0, 20.0), "Syracuse": (28.0, 23.5), "Boston College": (25.0, 22.0),
    "Wake Forest": (26.5, 24.0), "Georgia Tech": (27.5, 23.0), "Maryland": (28.0, 24.5),
    "Rutgers": (24.0, 21.0), "Indiana": (26.0, 23.0), "Purdue": (25.0, 26.0),
    "Illinois": (27.0, 20.5), "Minnesota": (25.5, 19.0), "Nebraska": (26.0, 21.0),
    "Northwestern": (22.0, 20.0), "Arkansas": (28.5, 23.5), "Mississippi State": (26.0, 24.0),
    "South Carolina": (27.0, 22.5), "Kentucky": (25.5, 21.0), "Vanderbilt": (26.0, 23.0),
    "Texas A&M": (30.0, 19.0), "Arkansas State": (27.0, 25.0), "Coastal Carolina": (29.0, 23.0),
    "Marshall": (28.0, 22.0), "Georgia Southern": (29.5, 24.0), "Old Dominion": (26.5, 23.5),
}

FALLBACK_ALIASES = {
    "georgia": "Georgia", "ohio state": "Ohio State", "alabama": "Alabama",
    "michigan": "Michigan", "texas": "Texas", "oregon": "Oregon",
    "penn state": "Penn State", "notre dame": "Notre Dame", "clemson": "Clemson",
    "lsu": "LSU", "florida state": "Florida State", "usc": "USC",
    "oklahoma": "Oklahoma", "tennessee": "Tennessee", "missouri": "Missouri",
    "ole miss": "Ole Miss", "washington": "Washington", "utah": "Utah",
    "kansas state": "Kansas State", "iowa": "Iowa", "wisconsin": "Wisconsin",
    "michigan state": "Michigan State", "auburn": "Auburn", "florida": "Florida",
    "miami": "Miami", "nc state": "NC State", "louisville": "Louisville",
    "boise": "Boise State", "liberty": "Liberty", "tulane": "Tulane",
    "memphis": "Memphis", "smu": "SMU", "james madison": "James Madison",
    "appalachian": "Appalachian State", "troy": "Troy", "south alabama": "South Alabama",
    "army": "Army", "navy": "Navy", "air force": "Air Force",
    "byu": "BYU", "kansas": "Kansas", "iowa state": "Iowa State",
    "tcu": "TCU", "baylor": "Baylor", "texas tech": "Texas Tech",
    "oklahoma state": "Oklahoma State", "west virginia": "West Virginia",
    "cincinnati": "Cincinnati", "houston": "Houston", "ucf": "UCF",
    "arizona": "Arizona", "arizona state": "Arizona State", "colorado": "Colorado",
    "utah state": "Utah State", "fresno": "Fresno State",
    "unlv": "UNLV", "oregon state": "Oregon State", "washington state": "Washington State",
    "stanford": "Stanford", "california": "California", "ucla": "UCLA",
    "duke": "Duke", "north carolina": "North Carolina", "virginia": "Virginia",
    "virginia tech": "Virginia Tech", "pittsburgh": "Pittsburgh", "syracuse": "Syracuse",
    "boston college": "Boston College", "wake forest": "Wake Forest",
    "georgia tech": "Georgia Tech", "maryland": "Maryland", "rutgers": "Rutgers",
    "indiana": "Indiana", "purdue": "Purdue", "illinois": "Illinois",
    "minnesota": "Minnesota", "nebraska": "Nebraska", "northwestern": "Northwestern",
    "arkansas": "Arkansas", "mississippi state": "Mississippi State",
    "south carolina": "South Carolina", "kentucky": "Kentucky", "vanderbilt": "Vanderbilt",
    "texas a&m": "Texas A&M",
    "arkansas state": "Arkansas State", "coastal carolina": "Coastal Carolina",
    "marshall": "Marshall", "georgia southern": "Georgia Southern",
    "old dominion": "Old Dominion",
}

HOME = 2.5

FALLBACK_ALIASES.update({
    **{k.lower(): k for k in FALLBACK_RATINGS},
    "miami fl": "Miami", "miami florida": "Miami", "miami fla": "Miami",
    "university of miami": "Miami",
    "app state": "Appalachian State", "appalachian st": "Appalachian State",
    "cal": "California", "pitt": "Pittsburgh", "southern california": "USC",
    "mississippi": "Ole Miss", "louisiana state": "LSU",
    "central florida": "UCF", "brigham young": "BYU",
    "southern methodist": "SMU", "north carolina state": "NC State",
    "texas christian": "TCU",
})

FALLBACK_MASCOTS = {
    "Georgia": "bulldogs", "Ohio State": "buckeyes", "Alabama": "crimson tide", "Michigan": "wolverines",
    "Texas": "longhorns", "Oregon": "ducks", "Penn State": "nittany lions", "Notre Dame": "fighting irish",
    "Clemson": "tigers", "LSU": "tigers", "Florida State": "seminoles", "USC": "trojans",
    "Oklahoma": "sooners", "Tennessee": "volunteers", "Missouri": "tigers", "Ole Miss": "rebels",
    "Washington": "huskies", "Utah": "utes", "Kansas State": "wildcats", "Iowa": "hawkeyes",
    "Wisconsin": "badgers", "Michigan State": "spartans", "Auburn": "tigers", "Florida": "gators",
    "Miami": "hurricanes", "NC State": "wolfpack", "Louisville": "cardinals", "Boise State": "broncos",
    "Liberty": "flames", "Tulane": "green wave", "Memphis": "tigers", "SMU": "mustangs",
    "James Madison": "dukes", "Appalachian State": "mountaineers", "Troy": "trojans", "South Alabama": "jaguars",
    "Army": "black knights", "Navy": "midshipmen", "Air Force": "falcons", "BYU": "cougars",
    "Kansas": "jayhawks", "Iowa State": "cyclones", "TCU": "horned frogs", "Baylor": "bears",
    "Texas Tech": "red raiders", "Oklahoma State": "cowboys", "West Virginia": "mountaineers", "Cincinnati": "bearcats",
    "Houston": "cougars", "UCF": "knights", "Arizona": "wildcats", "Arizona State": "sun devils",
    "Colorado": "buffaloes", "Utah State": "aggies", "Fresno State": "bulldogs", "San Diego State": "aztecs",
    "UNLV": "rebels", "Oregon State": "beavers", "Washington State": "cougars", "Stanford": "cardinal",
    "California": "golden bears", "UCLA": "bruins", "Duke": "blue devils", "North Carolina": "tar heels",
    "Virginia": "cavaliers", "Virginia Tech": "hokies", "Pittsburgh": "panthers", "Syracuse": "orange",
    "Boston College": "eagles", "Wake Forest": "demon deacons", "Georgia Tech": "yellow jackets", "Maryland": "terrapins",
    "Rutgers": "scarlet knights", "Indiana": "hoosiers", "Purdue": "boilermakers", "Illinois": "fighting illini",
    "Minnesota": "golden gophers", "Nebraska": "cornhuskers", "Northwestern": "wildcats", "Arkansas": "razorbacks",
    "Mississippi State": "bulldogs", "South Carolina": "gamecocks", "Kentucky": "wildcats", "Vanderbilt": "commodores",
    "Texas A&M": "aggies", "Arkansas State": "red wolves", "Coastal Carolina": "chanticleers", "Marshall": "thundering herd",
    "Georgia Southern": "eagles", "Old Dominion": "monarchs",
}

MODEL_VERSION = "cfb-v3"  # cfb-v3: ESPN opponent-adjusted FBS ratings from cfb/ratings.json


def _norm_team(name):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("\u2019", "")
    s = re.sub(r"[().,]", " ", s).replace("-", " ")
    s = " ".join(s.split())
    s = re.sub(r"\bst$", "state", s)
    s = re.sub(r"\bst\b(?= )", "state", s)
    return s


def _load_ratings(path="cfb/ratings.json"):
    """Return (ratings, aliases, mascots, built_at). Falls back to hardcoded ratings."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        ratings = {k: (float(v["off"]), float(v["def"])) for k, v in data["teams"].items()}
        if len(ratings) < 100:
            raise ValueError("too few rated teams")
        aliases = {_norm_team(a): k for a, k in data.get("aliases", {}).items()}
        for k in ratings:
            aliases.setdefault(_norm_team(k), k)
        mascots = {k: _norm_team(v) for k, v in data.get("mascots", {}).items()}
        return ratings, aliases, mascots, data.get("built_at", "")
    except Exception as e:
        print(f"Warning: could not load {path} ({e}); using fallback hardcoded ratings")
        aliases = {_norm_team(a): k for a, k in FALLBACK_ALIASES.items()}
        mascots = {k: _norm_team(v) for k, v in FALLBACK_MASCOTS.items()}
        return dict(FALLBACK_RATINGS), aliases, mascots, ""


_LOADED_RATINGS = _load_ratings()
RATINGS = _LOADED_RATINGS[0]
ALIASES = _LOADED_RATINGS[1]
MASCOTS = _LOADED_RATINGS[2]
RATINGS_BUILT_AT = _LOADED_RATINGS[3]
_ALIAS_ORDER = sorted(ALIASES, key=len, reverse=True)
MASCOT_VARIANTS = {"NC State": ("wolfpack", "wolf pack"), "Minnesota": ("golden gophers",),
                   "Tennessee": ("volunteers", "vols"), "Miami (OH)": ("redhawks", "red hawks")}

# Small ESPN injury penalty (injuries.py), applied only when ESPN lists recent
# college football injuries. Loaded once per run in build_recs; empty means no
# adjustment. Turn off with CFB_INJURY_ADJ=0.
INJURY_ADJ = {}


def match_team(name: str):
    """Match a whole school name or alias, optionally followed by its own mascot."""
    n = _norm_team(name)
    if not n:
        return None
    if n == "san diego aztecs":
        return "San Diego State"
    if n in ALIASES:
        return ALIASES[n]
    for a in _ALIAS_ORDER:
        if n.startswith(a + " "):
            k = ALIASES[a]
            rest = n[len(a):].strip()
            mascot = MASCOTS.get(k) or FALLBACK_MASCOTS.get(k)
            if (mascot and (rest == mascot or rest.startswith(mascot + " "))) or rest in MASCOT_VARIANTS.get(k, ()):
                return k
    return None

def _sel_matches(key, sel):
    """True if spread selection sel refers to team key."""
    if not key or not sel:
        return False
    sel = re.sub(r"\s+[+-]?\d+(?:\.\d+)?$", "", str(sel).strip())
    return match_team(sel) == key

def project(home_key, away_key, home_edge=None):
    if not home_key or not away_key or home_key not in RATINGS or away_key not in RATINGS:
        return None
    ho, hd = RATINGS[home_key]
    ao, ad = RATINGS[away_key]
    # Ratings are points per game (offense scored, defense allowed), so a team's
    # points = (team offense + opponent defense allowed) / 2. The old form used
    # (22 - opponent defense), which made a strong defense help the opponent.
    home_pts = (ho + ad) / 2
    away_pts = (ao + hd) / 2
    margin = (home_pts - away_pts) + (HOME if home_edge is None else home_edge)
    total = home_pts + away_pts
    proj = {"exp_margin": round(margin, 1), "exp_total": round(total, 1)}
    if INJURY_ADJ:
        try:
            import injuries
            proj = injuries.apply_adjustments(proj, home_key, away_key, INJURY_ADJ)
        except Exception as e:
            print(f"Warning: CFB injury adjustment not applied ({type(e).__name__})")
    return proj

def fetch_odds():
    base = "https://api.sharpapi.io/api/v1/odds?league=ncaaf&market=point_spread,total_points,moneyline&is_main_line=true&sportsbook=draftkings,fanduel&is_live=false&limit=200&state=pa"
    import urllib.parse
    all_rows = []
    offset = 0
    cursor = None
    max_pages = 10
    has_more = False
    for page in range(max_pages):
        if cursor:
            url = f"{base}&cursor={urllib.parse.quote(str(cursor), safe='')}"
        else:
            url = f"{base}&offset={offset}"
        req = urllib.request.Request(url, headers={"X-API-Key": API_KEY})
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")[:300]
                print(f"HTTP {e.code} attempt {attempt+1}: {body}")
                if e.code == 429 and attempt == 0:
                    print("Waiting 20s for rate limit...")
                    time.sleep(20)
                    continue
                raise
        else:
            raise SystemExit("Odds fetch failed")
        rows = data.get("data", [])
        all_rows.extend(rows)
        pag = data.get("pagination", {})
        has_more = bool(pag.get("has_more"))
        if not has_more or not rows:
            break
        # Use cursors for stable pagination; SharpAPI limits offsets to 500.
        next_cursor = pag.get("next_cursor")
        if next_cursor:
            if next_cursor == cursor:
                print("Warning: SharpAPI repeated an odds pagination cursor")
                break
            cursor = next_cursor
        else:
            offset = pag.get("next_offset", offset + len(rows))
            if offset > 500:
                print("Warning: cannot fetch more odds without a pagination cursor")
                break
        if page < max_pages - 1:
            time.sleep(6)
    if has_more:
        print(f"Warning: stopped fetching odds with more data available ({len(all_rows)} rows)")
    print(f"Fetched {len(all_rows)} odds rows")
    games = {}
    now = datetime.now(timezone.utc)
    for r in all_rows:
        if rejection(r, "cfb", now):
            continue
        away = (r.get("away_team") or "").strip()
        home = (r.get("home_team") or "").strip()
        if away and home:
            games.setdefault(f"{away} @ {home}", (home, away, r.get("event_start_time")))
    for name, (home, away, start) in games.items():
        proj = project(match_team(home), match_team(away))
        if proj:
            edge = home_edge_for({"game": {0: {"event_start_time": start}}}, home, away, "cfb", match_team)
            proj = project(match_team(home), match_team(away), home_edge=edge)
            print(f"CFB game evaluated: {name} | model home margin {proj['exp_margin']} | model total {proj['exp_total']}")
        else:
            print(f"CFB game skipped (missing rating): {name}")
    return all_rows

def build_recs(rows):
    global INJURY_ADJ
    try:
        import injuries
        INJURY_ADJ = injuries.load_cfb_adjustments(match_team)
    except Exception as e:
        print(f"Warning: CFB injury adjustment skipped ({type(e).__name__})")
        INJURY_ADJ = {}
    rows = filter_scheduled(rows, "cfb", match_team)
    events = defaultdict(lambda: defaultdict(dict))

    for r in rows:
        if not r.get("is_main_line"):
            continue
        away = r.get("away_team") or ""
        home = r.get("home_team") or ""
        if not away or not home:
            continue
        name = f"{away} @ {home}"
        mt = r.get("market_type")
        if mt not in ("point_spread", "total_points", "moneyline"):
            continue
        sel = r.get("selection")
        line = r.get("line")
        odds = r.get("odds_american")
        book = r.get("sportsbook")
        deep = r.get("deep_link")
        oid = r.get("id")
        if odds is None:
            continue
        key = (sel, line)
        current = events[name][mt].get(key)
        if current is None or odds > current["odds"]:
            events[name][mt][key] = {"line": line, "odds": odds, "book": book, "deep_link": deep, "id": oid, "sel": sel,
                                     "event_id": r.get("event_id") or "", "event_start_time": r.get("event_start_time") or ""}

    recs = []
    for name, mkts in sorted(events.items()):
        parts = name.split(" @ ")
        if len(parts) != 2:
            continue
        away_full, home_full = parts[0].strip(), parts[1].strip()
        home_key = match_team(home_full)
        away_key = match_team(away_full)
        proj = project(home_key, away_key)
        if not proj:
            continue
        home_edge = home_edge_for(mkts, home_full, away_full, "cfb", match_team)
        if home_edge == 0:
            proj = project(home_key, away_key, home_edge=0.0)
        print(f"CFB home edge: {name} | {home_edge:g}")

        home_spread = away_spread = None
        for (sel, line), p in mkts.get("point_spread", {}).items():
            if _sel_matches(home_key, sel):
                home_spread = p
            elif _sel_matches(away_key, sel):
                away_spread = p

        if home_spread and home_spread.get("line") is not None:
            edge = proj["exp_margin"] + home_spread["line"]
            if edge >= 2.0:
                recs.append({
                    "game": name, "market": "Spread",
                    "pick": f"{home_full} {home_spread['line']:+.1f}",
                    "odds": home_spread["odds"], "book": home_spread["book"],
                    "edge": round(edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}",
                    "deep_link": home_spread["deep_link"],
                    "id": home_spread.get("id"),
                    "line": home_spread["line"], "side": home_full,
                    "event_id": home_spread.get("event_id", ""),
                    "event_start_time": home_spread.get("event_start_time", ""),
                })
            elif edge <= -2.0 and away_spread:
                recs.append({
                    "game": name, "market": "Spread",
                    "pick": f"{away_full} {away_spread['line']:+.1f}",
                    "odds": away_spread["odds"], "book": away_spread["book"],
                    "edge": round(-edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}",
                    "deep_link": away_spread["deep_link"],
                    "id": away_spread.get("id"),
                    "line": away_spread["line"], "side": away_full,
                    "event_id": away_spread.get("event_id", ""),
                    "event_start_time": away_spread.get("event_start_time", ""),
                })

        over = under = None
        for (sel, line), p in mkts.get("total_points", {}).items():
            if "over" in sel.lower():
                over = p
            elif "under" in sel.lower():
                under = p
        if over and under and over.get("line") is not None:
            bt = over["line"]
            mt = proj["exp_total"]
            if mt >= bt + 3.0:
                recs.append({
                    "game": name, "market": "Total",
                    "pick": f"Over {bt}", "odds": over["odds"], "book": over["book"],
                    "edge": round(mt - bt, 1), "note": f"Model total {mt}",
                    "deep_link": over["deep_link"],
                    "id": over.get("id"),
                    "line": bt, "side": "Over",
                    "event_id": over.get("event_id", ""),
                    "event_start_time": over.get("event_start_time", ""),
                })
            elif mt <= bt - 3.0:
                recs.append({
                    "game": name, "market": "Total",
                    "pick": f"Under {bt}", "odds": under["odds"], "book": under["book"],
                    "edge": round(bt - mt, 1), "note": f"Model total {mt}",
                    "deep_link": under["deep_link"],
                    "id": under.get("id"),
                    "line": bt, "side": "Under",
                    "event_id": under.get("event_id", ""),
                    "event_start_time": under.get("event_start_time", ""),
                })

    def _ml_project(name, home_full, away_full, game_rows):
        home_key, away_key = match_team(home_full), match_team(away_full)
        if not project(home_key, away_key):
            return None
        start = next((r.get("event_start_time") for r in game_rows if r.get("event_start_time")), "")
        edge = home_edge_for({"game": {0: {"event_start_time": start}}}, home_full, away_full, "cfb", match_team)
        return home_key, away_key, project(home_key, away_key, home_edge=edge)

    recs.extend(moneyline_recs(rows, "cfb", match_team, _ml_project))

    for r in recs:
        away_full, home_full = [p.strip() for p in r["game"].split(" @ ")]
        home_key, away_key = match_team(home_full), match_team(away_full)
        home_edge = home_edge_for({r["market"]: {0: r}}, home_full, away_full, "cfb", match_team)
        if r["market"] != "Moneyline":
            r["why"] = explain_pick(r, home_key, away_key, project(home_key, away_key, home_edge=home_edge), RATINGS, home_edge, "home field")
        if INJURY_ADJ:
            try:
                import injuries
                injuries.append_note(r, injuries.injury_note(home_key, away_key, INJURY_ADJ))
            except Exception as e:
                print(f"Warning: CFB injury note skipped ({type(e).__name__})")
    recs = mark_correlated(recs, match_team)

    # Sportsbooks may use different spellings for the same teams. Show only
    # one recommendation per event and market, preserving an actual feed name
    # so closing-line capture can still find the game.
    unique = {}
    for i, r in enumerate(recs):
        event = r.get("event_id")
        if not event:
            unique[("row", i)] = r
            continue
        side = r.get("side")
        if r["market"] in ("Spread", "Moneyline"):
            side = match_team(side) or side
        key = (event, r["market"], side)
        prev = unique.get(key)
        if prev is None:
            unique[key] = r
        elif (needs_review(prev) and not needs_review(r)):
            unique[key] = r
        elif needs_review(prev) == needs_review(r):
            if (r["edge"], r["odds"]) > (prev["edge"], prev["odds"]):
                unique[key] = r
    recs = list(unique.values())

    recs.sort(key=lambda x: -x["edge"])
    return recs

def write_html(recs, review=()):
    def fmt(n):
        return f"+{n}" if n > 0 else str(n)

    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>CFB Plays</title>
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
    <h1>College Football – Numbers You Can Bet</h1>
    <div class="meta">Updated """ + updated + """ · Tap anywhere on the card to open the book</div>
    <div class="meta">Grade = size of model edge vs. our cutoff, not a guarantee.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a></p>
"""
    if not recs:
        html += '<div class="empty">No clear edges right now. More games appear as lines post.</div>'
    else:
        for r in recs:
            link = r.get("deep_link") or ""
            if not link or not link.startswith("http"):
                oid = r.get("id")
                if oid:
                    link = f"https://api.sharpapi.io/api/v1/deeplink/{oid}?state=pa"
                else:
                    link = "#"
            elif "state=" not in link:
                sep = "&" if "?" in link else "?"
                link = link + sep + "state=pa"
            html += f'''<a class="play" href="{link}" target="_blank" rel="noopener">
  <div class="pick">{r["pick"]} ({fmt(r["odds"])}) @{r["book"]} <span class="grade">{grade_for(r["market"], "cfb", r["edge"])}</span></div>
  <div class="game">{r["game"]}{start_time_html(r)}</div>
  <div class="details">{r["market"]} · Model edge ~{r["edge"]} {"pp" if r["market"] == "Moneyline" else "pts"} · {r["note"]}</div>
  {why_html(r)}
</a>'''
    if review:
        html += '<div class="review-title">Held for review · edge over 15 pts (total) - 10 pts (spread) - 15 pp (moneyline) · not logged</div>'
        for r in review:
            html += f'<div class="play review">'
            html += f'<div class="pick">REVIEW · {r["pick"]} ({fmt(r["odds"])}) @{r["book"]} <span class="grade">review</span></div>'
            html += f'<div class="game">{r["game"]}{start_time_html(r)}</div>'
            html += f'<div class="details">{r["market"]} · Model edge ~{r["edge"]} {"pp" if r["market"] == "Moneyline" else "pts"} · {r["note"]}</div>'
            html += why_html(r)
            html += '</div>'
    html += """
  <footer>
    Tap anywhere on a card to open the sportsbook with this bet pre-loaded in your bet slip (when the book supports it).<br>
    Ratings are early/rough and will improve. Includes bowls when lines are posted.
  </footer>
</body>
</html>
"""
    from final_section import final_section_html
    html = html.replace("  <footer>", "  " + final_section_html("cfb") + "  <footer>", 1)
    Path("cfb/board.html").write_text(html)
    print(f"Wrote cfb/board.html with {len(recs)} plays")

if __name__ == "__main__":
    from picks_log import save_picks
    Path("cfb").mkdir(exist_ok=True)
    rows = fetch_odds()
    recs = build_recs(rows)
    from picks_log import split_review
    recs, review = split_review(recs)
    write_html(recs, review)
    save_picks("cfb", MODEL_VERSION, recs)
    from close_lines import update_closing
    update_closing("cfb", rows)
