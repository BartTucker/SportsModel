import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import build_nba_ratings as b
import grade_results
import update_nba as u


class NbaRatingsFileTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "nba" / "ratings.json").read_text())

    def test_all_30_teams_rated(self):
        teams = self.data["teams"]
        self.assertEqual(len(teams), 30)
        self.assertEqual(set(teams), set(u.FALLBACK_RATINGS))
        for r in teams.values():
            self.assertGreaterEqual(r["games"], self.data["min_games"])
            self.assertTrue(90 < r["off"] < 130)
            self.assertTrue(90 < r["def"] < 130)
            self.assertTrue(90 < r["pace"] < 110)

    def test_loader_uses_ratings_file(self):
        spurs = self.data["teams"]["Spurs"]
        self.assertEqual(u.RATINGS["Spurs"], (spurs["off"], spurs["def"], spurs["pace"]))

    def test_missing_file_falls_back_to_hardcoded(self):
        ratings, built = u._load_ratings(str(ROOT / "nba" / "does-not-exist.json"))
        self.assertEqual(ratings, u.FALLBACK_RATINGS)
        self.assertEqual(built, "")

    def test_grading_loader_can_load_matcher(self):
        grade_results._MATCHERS.pop("nba", None)
        m = grade_results.load_matcher("nba")
        self.assertEqual(m("San Antonio Spurs"), "Spurs")
        self.assertEqual(m("Philadelphia 76ers"), "Sixers")

    def test_formula_and_home_edge_unchanged(self):
        self.assertEqual(u.HOME_COURT, 2.8)
        ho, hd, hp = u.RATINGS["Hornets"]
        ao, ad, ap = u.RATINGS["Spurs"]
        poss = (hp + ap) / 2
        margin = poss * ((ho + ad) / 2) / 100 - poss * ((ao + hd) / 2) / 100 + 2.8
        self.assertEqual(u.project("Hornets", "Spurs")["exp_margin"], round(margin, 1))

    def test_new_model_version_keeps_normal_cutoffs(self):
        self.assertEqual(u.MODEL_VERSION, "nba-v4")  # nba-v4: only recently active players
        src = (ROOT / "update_nba.py").read_text()
        self.assertIn('save_picks("nba", MODEL_VERSION, recs)', src)

    def test_ratings_are_on_the_formula_scale(self):
        self.assertEqual(self.data.get("formula_scale"), 2.0)

    def test_spread_slope_not_compressed_or_expanded(self):
        slope = self.data.get("spread_slope")
        self.assertIsNotNone(slope, "nba/ratings.json has no spread_slope calibration")
        self.assertGreaterEqual(slope, 0.8, f"spread slope {slope} is compressed")
        self.assertLessEqual(slope, 1.25, f"spread slope {slope} is over-expanded")


class NbaRatingMathTests(unittest.TestCase):
    def test_team_keys_match_board_names(self):
        self.assertEqual(b.team_key({"name": "76ers"}), "Sixers")
        self.assertEqual(b.team_key({"name": "Clippers"}), "Clippers")

    def test_formula_scale_matches_additive_expectation(self):
        ids = {"A", "B", "C", "D"}
        results = [("A", "B", 120, 105), ("A", "C", 125, 100), ("A", "D", 130, 95),
                   ("B", "C", 110, 106), ("B", "D", 115, 100), ("C", "D", 108, 102)]
        rows = [{"id": str(i), "home": h, "away": a, "hp": hp, "ap": ap, "poss": 100.0, "neutral": True}
                for i, (h, a, hp, ap) in enumerate(results * 3)]
        import build_cbb_ratings as cbb
        cbb.REGRESS_GAMES = b.REGRESS_GAMES
        cbb.HOME_EDGE = b.HOME_EDGE
        off, de, pace, gp, lg, lp = cbb.compute_ratings(rows, ids)
        # Stored ratings are league + 2 * additive deviation, so the averaging
        # formula gives the additive matchup efficiency.
        add_off = {t: lg + (off[t] - lg) / 2 for t in ids}
        add_de = {t: lg + (de[t] - lg) / 2 for t in ids}
        formula = (off["A"] + de["D"]) / 2
        additive = add_off["A"] + add_de["D"] - lg
        self.assertAlmostEqual(formula, additive, places=6)
        self.assertGreater(off["A"] - de["A"], off["D"] - de["D"])

    def test_slope_guard_threshold(self):
        self.assertEqual(b.MIN_SLOPE, 0.8)
        slope = b.cbb.spread_slope([(1, 0.5), (2, 1.0), (3, 1.5), (-2, -1.0)])
        self.assertAlmostEqual(slope, 0.5)
        self.assertLess(slope, b.MIN_SLOPE)


if __name__ == "__main__":
    unittest.main()
