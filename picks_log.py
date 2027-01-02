import csv
import math
import re
from datetime import datetime, timezone
from pathlib import Path

PICKS_FILE = Path("picks/picks.csv")
HEADERS = [
    "pick_id", "model_version", "league", "game", "market", "pick",
    "line", "odds", "book", "edge", "note", "timestamp_utc", "odds_id",
    "event_id", "event_start_time", "close_line", "close_odds", "close_captured_at",
    "home_score", "away_score", "result", "clv", "flag",
    "snap_line", "snap_odds", "snap_captured_at",
    "snap_book", "close_book", "grade",
    # Moneyline rows only: the other side's American odds at the same book when
    # the pick was logged, used to de-vig the taken price for ML CLV.
    "ml_opp_odds",
]

_LINE_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*$")


def parse_line(pick):
    """Line taken, parsed from the end of the pick text ('Over 141.5', 'Clemson +10.5')."""
    m = _LINE_RE.search(pick or "")
    return m.group(1) if m else ""


def side_of(market, pick):
    """Side of the bet without the line: 'Over'/'Under' for totals, team name for spreads."""
    p = (pick or "").strip()
    if market == "Total":
        return p.split()[0] if p else ""
    if market == "Moneyline":
        return re.sub(r"\s+ML$", "", p, flags=re.I).strip()
    return _LINE_RE.sub("", p).strip()


def _fmt_line(v):
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return "" if v is None else str(v)


def make_pick_id(league, r):
    side = r.get("side") or side_of(r["market"], r["pick"])
    key = r.get("event_id") or r["game"]
    return f"{league}|{key}|{r['market']}|{side}"


_CBB_CANON = None


def _cbb_canon(name):
    """Canonical CBB team key for a sportsbook name, so spelling variants dedupe."""
    global _CBB_CANON
    if _CBB_CANON is None:
        import json
        try:
            data = json.loads(Path("cbb/ratings.json").read_text(encoding="utf-8"))
            aliases = dict(data.get("aliases", {}))
            mascots = dict(data.get("mascots", {}))
        except Exception:
            aliases, mascots = {}, {}
        _CBB_CANON = (aliases, mascots)
    aliases, mascots = _CBB_CANON
    n = _norm_cbb(name)
    if not n or not aliases:
        return n
    if n in aliases:
        return aliases[n]
    for a in sorted(aliases, key=len, reverse=True):
        if n.startswith(a + " "):
            k = aliases[a]
            rest = n[len(a):].strip()
            m = mascots.get(k, "")
            if m and (rest == m or rest.startswith(m + " ")):
                return k
    return n


def _norm_cbb(name):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(name or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).lower()
    t = t.replace("&", " and ").replace("'", "").replace("\u2019", "")
    t = re.sub(r"[().]", " ", t).replace("-", " ")
    return " ".join(t.split())


def _keys(league, row):
    """Identity keys for a logged row: event_id-based and game-based, both without the line."""
    market = row.get("market", "")
    side = side_of(market, row.get("pick", ""))
    game = row.get("game", "")
    if league == "cbb":
        if market != "Total":
            side = _cbb_canon(side)
        parts = game.split(" @ ")
        if len(parts) == 2:
            game = f"{_cbb_canon(parts[0])} @ {_cbb_canon(parts[1])}"
    keys = set()
    if row.get("event_id"):
        keys.add((league, row["event_id"], market, side))
    keys.add((league, game, market, side))
    return keys


def read_rows():
    if not PICKS_FILE.exists():
        return []
    with PICKS_FILE.open(newline="") as f:
        return list(csv.DictReader(f))


def write_rows(rows):
    PICKS_FILE.parent.mkdir(exist_ok=True)
    with PICKS_FILE.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in HEADERS})


