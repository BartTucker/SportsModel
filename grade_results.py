#!/usr/bin/env python3
"""Grade finished picks from ESPN's free public scoreboards.

Only final games are graded. Flagged picks are graded too (for history); the
record page counts only clean picks.
"""
import ast
import csv
import json
import math
import os
import re
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from nba_team_names import NBA_TEAMS, canonical_nba_team
from picks_log import HEADERS, PICKS_FILE, parse_line, side_of
from tennis_names import PlayerMatcher, is_doubles_name, norm_player

ET = ZoneInfo("America/New_York")
BASE_DIR = Path(__file__).resolve().parent
STATUS_FILE = Path("picks/grading_status.json")
ESPN = {
    "cfb": ("football/college-football", "80", 1000),
    "nfl": ("football/nfl", None, 1000),
    "nba": ("basketball/nba", None, 1000),
    "nhl": ("hockey/nhl", None, 1000),
    "cbb": ("basketball/mens-college-basketball", "50", 500),
    "tennis_atp": ("tennis/atp", None, 500),
    "tennis_wta": ("tennis/wta", None, 500),
}
TENNIS_VOID_RE = re.compile(
    r"\b(?:retired|ret\.?|walkover|w/o|default|forfeit|withdrew|canceled|cancelled|abandoned)\b",
    re.I,
)
NOT_FINAL = {
    "STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_POSTPONED",
    "STATUS_ABANDONED", "STATUS_SUSPENDED", "STATUS_DELAYED",
}


class Skip(Exception):
    pass


def parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def norm(name):
    return " ".join(re.sub(r"[().,]", " ", str(name or "").lower()).split())


_MATCHERS = {}


def load_matcher(league):
    """Load the board's own team matcher without importing the board script.

    Board scripts require SHARPAPI_KEY at import time. Load only the data and
    functions that match_team depends on, so grading needs no odds API key.
    """
    if league in _MATCHERS:
        return _MATCHERS[league]
    path = BASE_DIR / f"update_{league}.py"
    tree = ast.parse(path.read_text(), filename=str(path))
    wanted = {"match_team"}
    definitions = {}
    for i, node in enumerate(tree.body):
        names = []
        if isinstance(node, ast.FunctionDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Attribute)
              and isinstance(node.value.func.value, ast.Name)):
            names = [node.value.func.value.id]
        for name in names:
            definitions.setdefault(name, []).append(i)

    selected = set()
    queue = list(wanted)
    seen = set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        for i in definitions.get(name, []):
            selected.add(i)
            for child in ast.walk(tree.body[i]):
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                    if child.id in definitions:
                        queue.append(child.id)
    module = ast.Module(body=[tree.body[i] for i in sorted(selected)], type_ignores=[])
    namespace = {"re": re, "math": math}
    exec(compile(module, str(path), "exec"), namespace)
    if "match_team" not in namespace:
        raise RuntimeError(f"No match_team in {path.name}")
    _MATCHERS[league] = namespace["match_team"]
    return _MATCHERS[league]


def same_team(name, team, league, matcher):
    """Whether a logged team name confidently identifies an ESPN team."""
    n = norm(name)
    if not n:
        return False
    # Prefer exact full names before ambiguous city names such as "New York".
    if league in ("nba", "nhl"):
        full = str(team.get("displayName") or "")
        if n == norm(full) and full:
            return True
        if league == "nba":
            canonical = canonical_nba_team(name)
            if canonical in NBA_TEAMS and full:
                return norm(canonical) == norm(full)
        if league == "nhl":
            full_key = matcher(full) if full else None
            exact_key = matcher(str(name))
            if full_key and exact_key:
                return exact_key == full_key
    fields = ["location", "displayName", "shortDisplayName"]
    if league in ("nfl", "nba", "nhl"):
        fields.append("name")
    names = [str(team[k]) for k in fields if team.get(k)]
    key = matcher(str(name))
    espn_key = None
    for candidate in names:
        espn_key = matcher(candidate)
        if espn_key:
            break
    if key and espn_key:
        return key == espn_key
    if n in {norm(x) for x in names}:
        return True
    # Accept the full ESPN school/location name followed by its own nickname.
    if team.get("location") and team.get("name"):
        if n == norm(f"{team['location']} {team['name']}"):
            return True
    return False


