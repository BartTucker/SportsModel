#!/usr/bin/env python3
"""
Updates the College Basketball board with clickable deep links.
"""
import os
import json
import math
import urllib.request
import time
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from pick_reasoning import explain_pick, why_html, start_time_html
from picks_log import grade_for, moneyline_recs, mark_correlated, CBB_V2_EDGE_CUTOFFS
from event_filter import home_edge_for, filter_scheduled

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

# Ratings come from cbb/ratings.json, built daily by build_cbb_ratings.py from
# ESPN's free public D1 scoreboards and box scores (opponent-adjusted offense,
# defense and pace on the same scale as the original 29 hand-set ratings).
# The original hand-set ratings below are only a fallback if that file is
# missing or unreadable.
FALLBACK_RATINGS = {
    "Illinois": (133.5, 97.4, 76.1), "Houston": (123.5, 91.9, 66.1),
    "Kansas": (123.5, 93.9, 72.4), "Duke": (120.4, 91.8, 70.1),
    "Arizona": (124.4, 95.1, 72.1), "Virginia": (121.9, 93.6, 69.6),
    "Vanderbilt": (121.1, 94.1, 70.0), "Indiana": (125.5, 98.1, 68.8),
    "Florida": (126.1, 99.4, 66.7), "UCLA": (122.5, 97.0, 68.0),
    "Texas": (121.2, 96.1, 70.7), "Belmont": (110.0, 105.0, 70.0),
    "Northern Iowa": (108.0, 106.0, 66.0), "Utah": (112.0, 102.0, 68.0),
    "Air Force": (100.0, 110.0, 65.0), "Bradley": (107.0, 106.0, 68.0),
    "Valparaiso": (105.0, 108.0, 67.0), "Boise State": (112.0, 100.0, 68.0),
    "Lamar": (102.0, 110.0, 70.0), "Cincinnati": (116.8, 97.6, 69.0),
    "Baylor": (117.5, 98.6, 69.5), "Alabama": (121.8, 102.5, 74.1),
    "Auburn": (118.1, 98.2, 68.2), "Arkansas": (119.4, 100.3, 67.5),
    "Clemson": (112.0, 102.0, 67.0), "Washington": (108.0, 104.0, 68.0),
    "Cornell": (102.0, 110.0, 70.0), "Harvard": (103.0, 108.0, 66.0),
    "Bryant": (100.0, 112.0, 68.0),
}

FALLBACK_ALIASES = {
    "belmont": "Belmont", "northern iowa": "Northern Iowa", "utah": "Utah",
    "air force": "Air Force", "bradley": "Bradley", "valparaiso": "Valparaiso",
    "boise": "Boise State", "boise state": "Boise State", "lamar": "Lamar", "cincinnati": "Cincinnati",
    "baylor": "Baylor", "alabama": "Alabama", "auburn": "Auburn",
    "arkansas": "Arkansas", "clemson": "Clemson", "virginia": "Virginia",
    "washington": "Washington", "cornell": "Cornell", "harvard": "Harvard",
    "bryant": "Bryant", "illinois": "Illinois", "houston": "Houston",
    "kansas": "Kansas", "duke": "Duke", "arizona": "Arizona",
    "vanderbilt": "Vanderbilt", "indiana": "Indiana", "florida": "Florida",
    "ucla": "UCLA", "texas": "Texas",
}

FALLBACK_MASCOTS = {
    "Illinois": "fighting illini", "Houston": "cougars", "Kansas": "jayhawks",
    "Duke": "blue devils", "Arizona": "wildcats", "Virginia": "cavaliers",
    "Vanderbilt": "commodores", "Indiana": "hoosiers", "Florida": "gators",
    "UCLA": "bruins", "Texas": "longhorns", "Belmont": "bruins",
    "Northern Iowa": "panthers", "Utah": "utes", "Air Force": "falcons",
    "Bradley": "braves", "Valparaiso": "beacons", "Boise State": "broncos",
    "Lamar": "cardinals", "Cincinnati": "bearcats", "Baylor": "bears",
    "Alabama": "crimson tide", "Auburn": "tigers", "Arkansas": "razorbacks",
    "Clemson": "tigers", "Washington": "huskies", "Cornell": "big red",
    "Harvard": "crimson", "Bryant": "bulldogs",
}

