#!/usr/bin/env python3
"""Build opponent-adjusted NHL team ratings from ESPN's free public data.

Sources (no API key):
  - ESPN NHL team list and daily scoreboards for completed regular-season games
  - ESPN NHL scoreboards for today and tomorrow (DraftKings market odds) for
    the daily calibration guard

Method:
  - Uses regulation goals (first 3 periods from linescores, or final score if
    linescores are absent) for completed regular-season games (season type 2).
  - Estimates league-average regulation goals per team per game, empirical
    home-ice edge in regulation goals (clamped to [0.05, 0.35]), and OT/SO home
    win probability shrunk toward 0.50 (100 pseudo-ties).
  - Iterative opponent-adjusted goals for (gf) and goals against (ga) per game
    with REGRESS_GAMES = 25.0 pseudo-games toward the league average to control
    hockey's high single-game variance.
  - Pricing (price_nhl_game): independent Poisson regulation goals with an
    empty-net / extra-attacker adjustment on 1-goal regulation outcomes
    (EN_SCORE = 0.18, EN_TIE = 0.20), plus +1 goal for OT/SO on regulation ties.

Daily calibration guard: compares ESPN market moneylines and totals for today
and tomorrow against the model and keeps the previous ratings if the ML
probability slope falls outside [0.70, 1.35] with at least 6 games.

Writes nhl/ratings.json.
"""
import json
import math
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT_FILE = Path("nhl/ratings.json")
SITE = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
REGULAR_SEASON = 2
REGRESS_GAMES = 25.0
MIN_GAMES = 5
PRIOR_HOME_EDGE = 0.15
MIN_HOME_EDGE = 0.05
MAX_HOME_EDGE = 0.35
OT_PRIOR_TIES = 100.0
EN_SCORE = 0.18
EN_TIE = 0.20
MIN_SLOPE = 0.70
MAX_SLOPE = 1.35
MIN_SLOPE_GAMES = 6


def fetch_json(url, timeout=20):
    last = None
    urls = [url]
    if "site.api.espn.com" in url:
        urls.append(url.replace("site.api.espn.com", "site.web.api.espn.com"))
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except Exception as e:
            last = e
    raise RuntimeError(f"ESPN request failed for {url}: {type(last).__name__}")


def season_start(today):
    year = today.year if today.month >= 8 else today.year - 1
    return datetime(year, 10, 1, tzinfo=timezone.utc).date()


def _implied(odds):
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(o) or -100 < o < 100:
        return None
    return 100.0 / (o + 100.0) if o > 0 else -o / (-o + 100.0)


def _novig(a, b):
    pa, pb = _implied(a), _implied(b)
    if pa is None or pb is None or pa + pb <= 0:
        return None
    return pa / (pa + pb)


def _poisson_pmf(lam, max_k=18):
    lam = max(0.05, float(lam))
    out = [math.exp(-lam)]
    for k in range(1, max_k):
        out.append(out[-1] * lam / k)
    return out


