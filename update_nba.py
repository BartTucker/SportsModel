#!/usr/bin/env python3
"""
Updates the NBA board with clickable deep links.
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
from picks_log import grade_for, moneyline_recs, mark_correlated
from event_filter import filter_scheduled

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

# Hardcoded fallback ratings, used only if nba/ratings.json is missing or unreadable.
# The live ratings come from nba/ratings.json, built daily by build_nba_ratings.py
# from ESPN regular-season games (opponent-adjusted offense, defense and pace,
# stored on the scale the averaging formula below expects).
FALLBACK_RATINGS = {
    "Celtics": (122.0, 110.0, 98.0), "Thunder": (120.5, 108.5, 99.0),
    "Nuggets": (119.0, 112.0, 97.0), "Knicks": (118.5, 111.0, 96.5),
    "Cavaliers": (118.0, 111.5, 97.5), "Bucks": (117.5, 113.0, 99.5),
    "Mavericks": (117.0, 114.0, 98.5), "Lakers": (116.5, 114.5, 100.0),
    "Timberwolves": (116.0, 112.5, 97.0), "Suns": (115.5, 115.0, 98.0),
    "Heat": (114.0, 112.0, 96.0), "Warriors": (115.0, 115.5, 100.5),
    "Clippers": (114.5, 113.5, 97.5), "Sixers": (114.0, 116.0, 98.0),
    "Pacers": (113.5, 116.5, 101.0), "Grizzlies": (113.0, 115.0, 99.0),
    "Magic": (112.5, 113.0, 96.5), "Hawks": (113.0, 117.0, 99.5),
    "Rockets": (112.0, 114.5, 98.5), "Kings": (112.5, 116.0, 100.0),
    "Pelicans": (111.5, 115.5, 98.0), "Spurs": (111.0, 116.5, 99.5),
    "Pistons": (110.5, 117.0, 97.0), "Hornets": (110.0, 118.0, 98.0),
    "Raptors": (109.5, 117.5, 97.5), "Trail Blazers": (109.0, 118.5, 99.0),
    "Jazz": (108.5, 119.0, 98.5), "Wizards": (108.0, 120.0, 100.0),
    "Bulls": (109.5, 117.0, 97.5), "Nets": (108.5, 118.0, 98.0),
}

ALIASES = {
    "boston": "Celtics", "oklahoma": "Thunder", "denver": "Nuggets",
    "new york": "Knicks", "cleveland": "Cavaliers", "milwaukee": "Bucks",
    "dallas": "Mavericks", "lakers": "Lakers", "minnesota": "Timberwolves",
    "phoenix": "Suns", "miami": "Heat", "golden state": "Warriors",
    "clippers": "Clippers", "philadelphia": "Sixers", "indiana": "Pacers",
    "memphis": "Grizzlies", "orlando": "Magic", "atlanta": "Hawks",
    "houston": "Rockets", "sacramento": "Kings", "new orleans": "Pelicans",
    "san antonio": "Spurs", "detroit": "Pistons", "charlotte": "Hornets",
    "toronto": "Raptors", "portland": "Trail Blazers", "utah": "Jazz",
    "washington": "Wizards", "chicago": "Bulls", "brooklyn": "Nets",
    "celtics": "Celtics", "thunder": "Thunder", "nuggets": "Nuggets",
    "knicks": "Knicks", "cavaliers": "Cavaliers", "bucks": "Bucks",
    "mavericks": "Mavericks", "timberwolves": "Timberwolves",
}

HOME_COURT = 2.8
MODEL_VERSION = "nba-v4"  # nba-v4: injury penalty only for players who played recently

# Loaded once per run in build_recs; empty means no adjustment. Turn off with NBA_INJURY_ADJ=0.
INJURY_ADJ = {}


def _load_ratings(path="nba/ratings.json"):
    """Return (ratings, built_at). Falls back to the hardcoded ratings."""
    import json as _json
    try:
        with open(path, encoding="utf-8") as f:
            data = _json.load(f)
        ratings = {k: (float(v["off"]), float(v["def"]), float(v["pace"]))
                   for k, v in data["teams"].items()}
        if len(ratings) < 30:
            raise ValueError("too few rated teams")
        return ratings, data.get("built_at", "")
    except Exception as e:
        print(f"Warning: could not load {path} ({e}); using fallback hardcoded ratings")
        return dict(FALLBACK_RATINGS), ""


_LOADED_RATINGS = _load_ratings()
RATINGS = _LOADED_RATINGS[0]
RATINGS_BUILT_AT = _LOADED_RATINGS[1]

def match_team(name: str):
    n = name.lower()
    for a, k in ALIASES.items():
        if a in n:
            return k
    return None

def project(home_key, away_key):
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
    margin = (home_pts - away_pts) + HOME_COURT
    total = home_pts + away_pts
    proj = {"exp_margin": round(margin, 1), "exp_total": round(total, 1)}
    if INJURY_ADJ:
        try:
            import injuries
            proj = injuries.apply_adjustments(proj, home_key, away_key, INJURY_ADJ)
        except Exception as e:
            print(f"Warning: NBA injury adjustment not applied ({type(e).__name__})")
    return proj

def fetch_odds():
    base = "https://api.sharpapi.io/api/v1/odds?league=nba&market=point_spread,total_points,moneyline&is_main_line=true&sportsbook=draftkings,fanduel&is_live=false&limit=200&state=pa"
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

def build_recs(rows):
    global INJURY_ADJ
    try:
        import injuries
        INJURY_ADJ = injuries.load_nba_adjustments(match_team)
    except Exception as e:
        print(f"Warning: NBA injury adjustment skipped ({type(e).__name__})")
        INJURY_ADJ = {}
    rows = filter_scheduled(rows, "nba")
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
            # Whole words only: "nets" must not match "hornets".
            if home_key and re.search(r"\b" + re.escape(home_key.lower()) + r"\b", sel.lower()):
                home_spread = p
            elif away_key and re.search(r"\b" + re.escape(away_key.lower()) + r"\b", sel.lower()):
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
        proj = project(home_key, away_key)
        return (home_key, away_key, proj) if proj else None

    recs.extend(moneyline_recs(rows, "nba", match_team, _ml_project))

    for r in recs:
        away_full, home_full = [p.strip() for p in r["game"].split(" @ ")]
        home_key, away_key = match_team(home_full), match_team(away_full)
        if r["market"] != "Moneyline":
            r["why"] = explain_pick(r, home_key, away_key, project(home_key, away_key), RATINGS, HOME_COURT, "home court")
        if INJURY_ADJ:
            try:
                import injuries
                injuries.append_note(r, injuries.injury_note(home_key, away_key, INJURY_ADJ))
            except Exception as e:
                print(f"Warning: NBA injury note skipped ({type(e).__name__})")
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
  <title>NBA Plays</title>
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
    <h1>NBA – Numbers You Can Bet</h1>
    <div class="meta">Updated """ + updated + """ · Tap anywhere on the card to open the book</div>
    <div class="meta">Grade = size of model edge vs. our cutoff, not a guarantee.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a> · <a href="../nba-props/board.html">NBA player props</a></p>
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
  <div class="pick">{r["pick"]} ({fmt(r["odds"])}) @{r["book"]} <span class="grade">{grade_for(r["market"], "nba", r["edge"])}</span></div>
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
    Team ratings refresh daily from ESPN regular-season results.
  </footer>
</body>
</html>
"""
    from final_section import final_section_html
    html = html.replace("  <footer>", "  " + final_section_html("nba") + "  <footer>", 1)
    Path("nba/board.html").write_text(html)
    print(f"Wrote nba/board.html with {len(recs)} plays")

if __name__ == "__main__":
    from picks_log import save_picks
    Path("nba").mkdir(exist_ok=True)
    rows = fetch_odds()
    recs = build_recs(rows)
    from picks_log import split_review
    recs, review = split_review(recs)
    write_html(recs, review)
    save_picks("nba", MODEL_VERSION, recs)
    from close_lines import update_closing
    update_closing("nba", rows)
