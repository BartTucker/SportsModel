"""NHL starting-goalie data and adjustment (free ESPN only).

ESPN's NHL scoreboard lists each competitor's probableStartingGoalie with a
status of "Expected" (probable) or "Confirmed". Goalie season stats (games,
shots against, saves) come from ESPN team rosters plus each goalie's stats page.

Adjustment, applied only when a starter is known:
  league_sv  = shots-weighted save percentage of all rostered goalies
  goalie_sv  = (saves + GOALIE_PRIOR_SHOTS * league_sv) / (shots + GOALIE_PRIOR_SHOTS)
  team_sv    = (team saves + TEAM_PRIOR_SHOTS * league_sv) / (team shots + TEAM_PRIOR_SHOTS)
               where team totals are the current roster's goalies, weighted by shots
  delta      = (team_sv - goalie_sv) * SHOTS_PER_GAME, clamped to +/-MAX_ADJ goals
delta is added to the regulation goals the opposing team is expected to score.
A starter better than the team's average usage lowers the opponent's goals.
"""
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

SITE = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
STATS = "https://site.web.api.espn.com/apis/common/v3/sports/hockey/nhl/athletes/{gid}/stats"
GOALIE_PRIOR_SHOTS = 900.0
TEAM_PRIOR_SHOTS = 300.0
SHOTS_PER_GAME = 28.0
MAX_ADJ = 0.40
LOCK_MINUTES = 30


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
    raise RuntimeError(f"ESPN request failed: {type(last).__name__}")


def season_year(today):
    return today.year + 1 if today.month >= 8 else today.year


def collect_goalie_stats(teams, season):
    """teams: {team_id: displayName}. Returns goalie payload or None on failure."""
    def roster(item):
        tid, name = item
        try:
            data = fetch_json(f"{SITE}/teams/{tid}/roster")
        except Exception:
            return []
        out = []
        for grp in data.get("athletes") or []:
            for a in grp.get("items") or []:
                if ((a.get("position") or {}).get("abbreviation")) == "G" and a.get("id"):
                    out.append((str(a["id"]), a.get("displayName") or "", name))
        return out

    with ThreadPoolExecutor(8) as ex:
        goalies = [g for gs in ex.map(roster, teams.items()) for g in gs]
    if not goalies:
        return None

    def stats(g):
        gid, name, team = g
        try:
            data = fetch_json(STATS.format(gid=gid))
        except Exception:
            return gid, name, team, None
        for c in data.get("categories") or []:
            if c.get("name") != "goaltender":
                continue
            names = c.get("names") or []
            for s in c.get("statistics") or []:
                if (s.get("season") or {}).get("year") == season:
                    d = dict(zip(names, s.get("stats") or []))
                    try:
                        return gid, name, team, {
                            "gp": float(d.get("games") or 0),
                            "gs": float(d.get("gameStarted") or 0),
                            "sa": float(d.get("shotsAgainst") or 0),
                            "sv": float(d.get("saves") or 0),
                        }
                    except (TypeError, ValueError):
                        return gid, name, team, None
        return gid, name, team, {"gp": 0, "gs": 0, "sa": 0, "sv": 0}

    with ThreadPoolExecutor(10) as ex:
        rows = list(ex.map(stats, goalies))

    out = {}
    tot_sa = tot_sv = 0.0
    for gid, name, team, d in rows:
        if d is None:
            continue
        tot_sa += d["sa"]
        tot_sv += d["sv"]
        out[gid] = {"name": name, "team": team, **d}
    if tot_sa <= 0:
        return None
    return {
        "season": season,
        "league_sv": round(tot_sv / tot_sa, 5),
        "goalies": out,
    }


def goalie_delta(goalies_payload, team_name, goalie_id):
    """Goals added to the opponent's expected regulation goals. 0 if unknown."""
    if not goalies_payload or not goalie_id:
        return 0.0, None
    goalies = goalies_payload.get("goalies") or {}
    lg = float(goalies_payload.get("league_sv") or 0.89)
    g = goalies.get(str(goalie_id))
    team_rows = [x for x in goalies.values() if x.get("team") == team_name]
    tsa = sum(float(x.get("sa") or 0) for x in team_rows)
    tsv = sum(float(x.get("sv") or 0) for x in team_rows)
    team_sv = (tsv + TEAM_PRIOR_SHOTS * lg) / (tsa + TEAM_PRIOR_SHOTS)
    if g is None:
        # Starter with no season stats: treat as league average.
        sa = sv = 0.0
        name = None
    else:
        sa = float(g.get("sa") or 0)
        sv = float(g.get("sv") or 0)
        name = g.get("name")
    goalie_sv = (sv + GOALIE_PRIOR_SHOTS * lg) / (sa + GOALIE_PRIOR_SHOTS)
    delta = (team_sv - goalie_sv) * SHOTS_PER_GAME
    delta = max(-MAX_ADJ, min(MAX_ADJ, delta))
    return delta, {"name": name, "goalie_sv": goalie_sv, "team_sv": team_sv, "sa": sa}


def parse_starters(scoreboard, match_team):
    """Map (away_key, home_key) -> {home: starter, away: starter, start: iso}."""
    games = {}
    for e in scoreboard.get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        sides = {}
        for c in comp.get("competitors") or []:
            key = match_team((c.get("team") or {}).get("displayName") or "")
            if not key:
                continue
            starter = None
            for p in c.get("probables") or []:
                if p.get("name") != "probableStartingGoalie":
                    continue
                ath = p.get("athlete") or {}
                status = ((p.get("status") or {}).get("type") or (p.get("status") or {}).get("name") or "").lower()
                starter = {
                    "id": str(ath.get("id") or p.get("playerId") or ""),
                    "name": ath.get("displayName") or "",
                    "status": status,
                }
            sides[c.get("homeAway")] = (key, starter)
        if "home" in sides and "away" in sides:
            games[(sides["away"][0], sides["home"][0])] = {
                "away": sides["away"][1],
                "home": sides["home"][1],
                "start": e.get("date"),
            }
    return games


def _parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def decide_basis(start, now, home_starter, away_starter):
    """Return tentative | confirmed | probable | team_average.

    Both confirmed -> confirmed.
    Otherwise, until LOCK_MINUTES before puck drop -> tentative.
    From LOCK_MINUTES before puck drop: probable if either starter is listed,
    else team_average.
    """
    hs = (home_starter or {}).get("status")
    aws = (away_starter or {}).get("status")
    if hs == "confirmed" and aws == "confirmed":
        return "confirmed"
    start_dt = _parse_time(start)
    if start_dt is not None and now >= start_dt - timedelta(minutes=LOCK_MINUTES):
        if home_starter or away_starter:
            return "probable"
        return "team_average"
    return "tentative"


def starter_used(starter, basis):
    """Whether this side's listed starter is used for the adjustment."""
    if not starter:
        return False
    if basis == "confirmed":
        return starter.get("status") == "confirmed"
    if basis == "probable":
        return starter.get("status") in ("confirmed", "expected", "probable")
    return False
