import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import build_cbb_ratings as b
import grade_results
import picks_log
import update_cbb as u

ROOT = Path(__file__).resolve().parents[1]


class CbbRatingsFileTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "cbb" / "ratings.json").read_text())

    def test_all_d1_teams_rated_on_expected_scale(self):
        teams = self.data["teams"]
        self.assertGreaterEqual(len(teams), 350)
        for name in ("Duke", "Houston", "Kansas", "Illinois", "Arizona"):
            self.assertIn(name, teams)
        for r in teams.values():
            self.assertGreaterEqual(r["games"], self.data["min_games"])
            self.assertTrue(60 < r["off"] < 175)
            self.assertTrue(55 < r["def"] < 160)
            self.assertTrue(55 < r["pace"] < 85)
        ranked = sorted(teams, key=lambda k: -(teams[k]["off"] - teams[k]["def"]))
        for name in ("Duke", "Houston", "Kansas"):
            self.assertLess(ranked.index(name), 40, name)

    def test_loader_uses_ratings_file(self):
        self.assertEqual(len(u.RATINGS), len(self.data["teams"]))
        duke = self.data["teams"]["Duke"]
        self.assertEqual(u.RATINGS["Duke"], (duke["off"], duke["def"], duke["pace"]))


class CbbMatchingTests(unittest.TestCase):
    def test_school_and_mascot_names(self):
        cases = {
            "Duke": "Duke", "Duke Blue Devils": "Duke",
            "Kansas": "Kansas", "Kansas Jayhawks": "Kansas",
            "Kansas State": "Kansas State", "Kansas St": "Kansas State",
            "Kansas State Wildcats": "Kansas State",
            "Miami": "Miami", "Miami (OH)": "Miami (OH)", "Miami OH RedHawks": "Miami (OH)",
            "St. John's": "St. John's", "Saint Johns": "St. John's",
            "Boise": "Boise State", "UConn Huskies": "UConn",
            "Texas A&M Aggies": "Texas A&M", "Boston University": "Boston University",
            "Boston College": "Boston College", "Michigan Wolverines": "Michigan",
            "Michigan State Spartans": "Michigan State",
        }
        for name, key in cases.items():
            self.assertEqual(u.match_team(name), key, name)

    def test_unknown_and_non_d1_names_do_not_match(self):
        for name in ("", "Culver Stockton", "Kansas City Royals Baseball", "Duke Energy"):
            self.assertIsNone(u.match_team(name), name)

    def test_grading_loader_can_load_matcher_without_key(self):
        m = grade_results.load_matcher("cbb")
        self.assertEqual(m("Clemson Tigers"), "Clemson")
        self.assertEqual(m("Bryant"), "Bryant")


class CbbProjectionTests(unittest.TestCase):
    def test_formula_unchanged(self):
        ho, hd, hp = u.RATINGS["Duke"]
        ao, ad, ap = u.RATINGS["Kansas"]
        poss = (hp + ap) / 2
        home_pts = poss * ((ho + ad) / 2) / 100
        away_pts = poss * ((ao + hd) / 2) / 100
        p = u.project("Duke", "Kansas")
        self.assertEqual(p["exp_margin"], round(home_pts - away_pts + 3.2, 1))
        self.assertEqual(p["exp_total"], round(home_pts + away_pts, 1))
        n = u.project("Duke", "Kansas", home_edge=0.0)
        self.assertEqual(n["exp_margin"], round(home_pts - away_pts, 1))

    def test_unrated_team_is_not_projected(self):
        self.assertIsNone(u.project("Duke", None))
        self.assertIsNone(u.project("Duke", "Culver Stockton"))


