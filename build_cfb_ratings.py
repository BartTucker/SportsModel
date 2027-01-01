#!/usr/bin/env python3
"""Build opponent-adjusted College Football (FBS) team ratings from ESPN's free public data.

Sources (no API key):
  - ESPN FBS team list via standings?group=80
  - ESPN FBS scoreboards (groups=80) for all regular-season and postseason/bowl weeks
  - ESPN game summaries (pickcenter closing spreads) for calibration

Method:
  - All completed FBS games (regular season + bowls)
  - Non-FBS (FCS) opponents are pooled into a single virtual opponent and
    down-weighted (FCS_WEIGHT) so blowouts against FCS teams do not inflate ratings
  - Iterative additive opponent adjustment on points scored and points allowed,
    with the model's 2.5-point home edge removed (0 on neutral sites)
  - Modest linear recency weighting (RECENCY_MIN in Week 1 -> 1.0 in latest week)
  - Light regression toward the FBS average (REGRESS_GAMES pseudo-games)
  - Offense and defense stored on the scale the unchanged averaging formula
    (off + opp_def) / 2 expects: league_avg + 2 * (additive_rating - league_avg)

Writes cfb/ratings.json (ratings plus aliases and mascots for update_cfb.py).
"""
import json
import re
import sys
import time
import unicodedata
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

OUT_FILE = Path("cfb/ratings.json")
SITE = "https://site.api.espn.com/apis/site/v2/sports/football/college-football"
STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/football/college-football/standings?group=80"
MIN_GAMES = 4
REGRESS_GAMES = 1.0
RECENCY_MIN = 0.85
FCS_WEIGHT = 0.35
FCS_ID = "__FCS__"
HOME_EDGE = 2.5
ITERATIONS = 100
FORMULA_SCALE = 2.0
MIN_SLOPE = 0.75
MAX_SLOPE = 1.35
MIN_SLOPE_GAMES = 10
REGULAR_WEEKS = 16
POSTSEASON_WEEKS = 3


def fetch_json(url, attempts=4):
    last = None
    for a in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except Exception as e:
            last = e
            time.sleep(1 + a)
    raise RuntimeError(f"fetch failed: {url}: {last}")


def norm_name(name):
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("\u2019", "")
    s = re.sub(r"[().,]", " ", s)
    s = s.replace("-", " ")
    s = " ".join(s.split())
    s = re.sub(r"\bst$", "state", s)
    s = re.sub(r"\bst\b(?= )", "state", s)
    return s


EXTRA_ALIASES = {
    "miami fl": "Miami",
    "miami florida": "Miami",
    "miami fla": "Miami",
    "university of miami": "Miami",
    "miami oh": "Miami (OH)",
    "miami ohio": "Miami (OH)",
    "miami oh redhawks": "Miami (OH)",
    "miami ohio redhawks": "Miami (OH)",
    "miami redhawks": "Miami (OH)",
    "appalachian state": "App State",
    "appalachian st": "App State",
    "app state": "App State",
    "ecu": "East Carolina",
    "east carolina": "East Carolina",
    "east carolina pirates": "East Carolina",
    "cal": "California",
    "pitt": "Pittsburgh",
    "southern california": "USC",
    "mississippi": "Ole Miss",
    "louisiana state": "LSU",
    "central florida": "UCF",
    "brigham young": "BYU",
    "southern methodist": "SMU",
    "north carolina state": "NC State",
    "nc state": "NC State",
    "texas christian": "TCU",
    "texas a and m": "Texas A&M",
    "uconn": "UConn",
    "connecticut": "UConn",
    "umass": "Massachusetts",
    "fiu": "Florida International",
    "fau": "Florida Atlantic",
    "usf": "South Florida",
    "ulm": "UL Monroe",
    "louisiana monroe": "UL Monroe",
    "louisiana lafayette": "Louisiana",
    "ul lafayette": "Louisiana",
    "san diego aztecs": "San Diego State",
    "sdsu": "San Diego State",
    "sjsu": "San José State",
    "san jose state": "San José State",
    "hawaii": "Hawai'i",
    "hawai i": "Hawai'i",
    "wku": "Western Kentucky",
    "mtsu": "Middle Tennessee",
    "middle tennessee state": "Middle Tennessee",
    "niu": "Northern Illinois",
    "cmu": "Central Michigan",
    "emu": "Eastern Michigan",
    "wmu": "Western Michigan",
    "bgsu": "Bowling Green",
    "utep": "UTEP",
    "utsa": "UTSA",
    "uab": "UAB",
    "unlv": "UNLV",
    "nmsu": "New Mexico State",
    "ndsu": "North Dakota State",
    "sac state": "Sacramento State",
    "sam houston state": "Sam Houston",
    "southern mississippi": "Southern Miss",
}


