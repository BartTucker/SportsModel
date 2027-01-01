#!/usr/bin/env python3
"""Build opponent-adjusted NFL team ratings from ESPN's free public data.

Sources (no API key):
  - ESPN NFL team list and regular-season weekly scoreboards (seasontype=2)
  - ESPN game summaries (pickcenter closing spreads) for calibration

Method:
  - Only completed regular-season games (season type 2) between NFL teams
  - Iterative additive opponent adjustment on points scored and points allowed,
    with the model's 2.5-point home edge removed (0 on neutral sites)
  - Modest linear recency weighting (RECENCY_MIN in Week 1 -> 1.0 in latest week)
  - Light regression toward the league average (REGRESS_GAMES pseudo-games)
  - Offense and defense stored on the scale the unchanged averaging formula
    (off + opp_def) / 2 expects: league_avg + 2 * (additive_rating - league_avg)

A calibration guard compares ESPN market/closing spreads for recent and upcoming
games with the model spreads and keeps the previous ratings if the slope is out
of range.

Writes nfl/ratings.json. Team keys are the nicknames used by update_nfl.py
("Chiefs", "Bills", "Ravens", ...).
"""
import json
import sys
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

OUT_FILE = Path("nfl/ratings.json")
SITE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
MIN_GAMES = 4
REGRESS_GAMES = 2.0
RECENCY_MIN = 0.75
HOME_EDGE = 2.5
ITERATIONS = 80
FORMULA_SCALE = 2.0
MIN_SLOPE = 0.75
MAX_SLOPE = 1.35
MIN_SLOPE_GAMES = 10
REGULAR_SEASON = 2
MAX_WEEKS = 18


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


def team_key(team):
    return team.get("name") or team.get("displayName")


def fetch_teams():
    data = fetch_json(f"{SITE}/teams?limit=50")
    out = {}
    for s in data.get("sports") or []:
        for lg in s.get("leagues") or []:
            for item in lg.get("teams") or []:
                t = item.get("team") or {}
                if t.get("id"):
                    out[str(t["id"])] = t
    return out


def collect_games(team_ids):
    def fetch_week(w):
        data = fetch_json(f"{SITE}/scoreboard?seasontype={REGULAR_SEASON}&week={w}&limit=50")
        return w, data.get("season") or {}, data.get("events") or []

    with ThreadPoolExecutor(8) as ex:
        weeks = list(ex.map(fetch_week, range(1, MAX_WEEKS + 1)))

    seen = set()
    rows = []
    upcoming = []
    skipped = 0
    season_year = None

    for w, season, evs in weeks:
        if season.get("year"):
            season_year = season["year"]
        for e in evs:
            eid = str(e.get("id") or "")
            if not eid or eid in seen:
                continue
            seen.add(eid)
            if (e.get("season") or {}).get("type") != REGULAR_SEASON:
                continue
            comp = (e.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            if "home" not in sides or "away" not in sides:
                skipped += 1
                continue
            h = str((sides["home"].get("team") or {}).get("id") or "")
            a = str((sides["away"].get("team") or {}).get("id") or "")
            if h not in team_ids or a not in team_ids:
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
                    "id": eid, "week": w, "home": h, "away": a,
                    "hp": hp, "ap": ap, "neutral": neutral,
                })
            else:
                odds = comp.get("odds") or []
                sp = odds[0].get("spread") if odds else None
                if sp is not None:
                    try:
                        upcoming.append({
                            "id": eid, "week": w, "home": h, "away": a,
                            "neutral": neutral, "spread": float(sp),
                        })
                    except (TypeError, ValueError):
                        pass

    return rows, upcoming, skipped, season_year


