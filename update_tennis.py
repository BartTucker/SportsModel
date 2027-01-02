#!/usr/bin/env python3
"""Updates the experimental Tennis board with clickable deep links.

tennis-v1: Surface-adjusted Elo (50% overall / 50% surface, ramped over 5 surface
matches) with modest recency-decayed form, a 45+ day layoff penalty, small-sample
shrinkage (<20 matches shrunk toward market; <8 skipped), and a no-vig market blend.
Moneyline only, built from free public match history in tennis/ratings.json.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path

from build_tennis_ratings import infer_surface
from event_filter import filter_scheduled
from final_section import final_section_html
from pick_reasoning import start_time_html, why_html
from picks_log import (
    ML_CUTOFF,
    REVIEW_LIMITS_BY_LEAGUE,
    grade_for,
    implied_prob,
    novig_prob,
    save_picks,
    split_review,
)
from tennis_names import PlayerMatcher, is_doubles_name

API_KEY = os.environ.get("SHARPAPI_KEY", "")
if not API_KEY:
    raise SystemExit("Missing SHARPAPI_KEY environment variable")

RATINGS_FILE = Path(__file__).resolve().parent / "tennis" / "ratings.json"
MODEL_VERSION = "tennis-v1"
LEAGUE = "tennis"

# Switchable tennis-v1 constants (each can be tuned or disabled independently)
MIN_MATCHES = 8               # Skip plays where either player has fewer than 8 rated matches
FULL_SAMPLE_MATCHES = 20      # Linearly shrink model weight toward market when min matches < 20
MARKET_BLEND_WEIGHT = 0.40    # blended = w * model + (1 - w) * market (1.0 disables blend)
USE_RECENT_FORM = True        # Apply recency-decayed form residual from ratings.json
FORM_HALF_LIFE_DAYS = 42.0    # ~6-week half-life for recent form decay
LAYOFF_DAYS = 45              # Inactive >= 45 days triggers layoff penalty
LAYOFF_PENALTY = 30.0         # Base Elo penalty at 45 days (0.0 disables)
LAYOFF_SCALE_DAYS = 90.0      # Scales linearly up to 2x base penalty (-60 Elo at 135+ days)
TENNIS_ML_CUTOFF = ML_CUTOFF  # 4.0 pp minimum blended edge
TENNIS_REVIEW_LIMIT = REVIEW_LIMITS_BY_LEAGUE.get("tennis", {}).get("Moneyline", 12.0)


def load_ratings(path=RATINGS_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    players = data.get("players") or {}
    matchers = {
        "atp": PlayerMatcher(players.get("atp") or {}),
        "wta": PlayerMatcher(players.get("wta") or {}),
    }
    return data, players, matchers


def detect_tour_hint(row):
    """Return 'atp', 'wta', or None from SharpAPI league/event metadata."""
    blob = " ".join(
        str(row.get(k) or "")
        for k in ("league", "event_name", "tournament", "competition")
    ).lower()
    has_wta = bool(re.search(r"\b(?:wta|women|womens|ladies|itf[ _-]?w|w\d{2,3})\b", blob))
    has_atp = bool(re.search(r"\b(?:atp|men|mens|challenger|itf[ _-]?m|m\d{2,3})\b", blob))
    if has_wta and not has_atp:
        return "wta"
    if has_atp and not has_wta:
        return "atp"
    return None


def match_pair(away_name, home_name, tour_hint, players, matchers):
    """Strictly match both players in the same tour. Returns (tour, away_key, home_key) or (None, None, None)."""
    if is_doubles_name(away_name) or is_doubles_name(home_name):
        return None, None, None

    tours = [tour_hint] if tour_hint in ("atp", "wta") else ["atp", "wta"]
    hits = []
    for t in tours:
        ak = matchers[t].match(away_name)
        hk = matchers[t].match(home_name)
        if ak and hk and ak != hk:
            if (players[t][ak].get("matches", 0) >= MIN_MATCHES
                    and players[t][hk].get("matches", 0) >= MIN_MATCHES):
                hits.append((t, ak, hk))
    if len(hits) == 1:
        return hits[0]
    return None, None, None


def _parse_date(raw):
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) >= 8:
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
        except ValueError:
            return None
    return None


def blended_elo(player_rec, surface):
    overall = float(player_rec["elo"])
    if not surface:
        return overall, False
    srec = (player_rec.get("surfaces") or {}).get(surface)
    if not srec or not srec.get("matches"):
        return overall, False
    w = 0.5 * min(1.0, float(srec["matches"]) / 5.0)
    return (1.0 - w) * overall + w * float(srec["elo"]), True


def effective_elo(player_rec, surface, match_date=None):
    """Surface-blended Elo plus decayed recent form and 45+ day layoff penalty."""
    base, used_surf = blended_elo(player_rec, surface)
    layoff_days = 0
    layoff_pen = 0.0
    form_adj = 0.0

    mdate = _parse_date(match_date) or datetime.now(timezone.utc).date()
    ldate = _parse_date(player_rec.get("last_match"))
    if ldate is not None:
        gap = max(0, (mdate - ldate).days)
        if USE_RECENT_FORM and player_rec.get("form"):
            form_adj = float(player_rec["form"]) * (0.5 ** (gap / FORM_HALF_LIFE_DAYS))
            base += form_adj
        if LAYOFF_PENALTY > 0.0 and gap >= LAYOFF_DAYS:
            layoff_days = gap
            scale = min(2.0, 1.0 + (gap - LAYOFF_DAYS) / LAYOFF_SCALE_DAYS) if LAYOFF_SCALE_DAYS > 0 else 1.0
            layoff_pen = LAYOFF_PENALTY * scale
            base -= layoff_pen
    elif USE_RECENT_FORM and player_rec.get("form"):
        form_adj = float(player_rec["form"])
        base += form_adj

    return base, used_surf, layoff_days, round(layoff_pen, 1), round(form_adj, 1)


def sample_blend_weight(away_matches, home_matches):
    """Return effective model weight after shrinking small samples (<FULL_SAMPLE_MATCHES)."""
    min_m = min(int(away_matches or 0), int(home_matches or 0))
    if FULL_SAMPLE_MATCHES > 0 and min_m < FULL_SAMPLE_MATCHES:
        factor = max(0.0, float(min_m) / float(FULL_SAMPLE_MATCHES))
    else:
        factor = 1.0
    return MARKET_BLEND_WEIGHT * factor, min_m


def blend_with_market(model_p, market_p, eff_weight):
    """Blend model win probability with no-vig market probability."""
    return eff_weight * model_p + (1.0 - eff_weight) * market_p


def project_match(away_rec, home_rec, surface, match_date=None):
    a_elo, a_surf, a_layoff, a_pen, a_form = effective_elo(away_rec, surface, match_date=match_date)
    h_elo, h_surf, h_layoff, h_pen, h_form = effective_elo(home_rec, surface, match_date=match_date)
    p_home = 1.0 / (1.0 + 10.0 ** ((a_elo - h_elo) / 400.0))
    return {
        "p_home": p_home,
        "p_away": 1.0 - p_home,
        "home_elo": round(h_elo, 1),
        "away_elo": round(a_elo, 1),
        "surface": surface if (a_surf or h_surf) else None,
        "home_layoff_days": h_layoff,
        "away_layoff_days": a_layoff,
        "home_layoff_pen": h_pen,
        "away_layoff_pen": a_pen,
        "home_form_adj": h_form,
        "away_form_adj": a_form,
    }


def _fmt_odds(odds):
    try:
        return f"{float(odds):+g}"
    except (TypeError, ValueError):
        return str(odds)


def _ml_side(row, home_full, away_full, matcher):
    st = str(row.get("selection_type") or "").strip().lower()
    if st in ("home", "away"):
        return st
    sel = str(row.get("selection") or "").strip()
    if not sel:
        return None
    if sel.lower() == home_full.lower():
        return "home"
    if sel.lower() == away_full.lower():
        return "away"
    if matcher:
        sk = matcher.match(sel)
        hk = matcher.match(home_full)
        ak = matcher.match(away_full)
        if sk and sk == hk and sk != ak:
            return "home"
        if sk and sk == ak and sk != hk:
            return "away"
    return None


def fetch_odds():
    base = (
        "https://api.sharpapi.io/api/v1/odds"
        "?sport=tennis&market=moneyline"
        "&sportsbook=draftkings&sportsbook=fanduel&limit=500"
    )
    all_rows = []
    cursor = None
    offset = 0
    max_pages = 3
    requests_made = 0
    has_more = False

    for page in range(max_pages):
        if cursor:
            url = f"{base}&cursor={urllib.parse.quote(str(cursor), safe='')}"
        else:
            url = f"{base}&offset={offset}"
        req = urllib.request.Request(url, headers={"X-API-Key": API_KEY})
        for attempt in range(2):
            try:
                requests_made += 1
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")[:300]
                print(f"HTTP {e.code} attempt {attempt + 1}: {body}")
                if e.code == 429 and attempt == 0:
                    print("Waiting 20s for rate limit...")
                    time.sleep(20)
                    continue
                if e.code in (400, 403, 404):
                    print(f"SharpAPI tennis unavailable (HTTP {e.code}); continuing with 0 rows")
                    return []
                raise
        else:
            raise SystemExit("Tennis odds fetch failed")
        rows = data.get("data", [])
        all_rows.extend(rows)
        pag = data.get("pagination", {})
        has_more = bool(pag.get("has_more"))
        if not has_more or not rows:
            break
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
        print(f"Warning: stopped fetching tennis odds with more data available ({len(all_rows)} rows)")
    print(f"Fetched {len(all_rows)} tennis odds rows in {requests_made} API request(s)")
    return all_rows


def build_recs(rows, ratings_data=None):
    if ratings_data is None:
        ratings_meta, players, matchers = load_ratings()
    else:
        ratings_meta, players, matchers = ratings_data

    # Diagnostics across raw pregame rows before filtering
    league_events = {}
    for r in rows:
        if r.get("is_live"):
            continue
        lg = str(r.get("league") or "unknown")
        ev = r.get("event_id") or f"{r.get('away_team', '')} @ {r.get('home_team', '')}"
        league_events.setdefault(lg, set()).add(ev)
    if league_events:
        summary = ", ".join(f"{lg}={len(evs)}" for lg, evs in sorted(league_events.items()))
        print(f"Tennis leagues in odds feed (events): {summary}")
    else:
        print("Tennis leagues in odds feed (events): none")

    filtered = filter_scheduled(rows, "tennis")

    games = {}
    for r in filtered:
        if not r.get("is_main_line") or r.get("is_live"):
            continue
        if r.get("market_type") != "moneyline":
            continue
        if implied_prob(r.get("odds_american")) is None:
            continue
        away = (r.get("away_team") or "").strip()
        home = (r.get("home_team") or "").strip()
        if not away or not home:
            continue
        gkey = r.get("event_id") or f"{away} @ {home}"
        info = games.setdefault(
            gkey,
            {"game": f"{away} @ {home}", "away": away, "home": home, "rows": [], "league": r.get("league") or ""},
        )
        info["rows"].append(r)

    rated_count = 0
    skipped_doubles = 0
    skipped_unrated = 0
    utr_players_seen = set()
    utr_players_rated = set()

    best = {}
    for gkey, info in sorted(games.items(), key=lambda kv: kv[1]["game"]):
        away_full, home_full = info["away"], info["home"]
        sample_row = info["rows"][0]
        lg_str = str(info["league"] or "").lower()

        if is_doubles_name(away_full) or is_doubles_name(home_full) or "doubles" in lg_str:
            skipped_doubles += 1
            continue

        if "utr" in lg_str:
            for pname in (away_full, home_full):
                utr_players_seen.add(pname)
                if matchers["atp"].match(pname) or matchers["wta"].match(pname):
                    utr_players_rated.add(pname)

        tour_hint = detect_tour_hint(sample_row)
        tour, away_key, home_key = match_pair(away_full, home_full, tour_hint, players, matchers)
        if not tour:
            skipped_unrated += 1
            continue

        rated_count += 1
        away_rec = players[tour][away_key]
        home_rec = players[tour][home_key]
        start_raw = str(sample_row.get("event_start_time") or "")
        date_key = re.sub(r"[^0-9]", "", start_raw)[:8]
        surface = infer_surface(
            " ".join(str(sample_row.get(k) or "") for k in ("league", "event_name", "tournament")),
            date_key,
        )
        proj = project_match(away_rec, home_rec, surface, match_date=start_raw)
        away_m = int(away_rec.get("matches", 0))
        home_m = int(home_rec.get("matches", 0))
        eff_weight, min_m = sample_blend_weight(away_m, home_m)

        by_book = {}
        for r in info["rows"]:
            book = (r.get("sportsbook") or "").lower()
            if book not in ("draftkings", "fanduel"):
                continue
            side = _ml_side(r, home_full, away_full, matchers[tour])
            if not side:
                continue
            cur = by_book.setdefault(book, {}).get(side)
            if cur is None or float(r["odds_american"]) > float(cur["odds_american"]):
                by_book[book][side] = r

        for book, sides in by_book.items():
            if "home" not in sides or "away" not in sides:
                continue
            for side, other in (("home", "away"), ("away", "home")):
                row, opp = sides[side], sides[other]
                market_p = novig_prob(row["odds_american"], opp["odds_american"])
                if market_p is None:
                    continue
                model_p = proj["p_home"] if side == "home" else proj["p_away"]
                blended_p = blend_with_market(model_p, market_p, eff_weight)
                edge = (blended_p - market_p) * 100.0
                if edge + 1e-9 < TENNIS_ML_CUTOFF:
                    continue
                player_full = home_full if side == "home" else away_full
                player_key = home_key if side == "home" else away_key
                my_elo = proj["home_elo"] if side == "home" else proj["away_elo"]
                opp_elo = proj["away_elo"] if side == "home" else proj["home_elo"]
                my_m = home_m if side == "home" else away_m
                opp_m = away_m if side == "home" else home_m
                my_layoff = proj["home_layoff_days"] if side == "home" else proj["away_layoff_days"]
                opp_layoff = proj["away_layoff_days"] if side == "home" else proj["home_layoff_days"]
                surf_label = f"{proj['surface'].lower()} Elo" if proj["surface"] else "overall Elo"
                odds = row["odds_american"]

                extras = []
                if min_m < FULL_SAMPLE_MATCHES:
                    extras.append(f"small sample n={min_m}, shrunk w={eff_weight:.2f}")
                if my_layoff >= LAYOFF_DAYS:
                    extras.append(f"{player_full} {my_layoff}d layoff")
                if opp_layoff >= LAYOFF_DAYS:
                    opp_full = away_full if side == "home" else home_full
                    extras.append(f"{opp_full} {opp_layoff}d layoff")
                extra_txt = (" · " + "; ".join(extras)) if extras else ""

                why = (
                    f"Model {model_p * 100:.0f}%, market {market_p * 100:.0f}% ({_fmt_odds(odds)} no-vig), "
                    f"blended {blended_p * 100:.0f}% (w={eff_weight:.2f}); "
                    f"{surf_label} {my_elo:.0f} vs {opp_elo:.0f} (n={my_m} vs {opp_m}){extra_txt}."
                )
                note = (
                    f"Model {model_p * 100:.0f}%, market {market_p * 100:.0f}%, "
                    f"blended {blended_p * 100:.0f}% ({surf_label} {my_elo:.0f} vs {opp_elo:.0f}; n={my_m}/{opp_m})"
                )
                rec = {
                    "league": LEAGUE,
                    "tour": tour.upper(),
                    "game": info["game"],
                    "market": "Moneyline",
                    "pick": f"{player_full} ML",
                    "odds": odds,
                    "book": row.get("sportsbook"),
                    "edge": round(edge, 1),
                    "note": note,
                    "deep_link": row.get("deep_link"),
                    "id": row.get("id"),
                    "line": odds,
                    "side": player_full,
                    "event_id": row.get("event_id") or "",
                    "event_start_time": row.get("event_start_time") or "",
                    "ml_opp_odds": opp["odds_american"],
                    "why": why,
                    "_player_key": player_key,
                }
                k = (rec["event_id"] or rec["game"], player_key)
                prev = best.get(k)
                if prev is None or (rec["edge"], float(odds)) > (prev["edge"], float(prev["odds"])):
                    best[k] = rec

    print(
        f"Tennis matching: {len(games)} pregame ML matches | "
        f"{rated_count} rated | {skipped_unrated} skipped (unmatched/<{MIN_MATCHES} matches) | "
        f"{skipped_doubles} skipped (doubles)"
    )
    if utr_players_seen:
        print(
            f"UTR Pro Series players in feed: {len(utr_players_rated)}/{len(utr_players_seen)} rated "
            f"(rated: {sorted(utr_players_rated)})"
        )

    recs = sorted(best.values(), key=lambda x: -x["edge"])
    return recs


def write_html(recs, review=(), ratings_meta=None):
    def fmt(n):
        return f"+{n}" if n > 0 else str(n)

    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    latest_data = (ratings_meta or {}).get("latest_match_date") or "unknown"
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <title>Tennis Plays (Experimental)</title>
  <style>
    :root { --bg:#0f1115; --card:#1a1d24; --border:#2a2e38; --text:#e8eaed; --muted:#9aa0a6; --green:#34d399; --amber:#fbbf24; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; padding:14px; max-width:640px; margin:0 auto; }
    header { margin-bottom:16px; }
    h1 { font-size:1.25rem; font-weight:600; }
    .badge { display:inline-block; vertical-align:middle; margin-left:6px; padding:2px 7px; border:1px solid var(--amber); border-radius:6px; font-size:0.72rem; font-weight:700; color:var(--amber); }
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
    <h1>Tennis – Numbers You Can Bet <span class="badge">Experimental</span></h1>
    <div class="meta">Experimental – new model, untested · Surface-adjusted Elo + market blend (ATP/WTA, moneyline only)</div>
    <div class="meta">Updated """ + updated + """ · Ratings through """ + escape(str(latest_data)) + """ · Tap a card to open the book</div>
    <div class="meta">Grade = size of blended edge vs. our """ + f"{TENNIS_ML_CUTOFF:g}" + """ pp cutoff, not a guarantee.</div>
  </header>
  <p style="margin-bottom:12px;"><a href="../index.html">← All boards</a></p>
"""
    if not recs:
        html += '<div class="empty">No clear edges right now (or no rated tennis matches with DK/FD lines posted).</div>'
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
            html += f'''<a class="play" href="{escape(link)}" target="_blank" rel="noopener">
  <div class="pick">{escape(r["pick"])} ({fmt(r["odds"])}) @{escape(str(r["book"]))} <span class="grade">{grade_for(r["market"], LEAGUE, r["edge"], model_version=MODEL_VERSION)}</span></div>
  <div class="game">{escape(r["game"])}{start_time_html(r)}</div>
  <div class="details">{escape(r["market"])} · Blended edge ~{r["edge"]} pp · {escape(r["note"])}</div>
  {why_html(r)}
</a>'''
    if review:
        html += f'<div class="review-title">Held for review · edge over {TENNIS_REVIEW_LIMIT:g} pp (moneyline) · not logged</div>'
        for r in review:
            html += '<div class="play review">'
            html += f'<div class="pick">REVIEW · {escape(r["pick"])} ({fmt(r["odds"])}) @{escape(str(r["book"]))} <span class="grade">review</span></div>'
            html += f'<div class="game">{escape(r["game"])}{start_time_html(r)}</div>'
            html += f'<div class="details">{escape(r["market"])} · Blended edge ~{r["edge"]} pp · {escape(r["note"])}</div>'
            html += why_html(r)
            html += '</div>'
    html += f"""
  <footer>
    Experimental – new model, untested. Surface-adjusted Elo ({int(round(MARKET_BLEND_WEIGHT * 100))}% model / {int(round((1 - MARKET_BLEND_WEIGHT) * 100))}% market blend) built from free public ATP/WTA match history.<br>
    Players with fewer than {MIN_MATCHES} rated matches or unmatched names are skipped; {MIN_MATCHES}–{FULL_SAMPLE_MATCHES - 1} matches shrunk toward market.
  </footer>
</body>
</html>
"""
    html = html.replace("  <footer>", "  " + final_section_html(LEAGUE) + "  <footer>", 1)
    Path("tennis").mkdir(exist_ok=True)
    Path("tennis/board.html").write_text(html, encoding="utf-8")
    print(f"Wrote tennis/board.html with {len(recs)} plays")


if __name__ == "__main__":
    Path("tennis").mkdir(exist_ok=True)
    ratings_meta, players, matchers = load_ratings()
    rows = fetch_odds()
    recs = build_recs(rows, (ratings_meta, players, matchers))
    recs, review = split_review(recs)
    write_html(recs, review, ratings_meta=ratings_meta)
    save_picks(LEAGUE, MODEL_VERSION, recs)
    from close_lines import update_closing
    update_closing(LEAGUE, rows)
