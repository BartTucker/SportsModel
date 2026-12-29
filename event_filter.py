"""Keep only upcoming, real scheduled games for board recommendations.

The full odds download is still passed to closing-line capture, so previously
logged picks continue to receive line snapshots.
"""
import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
WINDOWS = {"cbb": timedelta(hours=48), "cfb": timedelta(hours=48),
           "nba": timedelta(hours=48), "nfl": timedelta(days=7)}

PLACEHOLDER = re.compile(
    r"\b(?:tbd|tba|tbf|tbc|unknown|placeholder|to be determined|to be announced|winner|winners|loser|losers|seed)\b",
    re.I)
SPECIAL = re.compile(r"\b(?:futures?|specials?|outrights?|look[ -]?ahead|hypothetical|projected)\b", re.I)
INACTIVE = {
    "final", "finished", "completed", "complete", "closed", "ended", "gone",
    "cancelled", "canceled", "postponed", "abandoned", "suspended",
    "live", "in_progress", "inprogress", "in progress",
}
FLAG_FIELDS = ("is_future", "is_futures", "future", "futures", "is_special",
               "is_outright", "outright", "is_lookahead", "is_hypothetical")
META_FIELDS = ("event_type", "event_kind", "event_category", "type", "kind",
               "category", "market_type", "market_segment", "market_category",
               "event_name", "event_status", "status")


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


def _truthy(v):
    return v is True or v == 1 or (isinstance(v, str) and v.strip().lower() in ("true", "1", "yes"))


def metadata(r):
    return {k: v for k, v in r.items()
            if re.search(r"status|type|kind|category|segment|future|special|outright|lookahead|^is_live$", k, re.I)}


def rejection(r, league, now):
    away = str(r.get("away_team") or "").strip()
    home = str(r.get("home_team") or "").strip()
    if not away or not home or PLACEHOLDER.search(away) or PLACEHOLDER.search(home):
        return "missing or placeholder team"
    if SPECIAL.search(away) or SPECIAL.search(home):
        return "futures or special"
    start = parse_time(r.get("event_start_time"))
    if start is None:
        return "missing or invalid start time"
    if start <= now:
        return "already started"
    if start > now + WINDOWS[league]:
        return "outside time window"

    objects = [r]
    if isinstance(r.get("event"), dict):
        objects.append(r["event"])
    for obj in objects:
        if _truthy(obj.get("is_live")):
            return "live"
        for k in FLAG_FIELDS:
            if _truthy(obj.get(k)):
                return "futures or special"
        for k in META_FIELDS:
            v = obj.get(k)
            if not isinstance(v, str):
                continue
            words = re.sub(r"[_-]+", " ", v)
            if SPECIAL.search(words) or SPECIAL.search(v):
                return "futures or special"
            if k in ("status", "event_status") and v.strip().lower() in INACTIVE:
                return "event is not pregame"
    event_id = str(r.get("event_id") or "")
    if re.search(r"(?:^|[_-])(?:futures?|specials?|outrights?|lookahead)(?:$|[_-])", event_id, re.I):
        return "futures or special"
    return None


def _norm(name):
    return " ".join(re.sub(r"[().,]", " ", str(name or "").lower()).split())


def fetch_espn_day(day):
    urls = [
        f"https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard?dates={day}&groups={group}&limit=1000"
        for group in ("80", "81")
    ]
    events = []
    for group, url in zip(("80", "81"), urls):
        fallback = url.replace("https://site.api.espn.com/apis/site/v2/", "https://site.web.api.espn.com/apis/site/v2/")
        last_error = None
        for candidate in (url, fallback):
            try:
                req = urllib.request.Request(candidate, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.load(resp)
                if not isinstance(data, dict) or not isinstance(data.get("events"), list):
                    raise ValueError("ESPN response has no events list")
                events.extend(data["events"])
                break
            except Exception as e:
                last_error = e
        else:
            raise RuntimeError(f"ESPN scoreboard {day} group {group}: {last_error}")

    games = []
    for e in events:
        status = (e.get("status") or {}).get("type") or {}
        if status.get("name") in ("STATUS_CANCELED", "STATUS_CANCELLED", "STATUS_POSTPONED"):
            continue
        if status.get("state") and status.get("state") != "pre":
            continue
        start = parse_time(e.get("date"))
        for c in e.get("competitions") or []:
            sides = {t.get("homeAway"): t.get("team") or {} for t in c.get("competitors") or []}
            if start and sides.get("home") and sides.get("away"):
                pair = []
                for side in ("away", "home"):
                    t = sides[side]
                    pair.append({str(t[k]) for k in ("location", "displayName", "shortDisplayName") if t.get(k)})
                if any(PLACEHOLDER.search(n) for names in pair for n in names):
                    continue
                games.append((start, pair[0], pair[1]))
    return games


def _same_team(name, espn_names, match_team):
    if _norm(name) in {_norm(n) for n in espn_names}:
        return True
    key = match_team(name)
    return bool(key) and any(match_team(n) == key for n in espn_names)


def filter_scheduled(rows, league, match_team=None, now=None):
    now = now or datetime.now(timezone.utc)
    kept = []
    decisions = []
    for r in rows:
        decisions.append(rejection(r, league, now))

    if league == "cfb":
        schedule = {}
        days = sorted({
            parse_time(r["event_start_time"]).astimezone(ET).date()
            for r, reason in zip(rows, decisions) if reason is None
        })
        for day in days:
            try:
                schedule[day] = fetch_espn_day(day.strftime("%Y%m%d"))
            except Exception as e:
                print(f"Warning: {e}; dropping cfb recommendations for {day}")
                schedule[day] = None

        for i, r in enumerate(rows):
            if decisions[i] is not None:
                continue
            start = parse_time(r["event_start_time"])
            games = schedule.get(start.astimezone(ET).date())
            if games is None:
                decisions[i] = "ESPN schedule unavailable"
                continue
            found = False
            for espn_start, away, home in games:
                if abs(espn_start - start) > timedelta(hours=12):
                    continue
                a, h = r["away_team"], r["home_team"]
                # Sportsbooks can reverse home and away at neutral-site bowls.
                if ((_same_team(a, away, match_team) and _same_team(h, home, match_team)) or
                        (_same_team(a, home, match_team) and _same_team(h, away, match_team))):
                    found = True
                    break
            if not found:
                decisions[i] = "not listed by ESPN"

    seen = set()
    if rows and league == "cfb":
        print("cfb odds fields:", ",".join(sorted({k for r in rows for k in r})))
    for r, reason in zip(rows, decisions):
        if reason is None:
            kept.append(r)
        ident = (str(r.get("event_id") or ""), str(r.get("away_team") or ""),
                 str(r.get("home_team") or ""), str(r.get("event_start_time") or ""), reason)
        if ident not in seen and (league == "cfb" or reason is not None):
            seen.add(ident)
            detail = json.dumps(metadata(r), sort_keys=True, default=str)
            print(f"Event filter {league}: {'KEEP' if reason is None else 'DROP'} | "
                  f"{r.get('away_team')} @ {r.get('home_team')} | event_id={r.get('event_id')} | "
                  f"start={r.get('event_start_time')} | reason={reason or 'scheduled'} | meta={detail}")
    print(f"Event filter {league}: kept {len(kept)} of {len(rows)} odds rows")
    return kept
