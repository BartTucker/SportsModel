#!/usr/bin/env python3
"""Build surface-adjusted tennis Elo ratings from free public match history.

Sources (all free, public, no API keys or logins):
  1. Aneeshers/tennis-sackmann-archive (GitHub archival mirror of Jeff Sackmann's
     tennis_atp & tennis_wta datasets, which went offline in mid-2026):
     2022-2024 ATP main + qual/Challenger and WTA main + qual/ITF CSVs.
  2. minmaxxxer/atp-wta-matches-with-odds (Hugging Face CC-BY-4.0 dataset
     continuing Sackmann's format, updated weekly): 2025-2026 ATP & WTA CSVs
     plus players.csv for full names.
  3. ESPN public ATP & WTA scoreboards for completed singles matches after the
     latest CSV date so ongoing tournaments flow into ratings daily.

Writes compact ratings to tennis/ratings.json.
"""
import csv
import io
import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tennis_names import is_doubles_name, norm_player

OUT_FILE = Path("tennis/ratings.json")
MIN_MATCHES = 8  # Store players with >= 8 rated matches; update_tennis.py shrinks 8..19 toward market
START_ELO = 1500.0
SURFACES = ("Hard", "Clay", "Grass")

# Switchable recent-form & ESPN lookback constants (tennis-v1)
FORM_K = 6.0                 # Modest recency-decayed form residual (0.0 disables)
FORM_HALF_LIFE_DAYS = 42.0   # ~6-week half-life for recent form
FORM_CAP = 100.0             # Clamp form residual to +/- 100 Elo
ESPN_LOOKBACK_DAYS = 90      # Wide enough to bridge lags in weekly CSV updates

ARCHIVE_BASE = "https://raw.githubusercontent.com/Aneeshers/tennis-sackmann-archive/main"
HF_BASE = "https://huggingface.co/datasets/minmaxxxer/atp-wta-matches-with-odds/raw/main"

ARCHIVE_FILES = [
    ("atp", "main", f"{ARCHIVE_BASE}/atp/atp_matches_2022.csv"),
    ("atp", "main", f"{ARCHIVE_BASE}/atp/atp_matches_2023.csv"),
    ("atp", "main", f"{ARCHIVE_BASE}/atp/atp_matches_2024.csv"),
    ("atp", "chall", f"{ARCHIVE_BASE}/atp/atp_matches_qual_chall_2022.csv"),
    ("atp", "chall", f"{ARCHIVE_BASE}/atp/atp_matches_qual_chall_2023.csv"),
    ("atp", "chall", f"{ARCHIVE_BASE}/atp/atp_matches_qual_chall_2024.csv"),
    ("wta", "main", f"{ARCHIVE_BASE}/wta/wta_matches_2022.csv"),
    ("wta", "main", f"{ARCHIVE_BASE}/wta/wta_matches_2023.csv"),
    ("wta", "main", f"{ARCHIVE_BASE}/wta/wta_matches_2024.csv"),
    ("wta", "chall", f"{ARCHIVE_BASE}/wta/wta_matches_qual_itf_2022.csv"),
    ("wta", "chall", f"{ARCHIVE_BASE}/wta/wta_matches_qual_itf_2023.csv"),
    ("wta", "chall", f"{ARCHIVE_BASE}/wta/wta_matches_qual_itf_2024.csv"),
]

HF_PLAYERS_URL = f"{HF_BASE}/players.csv"
HF_FILES = [
    ("atp", "main", f"{HF_BASE}/atp_matches_2025.csv"),
    ("atp", "main", f"{HF_BASE}/atp_matches_2026.csv"),
    ("wta", "main", f"{HF_BASE}/wta_matches_2025.csv"),
    ("wta", "main", f"{HF_BASE}/wta_matches_2026.csv"),
]

_INCOMPLETE_RE = re.compile(r"\b(?:w/o|wo|ret|def|abd|walkover|retired|default|forfeit|withdrew)\b", re.I)