def fetch_fbs_teams():
    data = fetch_json(STANDINGS_URL)
    teams = {}

    def walk(node):
        for ent in (node.get("standings") or {}).get("entries") or []:
            t = ent.get("team") or {}
            if t.get("id"):
                teams[str(t["id"])] = t
        for ch in node.get("children") or []:
            walk(ch)

    walk(data)
    return teams


def build_aliases(teams):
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
                owners[norm_name(t[field])].add(key)
        if t.get("location") and t.get("name"):
            owners[norm_name(f"{t['location']} {t['name']}")].add(key)
    aliases = {a: next(iter(ks)) for a, ks in owners.items() if a and len(ks) == 1}
    for a, target_name in EXTRA_ALIASES.items():
        target = key_by_norm.get(norm_name(target_name))
        if target:
            aliases[norm_name(a)] = target
    mascots = {keys[tid]: norm_name(t.get("name") or "") for tid, t in teams.items() if t.get("name")}
    return aliases, mascots, keys


def collect_games(fbs_ids):
    queries = [(2, w) for w in range(1, REGULAR_WEEKS + 1)] + [(3, w) for w in range(1, POSTSEASON_WEEKS + 1)]

    def fetch_slot(sw):
        st_type, w = sw
        try:
            data = fetch_json(f"{SITE}/scoreboard?groups=80&seasontype={st_type}&week={w}&limit=200", attempts=3)
        except Exception:
            return sw, {}, []
        return sw, data.get("season") or {}, data.get("events") or []

    with ThreadPoolExecutor(8) as ex:
        slots = list(ex.map(fetch_slot, queries))

    seen = set()
    rows = []
    upcoming = []
    skipped = 0
    season_year = None

    for (st_type, w), season, evs in slots:
        if season.get("year"):
            season_year = season["year"]
        wk_idx = w if st_type == 2 else REGULAR_WEEKS + w
        for e in evs:
            eid = str(e.get("id") or "")
            if not eid or eid in seen:
                continue
            seen.add(eid)
            comp = (e.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            if "home" not in sides or "away" not in sides:
                skipped += 1
                continue
            h = str((sides["home"].get("team") or {}).get("id") or "")
            a = str((sides["away"].get("team") or {}).get("id") or "")
            if h not in fbs_ids and a not in fbs_ids:
                continue
            neutral = bool(comp.get("neutralSite"))
            completed = bool(((e.get("status") or {}).get("type") or {}).get("completed"))
            if completed:
                try:
                    hp = float(sides["home"].get("score"))
                    ap = float(sides["away"].get("score"))
                except (TypeError, ValueError):
                    skipped += 1
                    continue
                rows.append({
                    "id": eid, "week": wk_idx, "season_type": st_type,
                    "home": h, "away": a, "hp": hp, "ap": ap, "neutral": neutral,
                })
            else:
                odds = comp.get("odds") or []
                sp = odds[0].get("spread") if odds else None
                if sp is not None and h in fbs_ids and a in fbs_ids:
                    try:
                        upcoming.append({
                            "id": eid, "week": wk_idx, "home": h, "away": a,
                            "neutral": neutral, "spread": float(sp),
                        })
                    except (TypeError, ValueError):
                        pass

    return rows, upcoming, skipped, season_year


def compute_ratings(rows, fbs_ids, regress_games=REGRESS_GAMES, recency_min=RECENCY_MIN,
                    fcs_weight=FCS_WEIGHT, home_edge=HOME_EDGE, iterations=ITERATIONS):
    in_rows = [r for r in rows if r["home"] in fbs_ids and r["away"] in fbs_ids]
    if not in_rows:
        raise ValueError("No completed FBS-vs-FBS games provided")

    max_w = max(r["week"] for r in rows)
    min_w = min(r["week"] for r in rows)
    span = max(1, max_w - min_w)

    lg_avg = sum(r["hp"] + r["ap"] for r in in_rows) / (2 * len(in_rows))
    hca = home_edge / 2.0
    obs = defaultdict(list)
    gp = defaultdict(int)
    has_fcs = False

    for r in rows:
        h, a = r["home"], r["away"]
        h_in, a_in = h in fbs_ids, a in fbs_ids
        if not h_in and not a_in:
            continue
        w = recency_min + (1.0 - recency_min) * ((r["week"] - min_w) / span)
        if not h_in or not a_in:
            w *= fcs_weight
            has_fcs = True
            h_node = h if h_in else FCS_ID
            a_node = a if a_in else FCS_ID
        else:
            h_node, a_node = h, a
        s_h = 0 if r["neutral"] else 1
        obs[h_node].append((a_node, r["hp"], r["ap"], s_h, w))
        obs[a_node].append((h_node, r["ap"], r["hp"], -s_h, w))
        if h_in:
            gp[h] += 1
        if a_in:
            gp[a] += 1

    all_ids = list(fbs_ids) + ([FCS_ID] if has_fcs else [])
    off = {t: lg_avg for t in all_ids}
    de = {t: lg_avg for t in all_ids}
    k = float(regress_games)

    for _ in range(iterations):
        no, nd = {}, {}
        for t in all_ids:
            lst = obs.get(t, [])
            sw = sum(w for _, _, _, _, w in lst)
            so = sum(w * (pts - s * hca + (lg_avg - de[o])) for o, pts, opts, s, w in lst)
            sd = sum(w * (opts + s * hca + (lg_avg - off[o])) for o, pts, opts, s, w in lst)
            reg = k if t != FCS_ID else 1.0
            no[t] = (so + reg * lg_avg) / (sw + reg)
            nd[t] = (sd + reg * lg_avg) / (sw + reg)
        mo = sum(no[t] for t in fbs_ids) / len(fbs_ids)
        md = sum(nd[t] for t in fbs_ids) / len(fbs_ids)
        off = {t: no[t] - mo + lg_avg for t in all_ids}
        de = {t: nd[t] - md + lg_avg for t in all_ids}

    # Scale conversion for the unchanged averaging formula (off + opp_def) / 2.
    off_s = {t: lg_avg + FORMULA_SCALE * (off[t] - lg_avg) for t in fbs_ids}
    de_s = {t: lg_avg + FORMULA_SCALE * (de[t] - lg_avg) for t in fbs_ids}
    fcs_virtual = None
    if has_fcs:
        fcs_virtual = {"off": round(off[FCS_ID], 1), "def": round(de[FCS_ID], 1)}
    return off_s, de_s, gp, lg_avg, fcs_virtual


def projected_home_margin(h, a, neutral, off, de, home_edge=HOME_EDGE):
    hp = (off[h] + de[a]) / 2.0
    ap = (off[a] + de[h]) / 2.0
    return (hp - ap) + (0.0 if neutral else home_edge)


def spread_slope_and_mae(pairs):
    n = len(pairs)
    if n < 2:
        return None, None
    xs = [x for x, _ in pairs]
    ys = [y for _, y in pairs]
    mx = sum(xs) / n
    my = sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in pairs) / var if var else None
    mae = sum(abs(x - y) for x, y in pairs) / n
    return slope, mae