def flag_retired_injury_picks():
    """Flag nfl-v2 and nba-v3 picks before deduplication, changing only flag bytes."""
    if not PICKS_FILE.exists():
        return 0
    data = PICKS_FILE.read_bytes()
    lines = data.splitlines(keepends=True)
    if not lines:
        return 0
    header = lines[0].rstrip(b"\r\n").decode("utf-8").split(",")
    if "model_version" not in header or "flag" not in header:
        return 0
    vi, fi = header.index("model_version"), header.index("flag")
    count = 0
    for i, line in enumerate(lines[1:], 1):
        ending = b"\r\n" if line.endswith(b"\r\n") else (b"\n" if line.endswith(b"\n") else b"")
        body = line[:-len(ending)] if ending else line
        # Locate field boundaries while respecting quoted CSV fields.
        bounds = [0]
        quoted = False
        for j, ch in enumerate(body):
            if ch == 34:
                quoted = not quoted
            elif ch == 44 and not quoted:
                bounds.append(j + 1)
        bounds.append(len(body) + 1)
        if len(bounds) - 1 != len(header):
            continue
        version = body[bounds[vi]:bounds[vi + 1] - 1]
        flag = body[bounds[fi]:bounds[fi + 1] - 1]
        if version in (b"nfl-v2", b"nba-v3") and not flag:
            pos = bounds[fi]
            lines[i] = body[:pos] + b"bad_ratings" + body[pos:] + ending
            count += 1
    if count:
        PICKS_FILE.write_bytes(b"".join(lines))
        print(f"Flagged {count} nfl-v2/nba-v3 picks as bad_ratings")
    return count