def fetch_scoreboard(league, day, group="default"):
    sport, default_group, limit = ESPN[league]
    if group == "default":
        group = default_group
    suffix = f"{sport}/scoreboard?dates={day}&limit={limit}"
    if group:
        suffix += f"&groups={group}"
    last_error = None
    for host in ("site.api.espn.com", "site.web.api.espn.com"):
        url = f"https://{host}/apis/site/v2/sports/{suffix}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            if not isinstance(data, dict) or not isinstance(data.get("events"), list):
                raise ValueError("ESPN response has no events list")
            return data["events"]
        except Exception as e:
            last_error = e
    raise RuntimeError(f"ESPN scoreboard unavailable for {league} {day}: {last_error}")


class Scoreboards:
    def __init__(self, fetch=None):
        self.fetch = fetch or fetch_scoreboard
        self.cache = {}

    def get(self, league, day, group="default"):
        key = (league, day, group)
        if key not in self.cache:
            try:
                self.cache[key] = self.fetch(league, day, group)
            except Exception as e:
                self.cache[key] = e
        value = self.cache[key]
        if isinstance(value, Exception):
            raise Skip(str(value))
        return value


def candidates(events, start, away, home, league, matcher):
    direct, reversed_ = {}, {}
    day = start.astimezone(ET).date()
    for i, event in enumerate(events):
        competitions = event.get("competitions") or []
        if not competitions:
            continue
        comp = competitions[0]
        espn_start = parse_time(comp.get("date") or event.get("date"))
        if espn_start is None or espn_start.astimezone(ET).date() != day:
            continue
        sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
        if not sides.get("home") or not sides.get("away"):
            continue
        eh = sides["home"].get("team") or {}
        ea = sides["away"].get("team") or {}
        ident = str(event.get("id") or i)
        if same_team(away, ea, league, matcher) and same_team(home, eh, league, matcher):
            direct[ident] = (event, comp, sides)
        elif same_team(away, eh, league, matcher) and same_team(home, ea, league, matcher):
            reversed_[ident] = (event, comp, sides)
    return list(direct.values()), list(reversed_.values())


def find_game(boards, league, start, away, home, matcher):
    day = start.astimezone(ET).strftime("%Y%m%d")
    direct, reverse = candidates(boards.get(league, day), start, away, home, league, matcher)
    if not direct and not reverse and league == "cfb":
        # FCS games are not always included in the FBS scoreboard.
        direct, reverse = candidates(boards.get(league, day, "81"), start, away, home, league, matcher)
    if len(direct) > 1 or (direct and reverse):
        raise Skip("multiple matching ESPN games")
    if len(direct) == 1:
        return direct[0]
    if reverse:
        raise Skip("logged away/home order is reversed compared with ESPN")
    raise Skip("no confident ESPN match for date and both teams")


def is_final(event, comp):
    statuses = [
        (comp.get("status") or {}).get("type") or {},
        (event.get("status") or {}).get("type") or {},
    ]
    if any(s.get("name") in NOT_FINAL for s in statuses):
        return False
    return any(s.get("name") == "STATUS_FINAL" or s.get("completed") is True for s in statuses)


def score(competitor):
    raw = competitor.get("score")
    if isinstance(raw, dict):
        raw = raw.get("value")
    n = number(raw)
    if n is None or n < 0 or not n.is_integer():
        raise Skip("missing or invalid final score")
    return int(n)


def outcome(diff):
    if abs(diff) < 1e-9:
        return "push"
    return "win" if diff > 0 else "loss"


def taken_line(row):
    line = number(row.get("line"))
    parsed = number(parse_line(row.get("pick", "")))
    if line is None:
        line = parsed
    elif parsed is not None and abs(line - parsed) > 1e-9:
        raise Skip("line column disagrees with the line in the pick")
    if line is None:
        raise Skip("missing or invalid line")
    return line