# Known tournament keywords -> surface (for ESPN recent results which lack a surface field)
TOURNEY_SURFACE = (
    ("roland garros", "Clay"), ("french open", "Clay"), ("monte carlo", "Clay"),
    ("monte-carlo", "Clay"), ("madrid", "Clay"), ("rome", "Clay"), ("internazionali", "Clay"),
    ("barcelona", "Clay"), ("rio open", "Clay"), ("buenos aires", "Clay"),
    ("marrakech", "Clay"), ("munich", "Clay"), ("geneva", "Clay"), ("lyon", "Clay"),
    ("hamburg", "Clay"), ("bastad", "Clay"), ("gstaad", "Clay"), ("kitzbuhel", "Clay"),
    ("umag", "Clay"), ("charleston", "Clay"), ("stuttgart", "Clay"), ("strasbourg", "Clay"),
    ("rabat", "Clay"), ("bogota", "Clay"), ("bucharest", "Clay"), ("estoril", "Clay"),
    ("wimbledon", "Grass"), ("queen's", "Grass"), ("queens", "Grass"), ("halle", "Grass"),
    ("eastbourne", "Grass"), ("mallorca", "Grass"), ("hertogenbosch", "Grass"),
    ("bad homburg", "Grass"), ("nottingham", "Grass"), ("birmingham", "Grass"), ("berlin", "Grass"),
    ("australian open", "Hard"), ("us open", "Hard"), ("indian wells", "Hard"),
    ("miami", "Hard"), ("cincinnati", "Hard"), ("canada", "Hard"), ("montreal", "Hard"),
    ("toronto", "Hard"), ("shanghai", "Hard"), ("paris", "Hard"), ("brisbane", "Hard"),
    ("auckland", "Hard"), ("asb classic", "Hard"), ("hong kong", "Hard"),
    ("united cup", "Hard"), ("adelaide", "Hard"), ("hobart", "Hard"), ("canberra", "Hard"),
    ("doha", "Hard"), ("dubai", "Hard"), ("rotterdam", "Hard"), ("acapulco", "Hard"),
    ("dallas", "Hard"), ("delray", "Hard"), ("marseille", "Hard"), ("montpellier", "Hard"),
    ("beijing", "Hard"), ("tokyo", "Hard"), ("wuhan", "Hard"), ("vienna", "Hard"),
    ("basel", "Hard"), ("stockholm", "Hard"), ("antwerp", "Hard"), ("metz", "Hard"),
    ("next gen", "Hard"), ("atp finals", "Hard"), ("wta finals", "Hard"), ("limoges", "Hard"),
)


def fetch_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (SportsModel)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def normalize_surface(raw: str):
    s = str(raw or "").strip().lower()
    if s in ("hard", "carpet"):
        return "Hard"
    if s == "clay":
        return "Clay"
    if s == "grass":
        return "Grass"
    return None


def infer_surface(tourney_name: str, date_str: str = ""):
    n = str(tourney_name or "").lower()
    for kw, surf in TOURNEY_SURFACE:
        if kw in n:
            return surf
    # Seasonal fallback for unlisted tour events
    if len(date_str) >= 6:
        try:
            m = int(date_str[4:6])
            if m in (4, 5):
                return "Clay"
            if m == 6:
                return "Grass"
            return "Hard"
        except ValueError:
            pass
    return None


def k_factor(matches_played: int, level_mult: float = 1.0) -> float:
    return (250.0 / ((matches_played + 5.0) ** 0.4)) * level_mult


def parse_date_key(raw: str) -> str:
    s = re.sub(r"[^0-9]", "", str(raw or ""))
    return s[:8] if len(s) >= 8 else ""


def _date_to_ord(d: str):
    if len(d) != 8:
        return None
    try:
        return datetime.strptime(d, "%Y%m%d").toordinal()
    except ValueError:
        return None


def load_hf_players() -> dict:
    """Return {player_id: full_name} from minmaxxxer players.csv."""
    text = fetch_text(HF_PLAYERS_URL)
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        pid = (row.get("player_id") or "").strip()
        full = (row.get("full_name") or "").strip()
        if pid and full:
            out[pid] = full
    print(f"Loaded {len(out)} full player names from HF players.csv")
    return out