def compute_ratings(rows, team_ids, regress_games=REGRESS_GAMES, recency_min=RECENCY_MIN,
                    home_edge=HOME_EDGE, iterations=ITERATIONS):
    if not rows:
        raise ValueError("No completed games provided")
    max_w = max(r["week"] for r in rows)
    min_w = min(r["week"] for r in rows)
    span = max(1, max_w - min_w)

    lg_avg = sum(r["hp"] + r["ap"] for r in rows) / (2 * len(rows))
    hca = home_edge / 2.0
    obs = defaultdict(list)
    for r in rows:
        w = recency_min + (1.0 - recency_min) * ((r["week"] - min_w) / span)
        s_h = 0 if r["neutral"] else 1
        obs[r["home"]].append((r["away"], r["hp"], r["ap"], s_h, w))
        obs[r["away"]].append((r["home"], r["ap"], r["hp"], -s_h, w))

    off = {t: lg_avg for t in team_ids}
    de = {t: lg_avg for t in team_ids}
    k = float(regress_games)
    for _ in range(iterations):
        no, nd = {}, {}
        for t in team_ids:
            lst = obs.get(t, [])
            sw = sum(w for _, _, _, _, w in lst)
            so = sum(w * (pts - s * hca + (lg_avg - de[o])) for o, pts, opts, s, w in lst)
            sd = sum(w * (opts + s * hca + (lg_avg - off[o])) for o, pts, opts, s, w in lst)
            no[t] = (so + k * lg_avg) / (sw + k)
            nd[t] = (sd + k * lg_avg) / (sw + k)
        mo = sum(no.values()) / len(no)
        md = sum(nd.values()) / len(nd)
        off = {t: no[t] - mo + lg_avg for t in team_ids}
        de = {t: nd[t] - md + lg_avg for t in team_ids}

    # Scale conversion for the unchanged averaging formula (off + opp_def) / 2.
    off_s = {t: lg_avg + FORMULA_SCALE * (off[t] - lg_avg) for t in team_ids}
    de_s = {t: lg_avg + FORMULA_SCALE * (de[t] - lg_avg) for t in team_ids}
    gp = {t: len(obs.get(t, [])) for t in team_ids}
    return off_s, de_s, gp, lg_avg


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


def calibration_pairs(rows, upcoming, off, de, gp):
    pairs = []
    seen = set()
    for r in upcoming:
        h, a = r["home"], r["away"]
        if gp.get(h, 0) < MIN_GAMES or gp.get(a, 0) < MIN_GAMES:
            continue
        seen.add(r["id"])
        mod = projected_home_margin(h, a, r["neutral"], off, de)
        pairs.append((-r["spread"], mod))

    max_w = max((r["week"] for r in rows), default=0)
    recent = [r for r in rows if r["week"] >= max(1, max_w - 4) and r["id"] not in seen]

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
    teams = fetch_teams()
    if len(teams) != 32:
        raise SystemExit(f"Expected 32 NFL teams from ESPN, got {len(teams)}")

    rows, upcoming, skipped, season_year = collect_games(set(teams))
    if len(rows) < 32:
        raise SystemExit(f"Too few completed NFL games ({len(rows)}); keeping previous ratings")

    off, de, gp, lg_avg = compute_ratings(rows, set(teams))
    pairs = calibration_pairs(rows, upcoming, off, de, gp)
    slope, mae = spread_slope_and_mae(pairs)
    if slope is not None:
        print(f"Spread calibration: slope {slope:.3f}, MAE {mae:.2f} across {len(pairs)} recent/upcoming ESPN games")
    if len(pairs) >= MIN_SLOPE_GAMES and (slope is None or slope < MIN_SLOPE or slope > MAX_SLOPE):
        raise SystemExit(f"Spread slope {slope} outside [{MIN_SLOPE}, {MAX_SLOPE}]; keeping previous ratings")

    out_teams = {}
    for tid, t in teams.items():
        if gp[tid] < MIN_GAMES:
            continue
        out_teams[team_key(t)] = {
            "id": tid,
            "off": round(off[tid], 1),
            "def": round(de[tid], 1),
            "games": gp[tid],
            "name": t.get("displayName"),
        }
    if len(out_teams) != 32:
        raise SystemExit(f"Only {len(out_teams)} NFL teams rated; keeping previous ratings")

    payload = {
        "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": season_year or (now.year if now.month >= 8 else now.year - 1),
        "source": "ESPN public NFL regular-season scoreboards and closing spreads",
        "games_used": len(rows),
        "games_skipped": skipped,
        "min_games": MIN_GAMES,
        "regress_games": REGRESS_GAMES,
        "recency_min": RECENCY_MIN,
        "formula_scale": FORMULA_SCALE,
        "spread_slope": None if slope is None else round(slope, 3),
        "spread_mae": None if mae is None else round(mae, 2),
        "spread_slope_games": len(pairs),
        "league_ppg": round(lg_avg, 2),
        "teams": dict(sorted(out_teams.items())),
    }
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT_FILE)
    print(f"Wrote {OUT_FILE}: {len(out_teams)} teams rated from {len(rows)} regular-season games (league PPG {lg_avg:.2f})")
    for i, k in enumerate(sorted(out_teams, key=lambda k: -(out_teams[k]["off"] - out_teams[k]["def"])), 1):
        r = out_teams[k]
        print(f"  {i:2d}. {k:12s} off {r['off']:5.1f} def {r['def']:5.1f} net {(r['off']-r['def'])/2:+5.1f} gp {r['games']}")


if __name__ == "__main__":
    sys.exit(main())
