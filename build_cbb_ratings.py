#!/usr/bin/env python3
"""Build opponent-adjusted college basketball team ratings from ESPN's free public data.

Sources (no API key):
  - ESPN D1 team list:  site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/teams
  - ESPN D1 scoreboards (groups=50) for every day of the current season
  - ESPN game summaries (box scores) for completed games

Ratings use the same scale as the original hand-set CBB ratings:
  offense / defense = points per 100 possessions, pace = possessions per game.
  possessions = FGA - OREB + total turnovers + 0.475 * FTA (average of both teams).

Method:
  - Only games between two D1 teams are used (games vs non-D1 opponents are dropped).
  - Each game's efficiency is adjusted to a neutral site using the model's 3.2-point
    home edge (half on offense, half on defense).
  - Iterative opponent adjustment: a team's offense is credited for the defenses it
    faced, its defense for the offenses it faced, and pace for opponents' pace.
  - Ratings regress toward the D1 average with REGRESS_GAMES pseudo-games.
  - Teams with fewer than MIN_GAMES D1 games are left unrated.

Writes cbb/ratings.json (ratings plus name aliases for matching SharpAPI/ESPN names).
"""
import json
import re
import sys
import time
import unicodedata
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT_FILE = Path("cbb/ratings.json")
SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball"
MIN_GAMES = 5
REGRESS_GAMES = 3.0
HOME_EDGE = 3.2
ITERATIONS = 60
FORMULA_SCALE = 2.0  # see compute_ratings: matches the (off + opp def) / 2 formula
MIN_SLOPE = 0.8


def fetch_json(url, attempts=4):
    last = None
    for a in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except Exception as e:  # network hiccup; retry
            last = e
            time.sleep(1 + a)
    raise RuntimeError(f"fetch failed: {url}: {last}")


def season_start(today):
    # The season tips off in early November; start collecting on Oct 15.
    year = today.year if today.month >= 8 else today.year - 1
    return datetime(year, 10, 15, tzinfo=timezone.utc).date()


def norm_name(name):
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("\u2019", "")
    s = re.sub(r"[().]", " ", s)
    s = s.replace("-", " ")
    return " ".join(s.split())


EXTRA_ALIASES = {
    # SharpAPI / common variants -> ESPN location
    "boise": "Boise State", "uconn": "UConn", "connecticut": "UConn",
    "pitt": "Pittsburgh", "umass": "Massachusetts", "ole miss": "Ole Miss",
    "miami fl": "Miami", "miami florida": "Miami", "miami ohio": "Miami (OH)",
    "miami oh": "Miami (OH)", "nc state": "NC State", "north carolina state": "NC State",
    "st johns": "St. John's", "saint johns": "St. John's", "st. john's": "St. John's",
    "penn": "Pennsylvania", "smu": "SMU", "lsu": "LSU", "vcu": "VCU", "byu": "BYU",
    "ucf": "UCF", "unlv": "UNLV", "utep": "UTEP", "utsa": "UTSA", "usc": "USC",
    "uab": "UAB", "fdu": "Fairleigh Dickinson", "etsu": "East Tennessee State",
    "siue": "SIU Edwardsville", "lmu": "Loyola Marymount", "appalachian state": "App State",
    "louisiana lafayette": "Louisiana", "ul lafayette": "Louisiana",
    "texas a and m": "Texas A&M", "loyola md": "Loyola Maryland", "loyola maryland": "Loyola Maryland",
    "st marys": "Saint Mary's", "st josephs": "Saint Joseph's", "st louis": "Saint Louis",
    "st peters": "Saint Peter's", "st bonaventure": "St. Bonaventure",
    "saint bonaventure": "St. Bonaventure", "unc": "North Carolina",
    "southern california": "USC", "mississippi": "Ole Miss", "hawaii": "Hawai'i",
    "liu": "Long Island University", "illinois chicago": "UIC",
    "csu fullerton": "Cal State Fullerton", "csu bakersfield": "Cal State Bakersfield",
    "csu northridge": "Cal State Northridge", "mcneese state": "McNeese",
    "utrgv": "UT Rio Grande Valley", "college of charleston": "Charleston",
    "utrgv vaqueros": "UT Rio Grande Valley", "long island": "Long Island University",
    "ut arlington": "UT Arlington", "texas arlington": "UT Arlington",
    "ut martin": "UT Martin", "tennessee martin": "UT Martin",
    "middle tennessee state": "Middle Tennessee", "mtsu": "Middle Tennessee",
    "seattle": "Seattle U", "sam houston state": "Sam Houston",
    "nebraska omaha": "Omaha", "louisiana monroe": "UL Monroe", "ulm": "UL Monroe",
    "cal baptist": "California Baptist", "detroit": "Detroit Mercy",
    "iwu indianapolis": "IU Indianapolis", "iu indy": "IU Indianapolis",
    "queens nc": "Queens University", "queens university of charlotte": "Queens University",
    "houston baptist": "Houston Christian", "dixie state": "Utah Tech",
}