def grade_row(row, sides, league, matcher):
    home_score = score(sides["home"])
    away_score = score(sides["away"])
    market = row.get("market", "")
    pick = (row.get("pick") or "").strip()
    away, home = [p.strip() for p in row["game"].split(" @ ")]

    if market == "Total":
        side = side_of(market, pick).lower()
        if side not in ("over", "under"):
            raise Skip("unrecognized total selection")
        total = home_score + away_score
        line = taken_line(row)
        return home_score, away_score, outcome(total - line if side == "over" else line - total)

    if market not in ("Spread", "Moneyline"):
        raise Skip(f"unrecognized market {market!r}")
    side = side_of(market, pick)
    if not side:
        raise Skip("missing pick selection")

    matches = [s for s, logged in (("away", away), ("home", home)) if norm(side) == norm(logged)]
    if not matches:
        matches = [
            s for s in ("away", "home")
            if same_team(side, sides[s].get("team") or {}, league, matcher)
        ]
    if len(matches) != 1:
        raise Skip("pick does not confidently identify one team")
    if matches[0] == "home":
        margin = home_score - away_score
    else:
        margin = away_score - home_score

    if market == "Spread":
        return home_score, away_score, outcome(margin + taken_line(row))
    # A tied NFL game is a push for moneyline bets; otherwise win or loss.
    return home_score, away_score, outcome(margin)



def _tennis_void_status(event, comp):
    st = (comp.get("status") or {}).get("type") or {}
    ev_st = (event.get("status") or {}).get("type") or {}
    blob = " ".join(
        str(d.get(k) or "")
        for d in (st, ev_st)
        for k in ("name", "description", "detail", "shortDetail")
    )
    notes = " ".join(
        str(n.get("text") or "")
        for n in (comp.get("notes") or [])
        if isinstance(n, dict)
    )
    return bool(TENNIS_VOID_RE.search(blob + " " + notes))


def _tennis_sets_won(c1, c2):
    ls1 = c1.get("linescores") or []
    ls2 = c2.get("linescores") or []
    s1 = s2 = 0
    for a, b in zip(ls1, ls2):
        va = number(a.get("value") if isinstance(a, dict) else a)
        vb = number(b.get("value") if isinstance(b, dict) else b)
        if va is None or vb is None:
            continue
        if va > vb:
            s1 += 1
        elif vb > va:
            s2 += 1
    if s1 == 0 and s2 == 0:
        # Fallback if winner flag exists without linescores
        if c1.get("winner") is True and c2.get("winner") is False:
            return 1, 0
        if c2.get("winner") is True and c1.get("winner") is False:
            return 0, 1
    return s1, s2


def _find_tennis_match(boards, start, away, home):
    if is_doubles_name(away) or is_doubles_name(home):
        raise Skip("doubles matches are not graded")
    matcher = PlayerMatcher({norm_player(away): {"name": away}, norm_player(home): {"name": home}})
    ak = norm_player(away)
    hk = norm_player(home)
    if not ak or not hk or ak == hk:
        raise Skip("invalid or identical tennis player names")

    base_day = start.astimezone(ET).date()
    days = [
        (base_day + timedelta(days=offset)).strftime("%Y%m%d")
        for offset in (0, -1, 1)
    ]
    found = {}
    for tour_key in ("tennis_atp", "tennis_wta"):
        for day in days:
            try:
                events = boards.get(tour_key, day)
            except Skip:
                continue
            for ev in events:
                for grp in ev.get("groupings") or []:
                    slug = ((grp.get("grouping") or {}).get("slug") or "").lower()
                    if slug and "singles" not in slug:
                        continue
                    for comp in grp.get("competitions") or []:
                        c_time = parse_time(comp.get("date") or ev.get("date"))
                        if c_time is not None and abs((c_time - start).total_seconds()) > 48 * 3600:
                            continue
                        comps = comp.get("competitors") or []
                        if len(comps) != 2:
                            continue
                        names = [
                            ((c.get("athlete") or {}).get("displayName") or "").strip()
                            for c in comps
                        ]
                        if not all(names) or any(is_doubles_name(n) for n in names):
                            continue
                        m0 = matcher.match(names[0])
                        m1 = matcher.match(names[1])
                        if {m0, m1} == {ak, hk}:
                            cid = str(comp.get("id") or f"{ev.get('id')}:{names[0]}:{names[1]}")
                            c_away = comps[0] if m0 == ak else comps[1]
                            c_home = comps[1] if m0 == ak else comps[0]
                            found[cid] = (ev, comp, c_away, c_home)
    if len(found) > 1:
        raise Skip("multiple matching ESPN tennis matches")
    if len(found) == 1:
        return next(iter(found.values()))
    raise Skip("no confident ESPN tennis match for date and both players")


