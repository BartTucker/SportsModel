"""Small, logged injury penalties for the team models (NFL, NBA, CFB).

Data: ESPN's free public injuries feed
(site.api.espn.com/apis/site/v2/sports/{sport}/{league}/injuries), plus ESPN
depth charts and season team leaders (NFL) or season player stats (NBA) to
judge each missing player's role.

Only Out / Injured Reserve / Suspended count at full weight; Doubtful counts at
half weight. Questionable, Day-To-Day and Active are ignored.

Every loader fails open: any ESPN or parsing error returns no adjustments, so a
board update never breaks because of injury data.

Feature switches: set NFL_INJURY_ADJ=0, NBA_INJURY_ADJ=0 or CFB_INJURY_ADJ=0 to
turn a sport's penalty off (or flip the *_DEFAULT constants below).

Each team adjustment is a dict:
  {"penalty": float,            # points of team margin lost (after the cap)
   "offense": float,            # part applied by lowering the team's points
   "defense": float,            # part applied by raising the opponent's points
   "players": [(name, status, points, role), ...],
   "capped": bool}
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor
import re
import urllib.request
from datetime import datetime, timedelta, timezone

NFL_INJURY_ADJ_DEFAULT = True
NBA_INJURY_ADJ_DEFAULT = True
CFB_INJURY_ADJ_DEFAULT = True

# NFL weights (points of team margin)
NFL_QB = 6.0
NFL_LEAD_RB = 1.0
NFL_TOP_RECEIVER = 1.0
NFL_SECOND_RECEIVER = 0.75
NFL_THIRD_RECEIVER = 0.5
NFL_STARTING_OL = 0.5
NFL_TOP_DEFENDER = 0.75
NFL_OTHER_DEF_STARTER = 0.5
NFL_CAP = 8.0

# NBA: penalty = (minutes per game / 34) * (1.4 + points per game / 16)
NBA_MPG_BASE = 34.0
NBA_PROD_BASE = 1.4
NBA_PPG_DIV = 16.0
NBA_PLAYER_MIN = 0.25
NBA_PLAYER_MAX = 4.0
NBA_MIN_GAMES = 3
NBA_CAP = 8.0

# CFB weights
CFB_QB = 5.0
CFB_OTHER = 0.5
CFB_CAP = 6.0
CFB_MAX_AGE_DAYS = 21

FULL_OUT = {"out", "injured reserve", "ir", "suspension", "suspended"}
HALF_OUT = {"doubtful"}

OFFENSE_POS = {"QB", "RB", "FB", "WR", "TE", "OL", "OT", "OG", "G", "C", "T"}
OL_POS = {"OL", "OT", "OG", "G", "C", "T"}
SKILL_POS = {"RB", "FB", "WR", "TE"}
DEFENSE_POS = {"DE", "DT", "NT", "DL", "LB", "OLB", "ILB", "MLB", "CB", "S", "FS", "SS", "DB"}
OL_SLOTS = {"lt", "lg", "c", "rg", "rt"}


def enabled(sport):
    default = {"nfl": NFL_INJURY_ADJ_DEFAULT, "nba": NBA_INJURY_ADJ_DEFAULT,
               "cfb": CFB_INJURY_ADJ_DEFAULT}.get(sport, False)
    val = os.environ.get(f"{sport.upper()}_INJURY_ADJ")
    if val is None or not val.strip():
        return default
    return val.strip().lower() not in ("0", "false", "off", "no")


def status_weight(status):
    s = str(status or "").strip().lower()
    if s in FULL_OUT:
        return 1.0
    if s in HALF_OUT:
        return 0.5
    return 0.0


def status_word(status):
    s = str(status or "").strip().lower()
    if s in ("injured reserve", "ir"):
        return "IR"
    if s in ("suspension", "suspended"):
        return "suspended"
    if s == "doubtful":
        return "doubtful"
    return "out"


def espn_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def athlete_id(athlete):
    """ESPN athlete id from the id field or the player-card link."""
    if athlete.get("id"):
        return str(athlete["id"])
    for link in athlete.get("links") or []:
        m = re.search(r"/id/(\d+)", str(link.get("href") or ""))
        if m:
            return m.group(1)
    return None


def parse_injuries(data, match_team, max_age_days=None, now=None):
    """team key -> list of unavailable players {id, name, pos, status, weight}."""
    out = {}
    now = now or datetime.now(timezone.utc)
    for team_entry in (data or {}).get("injuries") or []:
        items = team_entry.get("injuries") or []
        team_name = team_entry.get("displayName") or ""
        if not team_name and items:
            team_name = ((items[0].get("athlete") or {}).get("team") or {}).get("displayName") or ""
        key = match_team(team_name) if team_name else None
        if not key:
            continue
        for item in items:
            w = status_weight(item.get("status"))
            if not w:
                continue
            if max_age_days is not None:
                try:
                    dt = datetime.fromisoformat(str(item.get("date") or "").replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if now - dt > timedelta(days=max_age_days):
                    continue
            ath = item.get("athlete") or {}
            name = ath.get("displayName") or ath.get("shortName") or ""
            if not name:
                continue
            out.setdefault(key, []).append({
                "id": athlete_id(ath),
                "name": name,
                "pos": ((ath.get("position") or {}).get("abbreviation") or "").upper(),
                "status": str(item.get("status") or ""),
                "weight": w,
                "team_id": str(team_entry.get("id") or ((ath.get("team") or {}).get("id") or "")),
                "athlete_team_id": str((ath.get("team") or {}).get("id") or ""),
            })
    return out


def _cap(players, cap):
    """players: list of (name, status, points, role, side). Scale down to the cap."""
    total = sum(p[2] for p in players)
    capped = total > cap + 1e-9
    scale = cap / total if capped and total > 0 else 1.0
    scaled = [(p[0], p[1], p[2] * scale, p[3], p[4]) for p in players]
    return scaled, min(total, cap), capped


def _adjustment(players, cap):
    scaled, total, capped = _cap(players, cap)
    off = sum(p[2] for p in scaled if p[4] == "offense")
    dfn = sum(p[2] for p in scaled if p[4] == "defense")
    return {
        "penalty": round(total, 2),
        "offense": off,
        "defense": dfn,
        "players": [(p[0], p[1], round(p[2], 2), p[3]) for p in scaled],
        "capped": capped,
    }


# ---------------------------------------------------------------- recent participation

NFL_RECENT_GAMES = 2
NBA_RECENT_GAMES = 3


def _completed_games(schedule, now=None):
    now = now or datetime.now(timezone.utc)
    games = {}
    for e in (schedule or {}).get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        st = (comp.get("status") or e.get("status") or {}).get("type") or {}
        if st.get("completed") is not True or not e.get("id"):
            continue
        season_type = (e.get("seasonType") or {}).get("type")
        if season_type is not None and int(season_type) not in (2, 3):
            continue  # ignore preseason
        date = datetime.fromisoformat(str(e.get("date") or "").replace("Z", "+00:00"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        if date <= now:
            games[str(e["id"])] = (date, str(e["id"]))
    return [gid for _, gid in sorted(games.values())]


def game_participants(roster):
    """Players who took part in one game. ESPN game rosters include offensive
    linemen, who usually do not appear in box-score statistics."""
    entries = (roster or {}).get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("empty game roster")
    return {str(e["playerId"]) for e in entries
            if e.get("playerId") and e.get("didNotPlay") is False}


def recent_participants(sport, tid, count):
    path, core = {
        "nfl": ("football/nfl", "football/leagues/nfl"),
        "nba": ("basketball/nba", "basketball/leagues/nba"),
    }[sport]
    base = f"https://site.api.espn.com/apis/site/v2/sports/{path}/teams/{tid}/schedule"
    schedule = espn_json(base)
    returned_team = str((schedule.get("team") or {}).get("id") or "")
    if returned_team and returned_team != str(tid):
        raise ValueError("schedule belongs to a different team")
    games = _completed_games(schedule)
    season = schedule.get("season") or {}
    if len(games) < count and season.get("type") == 3 and season.get("year"):
        regular = espn_json(f"{base}?season={season['year']}&seasontype=2")
        games = _completed_games({"events": (regular.get("events") or []) + (schedule.get("events") or [])})
    played = set()
    for gid in games[-count:]:
        roster = espn_json(
            f"https://sports.core.api.espn.com/v2/sports/{core}/events/{gid}/competitions/{gid}/competitors/{tid}/roster")
        played |= game_participants(roster)
    return played


def current_roster_ids(sport, tid):
    path = {"nfl": "football/nfl", "nba": "basketball/nba"}[sport]
    roster = espn_json(f"https://site.api.espn.com/apis/site/v2/sports/{path}/teams/{tid}/roster")
    returned_team = str((roster.get("team") or {}).get("id") or "")
    if returned_team and returned_team != str(tid):
        raise ValueError("roster belongs to a different team")
    ids = set()
    for a in roster.get("athletes") or []:
        members = a.get("items") if "items" in a else [a]
        for member in members or []:
            if member.get("id"):
                ids.add(str(member["id"]))
    if not ids:
        raise ValueError("empty current team roster")
    return ids


def recent_team_players(sport, key, tid, players):
    """Keep current team members who played in at least one of the team's last
    N completed games. If participation cannot be confirmed, apply no penalty."""
    if not players:
        return []
    label = sport.upper()
    count = NFL_RECENT_GAMES if sport == "nfl" else NBA_RECENT_GAMES
    try:
        if not tid:
            raise ValueError("missing team id")
        members = current_roster_ids(sport, tid)
        played = recent_participants(sport, tid, count)
    except Exception as e:
        print(f"Warning: {label} recent participation unavailable for {key} ({type(e).__name__}); no injury adjustment for this team")
        return []
    kept = []
    for player in players:
        pid = str(player.get("id") or "")
        listed = str(player.get("team_id") or "")
        own = str(player.get("athlete_team_id") or "")
        if (not pid or pid not in members or (listed and listed != str(tid))
                or (own and own != str(tid))):
            print(f"{label} injury skipped: {key} {player['name']} is not confirmed on this team's roster")
        elif pid not in played:
            print(f"{label} injury skipped: {key} {player['name']} missed the team's last {count} games")
        else:
            kept.append(player)
    return kept


# ---------------------------------------------------------------- NFL

def nfl_roles(depthchart, leaders):
    """Return role lookup tables from an ESPN depth chart and team leaders.

    depthchart: site API depthcharts payload. leaders: core API team leaders.
    """
    qb1, ol_starters, def_starters = set(), set(), set()
    for grp in (depthchart or {}).get("depthchart") or []:
        gname = str(grp.get("name") or "")
        if gname == "Special Teams":
            continue
        for slot, val in (grp.get("positions") or {}).items():
            ath = val.get("athletes") or []
            if not ath:
                continue
            first = str(ath[0].get("id") or "")
            if slot == "qb":
                qb1.add(first)
            elif slot in OL_SLOTS:
                ol_starters.add(first)
            elif gname.startswith("Base") or "D" == gname[-1:]:
                def_starters.add(first)
    lead = {}
    for c in (leaders or {}).get("categories") or []:
        ids = []
        for L in c.get("leaders") or []:
            ref = str((L.get("athlete") or {}).get("$ref") or "")
            m = re.search(r"/athletes/(\d+)", ref)
            if m:
                ids.append(m.group(1))
        lead[c.get("name")] = ids
    return {
        "qb1": qb1,
        "passing": lead.get("passingLeader") or lead.get("passingYards") or [],
        "rushing": lead.get("rushingLeader") or lead.get("rushingYards") or [],
        "receiving": lead.get("receivingLeader") or lead.get("receivingYards") or [],
        "tackles": lead.get("totalTackles") or [],
        "sacks": lead.get("sacks") or [],
        "ol_starters": ol_starters,
        "def_starters": def_starters,
    }


def nfl_player_value(player, roles):
    """Return (points, role label, side) for one unavailable NFL player."""
    pid = player.get("id")
    pos = player.get("pos") or ""
    roles = roles or {}
    passing = roles.get("passing") or []
    if pos == "QB":
        if pid and (pid in (roles.get("qb1") or set()) or (passing and pid == passing[0])):
            return NFL_QB, "QB", "offense"
        return 0.0, "", "offense"
    if not pid:
        return 0.0, "", "offense"
    if pos in SKILL_POS:
        rushing = roles.get("rushing") or []
        receiving = roles.get("receiving") or []
        if pos in ("RB", "FB") and rushing and pid == rushing[0]:
            return NFL_LEAD_RB, "lead RB", "offense"
        if pid in receiving[:3]:
            rank = receiving.index(pid)
            val = (NFL_TOP_RECEIVER, NFL_SECOND_RECEIVER, NFL_THIRD_RECEIVER)[rank]
            return val, f"{pos} receiving #{rank + 1}", "offense"
        return 0.0, "", "offense"
    if pos in OL_POS:
        if pid in (roles.get("ol_starters") or set()):
            return NFL_STARTING_OL, "starting OL", "offense"
        return 0.0, "", "offense"
    if pos in DEFENSE_POS:
        if pid in (roles.get("tackles") or [])[:2] or pid in (roles.get("sacks") or [])[:1]:
            return NFL_TOP_DEFENDER, "top defender", "defense"
        if pid in (roles.get("def_starters") or set()):
            return NFL_OTHER_DEF_STARTER, "defensive starter", "defense"
        return 0.0, "", "defense"
    return 0.0, "", "offense"


def nfl_team_adjustment(players, roles):
    valued = []
    for p in players:
        pts, role, side = nfl_player_value(p, roles)
        pts *= p.get("weight", 1.0)
        if pts > 0:
            valued.append((p["name"], p["status"], pts, role, side))
    if not valued:
        return None
    return _adjustment(valued, NFL_CAP)


def load_nfl_adjustments(match_team, season=2026):
    if not enabled("nfl"):
        print("NFL injury adjustment disabled (NFL_INJURY_ADJ)")
        return {}
    try:
        data = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries", timeout=40)
        unavailable = parse_injuries(data, match_team)
        try:
            teams = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams")
            ids = {match_team(t["team"]["displayName"]): t["team"]["id"]
                   for t in teams["sports"][0]["leagues"][0]["teams"] if match_team(t["team"]["displayName"])}
        except Exception:
            ids = {}
        def one_team(item):
            key, players = item
            tid = str(ids.get(key) or next((p["team_id"] for p in players if p.get("team_id")), ""))
            depth, leaders = {}, {}
            if tid:
                try:
                    depth = espn_json(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{tid}/depthcharts")
                except Exception as e:
                    print(f"Note: NFL depth chart unavailable for {key} ({type(e).__name__})")
                try:
                    leaders = espn_json(f"https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/seasons/{season}/types/2/teams/{tid}/leaders")
                except Exception as e:
                    print(f"Note: NFL leaders unavailable for {key} ({type(e).__name__})")
            roles = nfl_roles(depth, leaders)
            candidates = [p for p in players if nfl_player_value(p, roles)[0] * p.get("weight", 1.0) > 0]
            recent = recent_team_players("nfl", key, tid, candidates)
            return key, nfl_team_adjustment(recent, roles)

        out = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            for key, adj in pool.map(one_team, unavailable.items()):
                if adj:
                    out[key] = adj
                    print(f"NFL injury adj: {key} -{adj['penalty']:.1f} ({_players_text(adj)})")
        return out
    except Exception as e:
        print(f"Warning: NFL injury adjustment skipped ({type(e).__name__}: {e})")
        return {}


# ---------------------------------------------------------------- NBA

def nba_player_value(mpg, ppg, games):
    try:
        mpg, ppg, games = float(mpg), float(ppg), float(games)
    except (TypeError, ValueError):
        return 0.0
    if games < NBA_MIN_GAMES or mpg <= 0:
        return 0.0
    val = (mpg / NBA_MPG_BASE) * (NBA_PROD_BASE + ppg / NBA_PPG_DIV)
    return max(NBA_PLAYER_MIN, min(NBA_PLAYER_MAX, val))


def nba_team_adjustment(players, stats):
    """stats: athlete id -> (mpg, ppg, games)."""
    valued = []
    for p in players:
        st = stats.get(p.get("id"))
        if not st:
            continue
        pts = nba_player_value(*st) * p.get("weight", 1.0)
        if pts > 0:
            valued.append((p["name"], p["status"], pts, f"{st[0]:.0f} mpg", "split"))
    if not valued:
        return None
    adj = _adjustment(valued, NBA_CAP)
    # A missing NBA player hurts both ends, so split the penalty evenly.
    adj["offense"] = adj["penalty"] / 2.0
    adj["defense"] = adj["penalty"] / 2.0
    return adj


def _nba_stats(season):
    stats = {}
    page = 1
    while page <= 10:
        d = espn_json("https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
                      f"?region=us&lang=en&contentorigin=espn&season={season}&limit=100&page={page}", timeout=40)
        for a in d.get("athletes") or []:
            aid = str((a.get("athlete") or {}).get("id") or "")
            cats = {c.get("name"): c for c in a.get("categories") or []}
            top = {c.get("name"): c for c in d.get("categories") or []}
            gen = cats.get("general") or {}
            off = cats.get("offensive") or {}
            # Per-athlete categories carry values only; the stat names are listed
            # once in the top-level categories.
            gnames = gen.get("names") or (top.get("general") or {}).get("names") or []
            onames = off.get("names") or (top.get("offensive") or {}).get("names") or []
            gv, ov = gen.get("values") or [], off.get("values") or []

            def val(names, values, key):
                try:
                    return values[names.index(key)]
                except (ValueError, IndexError):
                    return None
            if aid:
                stats[aid] = (val(gnames, gv, "avgMinutes"), val(onames, ov, "avgPoints"),
                              val(gnames, gv, "gamesPlayed"))
        pages = int((d.get("pagination") or {}).get("pages") or 1)
        if page >= pages:
            break
        page += 1
    return stats


def load_nba_adjustments(match_team, season=None):
    if not enabled("nba"):
        print("NBA injury adjustment disabled (NBA_INJURY_ADJ)")
        return {}
    try:
        data = espn_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries", timeout=40)
        if season is None:
            season = ((data.get("season") or {}).get("year")) or 2027
        unavailable = parse_injuries(data, match_team)
        if not unavailable:
            return {}
        stats = _nba_stats(season)
        def one_team(item):
            key, players = item
            candidates = [p for p in players if p.get("id") in stats
                          and nba_player_value(*stats[p["id"]]) * p.get("weight", 1.0) > 0]
            tid = next((p.get("team_id") for p in candidates if p.get("team_id")), "")
            recent = recent_team_players("nba", key, tid, candidates)
            return key, nba_team_adjustment(recent, stats)

        out = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            for key, adj in pool.map(one_team, unavailable.items()):
                if adj:
                    out[key] = adj
                    print(f"NBA injury adj: {key} -{adj['penalty']:.1f} ({_players_text(adj)})")
        return out
    except Exception as e:
        print(f"Warning: NBA injury adjustment skipped ({type(e).__name__}: {e})")
        return {}


# ---------------------------------------------------------------- CFB

def cfb_team_adjustment(players):
    valued = []
    for p in players:
        pos = p.get("pos") or ""
        if pos == "QB":
            pts, role, side = CFB_QB, "QB", "offense"
        elif pos in DEFENSE_POS:
            pts, role, side = CFB_OTHER, pos or "player", "defense"
        else:
            pts, role, side = CFB_OTHER, pos or "player", "offense"
        pts *= p.get("weight", 1.0)
        valued.append((p["name"], p["status"], pts, role, side))
    if not valued:
        return None
    return _adjustment(valued, CFB_CAP)


def load_cfb_adjustments(match_team, now=None):
    """ESPN college football injuries are sparse and often stale; only recent
    entries (last CFB_MAX_AGE_DAYS days) count."""
    if not enabled("cfb"):
        print("CFB injury adjustment disabled (CFB_INJURY_ADJ)")
        return {}
    try:
        data = espn_json("https://site.api.espn.com/apis/site/v2/sports/football/college-football/injuries", timeout=40)
        unavailable = parse_injuries(data, match_team, max_age_days=CFB_MAX_AGE_DAYS, now=now)
        out = {}
        for key, players in unavailable.items():
            adj = cfb_team_adjustment(players)
            if adj:
                out[key] = adj
                print(f"CFB injury adj: {key} -{adj['penalty']:.1f} ({_players_text(adj)})")
        if not out:
            print("CFB injury adj: no current ESPN college football injuries; no adjustment")
        return out
    except Exception as e:
        print(f"Warning: CFB injury adjustment skipped ({type(e).__name__}: {e})")
        return {}


# ---------------------------------------------------------------- apply / notes

def _players_text(adj, limit=4):
    parts = []
    players = sorted(adj.get("players") or [], key=lambda p: -p[2])
    for name, status, pts, role in players[:limit]:
        label = f"{role} " if role and role not in ("split",) and not role.endswith("mpg") else ""
        parts.append(f"{label}{name} {status_word(status)} {pts:.1f}")
    if len(players) > limit:
        parts.append(f"+{len(players) - limit} more")
    return "; ".join(parts)


def apply_adjustments(proj, home_key, away_key, adjustments):
    """Return proj shifted for injuries. proj holds rounded exp_margin/exp_total."""
    if not proj or not adjustments:
        return proj
    h = adjustments.get(home_key) or {}
    a = adjustments.get(away_key) or {}
    if not h and not a:
        return proj
    home_pts_delta = -float(h.get("offense", 0.0)) + float(a.get("defense", 0.0))
    away_pts_delta = -float(a.get("offense", 0.0)) + float(h.get("defense", 0.0))
    out = dict(proj)
    out["exp_margin"] = round(float(proj["exp_margin"]) + home_pts_delta - away_pts_delta, 1)
    out["exp_total"] = round(float(proj["exp_total"]) + home_pts_delta + away_pts_delta, 1)
    return out


def injury_note(home_key, away_key, adjustments):
    """Comma-free note such as 'Injury adj: Bills -3.0 (QB X out 6.0)'."""
    if not adjustments:
        return ""
    parts = []
    for key in (away_key, home_key):
        adj = adjustments.get(key)
        if adj and adj.get("penalty"):
            cap = " capped" if adj.get("capped") else ""
            parts.append(f"{key} -{adj['penalty']:.1f}{cap} ({_players_text(adj)})")
    if not parts:
        return ""
    text = "Injury adj: " + "; ".join(parts)
    return text.replace(",", " ").replace('"', "'")


def append_note(rec, note):
    if not note:
        return rec
    base = rec.get("why") or rec.get("note") or ""
    rec["why"] = (base + " " + note).strip() if base else note
    return rec
