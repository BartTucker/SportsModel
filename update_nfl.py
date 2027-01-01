#!/usr/bin/env python3
"""
Updates the NFL board with clickable deep links.
"""
import os
import json
import math
import urllib.request
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from pick_reasoning import explain_pick, why_html, start_time_html
from picks_log import grade_for, moneyline_recs, mark_correlated
from event_filter import filter_scheduled

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

# Hardcoded fallback ratings, used only if nfl/ratings.json is missing or unreadable.
# The live ratings come from nfl/ratings.json, built daily by build_nfl_ratings.py
# from ESPN regular-season games (opponent-adjusted offense and defense, stored on
# the scale the averaging formula below expects).
FALLBACK_RATINGS = {
    "Chiefs": (25.5, 18.5), "Bills": (27.0, 19.0), "Ravens": (26.5, 19.5),
    "Lions": (28.0, 20.0), "Eagles": (25.0, 18.0), "49ers": (24.5, 18.5),
    "Cowboys": (24.0, 21.0), "Packers": (24.5, 20.5), "Dolphins": (23.5, 21.5),
    "Bengals": (24.0, 22.0), "Texans": (23.0, 19.0), "Jets": (18.0, 20.0),
    "Steelers": (20.5, 18.0), "Browns": (19.0, 20.5), "Chargers": (22.5, 20.0),
    "Raiders": (18.5, 23.0), "Broncos": (21.0, 19.5), "Colts": (22.0, 21.5),
    "Jaguars": (20.0, 22.0), "Titans": (18.0, 23.5), "Patriots": (19.0, 21.0),
    "Commanders": (23.0, 22.0), "Giants": (17.5, 23.0), "Vikings": (23.5, 20.0),
    "Bears": (20.0, 21.0), "Saints": (20.5, 21.5), "Falcons": (21.5, 22.0),
    "Panthers": (17.0, 24.0), "Buccaneers": (23.0, 21.0), "Rams": (23.5, 20.5),
    "Seahawks": (22.0, 21.0), "Cardinals": (21.0, 22.5),
}

ALIASES = {
    "kansas city": "Chiefs", "buffalo": "Bills", "baltimore": "Ravens",
    "detroit": "Lions", "philadelphia": "Eagles", "san francisco": "49ers",
    "dallas": "Cowboys", "green bay": "Packers", "miami": "Dolphins",
    "cincinnati": "Bengals", "houston": "Texans", "jets": "Jets",
    "pittsburgh": "Steelers", "cleveland": "Browns", "chargers": "Chargers",
    "raiders": "Raiders", "denver": "Broncos", "indianapolis": "Colts",
    "jacksonville": "Jaguars", "tennessee": "Titans", "new england": "Patriots",
    "commanders": "Commanders", "giants": "Giants", "minnesota": "Vikings",
    "chicago": "Bears", "new orleans": "Saints", "atlanta": "Falcons",
    "carolina": "Panthers", "tampa": "Buccaneers", "rams": "Rams",
    "seattle": "Seahawks", "arizona": "Cardinals", "eagles": "Eagles",
    "ravens": "Ravens", "bills": "Bills", "dolphins": "Dolphins",
    "49ers": "49ers", "bengals": "Bengals",
}

HOME = 2.5
MODEL_VERSION = "nfl-v4"  # nfl-v4: ESPN opponent-adjusted ratings from nfl/ratings.json


