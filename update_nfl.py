#!/usr/bin/env python3
"""
Updates the NFL board.
Pulls pregame DK + FD lines from SharpAPI free tier,
runs simple model logic, and writes nfl/board.html
with only green bettable edges.
"""
import os
import json
import math
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

# Rough points-per-game style ratings (off, def). Expand later.
RATINGS = {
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
    home_pts = (ho + (22 - ad) + 22) / 2
    away_pts = (ao + (22 - hd) + 22) / 2
    margin = (home_pts - away_pts) + HOME
    total = home_pts + away_pts
    return {"exp_margin": round(margin, 1), "exp_total": round(total, 1)}

def fetch_odds():
    base = "https://api.sharpapi.io/api/v1/odds/best?league=nfl&market=moneyline,point_spread,total_points&is_live=false&limit=100"
    all_rows = []
    offset = 0
    for _ in range(4):
        url = f"{base}&offset={offset}"
        req = urllib.request.Request(url, headers={"X-API-Key": API_KEY})
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.load(resp)
        rows = data.get("data", [])
        all_rows.extend(rows)
        pag = data.get("pagination", {})
        if not pag.get("has_more"):
            break
        offset = pag.get("next_offset", offset + 100)
    return all_rows

def build_recs(rows):
    events = defaultdict(lambda: {"spread": {}, "total": {}})
    for r in rows:
        if not r.get("is_main_line", False):
            continue
        name = r.get("event_name") or ""
        mt = r.get("market_type")
        sel = r.get("selection")
        line = r.get("line")
        best = r.get("best_odds", {}).get("american")
        book = r.get("best_book")
        if best is None:
            continue
        if mt == "point_spread":
            events[name]["spread"][sel] = {"line": line, "odds": best, "book": book}
        elif mt == "total_points":
            events[name]["total"][sel] = {"line": line, "odds": best, "book": book}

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
        for sel, p in mkts["spread"].items():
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
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}"
                })
            elif edge <= -1.5 and away_spread:
                recs.append({
                    "game": name, "market": "Spread",
                    "pick": f"{away_full} {away_spread['line']:+.1f}",
                    "odds": away_spread["odds"], "book": away_spread["book"],
                    "edge": round(-edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}"
                })

        over = under = None
        for sel, p in mkts["total"].items():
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
                    "edge": round(mt - bt, 1), "note": f"Model total {mt}"
                })
            elif mt <= bt - 2.5:
                recs.append({
                    "game": name, "market": "Total",
                    "pick": f"Under {bt}", "odds": under["odds"], "book": under["book"],
                    "edge": round(bt - mt, 1), "note": f"Model total {mt}"
                })

    recs.sort(key=lambda x: -x["edge"])
    return recs

def write_html(recs):
    def fmt(n):
        return f"+{n}" if n > 0 else str(n)

    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>NFL Plays</title>
  <style>
    :root {{ --bg:#0f1115; --card:#1a1d24; --border:#2a2e38; --text:#e8eaed; --muted:#9aa0a6; --green:#34d399; --amber:#fbbf24; }}
    * {{ box-sizing:border-box; margin:0; padding:0; }}
    body {{ font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; padding:14px; max-width:640px; margin:0 auto; }}
    header {{ margin-bottom:16px; }}
    h1 {{ font-size:1.25rem; font-weight:600; }}
    .meta {{ color:var(--muted); font-size:0.78rem; margin-top:3px; }}
    .play {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; margin-bottom:12px; }}
    .pick {{ font-size:1.15rem; font-weight:700; color:var(--green); margin-bottom:4px; }}
    .game {{ font-size:0.9rem; color:var(--muted); margin-bottom:6px; }}
    .details {{ font-size:0.85rem; }}
    .empty {{ text-align:center; color:var(--muted); padding:30px 10px; }}
    footer {{ margin-top:18px; font-size:0.72rem; color:var(--muted); text-align:center; }}
    a {{ color:var(--muted); }}
  </style>
</head>
<body>
  <header>
    <h1>NFL – Numbers You Can Bet</h1>
    <div class="meta">Updated {updated} · DK + FD · Clear model edges only</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a></p>
'''
    if not recs:
        html += '<div class="empty">No clear edges right now. More games appear as lines post.</div>'
    else:
        for r in recs:
            html += f'''<div class="play">
  <div class="pick">{r["pick"]} ({fmt(r["odds"])}) @{r["book"]}</div>
  <div class="game">{r["game"]}</div>
  <div class="details">{r["market"]} · Model edge ~{r["edge"]} pts · {r["note"]}</div>
</div>'''
    html += '''
  <footer>
    Green = the actual bet. Same style as the college board.<br>
    Ratings are early/rough and will improve.
  </footer>
</body>
</html>
'''
    Path("nfl/board.html").write_text(html)
    print(f"Wrote nfl/board.html with {len(recs)} plays")

if __name__ == "__main__":
    rows = fetch_odds()
    recs = build_recs(rows)
    write_html(recs)