def price_nhl_game(lh, la, ot_home_prob=0.52, en_score=EN_SCORE, en_tie=EN_TIE):
    """Price NHL regulation, ML (incl. OT/SO), puck line (+/-1.5) and totals.

    lh, la: expected regulation goals for home and away teams.
    Applies an empty-net / extra-attacker redistribution on 1-goal regulation
    margins while scaling base Poisson means slightly to preserve expected
    regulation goals, and adds +1 goal to the final score on OT/SO ties.
    """
    lh = max(0.4, float(lh))
    la = max(0.4, float(la))
    tot_reg = lh + la
    extra = 0.30 * (en_score + en_tie)
    scale = max(0.70, (tot_reg - extra) / tot_reg)
    sh, sa = lh * scale, la * scale
    ph = _poisson_pmf(sh, 18)
    pa = _poisson_pmf(sa, 18)

    p_reg_home = 0.0
    p_reg_away = 0.0
    p_reg_tie = 0.0
    p_home_m15 = 0.0
    p_away_m15 = 0.0
    total_dist = {}

    for i, pi in enumerate(ph):
        for j, pj in enumerate(pa):
            p = pi * pj
            if i == j:
                p_reg_tie += p
                total_dist[i + j + 1] = total_dist.get(i + j + 1, 0.0) + p
            elif abs(i - j) == 1:
                p_stay = p * (1.0 - en_score - en_tie)
                p_en = p * en_score
                p_et = p * en_tie
                if i > j:
                    p_reg_home += p_stay + p_en
                    p_home_m15 += p_en
                else:
                    p_reg_away += p_stay + p_en
                    p_away_m15 += p_en
                total_dist[i + j] = total_dist.get(i + j, 0.0) + p_stay
                total_dist[i + j + 1] = total_dist.get(i + j + 1, 0.0) + p_en
                p_reg_tie += p_et
                total_dist[i + j + 2] = total_dist.get(i + j + 2, 0.0) + p_et
            else:
                if i > j:
                    p_reg_home += p
                    p_home_m15 += p
                else:
                    p_reg_away += p
                    p_away_m15 += p
                total_dist[i + j] = total_dist.get(i + j, 0.0) + p

    mass = p_reg_home + p_reg_away + p_reg_tie
    if mass > 0:
        p_reg_home /= mass
        p_reg_away /= mass
        p_reg_tie /= mass
        p_home_m15 /= mass
        p_away_m15 /= mass
        total_dist = {k: v / mass for k, v in total_dist.items()}

    p_home_ml = p_reg_home + p_reg_tie * ot_home_prob
    p_away_ml = 1.0 - p_home_ml
    exp_total = sum(k * v for k, v in total_dist.items())

    return {
        "lh": lh,
        "la": la,
        "p_home_ml": p_home_ml,
        "p_away_ml": p_away_ml,
        "p_reg_home": p_reg_home,
        "p_reg_away": p_reg_away,
        "p_reg_tie": p_reg_tie,
        "p_home_m15": p_home_m15,
        "p_away_m15": p_away_m15,
        "p_home_p15": 1.0 - p_away_m15,
        "p_away_p15": 1.0 - p_home_m15,
        "total_dist": total_dist,
        "exp_total": exp_total,
    }


def total_probs(total_dist, line):
    """Return (p_over_cond, p_under_cond, p_push) for a goal total line."""
    line = float(line)
    p_over = sum(v for k, v in total_dist.items() if k > line + 1e-9)
    p_under = sum(v for k, v in total_dist.items() if k < line - 1e-9)
    p_push = max(0.0, 1.0 - p_over - p_under)
    non_push = p_over + p_under
    if non_push <= 0:
        return 0.5, 0.5, p_push
    return p_over / non_push, p_under / non_push, p_push


def fetch_teams():
    data = fetch_json(f"{SITE}/teams?limit=50")
    teams = {}
    for entry in data["sports"][0]["leagues"][0]["teams"]:
        t = entry["team"]
        tid = str(t["id"])
        teams[tid] = {
            "id": tid,
            "displayName": t.get("displayName", ""),
            "name": t.get("name", ""),
            "location": t.get("location", ""),
            "abbreviation": t.get("abbreviation", ""),
        }
    return teams


def collect_games(start, end, team_ids):
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)

    def day_events(day):
        return fetch_json(f"{SITE}/scoreboard?dates={day}&limit=200").get("events") or []

    with ThreadPoolExecutor(8) as ex:
        boards = list(ex.map(day_events, days))

    games = {}
    for evs in boards:
        for e in evs:
            if (e.get("season") or {}).get("type") != REGULAR_SEASON:
                continue
            if not ((e.get("status") or {}).get("type") or {}).get("completed"):
                continue
            comp = (e.get("competitions") or [{}])[0]
            cs = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            if "home" not in cs or "away" not in cs:
                continue
            hid = str((cs["home"].get("team") or {}).get("id", ""))
            aid = str((cs["away"].get("team") or {}).get("id", ""))
            if hid not in team_ids or aid not in team_ids:
                continue
            try:
                hs = int(float(cs["home"]["score"]))
                as_ = int(float(cs["away"]["score"]))
            except (KeyError, TypeError, ValueError):
                continue
            hls = [int(float(x.get("value", 0))) for x in cs["home"].get("linescores") or []]
            als = [int(float(x.get("value", 0))) for x in cs["away"].get("linescores") or []]
            h_reg = sum(hls[:3]) if len(hls) >= 3 else hs
            a_reg = sum(als[:3]) if len(als) >= 3 else as_
            neutral = bool(comp.get("neutralSite"))
            games[e["id"]] = {
                "id": e["id"],
                "home_id": hid,
                "away_id": aid,
                "home_score": hs,
                "away_score": as_,
                "home_reg": h_reg,
                "away_reg": a_reg,
                "neutral": neutral,
            }
    return list(games.values())