def parse_sackmann_rows(text: str, tour: str, tier: str, id_to_name: dict = None):
    matches = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        score = row.get("score") or ""
        if _INCOMPLETE_RE.search(score):
            continue
        if id_to_name is not None:
            wid = (row.get("winner_id") or "").strip()
            lid = (row.get("loser_id") or "").strip()
            wname = id_to_name.get(wid) or (row.get("winner_name") or "").strip()
            lname = id_to_name.get(lid) or (row.get("loser_name") or "").strip()
        else:
            wname = (row.get("winner_name") or "").strip()
            lname = (row.get("loser_name") or "").strip()
        if not wname or not lname or is_doubles_name(wname) or is_doubles_name(lname):
            continue
        wk = norm_player(wname)
        lk = norm_player(lname)
        if not wk or not lk or wk == lk:
            continue
        d = parse_date_key(row.get("tourney_date") or row.get("start_time_utc") or "")
        if not d:
            continue
        surf = normalize_surface(row.get("surface"))
        tlevel = (row.get("tourney_level") or "").strip().upper()
        if tier == "chall":
            mult = 0.8
        elif tlevel == "G":
            mult = 1.1
        else:
            mult = 1.0
        try:
            mnum = int(row.get("match_num") or 0)
        except ValueError:
            mnum = 0
        tid = (row.get("tourney_id") or "").strip()
        matches.append((d, tid, mnum, tour, wk, wname, lk, lname, surf, mult))
    return matches