HOME_COURT = 3.2
MODEL_VERSION = "cbb-v2"
# Pause switch: while True, the CBB board still shows projections and plays, with a
# note that picks are paused, but no new CBB picks are logged to picks/picks.csv.
# Set back to False only after the ratings calibration check passes.
CBB_PICKS_PAUSED = False
CBB_PAUSED_NOTE = "CBB picks paused while ratings are recalibrated"


def _norm_team(name):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("’", "")
    s = re.sub(r"[().]", " ", s).replace("-", " ")
    return " ".join(s.split())


def _load_ratings(path="cbb/ratings.json"):
    """Return (ratings, aliases, mascots, built_at). Falls back to the 29 hand-set teams."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        ratings = {k: (float(v["off"]), float(v["def"]), float(v["pace"]))
                   for k, v in data["teams"].items()}
        if len(ratings) < 100:
            raise ValueError("too few rated teams")
        aliases = {_norm_team(a): k for a, k in data.get("aliases", {}).items()}
        for k in ratings:
            aliases.setdefault(_norm_team(k), k)
        mascots = {k: _norm_team(v) for k, v in data.get("mascots", {}).items()}
        return ratings, aliases, mascots, data.get("built_at", "")
    except Exception as e:
        print(f"Warning: could not load {path} ({e}); using fallback hand-set ratings")
        aliases = {_norm_team(a): k for a, k in FALLBACK_ALIASES.items()}
        return dict(FALLBACK_RATINGS), aliases, {}, ""


_LOADED_RATINGS = _load_ratings()
RATINGS = _LOADED_RATINGS[0]
ALIASES = _LOADED_RATINGS[1]
MASCOTS = _LOADED_RATINGS[2]
RATINGS_BUILT_AT = _LOADED_RATINGS[3]
_ALIAS_ORDER = sorted(ALIASES, key=len, reverse=True)


def match_team(name: str):
    """Match the whole school name, optionally followed only by its mascot.

    The longest matching school alias wins, so "Kansas State Wildcats" is
    Kansas State, not Kansas.
    """
    n = _norm_team(name)
    if not n:
        return None
    if n in ALIASES:
        return ALIASES[n]
    for a in _ALIAS_ORDER:
        if n.startswith(a + " "):
            k = ALIASES[a]
            rest = n[len(a):].strip()
            mascot = MASCOTS.get(k) if MASCOTS else FALLBACK_MASCOTS.get(k)
            if mascot and (rest == mascot or rest.startswith(mascot + " ")):
                return k
            # A longer alias may still match exactly with its mascot; keep looking
            # only if this alias is a prefix of another school's name.
            continue
    return None


def _sel_matches(key, sel):
    """True if spread selection sel refers to team key."""
    if not key or not sel:
        return False
    sel = re.sub(r"\s+[+-]?\d+(?:\.\d+)?$", "", sel.strip())
    return match_team(sel) == key

def project(home_key, away_key, home_edge=None):
    if not home_key or not away_key or home_key not in RATINGS or away_key not in RATINGS:
        return None
    ho, hd, hp = RATINGS[home_key]
    ao, ad, ap = RATINGS[away_key]
    poss = (hp + ap) / 2
    # Standard efficiency form: points per 100 = (team off + opponent def) / 2,
    # scaled by pace. (The old form, off/100 + (1 - opp_def/100), subtracted the
    # opponent's defense and deflated totals.)
    home_pts = poss * ((ho + ad) / 2) / 100
    away_pts = poss * ((ao + hd) / 2) / 100
    margin = (home_pts - away_pts) + (HOME_COURT if home_edge is None else home_edge)
    total = home_pts + away_pts
    return {"exp_margin": round(margin, 1), "exp_total": round(total, 1)}

def fetch_odds():
    base = "https://api.sharpapi.io/api/v1/odds?league=ncaab&market=point_spread,total_points,moneyline&is_main_line=true&sportsbook=draftkings,fanduel&is_live=false&limit=200&state=pa"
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
    return all_rows


def _game_group(r, away, home):
    """Identity of a game across books: event_id, else matched team keys, else names."""
    eid = str(r.get("event_id") or "").strip()
    if eid:
        return "id:" + eid
    a, h = match_team(away), match_team(home)
    if a and h:
        return f"teams:{a}|{h}|{str(r.get('event_start_time') or '')[:10]}"
    return f"name:{away} @ {home}"


def _price_game(p, fallback):
    if p and p.get("away") and p.get("home"):
        return f"{p['away']} @ {p['home']}"
    return fallback


def build_recs(rows):
    # Injury adjustment: intentionally a no-op for CBB. ESPN's free men's college
    # basketball injuries feed (site/v2/sports/basketball/mens-college-basketball/injuries
    # and the core API team injuries) returned no entries on 2026-12-31, so there is
    # no reliable free source to penalize missing players. Revisit if ESPN starts
    # publishing college basketball injuries.
    rows = filter_scheduled(rows, "cbb")
    events = defaultdict(lambda: defaultdict(dict))
    group_names = {}
    for r in rows:
        if not r.get("is_main_line"):
            continue
        away = r.get("away_team") or ""
        home = r.get("home_team") or ""
        if not away or not home:
            continue
        name = f"{away} @ {home}"
        # Books sometimes spell a team differently ("Loyola (MD)" vs "Loyola
        # Maryland"). Group by SharpAPI event_id, or by the matched teams, so one
        # game is evaluated once and logged once.
        group = _game_group(r, away, home)
        group_names.setdefault(group, name)
        mt = r.get("market_type")
        if mt not in ("point_spread", "total_points", "moneyline"):
            continue
        sel = r.get("selection")
        line = r.get("line")
        odds = r.get("odds_american")
        # SharpAPI can send lines/odds as strings; keep them numeric for comparisons.
        try:
            line = None if line is None or line == "" else float(line)
            odds = float(odds) if odds is not None else None
            if odds is not None and odds.is_integer():
                odds = int(odds)
        except (TypeError, ValueError):
            continue
        book = r.get("sportsbook")
        deep = r.get("deep_link")
        oid = r.get("id")
        if odds is None:
            continue
        key = (sel, line)
        current = events[group][mt].get(key)
        if current is None or odds > current["odds"]:
            events[group][mt][key] = {"line": line, "odds": odds, "book": book, "deep_link": deep, "id": oid, "sel": sel,
                                      "event_id": r.get("event_id") or "", "event_start_time": r.get("event_start_time") or "",
                                      "away": away, "home": home}

    recs = []
    n_projected = 0
    for group, mkts in sorted(events.items(), key=lambda kv: group_names[kv[0]]):
        name = group_names[group]
        parts = name.split(" @ ")
        if len(parts) != 2:
            continue
        away_full, home_full = parts[0].strip(), parts[1].strip()
        home_key = match_team(home_full)
        away_key = match_team(away_full)
        proj = project(home_key, away_key)
        if not proj:
            missing = [n for n, k in ((away_full, away_key), (home_full, home_key)) if not k or k not in RATINGS]
            print(f"CBB not projected: {name} | no rating for: {', '.join(missing) or 'unknown'}")
            continue
        n_projected += 1
        home_edge = home_edge_for(mkts, home_full, away_full, "cbb", match_team)
        if home_edge == 0:
            proj = project(home_key, away_key, home_edge=0.0)
        print(f"CBB home edge: {name} | {home_edge:g}")
        mkt_spread = next((p["line"] for (sel, line), p in mkts.get("point_spread", {}).items()
                           if _sel_matches(home_key, sel) and p.get("line") is not None), None)
        mkt_total = next((p["line"] for (sel, line), p in mkts.get("total_points", {}).items()
                          if p.get("line") is not None), None)
        print(f"CBB projection: {name} | model margin home {proj['exp_margin']:+.1f} | model total {proj['exp_total']:.1f}"
              f" | market home spread {mkt_spread if mkt_spread is not None else 'n/a'}"
              f" | market total {mkt_total if mkt_total is not None else 'n/a'}")

        # Best available price for each side across books: the most favorable
        # line for that side, then the better odds.
        home_spread = away_spread = None
        for (sel, line), p in mkts.get("point_spread", {}).items():
            if p.get("line") is None:
                continue
            if _sel_matches(home_key, sel):
                if home_spread is None or (float(p["line"]), float(p["odds"])) > (float(home_spread["line"]), float(home_spread["odds"])):
                    home_spread = p
            elif _sel_matches(away_key, sel):
                if away_spread is None or (float(p["line"]), float(p["odds"])) > (float(away_spread["line"]), float(away_spread["odds"])):
                    away_spread = p

        if home_spread and home_spread.get("line") is not None:
            edge = proj["exp_margin"] + home_spread["line"]
            if edge >= CBB_V2_EDGE_CUTOFFS["Spread"]:
                recs.append({
                    "game": _price_game(home_spread, name), "market": "Spread",
                    "pick": f"{home_spread.get('home') or home_full} {home_spread['line']:+.1f}",
                    "odds": home_spread["odds"], "book": home_spread["book"],
                    "edge": round(edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}",
                    "deep_link": home_spread["deep_link"],
                    "id": home_spread.get("id"),
                    "line": home_spread["line"], "side": home_spread.get("home") or home_full,
                    "event_id": home_spread.get("event_id", ""), "_home_key": home_key, "_away_key": away_key,
                    "event_start_time": home_spread.get("event_start_time", ""),
                })
            elif edge <= -CBB_V2_EDGE_CUTOFFS["Spread"] and away_spread:
                recs.append({
                    "game": _price_game(away_spread, name), "market": "Spread",
                    "pick": f"{away_spread.get('away') or away_full} {away_spread['line']:+.1f}",
                    "odds": away_spread["odds"], "book": away_spread["book"],
                    "edge": round(-edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}",
                    "deep_link": away_spread["deep_link"],
                    "id": away_spread.get("id"),
                    "line": away_spread["line"], "side": away_spread.get("away") or away_full,
                    "event_id": away_spread.get("event_id", ""), "_home_key": home_key, "_away_key": away_key,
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
            if mt >= bt + CBB_V2_EDGE_CUTOFFS["Total"]:
                recs.append({
                    "game": _price_game(over, name), "market": "Total",
                    "pick": f"Over {bt}", "odds": over["odds"], "book": over["book"],
                    "edge": round(mt - bt, 1), "note": f"Model total {mt}",
                    "deep_link": over["deep_link"],
                    "id": over.get("id"),
                    "line": bt, "side": "Over",
                    "event_id": over.get("event_id", ""), "_home_key": home_key, "_away_key": away_key,
                    "event_start_time": over.get("event_start_time", ""),
                })
            elif mt <= bt - CBB_V2_EDGE_CUTOFFS["Total"]:
                recs.append({
                    "game": _price_game(under, name), "market": "Total",
                    "pick": f"Under {bt}", "odds": under["odds"], "book": under["book"],
                    "edge": round(bt - mt, 1), "note": f"Model total {mt}",
                    "deep_link": under["deep_link"],
                    "id": under.get("id"),
                    "line": bt, "side": "Under",
                    "event_id": under.get("event_id", ""), "_home_key": home_key, "_away_key": away_key,
                    "event_start_time": under.get("event_start_time", ""),
                })

    def _ml_project(name, home_full, away_full, game_rows):
        home_key, away_key = match_team(home_full), match_team(away_full)
        if not project(home_key, away_key):
            return None
        start = next((r.get("event_start_time") for r in game_rows if r.get("event_start_time")), "")
        edge = home_edge_for({"game": {0: {"event_start_time": start}}}, home_full, away_full, "cbb", match_team)
        return home_key, away_key, project(home_key, away_key, home_edge=edge)

    recs.extend(moneyline_recs(rows, "cbb", match_team, _ml_project, min_edge=CBB_V2_EDGE_CUTOFFS["Moneyline"],
                               game_key=lambda r: _game_group(r, r.get("away_team") or "", r.get("home_team") or "")))

    for r in recs:
        away_full, home_full = [p.strip() for p in r["game"].split(" @ ")]
        # Prefer the keys resolved when the game was projected: a book's own
        # spelling on the chosen price may not match by name.
        home_key = r.pop("_home_key", None) or match_team(home_full)
        away_key = r.pop("_away_key", None) or match_team(away_full)
        if not home_key or not away_key or home_key not in RATINGS or away_key not in RATINGS:
            print(f"CBB reasoning skipped (unmatched name): {r['game']} | {r['pick']}")
            continue
        home_edge = home_edge_for({r["market"]: {0: r}}, home_full, away_full, "cbb", match_team)
        if r["market"] != "Moneyline":
            r["why"] = explain_pick(r, home_key, away_key, project(home_key, away_key, home_edge=home_edge), RATINGS, home_edge, "home court")
    recs = mark_correlated(recs, match_team)
    print(f"CBB {MODEL_VERSION}: {n_projected} of {len(events)} odds events projected; ratings built {RATINGS_BUILT_AT or 'fallback'}")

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
  <title>CBB Plays</title>
  <style>
    :root { --bg:#0f1115; --card:#1a1d24; --border:#2a2e38; --text:#e8eaed; --muted:#9aa0a6; --green:#34d399; --amber:#fbbf24; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; padding:14px; max-width:640px; margin:0 auto; }
    header { margin-bottom:16px; }
    h1 { font-size:1.25rem; font-weight:600; }
    .meta { color:var(--muted); font-size:0.78rem; margin-top:3px; }
    .play { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; margin-bottom:12px; }
    .pick { font-size:1.15rem; font-weight:700; color:var(--green); margin-bottom:4px; text-decoration:none; display:block; }
    .pick:hover { text-decoration:underline; }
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
    <h1>College Basketball – Numbers You Can Bet</h1>
    <div class="meta">Updated """ + updated + """ · Tap the green text to open the book</div>
    <div class="meta">Grade = size of model edge vs. our cutoff, not a guarantee.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a></p>
"""
    if not recs:
        html += '<div class="empty">No clear edges right now.</div>'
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
            html += f'''<div class="play">
  <a class="pick" href="{link}" target="_blank" rel="noopener">{r["pick"]} ({fmt(r["odds"])}) @{r["book"]} <span class="grade">{grade_for(r["market"], "cbb", r["edge"], model_version=MODEL_VERSION)}</span></a>
  <div class="game">{r["game"]}{start_time_html(r)}</div>
  <div class="details">{r["market"]} · Model edge ~{r["edge"]} {"pp" if r["market"] == "Moneyline" else "pts"} · {r["note"]}</div>
  {why_html(r)}
</div>'''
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
    Green text is a link. Tap it to open the sportsbook with this bet pre-loaded in your bet slip (when the book supports it).<br>
    Team ratings cover Division I and refresh daily from ESPN results.
  </footer>
</body>
</html>
"""
    if CBB_PICKS_PAUSED:
        html = html.replace("<body>", f'<body>\n  <div class="paused-note"><b>{CBB_PAUSED_NOTE}</b></div>', 1)
    from final_section import final_section_html
    html = html.replace("  <footer>", "  " + final_section_html("cbb") + "  <footer>", 1)
    Path("cbb/board.html").write_text(html)
    print(f"Wrote cbb/board.html with {len(recs)} plays")

if __name__ == "__main__":
    from picks_log import save_picks
    rows = fetch_odds()
    recs = build_recs(rows)
    from picks_log import split_review
    recs, review = split_review(recs)
    write_html(recs, review)
    if CBB_PICKS_PAUSED:
        print(f"{CBB_PAUSED_NOTE}: {len(recs)} CBB plays shown but not logged")
    else:
        save_picks("cbb", MODEL_VERSION, recs)
    from close_lines import update_closing
    update_closing("cbb", rows)