def alias_variants(text):
    n = norm_name(text)
    out = {n}
    if " state" in n:
        out.add(n.replace(" state", " st"))
    if n.startswith("saint "):
        out.add("st " + n[len("saint "):])
    if n.startswith("st "):
        out.add("saint " + n[len("st "):])
    if n.endswith(" university"):
        out.add(n[: -len(" university")])
    return {x for x in out if x}


def build_aliases(teams):
    """teams: {id: espn team dict}. Returns alias -> key, dropping ambiguous aliases."""
    owners = defaultdict(set)
    keys = {}
    for tid, t in teams.items():
        key = t.get("location") or t.get("displayName")
        keys[tid] = key
    key_by_norm = {norm_name(k): k for k in keys.values()}
    for tid, t in teams.items():
        key = keys[tid]
        for field in ("location", "displayName", "shortDisplayName", "nickname"):
            if t.get(field):
                for v in alias_variants(t[field]):
                    owners[v].add(key)
        if t.get("location") and t.get("name"):
            for v in alias_variants(f"{t['location']} {t['name']}"):
                owners[v].add(key)
    aliases = {a: next(iter(ks)) for a, ks in owners.items() if len(ks) == 1}
    for a, key in EXTRA_ALIASES.items():
        target = key_by_norm.get(norm_name(key))
        if target:
            aliases.setdefault(norm_name(a), target)
    return aliases, keys


def parse_box(summary):
    out = {}
    for t in summary.get("teams", []):
        st = t.get("stats") or {}
        try:
            fga = float(str(st["fieldGoalsMade-fieldGoalsAttempted"]).split("-")[1])
            fta = float(str(st["freeThrowsMade-freeThrowsAttempted"]).split("-")[1])
            oreb = float(st["offensiveRebounds"])
            to = float(st.get("totalTurnovers", st.get("turnovers")))
        except (KeyError, ValueError, IndexError, TypeError):
            return None
        out[str(t["id"])] = fga - oreb + to + 0.475 * fta
    return out if len(out) == 2 else None


def collect_games(start, end):
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)

    def day_events(day):
        data = fetch_json(f"{SITE}/scoreboard?dates={day}&groups=50&limit=500")
        return data.get("events") or []

    with ThreadPoolExecutor(8) as ex:
        boards = list(ex.map(day_events, days))
    events = {}
    for evs in boards:
        for e in evs:
            events[e["id"]] = e
    done = [e for e in events.values() if ((e.get("status") or {}).get("type") or {}).get("completed")]

    def summary(e):
        try:
            data = fetch_json(f"{SITE}/summary?event={e['id']}")
        except Exception:
            return e["id"], None
        teams = []
        for t in (data.get("boxscore") or {}).get("teams") or []:
            teams.append({"id": str((t.get("team") or {}).get("id")),
                          "stats": {s.get("name"): s.get("displayValue") for s in t.get("statistics") or []}})
        return e["id"], {"teams": teams}

    with ThreadPoolExecutor(12) as ex:
        boxes = dict(ex.map(summary, done))
    return events, done, boxes


def game_rows(done, boxes, d1_ids):
    rows = []
    skipped = 0
    for e in done:
        comp = (e.get("competitions") or [{}])[0]
        sides = {}
        for c in comp.get("competitors") or []:
            sides[c.get("homeAway")] = c
        if "home" not in sides or "away" not in sides:
            skipped += 1
            continue
        h = str(sides["home"]["team"]["id"])
        a = str(sides["away"]["team"]["id"])
        if h not in d1_ids or a not in d1_ids:
            continue  # non-D1 opponent: dropped
        poss = parse_box(boxes.get(e["id"]) or {})
        try:
            hp = float(sides["home"].get("score"))
            ap = float(sides["away"].get("score"))
        except (TypeError, ValueError):
            skipped += 1
            continue
        if not poss or min(poss.values()) <= 30 or hp <= 0 or ap <= 0:
            skipped += 1
            continue
        rows.append({"id": e["id"], "home": h, "away": a, "hp": hp, "ap": ap,
                     "poss": (poss[h] + poss[a]) / 2, "neutral": bool(comp.get("neutralSite"))})
    return rows, skipped


