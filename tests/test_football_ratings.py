import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import build_cfb_ratings as bcfb
import build_nfl_ratings as bnfl
import grade_results
import pick_reasoning
import update_cfb as ucfb
import update_nfl as unfl


class NflRatingsTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "nfl" / "ratings.json").read_text())

    def test_all_32_teams_rated(self):
        teams = self.data["teams"]
        self.assertEqual(len(teams), 32)
        self.assertEqual(set(teams), set(unfl.FALLBACK_RATINGS))
        for r in teams.values():
            self.assertGreaterEqual(r["games"], self.data["min_games"])
            self.assertTrue(0 < r["off"] < 55)
            self.assertTrue(0 < r["def"] < 55)

    def test_loader_and_fallback(self):
        chiefs = self.data["teams"]["Chiefs"]
        self.assertEqual(unfl.RATINGS["Chiefs"], (chiefs["off"], chiefs["def"]))
        fb, built = unfl._load_ratings(str(ROOT / "nfl" / "does-not-exist.json"))
        self.assertEqual(fb, unfl.FALLBACK_RATINGS)
        self.assertEqual(built, "")

    def test_formula_and_version(self):
        self.assertEqual(unfl.HOME, 2.5)
        self.assertEqual(unfl.MODEL_VERSION, "nfl-v4")
        ho, hd = unfl.RATINGS["Bills"]
        ao, ad = unfl.RATINGS["Ravens"]
        exp = round(((ho + ad) / 2 - (ao + hd) / 2) + 2.5, 1)
        unfl.INJURY_ADJ = {}
        self.assertEqual(unfl.project("Bills", "Ravens")["exp_margin"], exp)

    def test_spread_slope_calibrated(self):
        self.assertEqual(self.data.get("formula_scale"), 2.0)
        slope = self.data.get("spread_slope")
        self.assertIsNotNone(slope)
        self.assertGreaterEqual(slope, 0.85)
        self.assertLessEqual(slope, 1.15)

    def test_synthetic_additive_scale_and_home_edge(self):
        ids = {"A", "B", "C", "D"}
        results = [
            ("A", "B", 31, 17), ("A", "C", 34, 14), ("A", "D", 38, 10),
            ("B", "C", 24, 20), ("B", "D", 28, 14), ("C", "D", 21, 17),
        ]
        rows = [{"id": str(i), "week": (i % 6) + 1, "home": h, "away": a,
                 "hp": hp, "ap": ap, "neutral": True}
                for i, (h, a, hp, ap) in enumerate(results * 2)]
        off, de, gp, lg = bnfl.compute_ratings(rows, ids, regress_games=2.0, recency_min=1.0)
        add_off = {t: lg + (off[t] - lg) / 2.0 for t in ids}
        add_de = {t: lg + (de[t] - lg) / 2.0 for t in ids}
        self.assertAlmostEqual((off["A"] + de["D"]) / 2.0, add_off["A"] + add_de["D"] - lg, places=6)
        self.assertGreater(off["A"] - de["A"], off["D"] - de["D"])
        # Neutral vs home projection differs by exactly 2.5
        m_home = bnfl.projected_home_margin("A", "B", False, off, de)
        m_neut = bnfl.projected_home_margin("A", "B", True, off, de)
        self.assertAlmostEqual(m_home - m_neut, 2.5, places=6)

    def test_pick_reasoning_and_matcher(self):
        grade_results._MATCHERS.pop("nfl", None)
        m = grade_results.load_matcher("nfl")
        self.assertEqual(m("Baltimore Ravens"), "Ravens")
        self.assertEqual(m("Kansas City Chiefs"), "Chiefs")
        unfl.INJURY_ADJ = {}
        proj = unfl.project("Chiefs", "Ravens")
        rec = {"market": "Spread", "line": -3.5, "edge": 2.0, "side": "Kansas City Chiefs",
               "game": "Baltimore Ravens @ Kansas City Chiefs"}
        txt = pick_reasoning.explain_pick(rec, "Chiefs", "Ravens", proj, unfl.RATINGS, unfl.HOME, "home field")
        self.assertIn("Chiefs", txt)


class CfbRatingsTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "cfb" / "ratings.json").read_text())

    def test_fbs_coverage_and_calibration(self):
        teams = self.data["teams"]
        self.assertGreaterEqual(len(teams), 130)
        for key in ("Georgia", "BYU", "Iowa", "Notre Dame", "Ohio State", "East Carolina", "Miami (OH)"):
            self.assertIn(key, teams)
        self.assertEqual(self.data.get("formula_scale"), 2.0)
        slope = self.data.get("spread_slope")
        self.assertIsNotNone(slope)
        self.assertGreaterEqual(slope, 0.85)
        self.assertLessEqual(slope, 1.15)

    def test_loader_fallback_and_aliases(self):
        uga = self.data["teams"]["Georgia"]
        self.assertEqual(ucfb.RATINGS["Georgia"], (uga["off"], uga["def"]))
        fb, aliases, mascots, built = ucfb._load_ratings(str(ROOT / "cfb" / "does-not-exist.json"))
        self.assertEqual(fb, ucfb.FALLBACK_RATINGS)
        self.assertEqual(built, "")
        self.assertEqual(ucfb.MODEL_VERSION, "cfb-v3")
        self.assertEqual(ucfb.match_team("Miami (OH) RedHawks"), "Miami (OH)")
        self.assertEqual(ucfb.match_team("Miami Ohio"), "Miami (OH)")
        self.assertEqual(ucfb.match_team("Miami Hurricanes"), "Miami")
        self.assertEqual(ucfb.match_team("East Carolina Pirates"), "East Carolina")
        self.assertEqual(ucfb.match_team("Appalachian State Mountaineers"), "App State")
        self.assertIsNone(ucfb.match_team("Not A Real Team"))

    def test_synthetic_fcs_pooling_and_scale(self):
        fbs_ids = {"A", "B", "C", "D"}
        rows = [
            {"id": "1", "week": 1, "home": "A", "away": "B", "hp": 35, "ap": 21, "neutral": False},
            {"id": "2", "week": 2, "home": "B", "away": "C", "hp": 28, "ap": 24, "neutral": False},
            {"id": "3", "week": 3, "home": "C", "away": "D", "hp": 27, "ap": 17, "neutral": False},
            {"id": "4", "week": 4, "home": "D", "away": "A", "hp": 14, "ap": 38, "neutral": False},
            {"id": "5", "week": 5, "home": "A", "away": "C", "hp": 31, "ap": 14, "neutral": True},
            {"id": "6", "week": 6, "home": "B", "away": "D", "hp": 30, "ap": 17, "neutral": True},
            # FCS blowout by D should not push D above A
            {"id": "7", "week": 1, "home": "D", "away": "FCS_1", "hp": 56, "ap": 3, "neutral": False},
            {"id": "8", "week": 2, "home": "A", "away": "FCS_2", "hp": 49, "ap": 7, "neutral": False},
        ]
        off, de, gp, lg, fcs = bcfb.compute_ratings(rows, fbs_ids, regress_games=1.0, recency_min=0.85, fcs_weight=0.35)
        self.assertIsNotNone(fcs)
        self.assertGreater(off["A"] - de["A"], off["D"] - de["D"])
        add_off = {t: lg + (off[t] - lg) / 2.0 for t in fbs_ids}
        add_de = {t: lg + (de[t] - lg) / 2.0 for t in fbs_ids}
        self.assertAlmostEqual((off["A"] + de["D"]) / 2.0, add_off["A"] + add_de["D"] - lg, places=6)

    def test_pick_reasoning_and_matcher(self):
        grade_results._MATCHERS.pop("cfb", None)
        m = grade_results.load_matcher("cfb")
        self.assertEqual(m("Georgia Bulldogs"), "Georgia")
        self.assertEqual(m("East Carolina Pirates"), "East Carolina")
        self.assertEqual(m("Miami (OH) RedHawks"), "Miami (OH)")
        ucfb.INJURY_ADJ = {}
        proj = ucfb.project("Georgia", "BYU", home_edge=0.0)
        rec = {"market": "Spread", "line": -17.5, "edge": 1.0, "side": "Georgia Bulldogs",
               "game": "BYU Cougars @ Georgia Bulldogs"}
        txt = pick_reasoning.explain_pick(rec, "Georgia", "BYU", proj, ucfb.RATINGS, 0.0, "home field")
        self.assertIn("Georgia", txt)


if __name__ == "__main__":
    unittest.main()