def flag_pending_props_v0(now=None):
    """Retire ungraded, not-yet-started props-v0 picks; change only the flag field."""
    if not PICKS_FILE.exists():
        return 0
    data = PICKS_FILE.read_bytes()
    # Split records without breaking quoted fields that contain newlines.
    records, current, quoted = [], [], False
    for line in data.splitlines(keepends=True):
        current.append(line)
        if line.count(b'"') % 2:
            quoted = not quoted
        if not quoted:
            records.append(b"".join(current))
            current = []
    if current:
        records.append(b"".join(current))
    if not records:
        return 0
    header = next(csv.reader([records[0].decode("utf-8")]))
    required = ("model_version", "league", "result", "event_start_time", "flag")
    if any(h not in header for h in required):
        raise ValueError("picks.csv is missing columns required for the props-v0 migration")
    fi = header.index("flag")
    now = now or datetime.now(timezone.utc)
    count = 0
    for i, record in enumerate(records[1:], 1):
        ending = b"\r\n" if record.endswith(b"\r\n") else (b"\n" if record.endswith(b"\n") else b"")
        body = record[:-len(ending)] if ending else record
        values = next(csv.reader([record.decode("utf-8")]), [])
        if len(values) != len(header):
            continue
        row = dict(zip(header, values))
        if (row["league"] != "nba-props" or row["model_version"] != "props-v0"
                or row["result"] != "" or row["flag"].strip()):
            continue
        try:
            start = datetime.fromisoformat(row["event_start_time"].strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if start <= now:
            continue
        index, quoted = 0, False
        for j, ch in enumerate(body):
            if ch == 34:
                quoted = not quoted
            elif ch == 44 and not quoted:
                index += 1
                if index == fi:
                    break
        pos = j + 1
        records[i] = body[:pos] + b"old_formula" + body[pos:] + ending
        count += 1
    if count:
        PICKS_FILE.write_bytes(b"".join(records))
        print(f"Flagged {count} pending props-v0 picks as old_formula")
    return count


# Commit 750050d introduced cfb-v3 and nfl-v4.
FOOTBALL_REBUILD_CUTOFF = datetime(2027, 1, 1, 19, 53, 38, tzinfo=timezone.utc)


def flag_pending_old_football_picks(now=None):
    """Retire pending pre-rebuild NFL/CFB picks; change only the flag field."""
    if not PICKS_FILE.exists():
        return 0
    data = PICKS_FILE.read_bytes()
    # Split records without breaking quoted fields that contain newlines.
    records, current, quoted = [], [], False
    for line in data.splitlines(keepends=True):
        current.append(line)
        if line.count(b'"') % 2:
            quoted = not quoted
        if not quoted:
            records.append(b"".join(current))
            current = []
    if current:
        records.append(b"".join(current))
    if not records:
        return 0
    header = next(csv.reader([records[0].decode("utf-8")]))
    required = ("model_version", "league", "timestamp_utc", "result", "event_start_time", "flag")
    if any(h not in header for h in required):
        return 0
    fi = header.index("flag")
    now = now or datetime.now(timezone.utc)

    def parse_time(value):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    current_versions = {"nfl": 4, "cfb": 3}
    counts = {"nfl": 0, "cfb": 0}
    for i, record in enumerate(records[1:], 1):
        ending = b"\r\n" if record.endswith(b"\r\n") else (b"\n" if record.endswith(b"\n") else b"")
        body = record[:-len(ending)] if ending else record
        values = next(csv.reader([record.decode("utf-8")]), [])
        if len(values) != len(header):
            continue
        row = dict(zip(header, values))
        league = row["league"]
        if league not in current_versions or row["result"] != "" or row["flag"] != "":
            continue
        match = re.fullmatch(re.escape(league) + r"-v(\d+)", row["model_version"])
        if match and int(match.group(1)) >= current_versions[league]:
            continue
        logged = parse_time(row["timestamp_utc"])
        start = parse_time(row["event_start_time"])
        if logged is None or start is None:
            continue
        if logged >= FOOTBALL_REBUILD_CUTOFF or start <= now:
            continue
        index, quoted = 0, False
        for j, ch in enumerate(body):
            if ch == 34:
                quoted = not quoted
            elif ch == 44 and not quoted:
                index += 1
                if index == fi:
                    break
        pos = j + 1
        records[i] = body[:pos] + b"bad_ratings" + body[pos:] + ending
        counts[league] += 1
    count = counts["nfl"] + counts["cfb"]
    if count:
        PICKS_FILE.write_bytes(b"".join(records))
        print(f"Flagged {count} pending old football picks as bad_ratings "
              f"(NFL {counts['nfl']}, CFB {counts['cfb']})")
    return count



# Commit introducing tennis-v1 (market blend, form, layoff, small-sample shrinkage).
TENNIS_V1_CUTOFF = datetime(2027, 1, 2, 4, 30, 0, tzinfo=timezone.utc)


def flag_pending_tennis_v0(now=None):
    """Retire ungraded, not-yet-started tennis-v0 picks logged before tennis-v1; change only the flag field."""
    if not PICKS_FILE.exists():
        return 0
    data = PICKS_FILE.read_bytes()
    records, current, quoted = [], [], False
    for line in data.splitlines(keepends=True):
        current.append(line)
        if line.count(b'"') % 2:
            quoted = not quoted
        if not quoted:
            records.append(b"".join(current))
            current = []
    if current:
        records.append(b"".join(current))
    if not records:
        return 0
    header = next(csv.reader([records[0].decode("utf-8")]))
    required = ("model_version", "league", "timestamp_utc", "result", "event_start_time", "flag")
    if any(h not in header for h in required):
        return 0
    fi = header.index("flag")
    now = now or datetime.now(timezone.utc)

    def parse_time(value):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    count = 0
    for i, record in enumerate(records[1:], 1):
        ending = b"\r\n" if record.endswith(b"\r\n") else (b"\n" if record.endswith(b"\n") else b"")
        body = record[:-len(ending)] if ending else record
        values = next(csv.reader([record.decode("utf-8")]), [])
        if len(values) != len(header):
            continue
        row = dict(zip(header, values))
        if (row["league"] != "tennis" or row["model_version"] != "tennis-v0"
                or row["result"] != "" or row["flag"].strip()):
            continue
        logged = parse_time(row["timestamp_utc"])
        start = parse_time(row["event_start_time"])
        if logged is None or start is None:
            continue
        if logged >= TENNIS_V1_CUTOFF or start <= now:
            continue
        index, quoted = 0, False
        for j, ch in enumerate(body):
            if ch == 34:
                quoted = not quoted
            elif ch == 44 and not quoted:
                index += 1
                if index == fi:
                    break
        pos = j + 1
        records[i] = body[:pos] + b"old_formula" + body[pos:] + ending
        count += 1
    if count:
        PICKS_FILE.write_bytes(b"".join(records))
        print(f"Flagged {count} pending tennis-v0 picks as old_formula")
    return count


def save_picks(league, model_version, recs):
    PICKS_FILE.parent.mkdir(exist_ok=True)
    flag_retired_injury_picks()
    flag_pending_props_v0()
    flag_pending_old_football_picks()
    flag_pending_tennis_v0()
    rows = read_rows()
    existing = set()
    used_ids = {row.get("pick_id", "") for row in rows}
    for row in rows:
        if (row.get("flag") or "").strip():
            continue  # flagged rows are excluded; allow the corrected model to log this play again
        existing |= _keys(row.get("league", ""), row)

    new_rows = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in recs:
        if needs_review(r):
            continue  # guardrail: held back for review, never logged as a green play
        side = r.get("side") or side_of(r["market"], r["pick"])
        keys = _keys(league, {"game": r["game"], "market": r["market"], "pick": r["pick"],
                              "event_id": r.get("event_id", ""), "side_override": side})
        if league == "cbb" and r["market"] != "Total" and r.get("side"):
            keys = _keys(league, {"game": r["game"], "market": r["market"],
                                  "pick": r["side"] + (" ML" if r["market"] == "Moneyline" else ""),
                                  "event_id": r.get("event_id", "")})
        if keys & existing:
            continue
        existing |= keys
        line = r.get("line")
        if line is None or line == "":
            line = parse_line(r["pick"])
        pick_id = make_pick_id(league, r)
        if pick_id in used_ids:
            base_id = pick_id
            version = 2
            pick_id = f"{base_id}|v{version}"
            while pick_id in used_ids:
                version += 1
                pick_id = f"{base_id}|v{version}"
        used_ids.add(pick_id)
        new_rows.append({
            "pick_id": pick_id,
            "model_version": model_version,
            "league": league,
            "game": r["game"],
            "market": r["market"],
            "pick": r["pick"],
            "line": _fmt_line(line),
            "odds": r.get("odds", ""),
            "book": r.get("book", ""),
            "edge": r.get("edge", ""),
            "note": " ".join(str(r.get("why") or r.get("note", "") or "").replace(",", ";").splitlines()),
            "timestamp_utc": now,
            "odds_id": r.get("id", ""),
            "event_id": r.get("event_id", "") or "",
            "event_start_time": r.get("event_start_time", "") or "",
            "grade": grade_for(r["market"], league, r.get("edge"), model_version=model_version),
            "ml_opp_odds": "" if r.get("ml_opp_odds") in (None, "") else _fmt_line(r.get("ml_opp_odds")),
        })

    if not new_rows:
        # Add newly introduced columns even when this run logs no new picks.
        if PICKS_FILE.exists():
            with PICKS_FILE.open(newline="") as f:
                header = next(csv.reader(f), [])
            if header and header != HEADERS and header == HEADERS[:len(header)]:
                write_rows(rows)
        print(f"No new {league} picks to log")
        return

    write_rows(rows + new_rows)
    print(f"Logged {len(new_rows)} new {league} picks")


# Guardrail: an edge this large is more likely a data or model error than a real edge.
REVIEW_LIMITS = {"Total": 15.0, "Spread": 10.0, "Moneyline": 15.0}  # Moneyline: percentage points
# NBA player props (props-v0): edge in probability percentage points.
REVIEW_LIMITS.update({"Points": 15.0, "Rebounds": 15.0, "Assists": 15.0})
# NFL anytime touchdown scorers (nfl-td-v0): edge in probability percentage points.
REVIEW_LIMITS.update({"Anytime TD": 15.0})
# NHL (nhl-v0): all three markets are in probability percentage points.
REVIEW_LIMITS_BY_LEAGUE = {
    "nhl": {"Spread": 15.0, "Total": 15.0, "Moneyline": 15.0},
    "tennis": {"Moneyline": 12.0},
}


def review_limit_for(r, league=None):
    lg = (league or r.get("league") or "").strip().lower()
    return REVIEW_LIMITS_BY_LEAGUE.get(lg, REVIEW_LIMITS).get(r.get("market"))


def needs_review(r, league=None):
    limit = review_limit_for(r, league=league)
    try:
        edge = float(r.get("edge"))
    except (TypeError, ValueError):
        return False
    return limit is not None and edge > limit


def split_review(recs):
    """Return (green plays, held-back review plays)."""
    green = [r for r in recs if not needs_review(r)]
    review = [r for r in recs if needs_review(r)]
    for r in review:
        print(f"REVIEW: {r['game']} | {r['market']} | {r['pick']} | edge {r['edge']} "
              f"exceeds {review_limit_for(r):g} pts; not logged")
    return green, review


# Confidence grades: edge relative to the league/market logging cutoff.
# Recalibrate these cutoffs and buckets here for every board and the pick log.
GRADE_CUTOFFS = {
    "cbb": {"Spread": 2.0, "Total": 3.0},
    "nba": {"Spread": 2.0, "Total": 3.0},
    "nhl": {"Spread": 4.0, "Total": 4.0},
    "nfl": {"Spread": 1.5, "Total": 2.5},
    "cfb": {"Spread": 2.0, "Total": 3.0},
    "tennis": {},
    # NBA player props: edge in probability percentage points.
    "nba-props": {"Points": 5.0, "Rebounds": 5.0, "Assists": 5.0},
    # NFL anytime touchdown scorers: edge in probability percentage points.
    "nfl-td": {"Anytime TD": 4.0},
}
# Moneyline plays use one cutoff for every league: edge in percentage points.
ML_CUTOFF = 4.0
for _cuts in GRADE_CUTOFFS.values():
    _cuts["Moneyline"] = ML_CUTOFF

# Temporary stricter CBB cutoffs for cbb-v2 (all-Division-I ESPN ratings, from
# 2026-12-30). They stay in place until about 30 graded cbb-v2 picks, when the
# weekly review may lower them. Older cbb-v1 picks keep the cutoffs above.
CBB_V2_EDGE_CUTOFFS = {"Spread": 3.0, "Total": 4.5, "Moneyline": 6.0}

# Standard deviation (points) of the final margin around the model's projected
# margin. Home win probability = normal CDF(projected home margin / ML_SD).
ML_SD = {"nfl": 13.5, "cfb": 16.0, "cbb": 11.0, "nba": 12.0}
# (minimum ratio inclusive, grade), lowest to highest.
GRADE_BUCKETS = (
    (1.00, "C-"),
    (1.35, "C"),
    (1.70, "C+"),
    (2.05, "B-"),
    (2.40, "B"),
    (2.75, "B+"),
    (3.10, "A-"),
    (3.45, "A"),
    (3.80, "A+"),
)


def grade_for(market, league, edge, model_version=None):
    """Return the letter grade, 'review' above the guardrail, or '' below cutoff."""
    if league == "cbb" and model_version == "cbb-v2":
        cutoff = CBB_V2_EDGE_CUTOFFS.get(market)
    else:
        cutoff = GRADE_CUTOFFS.get(league, {}).get(market)
    try:
        value = float(edge)
    except (TypeError, ValueError):
        return ""
    if not cutoff or not (float("-inf") < value < float("inf")):
        return ""
    if needs_review({"market": market, "edge": value, "league": league}):
        return "review"
    ratio = value / cutoff
    grade = ""
    for minimum, letter in GRADE_BUCKETS:
        if ratio + 1e-9 >= minimum:
            grade = letter
        else:
            break
    return grade


def win_prob(margin, league):
    """Model probability that the home team wins, from its projected margin."""
    sd = ML_SD.get(league)
    if sd is None:
        return None
    return 0.5 * (1.0 + math.erf(float(margin) / sd / math.sqrt(2.0)))


def implied_prob(odds):
    """Implied win probability of American odds, including the book's vig."""
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if not (float("-inf") < o < float("inf")) or -100 < o < 100:
        return None
    return 100.0 / (o + 100.0) if o > 0 else -o / (-o + 100.0)


def novig_prob(odds, opp_odds):
    """No-vig probability for the side priced at odds, vs the other side."""
    a, b = implied_prob(odds), implied_prob(opp_odds)
    if a is None or b is None or a + b <= 0:
        return None
    return a / (a + b)


def _fmt_odds(odds):
    try:
        return f"{float(odds):+g}"
    except (TypeError, ValueError):
        return str(odds)


def _ml_side(row, home_key, away_key, match_team):
    st = str(row.get("selection_type") or "").strip().lower()
    if st in ("home", "away"):
        return st
    sel = row.get("selection")
    if match_team and sel:
        k = match_team(re.sub(r"\s+[+-]?\d+(?:\.\d+)?$", "", str(sel).strip()))
        if k and k == home_key and k != away_key:
            return "home"
        if k and k == away_key and k != home_key:
            return "away"
    return None


def _ml_games(rows, game_key=None):
    games = {}
    for r in rows:
        if not r.get("is_main_line") or r.get("is_live"):
            continue
        away = (r.get("away_team") or "").strip()
        home = (r.get("home_team") or "").strip()
        if not away or not home:
            continue
        # game_key lets a board merge books that spell the same game differently.
        key = game_key(r) if game_key else f"{away} @ {home}"
        info = games.setdefault(key, {"name": f"{away} @ {home}", "home": home, "away": away, "rows": [], "ml": []})
        info["rows"].append(r)
        if r.get("market_type") == "moneyline" and implied_prob(r.get("odds_american")) is not None:
            info["ml"].append(r)
    return games


def moneyline_recs(rows, league, match_team, project_game, min_edge=None, game_key=None):
    """Moneyline plays: model win probability vs each book's no-vig probability.

    project_game(name, home_full, away_full, game_rows) returns
    (home_key, away_key, proj), where proj["exp_margin"] is the projected home
    margin (including any neutral-site logic), or None to skip the game.
    Each book is judged on its own two prices. When both books qualify on the
    same team, the larger edge is kept, then the better price.
    """
    best = {}
    for name, info in sorted(_ml_games(rows, game_key).items()):
        if not info["ml"]:
            continue
        home_full, away_full = info["home"], info["away"]
        name = info.get("name", name)
        pg = project_game(name, home_full, away_full, info["rows"])
        if not pg:
            continue
        home_key, away_key, proj = pg
        p_home = win_prob(proj["exp_margin"], league)
        if p_home is None:
            continue
        by_book = {}
        for r in info["ml"]:
            book = (r.get("sportsbook") or "").lower()
            side = _ml_side(r, home_key, away_key, match_team)
            if not side or book not in ("draftkings", "fanduel"):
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
                model_p = p_home if side == "home" else 1.0 - p_home
                edge = (model_p - market_p) * 100.0
                if edge + 1e-9 < (ML_CUTOFF if min_edge is None else min_edge):
                    continue
                team = home_full if side == "home" else away_full
                row_home = (row.get("home_team") or "").strip() or home_full
                row_away = (row.get("away_team") or "").strip() or away_full
                if game_key:
                    team = row_home if side == "home" else row_away
                odds = row["odds_american"]
                rec = {
                    "game": f"{row_away} @ {row_home}" if game_key else name, "market": "Moneyline",
                    "pick": f"{team} ML",
                    "odds": odds, "book": row.get("sportsbook"),
                    "edge": round(edge, 1),
                    "note": f"Model fair ~{-proj['exp_margin']:+.1f}",
                    "deep_link": row.get("deep_link"),
                    "id": row.get("id"),
                    "line": odds, "side": team,
                    "event_id": row.get("event_id") or "",
                    "event_start_time": row.get("event_start_time") or "",
                    "_home_key": home_key, "_away_key": away_key,
                    "ml_opp_odds": opp["odds_american"],
                    "why": (f"Model gives {team} a {model_p * 100:.0f}% win chance vs "
                            f"{market_p * 100:.0f}% implied by {_fmt_odds(odds)} (no-vig). "
                            f"Model fair ~{-proj['exp_margin']:+.1f}."),
                    "_team_key": (home_key if side == "home" else away_key) or team,
                }
                key = (rec["event_id"] or name, rec["_team_key"])
                prev = best.get(key)
                if prev is None or (rec["edge"], float(odds)) > (prev["edge"], float(prev["odds"])):
                    best[key] = rec
    return list(best.values())


def mark_correlated(recs, match_team=None):
    """Note when a spread play and a moneyline play back the same team.

    Plays held for review are not shown as plays, so they are ignored.
    """
    def team(r):
        side = r.get("side") or side_of(r["market"], r["pick"])
        return (match_team(side) if match_team else None) or side

    def game(r):
        return r.get("event_id") or r["game"]

    shown = [r for r in recs if not needs_review(r)]
    spreads = {(game(r), team(r)) for r in shown if r.get("market") == "Spread"}
    mls = {(game(r), team(r)) for r in shown if r.get("market") == "Moneyline"}
    for r in recs:
        if not r.get("why"):
            continue
        k = (game(r), team(r))
        if r.get("market") == "Moneyline" and k in spreads:
            r["why"] += " Correlated with the spread play on this team."
        elif r.get("market") == "Spread" and k in mls:
            r["why"] += " Correlated with the moneyline play on this team."
    return recs
