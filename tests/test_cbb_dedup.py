import csv
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import event_filter
import picks_log
import update_cbb as u

ROOT = Path(__file__).resolve().parents[1]


def row(eid, book, away, home, mt, sel, line, odds, st, start):
    return dict(is_main_line=True, away_team=away, home_team=home, market_type=mt, selection=sel,
                line=line, odds_american=odds, sportsbook=book, event_id=eid, event_start_time=start,
                selection_type=st, deep_link="", id=f"{eid}-{book}-{mt}-{sel}")


def future_start(hours):
    # Keep fixture games upcoming within the CBB 48-hour window whenever tests run.
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")


def variant_rows():
    rows = []
    e = "evt-bona"
    s = future_start(6)
    for book, h in (("draftkings", "Saint Bonaventure"), ("fanduel", "St. Bonaventure")):
        rows += [row(e, book, "VCU", h, "point_spread", f"{h} +6.5", 6.5, -113, "home", s),
                 row(e, book, "VCU", h, "point_spread", "VCU -6.5", -6.5, -107, "away", s)]
    e2 = "evt-loyola"
    s2 = future_start(4)
    # Lines are far enough from the recalibrated model (Boston by ~11.6) to clear the spread cutoff.
    for book, h, hs in (("fanduel", "Loyola (MD)", 16.5), ("draftkings", "Loyola Maryland", 15.5)):
        rows += [row(e2, book, "Boston University", h, "point_spread", f"{h} +{hs}", hs, -110, "home", s2),
                 row(e2, book, "Boston University", h, "point_spread", f"Boston University -{hs}", -hs, -110, "away", s2),
                 row(e2, book, "Boston University", h, "total_points", "Over 139.5", 139.5, -110, "over", s2),
                 row(e2, book, "Boston University", h, "total_points", "Under 139.5", 139.5, -110, "under", s2)]
    e3 = "evt-sju"
    s3 = future_start(8)
    for book, h in (("draftkings", "Saint Josephs"), ("fanduel", "Saint Joseph's")):
        rows += [row(e3, book, "Rhode Island", h, "moneyline", "Rhode Island", None, 230, "away", s3),
                 row(e3, book, "Rhode Island", h, "moneyline", h, None, -280, "home", s3),
                 row(e3, book, "Rhode Island", h, "point_spread", "Rhode Island +6.5", 6.5, -110, "away", s3),
                 row(e3, book, "Rhode Island", h, "point_spread", f"{h} -6.5", -6.5, -110, "home", s3)]
    return rows


class CbbVariantDedupTests(unittest.TestCase):
    def setUp(self):
        self.orig = event_filter.filter_scheduled
        event_filter.filter_scheduled = lambda rows, league, *a, **k: rows
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(ROOT)
        self.picks = picks_log.PICKS_FILE
        picks_log.PICKS_FILE = Path(self.tmp) / "picks.csv"

    def tearDown(self):
        event_filter.filter_scheduled = self.orig
        picks_log.PICKS_FILE = self.picks
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_variants_make_one_recommendation_per_game_and_market(self):
        recs = u.build_recs(variant_rows())
        keys = [(r["event_id"], r["market"]) for r in recs]
        self.assertEqual(len(keys), len(set(keys)), keys)
        loyola = [r for r in recs if r["event_id"] == "evt-loyola" and r["market"] == "Spread"]
        self.assertEqual(len(loyola), 1)
        # Best home line across the two spellings is +16.5.
        self.assertEqual(loyola[0]["line"], 16.5)
        self.assertEqual(loyola[0]["game"], "Boston University @ Loyola (MD)")

    def test_logged_variant_blocks_other_spelling(self):
        with picks_log.PICKS_FILE.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=picks_log.HEADERS)
            w.writeheader()
            w.writerow({"pick_id": "x1", "league": "cbb", "model_version": "cbb-v2",
                        "game": "VCU @ St. Bonaventure", "market": "Spread", "pick": "St. Bonaventure +6.5",
                        "event_id": "evt-bona"})
            w.writerow({"pick_id": "x2", "league": "cbb", "model_version": "cbb-v2",
                        "game": "Rhode Island @ Saint Joseph's", "market": "Spread", "pick": "Rhode Island +6.5",
                        "event_id": "evt-sju"})
        recs = [
            {"game": "VCU @ Saint Bonaventure", "market": "Spread", "pick": "Saint Bonaventure +6.5",
             "side": "Saint Bonaventure", "event_id": "evt-bona", "edge": 6.8, "line": 6.5},
            {"game": "Rhode Island @ Saint Josephs", "market": "Moneyline", "pick": "Rhode Island ML",
             "side": "Rhode Island", "event_id": "evt-sju", "edge": 11.2, "line": 230},
        ]
        picks_log.save_picks("cbb", "cbb-v2", recs)
        with picks_log.PICKS_FILE.open(newline="") as f:
            rows = list(csv.DictReader(f))
        # Bonaventure variant is blocked; Rhode Island moneyline is a different market and is logged.
        self.assertEqual([(r["market"], r["game"]) for r in rows[2:]], [("Moneyline", "Rhode Island @ Saint Josephs")])

    def test_canonical_keys(self):
        a = picks_log._keys("cbb", {"game": "Boston University @ Loyola (MD)", "market": "Spread",
                                    "pick": "Loyola (MD) +10.5", "event_id": "e"})
        b = picks_log._keys("cbb", {"game": "Boston University @ Loyola Maryland", "market": "Spread",
                                    "pick": "Loyola Maryland +9.5", "event_id": "e"})
        self.assertTrue(a & b)
        c = picks_log._keys("cbb", {"game": "Boston University @ Loyola Maryland", "market": "Spread",
                                    "pick": "Boston University -9.5", "event_id": "e"})
        self.assertFalse(a & c)

    def test_string_lines_do_not_crash_and_best_line_wins(self):
        rows = variant_rows()
        for r in rows:
            if r["sportsbook"] == "draftkings" and r["line"] is not None:
                r["line"] = str(r["line"])
                r["odds_american"] = str(r["odds_american"])
        recs = u.build_recs(rows)
        keys = [(r["event_id"], r["market"]) for r in recs]
        self.assertEqual(len(keys), len(set(keys)), keys)
        loyola = [r for r in recs if r["event_id"] == "evt-loyola" and r["market"] == "Spread"]
        self.assertEqual(len(loyola), 1)
        self.assertEqual(float(loyola[0]["line"]), 16.5)


if __name__ == "__main__":
    unittest.main()