def grade_tennis_row(row, ev, comp, c_away, c_home, away, home):
    if row.get("market") != "Moneyline":
        raise Skip(f"unsupported tennis market {row.get('market')!r}")
    if _tennis_void_status(ev, comp):
        return "", "", "void"
    w_away = c_away.get("winner") is True
    w_home = c_home.get("winner") is True
    if w_away == w_home:
        raise Skip("tennis match has no unambiguous winner")
    side = side_of("Moneyline", (row.get("pick") or "").strip())
    if not side:
        raise Skip("missing pick selection")
    matcher = PlayerMatcher({norm_player(away): {"name": away}, norm_player(home): {"name": home}})
    picked_key = matcher.match(side)
    if picked_key == norm_player(away):
        picked_won = w_away
    elif picked_key == norm_player(home):
        picked_won = w_home
    else:
        raise Skip("pick does not confidently identify one player")
    away_sets, home_sets = _tennis_sets_won(c_away, c_home)
    return home_sets, away_sets, ("win" if picked_won else "loss")


PROP_MARKETS = {"Points": "PTS", "Rebounds": "REB", "Assists": "AST"}
_PROP_PICK = re.compile(r"^(.*?)\s+(Over|Under)\s+([+-]?\d+(?:\.\d+)?)\s*$", re.I)
_SUMMARIES = {}