def _load_ratings(path="nfl/ratings.json"):
    """Return (ratings, built_at). Falls back to the hardcoded ratings."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        ratings = {k: (float(v["off"]), float(v["def"])) for k, v in data["teams"].items()}
        if len(ratings) < 32:
            raise ValueError("too few rated teams")
        return ratings, data.get("built_at", "")
    except Exception as e:
        print(f"Warning: could not load {path} ({e}); using fallback hardcoded ratings")
        return dict(FALLBACK_RATINGS), ""


_LOADED_RATINGS = _load_ratings()
RATINGS = _LOADED_RATINGS[0]
RATINGS_BUILT_AT = _LOADED_RATINGS[1]

# Small ESPN injury penalty (injuries.py). Loaded once per run in build_recs;
# empty means no adjustment. Turn off with NFL_INJURY_ADJ=0.
INJURY_ADJ = {}

def match_team(name: str):
    n = name.lower()
    for a, k in ALIASES.items():
        if a in n:
            return k
    return None

def project(home_key, away_key):
    if not home_key or not away_key or home_key not in RATINGS or away_key not in RATINGS:
        return None
    ho, hd = RATINGS[home_key]
    ao, ad = RATINGS[away_key]
    # Ratings are points per game (offense scored, defense allowed), so a team's
    # points = (team offense + opponent defense allowed) / 2. The old form used
    # (22 - opponent defense), which made a strong defense help the opponent.
    home_pts = (ho + ad) / 2
    away_pts = (ao + hd) / 2
    margin = (home_pts - away_pts) + HOME
    total = home_pts + away_pts
    proj = {"exp_margin": round(margin, 1), "exp_total": round(total, 1)}
    if INJURY_ADJ:
        try:
            import injuries
            proj = injuries.apply_adjustments(proj, home_key, away_key, INJURY_ADJ)
        except Exception as e:
            print(f"Warning: NFL injury adjustment not applied ({type(e).__name__})")
    return proj

def fetch_odds():
    base = "https://api.sharpapi.io/api/v1/odds?league=nfl&market=point_spread,total_points,moneyline&is_main_line=true&sportsbook=draftkings,fanduel&is_live=false&limit=200&state=pa"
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
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")[:300]
                print(f"HTTP {e.code} attempt {attempt+1}: {body}")
                if e.code == 429 and attempt < 2:
                    print("Rate limited, waiting 15s...")
                    time.sleep(15)
                    continue
                raise
        else:
            raise SystemExit("Odds fetch failed after retries")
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

def build_recs(rows):
    global INJURY_ADJ
    try:
        import injuries
        INJURY_ADJ = injuries.load_nfl_adjustments(match_team)
    except Exception as e:
        print(f"Warning: NFL injury adjustment skipped ({type(e).__name__})")
        INJURY_ADJ = {}
    rows = filter_scheduled(rows, "nfl")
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

        home_spread = away_spread = None
        for (sel, line), p in mkts.get("point_spread", {}).items():
            if home_key and home_key.lower() in sel.lower():
                home_spread = p
            elif away_key and away_key.lower() in sel.lower():
                away_spread = p

        if home_spread and home_spread.get("line") is not None:
            edge = proj["exp_margin"] + home_spread["line"]
            if edge >= 1.5:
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
            elif edge <= -1.5 and away_spread:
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
            if mt >= bt + 2.5:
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
            elif mt <= bt - 2.5:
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
        proj = project(home_key, away_key)
        return (home_key, away_key, proj) if proj else None

    recs.extend(moneyline_recs(rows, "nfl", match_team, _ml_project))

    for r in recs:
        away_full, home_full = [p.strip() for p in r["game"].split(" @ ")]
        home_key, away_key = match_team(home_full), match_team(away_full)
        if r["market"] != "Moneyline":
            r["why"] = explain_pick(r, home_key, away_key, project(home_key, away_key), RATINGS, HOME, "home field")
        if INJURY_ADJ:
            try:
                import injuries
                injuries.append_note(r, injuries.injury_note(home_key, away_key, INJURY_ADJ))
            except Exception as e:
                print(f"Warning: NFL injury note skipped ({type(e).__name__})")
    recs = mark_correlated(recs)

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
  <title>NFL Plays</title>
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
    <h1>NFL – Numbers You Can Bet</h1>
    <div class="meta">Updated """ + updated + """ · Tap anywhere on the card to open the book</div>
    <div class="meta">Grade = size of model edge vs. our cutoff, not a guarantee.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a> · <a href="../nfl-td/board.html">NFL anytime TD scorers</a></p>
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
  <div class="pick">{r["pick"]} ({fmt(r["odds"])}) @{r["book"]} <span class="grade">{grade_for(r["market"], "nfl", r["edge"])}</span></div>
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
    Ratings are early/rough and will improve.
  </footer>
</body>
</html>
"""
    from final_section import final_section_html
    html = html.replace("  <footer>", "  " + final_section_html("nfl") + "  <footer>", 1)
    Path("nfl/board.html").write_text(html)
    print(f"Wrote nfl/board.html with {len(recs)} plays")

if __name__ == "__main__":
    from picks_log import save_picks
    rows = fetch_odds()
    recs = build_recs(rows)
    from picks_log import split_review
    recs, review = split_review(recs)
    write_html(recs, review)
    save_picks("nfl", MODEL_VERSION, recs)
    from close_lines import update_closing
    update_closing("nfl", rows)
