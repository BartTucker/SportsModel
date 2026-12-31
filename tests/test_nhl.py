import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import build_nhl_ratings as nhl_ratings
import close_lines
import grade_results
import picks_log
import update_nhl

ROOT = Path(__file__).resolve().parents[1]


class NHLRatingsTests(unittest.TestCase):
    def test_ratings_file_calibration_and_completeness(self):
        path = ROOT / "nhl" / "ratings.json"
        self.assertTrue(path.exists(), "nhl/ratings.json must exist")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["teams"]), 32)
        self.assertGreaterEqual(data["games"], 100)
        self.assertGreater(data["home_edge"], 0.05)
        self.assertLess(data["home_edge"], 0.35)
        cal = data.get("calibration") or {}
        if cal.get("ml_games", 0) >= 6:
            self.assertIsNotNone(cal.get("ml_slope"))
            self.assertGreaterEqual(cal["ml_slope"], nhl_ratings.MIN_SLOPE)
            self.assertLessEqual(cal["ml_slope"], nhl_ratings.MAX_SLOPE)

    def test_price_nhl_game_probabilities_and_push_handling(self):
        p = nhl_ratings.price_nhl_game(3.1, 2.9, ot_home_prob=0.53)
        self.assertAlmostEqual(p["p_home_ml"] + p["p_away_ml"], 1.0, places=6)
        self.assertAlmostEqual(p["p_reg_home"] + p["p_reg_away"] + p["p_reg_tie"], 1.0, places=6)
        self.assertAlmostEqual(p["p_home_m15"] + p["p_away_p15"], 1.0, places=6)
        self.assertAlmostEqual(p["p_away_m15"] + p["p_home_p15"], 1.0, places=6)
        self.assertAlmostEqual(sum(p["total_dist"].values()), 1.0, places=6)
        # Expected final total exceeds regulation goals because OT/SO ties add 1 goal.
        self.assertGreater(p["exp_total"], 6.0)
        # Whole-number total 6.0 has positive push probability; conditional probs sum to 1.
        p_ov, p_un, p_push = nhl_ratings.total_probs(p["total_dist"], 6.0)
        self.assertGreater(p_push, 0.05)
        self.assertAlmostEqual(p_ov + p_un, 1.0, places=6)