def fetch_espn_recent(tour: str, since_date: str, since_by_tour: dict = None):
    """Fetch completed non-retired singles matches from ESPN after since_date (YYYYMMDD).

    Also routes cross-listed singles (e.g. United Cup men's/women's matches appearing
    on the opposite tour's scoreboard) to the right tour; compute_elo deduplicates.
    """
    if not since_date:
        return []
    try:
        start_dt = datetime.strptime(since_date, "%Y%m%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
    except ValueError:
        return []
    # Include +1 UTC day so completed Australia/NZ matches are captured immediately.
    end_limit = datetime.now(timezone.utc) + timedelta(days=1)
    if start_dt > end_limit:
        return []
    earliest = datetime.now(timezone.utc) - timedelta(days=ESPN_LOOKBACK_DAYS)
    if start_dt < earliest:
        start_dt = earliest

    slug_to_tour = {"mens-singles": "atp", "womens-singles": "wta"}
    matches = []
    cur = start_dt
    while cur <= end_limit:
        end = min(cur + timedelta(days=6), end_limit)
        drange = f"{cur.strftime('%Y%m%d')}-{end.strftime('%Y%m%d')}"
        url = f"https://site.api.espn.com/apis/site/v2/sports/tennis/{tour}/scoreboard?dates={drange}"
        try:
            data = json.loads(fetch_text(url, timeout=20))
        except Exception as e:
            print(f"Warning: ESPN {tour} {drange} fetch failed: {e}")
            cur = end + timedelta(days=1)
            continue
        for ev in data.get("events") or []:
            tname = ev.get("name") or ""
            for grp in ev.get("groupings") or []:
                gslug = ((grp.get("grouping") or {}).get("slug") or "").lower()
                match_tour = slug_to_tour.get(gslug)
                if not match_tour:
                    continue
                min_date = (since_by_tour or {}).get(match_tour, since_date)
                for comp in grp.get("competitions") or []:
                    st = (comp.get("status") or {}).get("type") or {}
                    if not (st.get("name") == "STATUS_FINAL" or st.get("completed") is True):
                        continue
                    status_blob = " ".join(str(st.get(k) or "") for k in ("name", "description", "detail", "shortDetail"))
                    notes_blob = " ".join(str(n.get("text") or "") for n in (comp.get("notes") or []) if isinstance(n, dict))
                    if _INCOMPLETE_RE.search(status_blob + " " + notes_blob):
                        continue
                    comps = comp.get("competitors") or []
                    if len(comps) != 2:
                        continue
                    winners = [c for c in comps if c.get("winner") is True]
                    losers = [c for c in comps if c.get("winner") is False]
                    if len(winners) != 1 or len(losers) != 1:
                        continue
                    wname = ((winners[0].get("athlete") or {}).get("displayName") or "").strip()
                    lname = ((losers[0].get("athlete") or {}).get("displayName") or "").strip()
                    if not wname or not lname or is_doubles_name(wname) or is_doubles_name(lname):
                        continue
                    wk, lk = norm_player(wname), norm_player(lname)
                    if not wk or not lk or wk == lk:
                        continue
                    d = parse_date_key(comp.get("date") or ev.get("date") or "")
                    if not d or (min_date and d <= min_date):
                        continue
                    surf = infer_surface(tname, d)
                    matches.append((d, str(ev.get("id") or "espn"), int(comp.get("id") or 0) if str(comp.get("id") or "").isdigit() else 0, match_tour, wk, wname, lk, lname, surf, 1.0))
        cur = end + timedelta(days=1)
    return matches


def compute_elo(matches):
    """Run chronological surface-adjusted Elo + recency-decayed form separately for ATP and WTA."""
    matches.sort(key=lambda m: (m[0], m[1], m[2]))
    pools = {"atp": {}, "wta": {}}
    seen_recent = set()
    ord_cache = {}

    def get_ord(d):
        v = ord_cache.get(d)
        if v is None:
            v = _date_to_ord(d)
            ord_cache[d] = v
        return v

    def get_player(pool, key, display_name):
        p = pool.get(key)
        if p is None:
            p = {
                "name": display_name,
                "elo": START_ELO,
                "matches": 0,
                "form": 0.0,
                "last_date": "",
                "last_ord": None,
                "surfaces": {s: {"elo": START_ELO, "matches": 0} for s in SURFACES},
            }
            pool[key] = p
        elif len(display_name) > len(p["name"]) and "." not in display_name:
            p["name"] = display_name
        return p

    applied = 0
    latest_date = ""
    for d, tid, mnum, tour, wk, wname, lk, lname, surf, mult in matches:
        dedup_key = (tour, d, wk, lk)
        if dedup_key in seen_recent:
            continue
        seen_recent.add(dedup_key)

        pool = pools[tour]
        pw = get_player(pool, wk, wname)
        pl = get_player(pool, lk, lname)
        cur_ord = get_ord(d)

        # Decay existing recent-form residual to match date before updating
        if FORM_K > 0.0 and cur_ord is not None:
            for p in (pw, pl):
                if p["last_ord"] is not None:
                    gap = max(0, cur_ord - p["last_ord"])
                    if gap > 0:
                        p["form"] *= 0.5 ** (gap / FORM_HALF_LIFE_DAYS)

        # Overall Elo update
        ew = 1.0 / (1.0 + 10.0 ** ((pl["elo"] - pw["elo"]) / 400.0))
        kw = k_factor(pw["matches"], mult)
        kl = k_factor(pl["matches"], mult)
        pw["elo"] += kw * (1.0 - ew)
        pl["elo"] -= kl * (1.0 - ew)
        if FORM_K > 0.0:
            pw["form"] = max(-FORM_CAP, min(FORM_CAP, pw["form"] + FORM_K * (1.0 - ew)))
            pl["form"] = max(-FORM_CAP, min(FORM_CAP, pl["form"] - FORM_K * (1.0 - ew)))
        pw["matches"] += 1
        pl["matches"] += 1
        if d > pw["last_date"]:
            pw["last_date"] = d
            pw["last_ord"] = cur_ord
        if d > pl["last_date"]:
            pl["last_date"] = d
            pl["last_ord"] = cur_ord

        # Surface Elo update
        if surf in SURFACES:
            sw = pw["surfaces"][surf]
            sl = pl["surfaces"][surf]
            esw = 1.0 / (1.0 + 10.0 ** ((sl["elo"] - sw["elo"]) / 400.0))
            ksw = k_factor(sw["matches"], mult)
            ksl = k_factor(sl["matches"], mult)
            sw["elo"] += ksw * (1.0 - esw)
            sl["elo"] -= ksl * (1.0 - esw)
            sw["matches"] += 1
            sl["matches"] += 1

        applied += 1
        if d > latest_date:
            latest_date = d

    return pools, applied, latest_date


def main():
    all_matches = []
    source_summary = []

    # 1. Historical 2022-2024 from Aneeshers/tennis-sackmann-archive
    for tour, tier, url in ARCHIVE_FILES:
        text = fetch_text(url)
        rows = parse_sackmann_rows(text, tour, tier)
        all_matches.extend(rows)
        print(f"Loaded {len(rows):5d} matches from {url.split('/')[-1]}")
    source_summary.append("Aneeshers/tennis-sackmann-archive (2022-2024 ATP/WTA main + qual/Challenger/ITF)")

    # 2. 2025-2026 from minmaxxxer/atp-wta-matches-with-odds (Sackmann format)
    hf_players = load_hf_players()
    latest_csv_by_tour = {"atp": "", "wta": ""}
    for tour, tier, url in HF_FILES:
        text = fetch_text(url)
        rows = parse_sackmann_rows(text, tour, tier, id_to_name=hf_players)
        all_matches.extend(rows)
        if rows:
            mx = max(r[0] for r in rows)
            if mx > latest_csv_by_tour[tour]:
                latest_csv_by_tour[tour] = mx
        print(f"Loaded {len(rows):5d} matches from {url.split('/')[-1]}")
    source_summary.append("minmaxxxer/atp-wta-matches-with-odds (2025-2026 ATP/WTA singles, updated weekly)")

    # 3. Supplement with recent ESPN completed singles matches
    espn_total = 0
    for tour in ("atp", "wta"):
        recent = fetch_espn_recent(tour, latest_csv_by_tour[tour], since_by_tour=latest_csv_by_tour)
        all_matches.extend(recent)
        espn_total += len(recent)
        print(f"Loaded {len(recent):5d} recent ESPN {tour.upper()} scoreboard matches after {latest_csv_by_tour[tour]}")
    source_summary.append(f"ESPN public ATP/WTA scoreboards ({espn_total} recent matches)")

    pools, applied, latest_date = compute_elo(all_matches)

    # Filter to MIN_MATCHES and round cleanly for compact JSON
    out_players = {"atp": {}, "wta": {}}
    for tour in ("atp", "wta"):
        for key, p in sorted(pools[tour].items()):
            if p["matches"] < MIN_MATCHES:
                continue
            surfs = {}
            for s in SURFACES:
                if p["surfaces"][s]["matches"] > 0:
                    surfs[s] = {
                        "elo": round(p["surfaces"][s]["elo"], 1),
                        "matches": p["surfaces"][s]["matches"],
                    }
            ld = p["last_date"]
            rec = {
                "name": p["name"],
                "elo": round(p["elo"], 1),
                "matches": p["matches"],
                "form": round(p["form"], 1),
                "last_match": f"{ld[:4]}-{ld[4:6]}-{ld[6:8]}" if len(ld) == 8 else ld,
                "surfaces": surfs,
            }
            out_players[tour][key] = rec

    payload = {
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest_match_date": f"{latest_date[:4]}-{latest_date[4:6]}-{latest_date[6:8]}" if len(latest_date) == 8 else latest_date,
        "latest_csv_dates": {
            t: (f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d)
            for t, d in latest_csv_by_tour.items()
        },
        "min_matches": MIN_MATCHES,
        "form_k": FORM_K,
        "form_half_life_days": FORM_HALF_LIFE_DAYS,
        "total_matches_processed": applied,
        "sources": source_summary,
        "players": out_players,
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_FILE}: ATP={len(out_players['atp'])} players, WTA={len(out_players['wta'])} players, latest={payload['latest_match_date']}")

    for tour in ("atp", "wta"):
        top = sorted(out_players[tour].values(), key=lambda x: -x["elo"])[:10]
        print(f"\nTop 10 {tour.upper()} by overall Elo:")
        for i, p in enumerate(top, 1):
            h = p["surfaces"].get("Hard", {}).get("elo", "-")
            c = p["surfaces"].get("Clay", {}).get("elo", "-")
            g = p["surfaces"].get("Grass", {}).get("elo", "-")
            print(f"  {i:2d}. {p['name']:24s} Elo={p['elo']:6.1f} (n={p['matches']:3d}, form={p['form']:+5.1f}, last={p['last_match']}) | Hard={h} Clay={c} Grass={g}")


if __name__ == "__main__":
    main()