def calibration_pairs(rows, upcoming, fbs_ids, off, de, gp):
    pairs = []
    seen = set()
    for r in upcoming:
        h, a = r["home"], r["away"]
        if gp.get(h, 0) < MIN_GAMES or gp.get(a, 0) < MIN_GAMES:
            continue
        seen.add(r["id"])
        mod = projected_home_margin(h, a, r["neutral"], off, de)
        pairs.append((-r["spread"], mod))

    fbs_done = [r for r in rows if r["home"] in fbs_ids and r["away"] in fbs_ids and r["id"] not in seen]
    max_w = max((r["week"] for r in fbs_done), default=0)
    # Use recent completed games (last ~3 weeks + bowls, capped at 120 most recent).
    recent = [r for r in fbs_done if r["season_type"] == 3 or r["week"] >= max(1, max_w - 4)]
    recent = sorted(recent, key=lambda r: (r["week"], r["id"]), reverse=True)[:120]

    def fetch_close(r):
        try:
            pc = fetch_json(f"{SITE}/summary?event={r['id']}", attempts=2).get("pickcenter") or []
            if pc and pc[0].get("spread") is not None:
                return r, float(pc[0]["spread"])
        except Exception:
            pass
        return r, None

    with ThreadPoolExecutor(12) as ex:
        results = list(ex.map(fetch_close, recent))

    for r, sp in results:
        if sp is None:
            continue
        h, a = r["home"], r["away"]
        if gp.get(h, 0) < MIN_GAMES or gp.get(a, 0) < MIN_GAMES:
            continue
        mod = projected_home_margin(h, a, r["neutral"], off, de)
        pairs.append((-sp, mod))
    return pairs