class CbbV2CutoffTests(unittest.TestCase):
    def test_temporary_cutoffs(self):
        self.assertEqual(picks_log.CBB_V2_EDGE_CUTOFFS, {"Spread": 3.0, "Total": 4.5, "Moneyline": 6.0})
        self.assertEqual(u.MODEL_VERSION, "cbb-v2")

    def test_grades_relative_to_new_cutoff(self):
        # 3.0 spread edge is exactly the new cutoff: C-
        self.assertEqual(picks_log.grade_for("Spread", "cbb", 3.0, model_version="cbb-v2"), "C-")
        self.assertEqual(picks_log.grade_for("Spread", "cbb", 3.0 * 1.7, model_version="cbb-v2"), "C+")
        self.assertEqual(picks_log.grade_for("Total", "cbb", 4.5, model_version="cbb-v2"), "C-")
        self.assertEqual(picks_log.grade_for("Moneyline", "cbb", 6.0, model_version="cbb-v2"), "C-")
        # Review guardrails unchanged
        self.assertEqual(picks_log.grade_for("Spread", "cbb", 10.5, model_version="cbb-v2"), "review")
        self.assertEqual(picks_log.grade_for("Total", "cbb", 15.5, model_version="cbb-v2"), "review")
        self.assertEqual(picks_log.grade_for("Moneyline", "cbb", 15.5, model_version="cbb-v2"), "review")

    def test_old_cbb_grades_unchanged(self):
        self.assertEqual(picks_log.grade_for("Spread", "cbb", 2.0), "C-")
        self.assertEqual(picks_log.grade_for("Spread", "cbb", 7.5), "A")
        self.assertEqual(picks_log.grade_for("Total", "cbb", 6.2), "B-")
        self.assertEqual(picks_log.grade_for("Moneyline", "nba", 4.0), "C-")


class CbbRatingMathTests(unittest.TestCase):
    def test_possessions_formula(self):
        summary = {"teams": [
            {"id": "1", "stats": {"fieldGoalsMade-fieldGoalsAttempted": "25-60",
                                  "freeThrowsMade-freeThrowsAttempted": "10-20",
                                  "offensiveRebounds": "10", "totalTurnovers": "12"}},
            {"id": "2", "stats": {"fieldGoalsMade-fieldGoalsAttempted": "20-50",
                                  "freeThrowsMade-freeThrowsAttempted": "5-10",
                                  "offensiveRebounds": "8", "turnovers": "15"}},
        ]}
        poss = b.parse_box(summary)
        self.assertAlmostEqual(poss["1"], 60 - 10 + 12 + 0.475 * 20)
        self.assertAlmostEqual(poss["2"], 50 - 8 + 15 + 0.475 * 10)

    def test_better_team_rates_higher_and_small_samples_regress(self):
        ids = {"A", "B", "C", "D"}
        rows = []
        # A beats everyone; D loses to everyone; neutral sites.
        results = [("A", "B", 80, 65), ("A", "C", 85, 60), ("A", "D", 90, 55),
                   ("B", "C", 70, 66), ("B", "D", 75, 60), ("C", "D", 68, 62)]
        for i, (h, a, hp, ap) in enumerate(results * 3):
            rows.append({"id": str(i), "home": h, "away": a, "hp": hp, "ap": ap, "poss": 68.0, "neutral": True})
        off, de, pace, gp, lg_eff, lg_pace = b.compute_ratings(rows, ids)
        net = {t: off[t] - de[t] for t in ids}
        self.assertGreater(net["A"], net["B"])
        self.assertGreater(net["B"], net["C"])
        self.assertGreater(net["C"], net["D"])
        self.assertAlmostEqual(sum(off.values()) / 4, lg_eff, places=6)
        self.assertEqual(gp["A"], 9)

    def test_ratings_are_on_the_formula_scale(self):
        # Ratings are stored as league + 2 * (additive rating - league) so the
        # unchanged (off + opp def) / 2 formula matches additive efficiency.
        data = json.loads((ROOT / "cbb" / "ratings.json").read_text())
        self.assertEqual(data.get("formula_scale"), 2.0)

    def test_spread_slope_not_compressed(self):
        slope = json.loads((ROOT / "cbb" / "ratings.json").read_text()).get("spread_slope")
        self.assertIsNotNone(slope, "ratings.json has no spread_slope calibration")
        self.assertGreaterEqual(slope, 0.8, f"spread slope {slope} is compressed")
        self.assertLessEqual(slope, 1.25, f"spread slope {slope} is over-expanded")


if __name__ == "__main__":
    unittest.main()
