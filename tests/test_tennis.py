import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import grade_results as g
import picks_log
import update_tennis as ut
from tennis_names import PlayerMatcher, norm_player


class TennisNameTests(unittest.TestCase):
    def test_normalization_and_strict_initials(self):
        players = {
            "carlos alcaraz": {"name": "Carlos Alcaraz", "elo": 2360.0, "matches": 200},
            "alex de minaur": {"name": "Alex De Minaur", "elo": 2040.0, "matches": 200},
            "sebastian baez": {"name": "Sebastian Baez", "elo": 1800.0, "matches": 150},
            "jannik sinner": {"name": "Jannik Sinner", "elo": 2440.0, "matches": 200},
            # Ambiguous surname + same first initial
            "john smith": {"name": "John Smith", "elo": 1700.0, "matches": 50},
            "james smith": {"name": "James Smith", "elo": 1680.0, "matches": 50},
        }
        m = PlayerMatcher(players)
        self.assertEqual(m.match("Carlos Alcaraz"), "carlos alcaraz")
        self.assertEqual(m.match("Alcaraz, Carlos"), "carlos alcaraz")
        self.assertEqual(m.match("Alcaraz C."), "carlos alcaraz")
        self.assertEqual(m.match("C. Alcaraz"), "carlos alcaraz")
        self.assertEqual(m.match("Sebastián Báez"), "sebastian baez")
        self.assertEqual(m.match("De Minaur, Alex"), "alex de minaur")
        self.assertEqual(m.match("A. De Minaur"), "alex de minaur")
        # Ambiguous initial MUST return None
        self.assertIsNone(m.match("J. Smith"))
        self.assertIsNone(m.match("Smith J."))
        # Doubles MUST return None
        self.assertIsNone(m.match("Carlos Alcaraz / Rafael Nadal"))


class TennisModelTests(unittest.TestCase):
    def test_real_ratings_and_mocked_odds(self):
        meta, players, matchers = ut.load_ratings()
        self.assertGreater(len(players["atp"]), 500)
        self.assertGreater(len(players["wta"]), 1000)
        self.assertIn("jannik sinner", players["atp"])
        self.assertIn("carlos alcaraz", players["atp"])
        self.assertIn("iga swiatek", players["wta"])

        start = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        mock_rows = [
            # ATP match with a real edge: Sinner priced near even (-115 / -105) vs Tommy Paul
            {
                "id": "t1", "event_id": "ten_1", "league": "atp_brisbane",
                "event_start_time": start, "away_team": "Jannik Sinner", "home_team": "Tommy Paul",
                "market_type": "moneyline", "is_main_line": True, "is_live": False,
                "sportsbook": "draftkings", "selection": "Jannik Sinner", "selection_type": "away",
                "odds_american": -115, "deep_link": "https://dk.example/t1",
            },
            {
                "id": "t2", "event_id": "ten_1", "league": "atp_brisbane",
                "event_start_time": start, "away_team": "Jannik Sinner", "home_team": "Tommy Paul",
                "market_type": "moneyline", "is_main_line": True, "is_live": False,
                "sportsbook": "draftkings", "selection": "Tommy Paul", "selection_type": "home",
                "odds_american": -105, "deep_link": "https://dk.example/t2",
            },
            # Unmatched UTR match -> must be skipped
            {
                "id": "u1", "event_id": "utr_1", "league": "utr_pro_series",
                "event_start_time": start, "away_team": "Eita Suzuki", "home_team": "Seiya Nakanishi",
                "market_type": "moneyline", "is_main_line": True, "is_live": False,
                "sportsbook": "fanduel", "selection": "Eita Suzuki", "selection_type": "away",
                "odds_american": 120,
            },
            {
                "id": "u2", "event_id": "utr_1", "league": "utr_pro_series",
                "event_start_time": start, "away_team": "Eita Suzuki", "home_team": "Seiya Nakanishi",
                "market_type": "moneyline", "is_main_line": True, "is_live": False,
                "sportsbook": "fanduel", "selection": "Seiya Nakanishi", "selection_type": "home",
                "odds_american": -150,
            },
            # Doubles match -> must be skipped
            {
                "id": "d1", "event_id": "dbl_1", "league": "atp_brisbane",
                "event_start_time": start, "away_team": "Jannik Sinner / Carlos Alcaraz",
                "home_team": "Tommy Paul / Taylor Fritz",
                "market_type": "moneyline", "is_main_line": True, "is_live": False,
                "sportsbook": "draftkings", "selection": "Jannik Sinner / Carlos Alcaraz",
                "selection_type": "away", "odds_american": -110,
            },
        ]
        recs = ut.build_recs(mock_rows, (meta, players, matchers))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["pick"], "Jannik Sinner ML")
        self.assertGreater(recs[0]["edge"], 15.0)  # Sinner huge favorite -> held for review
        green, review = picks_log.split_review(recs)
        self.assertEqual(len(green), 0)
        self.assertEqual(len(review), 1)
        self.assertEqual(picks_log.grade_for("Moneyline", "tennis", 8.5), "B-")
        self.assertEqual(picks_log.grade_for("Moneyline", "tennis", 16.0), "review")

        # Verify board HTML renders cleanly with Experimental label and Final section
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                ut.write_html(green, review, ratings_meta=meta)
                html = Path("tennis/board.html").read_text(encoding="utf-8")
                self.assertIn("Experimental – new model, untested", html)
                self.assertIn('id="finalPicks" data-league="tennis"', html)
                self.assertIn("board-finals.js", html)
                self.assertIn("REVIEW · Jannik Sinner ML", html)
            finally:
                os.chdir(old_cwd)