def fit_ratings(teams, games, regress_games=REGRESS_GAMES):
    non_neutral = [g for g in games if not g["neutral"]]
    if not games:
        raise RuntimeError("No completed regular-season NHL games found")

    h_reg_avg = sum(g["home_reg"] for g in non_neutral) / len(non_neutral) if non_neutral else 3.05
    a_reg_avg = sum(g["away_reg"] for g in non_neutral) / len(non_neutral) if non_neutral else 2.95
    lg_avg = (h_reg_avg + a_reg_avg) / 2.0

    raw_he = h_reg_avg - a_reg_avg
    w = min(1.0, len(non_neutral) / 80.0)
    home_edge = max(MIN_HOME_EDGE, min(MAX_HOME_EDGE, w * raw_he + (1.0 - w) * PRIOR_HOME_EDGE))

    ties = [g for g in non_neutral if g["home_reg"] == g["away_reg"]]
    home_ot_wins = sum(1 for g in ties if g["home_score"] > g["away_score"])
    ot_home_prob = (home_ot_wins + 0.5 * OT_PRIOR_TIES) / (len(ties) + OT_PRIOR_TIES)

    gf = {tid: lg_avg for tid in teams}
    ga = {tid: lg_avg for tid in teams}
    gp = {tid: 0 for tid in teams}
    for g in games:
        gp[g["home_id"]] += 1
        gp[g["away_id"]] += 1

    for _ in range(40):
        new_gf, new_ga = {}, {}
        for tid in teams:
            s_gf = regress_games * lg_avg
            s_ga = regress_games * lg_avg
            cnt = regress_games
            for g in games:
                he = 0.0 if g["neutral"] else home_edge / 2.0
                if g["home_id"] == tid:
                    opp = g["away_id"]
                    s_gf += g["home_reg"] - (ga[opp] - lg_avg) - he
                    s_ga += g["away_reg"] - (gf[opp] - lg_avg) + he
                    cnt += 1
                elif g["away_id"] == tid:
                    opp = g["home_id"]
                    s_gf += g["away_reg"] - (ga[opp] - lg_avg) + he
                    s_ga += g["home_reg"] - (gf[opp] - lg_avg) - he
                    cnt += 1
            new_gf[tid] = s_gf / cnt
            new_ga[tid] = s_ga / cnt
        gf, ga = new_gf, new_ga

    return {
        "league_avg_goals": lg_avg,
        "home_edge": home_edge,
        "raw_home_edge": raw_he,
        "ot_home_prob": ot_home_prob,
        "reg_tie_rate": len(ties) / len(non_neutral) if non_neutral else 0.22,
        "gf": gf,
        "ga": ga,
        "gp": gp,
    }


def check_calibration(days, teams, fit):
    xs, ys, tot_diffs, ml_errs = [], [], [], []
    seen = set()
    lg_avg = fit["league_avg_goals"]
    he = fit["home_edge"]
    ot_p = fit["ot_home_prob"]

    for day in days:
        data = fetch_json(f"{SITE}/scoreboard?dates={day}&limit=200")
        for e in data.get("events") or []:
            if e["id"] in seen or (e.get("season") or {}).get("type") != REGULAR_SEASON:
                continue
            seen.add(e["id"])
            comp = (e.get("competitions") or [{}])[0]
            odds = comp.get("odds") or []
            if not odds:
                continue
            o = odds[0]
            cs = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            if "home" not in cs or "away" not in cs:
                continue
            hid = str((cs["home"].get("team") or {}).get("id", ""))
            aid = str((cs["away"].get("team") or {}).get("id", ""))
            if hid not in teams or aid not in teams:
                continue
            if fit["gp"][hid] < MIN_GAMES or fit["gp"][aid] < MIN_GAMES:
                continue
            neutral = bool(comp.get("neutralSite"))
            h_shift = 0.0 if neutral else he / 2.0
            lh = max(0.5, fit["gf"][hid] + fit["ga"][aid] - lg_avg + h_shift)
            la = max(0.5, fit["gf"][aid] + fit["ga"][hid] - lg_avg - h_shift)
            priced = price_nhl_game(lh, la, ot_home_prob=ot_p)

            ml = o.get("moneyline") or {}
            hml = ((ml.get("home") or {}).get("close") or {}).get("odds")
            aml = ((ml.get("away") or {}).get("close") or {}).get("odds")
            mkt_p = _novig(hml, aml)
            if mkt_p is not None:
                xs.append(priced["p_home_ml"] - 0.5)
                ys.append(mkt_p - 0.5)
                ml_errs.append(abs(priced["p_home_ml"] - mkt_p) * 100.0)

            ou = o.get("overUnder")
            if ou is not None:
                try:
                    tot_diffs.append(priced["exp_total"] - float(ou))
                except (TypeError, ValueError):
                    pass

    slope = None
    if len(xs) >= 2:
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        if sxx > 1e-9:
            slope = sxy / sxx

    return {
        "ml_games": len(xs),
        "ml_slope": round(slope, 3) if slope is not None else None,
        "ml_mae_pp": round(sum(ml_errs) / len(ml_errs), 2) if ml_errs else None,
        "total_games": len(tot_diffs),
        "avg_total_diff": round(sum(tot_diffs) / len(tot_diffs), 3) if tot_diffs else None,
    }