def _norm_player(name):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(name or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = t.replace(".", "").replace("'", "").replace("\u2019", "").replace("-", " ")
    return " ".join(p for p in t.split() if p not in ("jr", "sr", "ii", "iii", "iv", "v"))


def fetch_summary(event_id):
    if event_id in _SUMMARIES:
        return _SUMMARIES[event_id]
    last = None
    for host in ("site.api.espn.com", "site.web.api.espn.com"):
        url = f"https://{host}/apis/site/v2/sports/basketball/nba/summary?event={event_id}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            _SUMMARIES[event_id] = data
            return data
        except Exception as e:
            last = e
    raise Skip(f"ESPN box score unavailable: {type(last).__name__}")


def prop_stat(summary, player, market):
    """Return (stat, did_not_play) for player from an ESPN NBA box score."""
    label = PROP_MARKETS[market]
    want = _norm_player(player)
    found = []
    for team in (summary.get("boxscore") or {}).get("players") or []:
        for st in team.get("statistics") or []:
            labels = st.get("labels") or st.get("names") or []
            if label not in labels or "MIN" not in labels:
                continue
            for a in st.get("athletes") or []:
                nm = _norm_player((a.get("athlete") or {}).get("displayName"))
                if nm != want:
                    continue
                stats = a.get("stats") or []
                dnp = bool(a.get("didNotPlay")) or not stats
                if not dnp:
                    mins = number(str(stats[labels.index("MIN")]).split(":")[0])
                    dnp = mins is None or mins <= 0
                val = None if dnp else number(stats[labels.index(label)])
                found.append((val, dnp))
    if len(found) != 1:
        raise Skip("player not found exactly once in the box score")
    return found[0]


def grade_prop_row(row, event, comp, sides, summary=None):
    """Grade an NBA player prop. Returns (home_score, away_score, result, stat)."""
    market = row.get("market", "")
    if market not in PROP_MARKETS:
        raise Skip(f"unrecognized prop market {market!r}")
    m = _PROP_PICK.match((row.get("pick") or "").strip())
    if not m:
        raise Skip("prop pick is not 'Player Over/Under line'")
    line = taken_line(row)
    home_score = score(sides["home"])
    away_score = score(sides["away"])
    if summary is None:
        summary = fetch_summary(str(event.get("id")))
    stat, dnp = prop_stat(summary, m.group(1), market)
    if dnp or stat is None:
        return home_score, away_score, "push", None  # books void props for players who do not play
    diff = stat - line if m.group(2).lower() == "over" else line - stat
    return home_score, away_score, outcome(diff), stat


TD_CATEGORIES = ("rushing", "receiving", "kickReturns", "puntReturns", "defensive", "interceptions")
_NFL_SUMMARIES = {}


def fetch_nfl_summary(event_id):
    if event_id in _NFL_SUMMARIES:
        return _NFL_SUMMARIES[event_id]
    last = None
    for host in ("site.api.espn.com", "site.web.api.espn.com"):
        url = f"https://{host}/apis/site/v2/sports/football/nfl/summary?event={event_id}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            _NFL_SUMMARIES[event_id] = data
            return data
        except Exception as e:
            last = e
    raise Skip(f"ESPN NFL box score unavailable: {type(last).__name__}")


def td_stat(summary, player):
    """Touchdowns scored by player in an ESPN NFL box score (passing TDs excluded).

    Counts rushing, receiving, kick/punt return, defensive and interception
    return TDs. Returns (tds, listed) where listed is False if the player does
    not appear in any box score category.
    """
    want = _norm_player(player)
    tds = 0
    listed = False
    names = set()
    for team in (summary.get("boxscore") or {}).get("players") or []:
        for st in team.get("statistics") or []:
            labels = st.get("labels") or st.get("names") or []
            for a in st.get("athletes") or []:
                nm = _norm_player((a.get("athlete") or {}).get("displayName"))
                if nm == want:
                    listed = True
                    if st.get("name") in TD_CATEGORIES and "TD" in labels:
                        stats = a.get("stats") or []
                        idx = labels.index("TD")
                        v = number(stats[idx]) if idx < len(stats) else None
                        tds += int(v or 0)
                names.add(nm)
    return tds, listed


def grade_td_row(row, event, comp, sides, summary=None):
    """Grade an NFL anytime TD pick. Returns (home_score, away_score, result, tds)."""
    if row.get("market") != "Anytime TD":
        raise Skip(f"unrecognized TD market {row.get('market')!r}")
    m = re.match(r"^(.*?)\s+Anytime TD\s*$", (row.get("pick") or "").strip())
    if not m:
        raise Skip("TD pick is not 'Player Anytime TD'")
    home_score = score(sides["home"])
    away_score = score(sides["away"])
    if summary is None:
        summary = fetch_nfl_summary(str(event.get("id")))
    tds, listed = td_stat(summary, m.group(1))
    if tds > 0:
        return home_score, away_score, "win", tds
    if not listed:
        # Not in the box score: usually inactive (books void), so leave ungraded
        # rather than guess a loss.
        raise Skip("player not listed in the box score (possibly inactive); left ungraded")
    return home_score, away_score, "loss", 0


MANUAL_TENNIS_RESULTS = Path("tennis/manual_results.csv")


def load_manual_tennis_results(path=MANUAL_TENNIS_RESULTS):
    """Verified public results for tennis matches ESPN does not cover."""
    path = Path(path)
    if not path.exists():
        return {}
    out = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            pid = (row.get("pick_id") or "").strip()
            result = (row.get("result") or "").strip().lower()
            if pid and result in ("win", "loss", "push", "void"):
                out[pid] = row
    return out


def grade_rows(rows, now=None, boards=None, manual_tennis=None):
    now = now or datetime.now(timezone.utc)
    boards = boards or Scoreboards()
    manual_tennis = load_manual_tennis_results() if manual_tennis is None else manual_tennis
    graded = 0
    skipped = 0
    for row in rows:
        if (row.get("result") or "").strip():
            continue
        if (row.get("league") or "").strip().lower() == "tennis":
            manual = manual_tennis.get((row.get("pick_id") or "").strip())
            if manual:
                row["home_score"] = str(manual.get("home_score") or "")
                row["away_score"] = str(manual.get("away_score") or "")
                row["result"] = (manual.get("result") or "").strip().lower()
                graded += 1
                print(f"Graded {row.get('league')} | {row.get('game')} | {row.get('pick')} | manual {row['result']} | {manual.get('source','')}")
                continue
        label = f"{row.get('league', '')} | {row.get('game', '')} | {row.get('pick', '')}"
        try:
            start = parse_time(row.get("event_start_time"))
            if start is None:
                raise Skip("missing or invalid event start time")
            if start >= now:
                continue
            league = (row.get("league") or "").strip().lower()
            if league not in ("tennis", "nba-props", "nfl-td") and league not in ESPN:
                raise Skip("unsupported league")
            parts = (row.get("game") or "").split(" @ ")
            if len(parts) != 2 or not all(p.strip() for p in parts):
                raise Skip("game is not in Away @ Home format")
            away, home = (p.strip() for p in parts)
            if league == "tennis":
                event, comp, c_away, c_home = _find_tennis_match(boards, start, away, home)
                if _tennis_void_status(event, comp):
                    home_score, away_score, result = "", "", "void"
                elif not is_final(event, comp):
                    status = (comp.get("status") or event.get("status") or {}).get("type") or {}
                    print(f"Pending grading {label} | {status.get('name') or 'not final'}")
                    continue
                else:
                    home_score, away_score, result = grade_tennis_row(row, event, comp, c_away, c_home, away, home)
            elif league == "nfl-td":
                matcher = load_matcher("nfl")
                if norm(away) == norm(home):
                    raise Skip("away and home teams are identical")
                event, comp, sides = find_game(boards, "nfl", start, away, home, matcher)
                if not is_final(event, comp):
                    status = (comp.get("status") or event.get("status") or {}).get("type") or {}
                    print(f"Pending grading {label} | {status.get('name') or 'not final'}")
                    continue
                home_score, away_score, result, tds = grade_td_row(row, event, comp, sides)
                print(f"TD stat {label} | {tds} TD")
            elif league == "nba-props":
                matcher = load_matcher("nba")
                if norm(away) == norm(home):
                    raise Skip("away and home teams are identical")
                event, comp, sides = find_game(boards, "nba", start, away, home, matcher)
                if not is_final(event, comp):
                    status = (comp.get("status") or event.get("status") or {}).get("type") or {}
                    print(f"Pending grading {label} | {status.get('name') or 'not final'}")
                    continue
                home_score, away_score, result, stat = grade_prop_row(row, event, comp, sides)
                print(f"Prop stat {label} | {row.get('market')} {stat if stat is not None else 'DNP'}")
            else:
                matcher = load_matcher(league)
                if norm(away) == norm(home):
                    raise Skip("away and home teams are identical")
                event, comp, sides = find_game(boards, league, start, away, home, matcher)
                if not is_final(event, comp):
                    status = (comp.get("status") or event.get("status") or {}).get("type") or {}
                    print(f"Pending grading {label} | {status.get('name') or 'not final'}")
                    continue
                home_score, away_score, result = grade_row(row, sides, league, matcher)
        except Skip as e:
            skipped += 1
            print(f"Skipped grading {label} | {e}")
            continue
        row["home_score"] = str(home_score)
        row["away_score"] = str(away_score)
        row["result"] = result
        graded += 1
        print(f"Graded {label} | away {away_score} home {home_score} | {result}")
    print(f"Grading: {graded} graded; {skipped} skipped; {len(boards.cache)} scoreboard(s) requested")
    return graded


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(now=None, boards=None):
    import io

    now = now or datetime.now(timezone.utc)
    if not PICKS_FILE.exists():
        print("No picks file; nothing to grade")
        return
    with PICKS_FILE.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    if not headers:
        print("Empty picks file; nothing to grade")
        return
    if any(None in row for row in rows):
        raise ValueError("picks.csv contains rows with extra fields; not rewriting it")
    for h in HEADERS:
        if h not in headers:
            headers.append(h)

    graded = grade_rows(rows, now=now, boards=boards)
    if graded:
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            note = row.get("note") or ""
            row["note"] = " ".join(note.replace(",", ";").splitlines())
            writer.writerow(row)
        atomic_write(PICKS_FILE, buf.getvalue())
    atomic_write(STATUS_FILE, json.dumps({
        "updated_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "graded": graded,
    }) + "\n")


if __name__ == "__main__":
    main()