def compute_ratings(rows, d1_ids):
    lg_eff = 100 * sum(r["hp"] + r["ap"] for r in rows) / sum(2 * r["poss"] for r in rows)
    lg_pace = sum(r["poss"] for r in rows) / len(rows)
    hca_eff = 100 * HOME_EDGE / lg_pace / 2
    obs = defaultdict(list)
    for r in rows:
        for t, o, pts, opts, site in ((r["home"], r["away"], r["hp"], r["ap"], 1),
                                      (r["away"], r["home"], r["ap"], r["hp"], -1)):
            if r["neutral"]:
                site = 0
            obs[t].append((o, 100 * pts / r["poss"], 100 * opts / r["poss"], r["poss"], site))
    off = {t: lg_eff for t in d1_ids}
    de = {t: lg_eff for t in d1_ids}
    pace = {t: lg_pace for t in d1_ids}
    k = REGRESS_GAMES
    for _ in range(ITERATIONS):
        no, nd, npc = {}, {}, {}
        for t in d1_ids:
            lst = obs.get(t, [])
            n = len(lst)
            so = sum(o_ - s * hca_eff + (lg_eff - de[o]) for o, o_, d_, p_, s in lst)
            sd = sum(d_ + s * hca_eff + (lg_eff - off[o]) for o, o_, d_, p_, s in lst)
            sp = sum(p_ + (lg_pace - pace[o]) for o, o_, d_, p_, s in lst)
            no[t] = (so + k * lg_eff) / (n + k)
            nd[t] = (sd + k * lg_eff) / (n + k)
            npc[t] = (sp + k * lg_pace) / (n + k)
        mo = sum(no.values()) / len(no)
        md = sum(nd.values()) / len(nd)
        mp = sum(npc.values()) / len(npc)
        off = {t: no[t] - mo + lg_eff for t in d1_ids}
        de = {t: nd[t] - md + lg_eff for t in d1_ids}
        pace = {t: npc[t] - mp + lg_pace for t in d1_ids}
    # Scale conversion, not a fudge factor. The opponent adjustment above estimates
    # additive efficiencies: a matchup's expected points per 100 is
    # team offense + opponent defense - league average. The unchanged projection
    # formula averages them instead, pace * (off + opp def) / 2 / 100, which halves
    # every efficiency difference from the league average. Store each rating as
    # league + 2 * (additive rating - league) so the averaging formula returns the
    # additive expectation. Pace is not rescaled.
    off = {t: lg_eff + FORMULA_SCALE * (off[t] - lg_eff) for t in d1_ids}
    de = {t: lg_eff + FORMULA_SCALE * (de[t] - lg_eff) for t in d1_ids}
    gp = {t: len(obs.get(t, [])) for t in d1_ids}
    return off, de, pace, gp, lg_eff, lg_pace


def projected_home_margin(h, a, neutral, off, de, pace, keys_unused=None):
    """Home margin from the unchanged CBB formula, home edge 3.2 unless neutral."""
    poss = (pace[h] + pace[a]) / 2
    hp = poss * ((off[h] + de[a]) / 2) / 100
    ap = poss * ((off[a] + de[h]) / 2) / 100
    return hp - ap + (0.0 if neutral else HOME_EDGE)


def spread_slope(pairs):
    """Slope of market home margin regressed on model home margin."""
    n = len(pairs)
    if n < 3:
        return None
    mx = sum(m for m, _ in pairs) / n
    my = sum(k for _, k in pairs) / n
    sxx = sum((m - mx) ** 2 for m, _ in pairs)
    if sxx == 0:
        return None
    return sum((m - mx) * (k - my) for m, k in pairs) / sxx