def main():
    now = datetime.now(timezone.utc)
    today = now.date()
    start = season_start(today)
    teams = fetch_teams()
    games = collect_games(start, today, set(teams))
    fit = fit_ratings(teams, games)
    cal_days = [today.strftime("%Y%m%d"), (today + timedelta(days=1)).strftime("%Y%m%d")]
    cal = check_calibration(cal_days, teams, fit)

    print(
        f"NHL ratings: {len(teams)} teams, {len(games)} games | "
        f"lg_avg={fit['league_avg_goals']:.3f} reg goals/team, "
        f"home_edge={fit['home_edge']:.3f} (raw {fit['raw_home_edge']:.3f}), "
        f"ot_home={fit['ot_home_prob']:.3f}, tie_rate={fit['reg_tie_rate']:.3f}"
    )
    print(
        f"NHL calibration: ml_games={cal['ml_games']}, ml_slope={cal['ml_slope']}, "
        f"ml_mae_pp={cal['ml_mae_pp']}, avg_total_diff={cal['avg_total_diff']}"
    )

    if (
        OUT_FILE.exists()
        and cal["ml_games"] >= MIN_SLOPE_GAMES
        and cal["ml_slope"] is not None
        and (cal["ml_slope"] < MIN_SLOPE or cal["ml_slope"] > MAX_SLOPE)
    ):
        print(
            f"Guard: NHL calibration slope {cal['ml_slope']} outside [{MIN_SLOPE}, {MAX_SLOPE}] "
            f"over {cal['ml_games']} games; keeping existing {OUT_FILE}",
            file=sys.stderr,
        )
        return

    ratings_by_name = {}
    for tid, meta in sorted(teams.items(), key=lambda kv: kv[1]["displayName"]):
        name = meta["displayName"]
        ratings_by_name[name] = {
            "id": tid,
            "abbreviation": meta["abbreviation"],
            "name": meta["name"],
            "location": meta["location"],
            "gf": round(fit["gf"][tid], 4),
            "ga": round(fit["ga"][tid], 4),
            "gp": fit["gp"][tid],
        }

    goalies = None
    try:
        from nhl_goalies import collect_goalie_stats, season_year
        goalies = collect_goalie_stats({tid: meta["displayName"] for tid, meta in teams.items()}, season_year(today))
    except Exception as e:
        print(f"Warning: NHL goalie stats unavailable ({type(e).__name__})")
    if goalies:
        print(f"NHL goalies: {len(goalies['goalies'])} rostered, league sv% {goalies['league_sv']}")
    elif OUT_FILE.exists():
        try:
            goalies = json.loads(OUT_FILE.read_text(encoding="utf-8")).get("goalies")
        except Exception:
            goalies = None

    payload = {
        "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "ESPN NHL regular-season scoreboards",
        "games": len(games),
        "regress_games": REGRESS_GAMES,
        "league_avg_goals": round(fit["league_avg_goals"], 4),
        "home_edge": round(fit["home_edge"], 4),
        "raw_home_edge": round(fit["raw_home_edge"], 4),
        "ot_home_prob": round(fit["ot_home_prob"], 4),
        "reg_tie_rate": round(fit["reg_tie_rate"], 4),
        "en_score": EN_SCORE,
        "en_tie": EN_TIE,
        "calibration": cal,
        "teams": ratings_by_name,
        "goalies": goalies,
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_FILE}")


if __name__ == "__main__":
    main()