class TennisGradingTests(unittest.TestCase):
    def _espn_tennis_event(self, p1, p2, winner_idx=0, sets=((6, 4), (6, 3)), status_name="STATUS_FINAL", status_detail="Final", notes=None):
        c1 = {
            "homeAway": "away",
            "winner": winner_idx == 0,
            "athlete": {"displayName": p1},
            "linescores": [{"value": a} for a, _ in sets],
        }
        c2 = {
            "homeAway": "home",
            "winner": winner_idx == 1,
            "athlete": {"displayName": p2},
            "linescores": [{"value": b} for _, b in sets],
        }
        return [{
            "id": "ev-970",
            "date": "2026-12-29T05:00Z",
            "name": "Brisbane International",
            "groupings": [{
                "grouping": {"slug": "mens-singles"},
                "competitions": [{
                    "id": "comp-1",
                    "date": "2026-12-29T16:00Z",
                    "status": {"type": {"name": status_name, "completed": status_name == "STATUS_FINAL", "detail": status_detail}},
                    "notes": notes or [],
                    "competitors": [c1, c2],
                }],
            }],
        }]

    def test_grade_completed_tennis_win_and_loss(self):
        events = self._espn_tennis_event("Carlos Alcaraz", "Taylor Fritz", winner_idx=0, sets=((6, 4), (3, 6), (6, 2)))
        rows = [
            {
                "league": "tennis", "game": "Carlos Alcaraz @ Taylor Fritz", "market": "Moneyline",
                "pick": "Carlos Alcaraz ML", "line": "-150", "odds": "-150",
                "event_start_time": "2026-12-29T16:00:00Z", "home_score": "", "away_score": "", "result": "",
            },
            {
                "league": "tennis", "game": "Carlos Alcaraz @ Taylor Fritz", "market": "Moneyline",
                "pick": "Taylor Fritz ML", "line": "+130", "odds": "+130",
                "event_start_time": "2026-12-29T16:00:00Z", "home_score": "", "away_score": "", "result": "",
            },
        ]
        now = datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)
        boards = g.Scoreboards(fetch=lambda lg, day, grp="default": events if lg == "tennis_atp" else [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            graded = g.grade_rows(rows, now=now, boards=boards)
        self.assertEqual(graded, 2)
        self.assertEqual(rows[0]["result"], "win")
        self.assertEqual(rows[0]["away_score"], "2")
        self.assertEqual(rows[0]["home_score"], "1")
        self.assertEqual(rows[1]["result"], "loss")

    def test_grade_retired_and_walkover_void(self):
        events = self._espn_tennis_event(
            "Jannik Sinner", "Ben Shelton", winner_idx=0, sets=((6, 4), (2, 1)),
            status_name="STATUS_FINAL", status_detail="Final - Retired",
        )
        rows = [{
            "league": "tennis", "game": "Jannik Sinner @ Ben Shelton", "market": "Moneyline",
            "pick": "Jannik Sinner ML", "line": "-180", "odds": "-180",
            "event_start_time": "2026-12-29T16:00:00Z", "home_score": "", "away_score": "", "result": "",
        }]
        now = datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)
        boards = g.Scoreboards(fetch=lambda lg, day, grp="default": events if lg == "tennis_atp" else [])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            graded = g.grade_rows(rows, now=now, boards=boards)
        self.assertEqual(graded, 1)
        self.assertEqual(rows[0]["result"], "void")
        self.assertEqual(rows[0]["away_score"], "")
        self.assertEqual(rows[0]["home_score"], "")


if __name__ == "__main__":
    unittest.main()