def main():
    now = datetime.now(timezone.utc)
    teams = fetch_fbs_teams()
    if len(teams) < 120:
        raise SystemExit(f"Expected >=120 FBS teams from ESPN, got {len(teams)}")

    aliases, mascots, keys = build_aliases(teams)
    rows, upcoming, skipped, season_year = collect_games(set(teams))
    if len(rows) < 200:
        raise SystemExit(f"Too few completed CFB games ({len(rows)}); keeping previous ratings")

    off, de, gp, lg_avg, fcs_virtual = compute_ratings(rows, set(teams))
    pairs = calibration_pairs(rows, upcoming, set(teams), off, de, gp)
    slope, mae = spread_slope_and_mae(pairs)
    if slope is not None:
        print(f"Spread calibration: slope {slope:.3f}, MAE {mae:.2f} across {len(pairs)} recent/upcoming ESPN games")
    if len(pairs) >= MIN_SLOPE_GAMES and (slope is None or slope < MIN_SLOPE or slope > MAX_SLOPE):
        raise SystemExit(f"Spread slope {slope} outside [{MIN_SLOPE}, {MAX_SLOPE}]; keeping previous ratings")

    out_teams = {}
    for tid, t in teams.items():
        if gp.get(tid, 0) < MIN_GAMES:
            continue
        key = keys[tid]
        out_teams[key] = {
            "id": tid,
            "off": round(off[tid], 1),
            "def": round(de[tid], 1),
            "games": gp[tid],
            "name": t.get("displayName"),
        }
    if len(out_teams) < 120:
        raise SystemExit(f"Only {len(out_teams)} FBS teams rated; keeping previous ratings")

    out_aliases = {a: k for a, k in sorted(aliases.items()) if k in out_teams}
    out_mascots = {k: v for k, v in sorted(mascots.items()) if k in out_teams and v}
    payload = {
        "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": season_year or (now.year if now.month >= 8 else now.year - 1),
        "source": "ESPN public CFB FBS scoreboards (regular season + bowls) and closing spreads",
        "games_used": len(rows),
        "games_skipped": skipped,
        "min_games": MIN_GAMES,
        "regress_games": REGRESS_GAMES,
        "recency_min": RECENCY_MIN,
        "fcs_weight": FCS_WEIGHT,
        "fcs_virtual": fcs_virtual,
        "formula_scale": FORMULA_SCALE,
        "spread_slope": None if slope is None else round(slope, 3),
        "spread_mae": None if mae is None else round(mae, 2),
        "spread_slope_games": len(pairs),
        "league_ppg": round(lg_avg, 2),
        "teams": dict(sorted(out_teams.items())),
        "aliases": out_aliases,
        "mascots": out_mascots,
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT_FILE)
    print(f"Wrote {OUT_FILE}: {len(out_teams)} teams rated from {len(rows)} games (league PPG {lg_avg:.2f})")
    ranked = sorted(out_teams, key=lambda k: -(out_teams[k]["off"] - out_teams[k]["def"]))
    for i, k in enumerate(ranked[:15], 1):
        r = out_teams[k]
        print(f"  {i:2d}. {k:18s} off {r['off']:5.1f} def {r['def']:5.1f} net {(r['off']-r['def'])/2:+5.1f} gp {r['games']}")


if __name__ == "__main__":
    sys.exit(main())