class NHLTeamMatchingAndRecsTests(unittest.TestCase):
    def test_match_team_handles_dk_fanduel_and_espn_names(self):
        cases = {
            "CBJ Blue Jackets": "Columbus Blue Jackets",
            "WAS Capitals": "Washington Capitals",
            "Columbus Blue Jackets": "Columbus Blue Jackets",
            "Montréal Canadiens": "Montreal Canadiens",
            "St Louis Blues": "St. Louis Blues",
            "Utah Hockey Club": "Utah Mammoth",
            "UTA Mammoth": "Utah Mammoth",
            "LAK Kings": "Los Angeles Kings",
            "SJS Sharks": "San Jose Sharks",
            "NJD Devils": "New Jersey Devils",
            "TBL Lightning": "Tampa Bay Lightning",
            "NYR Rangers": "New York Rangers",
            "NYI Islanders": "New York Islanders",
            "VGK Golden Knights": "Vegas Golden Knights",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(update_nhl.match_team(raw), expected)

    def test_build_recs_prices_all_three_markets_and_ignores_3way(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ratings = {
            "league_avg_goals": 3.0,
            "home_edge": 0.15,
            "ot_home_prob": 0.52,
            "en_score": 0.18,
            "en_tie": 0.20,
            "teams": {
                "Carolina Hurricanes": {"gf": 3.8, "ga": 2.4, "gp": 40},
                "Chicago Blackhawks": {"gf": 2.5, "ga": 3.6, "gp": 40},
            },
        }
        rows = [
            # 3-way moneyline must be ignored
            {"id": "3w", "event_id": "e1", "event_start_time": future, "sportsbook": "fanduel",
             "home_team": "Carolina Hurricanes", "away_team": "Chicago Blackhawks",
             "market_type": "moneyline_3-way", "selection_type": "home", "selection": "Carolina Hurricanes",
             "line": None, "odds_american": 100, "is_main_line": True, "is_live": False},
            # 2-way ML priced artificially close to 50/50 so Carolina has a big edge
            {"id": "ml_h", "event_id": "e1", "event_start_time": future, "sportsbook": "draftkings",
             "home_team": "CAR Hurricanes", "away_team": "CHI Blackhawks",
             "market_type": "moneyline", "selection_type": "home", "selection": "CAR Hurricanes",
             "line": None, "odds_american": -120, "is_main_line": True, "is_live": False},
            {"id": "ml_a", "event_id": "e1", "event_start_time": future, "sportsbook": "draftkings",
             "home_team": "CAR Hurricanes", "away_team": "CHI Blackhawks",
             "market_type": "moneyline", "selection_type": "away", "selection": "CHI Blackhawks",
             "line": None, "odds_american": 100, "is_main_line": True, "is_live": False},
            # Puck line +/-1.5
            {"id": "pl_h", "event_id": "e1", "event_start_time": future, "sportsbook": "fanduel",
             "home_team": "Carolina Hurricanes", "away_team": "Chicago Blackhawks",
             "market_type": "puck_line", "selection_type": "home", "selection": "Carolina Hurricanes",
             "line": -1.5, "odds_american": 130, "is_main_line": True, "is_live": False},
            {"id": "pl_a", "event_id": "e1", "event_start_time": future, "sportsbook": "fanduel",
             "home_team": "Carolina Hurricanes", "away_team": "Chicago Blackhawks",
             "market_type": "puck_line", "selection_type": "away", "selection": "Chicago Blackhawks",
             "line": 1.5, "odds_american": -155, "is_main_line": True, "is_live": False},
            # Total 6.5 priced heavily toward Under so Over has edge (or vice versa)
            {"id": "tot_o", "event_id": "e1", "event_start_time": future, "sportsbook": "fanduel",
             "home_team": "Carolina Hurricanes", "away_team": "Chicago Blackhawks",
             "market_type": "total_goals", "selection_type": "over", "selection": "Over",
             "line": 5.5, "odds_american": 130, "is_main_line": True, "is_live": False},
            {"id": "tot_u", "event_id": "e1", "event_start_time": future, "sportsbook": "fanduel",
             "home_team": "Carolina Hurricanes", "away_team": "Chicago Blackhawks",
             "market_type": "total_goals", "selection_type": "under", "selection": "Under",
             "line": 5.5, "odds_american": -155, "is_main_line": True, "is_live": False},
        ]
        recs = update_nhl.build_recs(rows, ratings=ratings, injuries={"Chicago Blackhawks": ["A. Player (C)"]})
        markets = {r["market"] for r in recs}
        self.assertEqual(markets, {"Moneyline", "Spread", "Total"})
        for r in recs:
            self.assertEqual(r["game"], "Chicago Blackhawks @ Carolina Hurricanes")
            self.assertIn("Tentative — waiting on starting goalies", r["why"])
            self.assertIn("Blackhawks Out: A. Player (C)", r["why"])
        # NHL review guardrail is 15 pp for all 3 markets (not 10 for Spread)
        self.assertFalse(picks_log.needs_review({"league": "nhl", "market": "Spread", "edge": 12.0}))
        self.assertTrue(picks_log.needs_review({"league": "nhl", "market": "Spread", "edge": 16.0}))
        self.assertEqual(picks_log.grade_for("Spread", "nhl", 4.0), "C-")
        self.assertEqual(picks_log.grade_for("Spread", "nhl", 12.0), "B+")
        self.assertEqual(picks_log.grade_for("Spread", "nhl", 16.0), "review")


class NHLClosingAndGradingTests(unittest.TestCase):
    def test_close_lines_matches_puck_line_and_total_goals(self):
        rows = [
            {"away_team": "Washington Capitals", "home_team": "Columbus Blue Jackets",
             "market_type": "puck_line", "selection_type": "home", "selection": "Columbus Blue Jackets",
             "line": 1.5, "odds_american": -250, "sportsbook": "fanduel", "is_main_line": True, "is_live": False},
            {"away_team": "Washington Capitals", "home_team": "Columbus Blue Jackets",
             "market_type": "total_goals", "selection_type": "over", "selection": "Over",
             "line": 6.5, "odds_american": -115, "sportsbook": "fanduel", "is_main_line": True, "is_live": False},
        ]
        pl_pick = {"league": "nhl", "game": "Washington Capitals @ Columbus Blue Jackets",
                   "market": "Spread", "pick": "Columbus Blue Jackets +1.5", "book": "fanduel"}
        tot_pick = {"league": "nhl", "game": "Washington Capitals @ Columbus Blue Jackets",
                    "market": "Total", "pick": "Over 6.5", "book": "fanduel"}
        self.assertIsNotNone(close_lines._find_price(rows, pl_pick))
        self.assertIsNotNone(close_lines._find_price(rows, tot_pick))

    def test_grade_results_nhl_ot_ml_puck_line_and_whole_total_push(self):
        matcher = grade_results.load_matcher("nhl")
        # Final/SO 4-3 home win (away lost in SO by 1 -> +1.5 covers, -1.5 loses, total 7 > 6.5)
        sides = {
            "home": {"score": "4", "team": {"displayName": "Florida Panthers", "name": "Panthers", "location": "Florida"}},
            "away": {"score": "3", "team": {"displayName": "Buffalo Sabres", "name": "Sabres", "location": "Buffalo"}},
        }
        game = "Buffalo Sabres @ Florida Panthers"
        _, _, res_ml = grade_results.grade_row(
            {"game": game, "market": "Moneyline", "pick": "Florida Panthers ML", "line": "-140"}, sides, "nhl", matcher
        )
        self.assertEqual(matcher("CBJ Blue Jackets"), "Columbus Blue Jackets")
        self.assertEqual(matcher("Montréal Canadiens"), "Montreal Canadiens")
        self.assertEqual(res_ml, "win")
        _, _, res_pl_fav = grade_results.grade_row(
            {"game": game, "market": "Spread", "pick": "Florida Panthers -1.5", "line": "-1.5"}, sides, "nhl", matcher
        )
        self.assertEqual(res_pl_fav, "loss")
        _, _, res_pl_dog = grade_results.grade_row(
            {"game": game, "market": "Spread", "pick": "Buffalo Sabres +1.5", "line": "1.5"}, sides, "nhl", matcher
        )
        self.assertEqual(res_pl_dog, "win")
        # Whole-number total 6.0 pushes on a 4-2 final
        sides_6 = {
            "home": {"score": "4", "team": {"displayName": "Florida Panthers", "name": "Panthers", "location": "Florida"}},
            "away": {"score": "2", "team": {"displayName": "Buffalo Sabres", "name": "Sabres", "location": "Buffalo"}},
        }
        _, _, res_push = grade_results.grade_row(
            {"game": game, "market": "Total", "pick": "Over 6", "line": "6"}, sides_6, "nhl", matcher
        )
        self.assertEqual(res_push, "push")


if __name__ == "__main__":
    unittest.main()