def market_pairs(day, off, de, pace, gp, d1_ids):
    """(model home margin, market home margin) for a day's ESPN games with a spread."""
    data = fetch_json(f"{SITE}/scoreboard?dates={day}&groups=50&limit=500")
    pairs = []
    for e in data.get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        odds = comp.get("odds") or []
        if not odds or odds[0].get("spread") is None:
            continue
        sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if "home" not in sides or "away" not in sides:
            continue
        h = str(sides["home"]["team"]["id"])
        a = str(sides["away"]["team"]["id"])
        if h not in d1_ids or a not in d1_ids or gp.get(h, 0) < MIN_GAMES or gp.get(a, 0) < MIN_GAMES:
            continue
        try:
            market_home = -float(odds[0]["spread"])
        except (TypeError, ValueError):
            continue
        pairs.append((projected_home_margin(h, a, bool(comp.get("neutralSite")), off, de, pace), market_home))
    return pairs


def main():
    now = datetime.now(timezone.utc)
    teams_data = fetch_json(f"{SITE}/teams?limit=500")
    teams = {str(t["team"]["id"]): t["team"] for t in teams_data["sports"][0]["leagues"][0]["teams"]}
    if len(teams) < 300:
        raise SystemExit(f"ESPN D1 team list looks incomplete ({len(teams)}); keeping previous ratings")
    events, done, boxes = collect_games(season_start(now.date()), now.date())
    rows, skipped = game_rows(done, boxes, set(teams))
    if len(rows) < 200:
        raise SystemExit(f"Only {len(rows)} usable D1 games; keeping previous ratings")
    off, de, pace, gp, lg_eff, lg_pace = compute_ratings(rows, set(teams))
    # Calibration sanity check: market spreads should move about 1 point per model
    # point. If the slope drops below MIN_SLOPE, keep the previous ratings.
    slope = None
    pairs = []
    try:
        pairs = market_pairs(now.strftime("%Y%m%d"), off, de, pace, gp, set(teams))
        slope = spread_slope(pairs)
        if slope is not None:
            print(f"Calibration: market spread vs model spread slope {slope:.3f} over {len(pairs)} games")
    except Exception as e:
        print(f"Calibration check skipped: {e}")
    if slope is not None and len(pairs) >= 15 and slope < MIN_SLOPE:
        raise SystemExit(f"Spread slope {slope:.3f} is below {MIN_SLOPE}; keeping previous ratings")
    aliases, keys = build_aliases(teams)
    mascots = {keys[t]: norm_name(teams[t].get("name")) for t in teams}
    out_teams = {}
    for t in teams:
        if gp[t] < MIN_GAMES:
            continue
        out_teams[keys[t]] = {
            "id": t, "off": round(off[t], 1), "def": round(de[t], 1), "pace": round(pace[t], 1),
            "games": gp[t], "short": teams[t].get("shortDisplayName"), "mascot": teams[t].get("name"),
        }
    if len(out_teams) < 300:
        raise SystemExit(f"Only {len(out_teams)} teams rated; keeping previous ratings")
    payload = {
        "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": now.year + 1 if now.month >= 8 else now.year,
        "source": "ESPN public D1 scoreboards and game box scores",
        "games_used": len(rows),
        "games_skipped": skipped,
        "min_games": MIN_GAMES,
        "regress_games": REGRESS_GAMES,
        "formula_scale": FORMULA_SCALE,
        "spread_slope": None if slope is None else round(slope, 3),
        "league_eff": round(lg_eff, 2),
        "league_pace": round(lg_pace, 2),
        "teams": dict(sorted(out_teams.items())),
        "aliases": dict(sorted(aliases.items())),
        "mascots": dict(sorted(mascots.items())),
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT_FILE)
    print(f"Wrote {OUT_FILE}: {len(out_teams)} teams rated from {len(rows)} D1 games "
          f"(league eff {lg_eff:.2f}, pace {lg_pace:.2f}); {len(aliases)} aliases")
    top = sorted(out_teams, key=lambda k: -(out_teams[k]["off"] - out_teams[k]["def"]))
    for i, k in enumerate(top[:25], 1):
        r = out_teams[k]
        print(f"  {i:2d}. {k:22s} off {r['off']:6.1f} def {r['def']:6.1f} pace {r['pace']:5.1f} gp {r['games']}")
    unrated = sorted(keys[t] for t in teams if gp[t] < MIN_GAMES)
    if unrated:
        print("Unrated (< min games):", ", ".join(unrated))


if __name__ == "__main__":
    sys.exit(main())
