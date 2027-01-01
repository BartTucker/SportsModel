import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import injuries


def P(pid, name, pos, status="Out"):
    return {"id": pid, "name": name, "pos": pos, "status": status,
            "weight": injuries.status_weight(status), "team_id": "1"}


ROLES = {
    "qb1": {"qb1"},
    "passing": ["penix", "dalton"],
    "rushing": ["irving", "rb2"],
    "receiving": ["wr_a", "wr_b", "adams"],
    "tackles": ["tack1", "ham"],
    "sacks": ["green"],
    "ol_starters": {"stanley"},
    "def_starters": {"humphrey", "cb2"},
}


class StatusTests(unittest.TestCase):
    def test_status_weights(self):
        for s in ("Out", "Injured Reserve", "Suspension", "Suspended"):
            self.assertEqual(injuries.status_weight(s), 1.0)
        self.assertEqual(injuries.status_weight("Doubtful"), 0.5)
        for s in ("Questionable", "Day-To-Day", "Active", "", None):
            self.assertEqual(injuries.status_weight(s), 0.0)

    def test_feature_switch(self):
        with mock.patch.dict(os.environ, {"NFL_INJURY_ADJ": "0"}):
            self.assertFalse(injuries.enabled("nfl"))
            self.assertEqual(injuries.load_nfl_adjustments(lambda n: n), {})
        with mock.patch.dict(os.environ, {"NBA_INJURY_ADJ": "off"}):
            self.assertFalse(injuries.enabled("nba"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CFB_INJURY_ADJ", None)
            self.assertTrue(injuries.enabled("cfb"))


class NflTests(unittest.TestCase):
    def test_starting_qb_by_depth_or_passing_leader(self):
        self.assertEqual(injuries.nfl_player_value(P("qb1", "A", "QB"), ROLES)[0], 6.0)
        self.assertEqual(injuries.nfl_player_value(P("penix", "Penix", "QB"), ROLES)[0], 6.0)
        self.assertEqual(injuries.nfl_player_value(P("dalton", "Dalton", "QB"), ROLES)[0], 0.0)

    def test_skill_ol_and_defense_weights(self):
        v = injuries.nfl_player_value
        self.assertEqual(v(P("irving", "Irving", "RB"), ROLES)[0], 1.0)
        self.assertEqual(v(P("rb2", "Backup", "RB"), ROLES)[0], 0.0)
        self.assertEqual(v(P("wr_a", "A", "WR"), ROLES)[0], 1.0)
        self.assertEqual(v(P("wr_b", "B", "WR"), ROLES)[0], 0.75)
        self.assertEqual(v(P("adams", "Adams", "WR"), ROLES)[0], 0.5)
        self.assertEqual(v(P("stanley", "Stanley", "OT"), ROLES)[0], 0.5)
        self.assertEqual(v(P("ham", "Hamilton", "S"), ROLES)[0], 0.75)
        self.assertEqual(v(P("green", "Green", "LB"), ROLES)[0], 0.75)
        self.assertEqual(v(P("humphrey", "Humphrey", "CB"), ROLES)[0], 0.5)
        self.assertEqual(v(P("nobody", "N", "CB"), ROLES)[0], 0.0)
        self.assertEqual(v(P("k", "K", "PK"), ROLES)[0], 0.0)

    def test_doubtful_half_and_cap(self):
        adj = injuries.nfl_team_adjustment([P("stanley", "Stanley", "OT", "Doubtful")], ROLES)
        self.assertAlmostEqual(adj["penalty"], 0.25)
        many = [P("qb1", "QB", "QB"), P("irving", "RB", "RB"), P("wr_a", "W1", "WR"),
                P("wr_b", "W2", "WR"), P("stanley", "OT", "OT"), P("ham", "S", "S"),
                P("humphrey", "CB", "CB")]
        adj = injuries.nfl_team_adjustment(many, ROLES)
        self.assertEqual(adj["penalty"], 8.0)
        self.assertTrue(adj["capped"])
        self.assertAlmostEqual(adj["offense"] + adj["defense"], 8.0, places=6)
        self.assertGreater(adj["defense"], 0)

    def test_questionable_ignored_and_no_players(self):
        self.assertIsNone(injuries.nfl_team_adjustment([P("qb1", "QB", "QB", "Questionable")], ROLES))

    def test_roles_from_depth_chart_and_leaders(self):
        depth = {"depthchart": [
            {"name": "Base 3-4 D", "positions": {"lcb": {"athletes": [{"id": "cb"}]}}},
            {"name": "Special Teams", "positions": {"pr": {"athletes": [{"id": "x"}]}}},
            {"name": "3WR 1TE", "positions": {"qb": {"athletes": [{"id": "11"}, {"id": "12"}]},
                                              "lt": {"athletes": [{"id": "77"}]}}},
        ]}
        leaders = {"categories": [{"name": "passingLeader", "leaders": [
            {"athlete": {"$ref": "http://x/seasons/2026/athletes/99?lang=en"}}]}]}
        roles = injuries.nfl_roles(depth, leaders)
        self.assertEqual(roles["qb1"], {"11"})
        self.assertEqual(roles["ol_starters"], {"77"})
        self.assertEqual(roles["def_starters"], {"cb"})
        self.assertEqual(roles["passing"], ["99"])


class NbaTests(unittest.TestCase):
    def test_star_and_rotation_ranges(self):
        star = injuries.nba_player_value(35, 27, 30)
        self.assertTrue(2.5 <= star <= 4.0, star)
        rot = injuries.nba_player_value(20, 9, 30)
        self.assertTrue(0.5 <= rot <= 1.5, rot)
        self.assertEqual(injuries.nba_player_value(40, 40, 30), 4.0)  # capped per player
        self.assertEqual(injuries.nba_player_value(30, 20, 1), 0.0)  # tiny sample
        self.assertEqual(injuries.nba_player_value(None, None, None), 0.0)

    def test_team_cap_and_split(self):
        players = [P(str(i), f"P{i}", "G") for i in range(4)]
        stats = {str(i): (36, 30, 30) for i in range(4)}
        adj = injuries.nba_team_adjustment(players, stats)
        self.assertEqual(adj["penalty"], 8.0)
        self.assertTrue(adj["capped"])
        self.assertAlmostEqual(adj["offense"], 4.0)
        self.assertAlmostEqual(adj["defense"], 4.0)

    def test_player_without_stats_is_ignored(self):
        self.assertIsNone(injuries.nba_team_adjustment([P("zz", "Z", "G")], {}))


class CfbTests(unittest.TestCase):
    def test_qb_others_and_cap(self):
        adj = injuries.cfb_team_adjustment([P("1", "QB", "QB"), P("2", "CB", "CB"), P("3", "WR", "WR")])
        self.assertAlmostEqual(adj["penalty"], 6.0)
        self.assertAlmostEqual(adj["offense"], 5.5)
        self.assertAlmostEqual(adj["defense"], 0.5)
        adj = injuries.cfb_team_adjustment([P("1", "QB", "QB")] + [P(str(i), "X", "CB") for i in range(4)])
        self.assertEqual(adj["penalty"], 6.0)
        self.assertTrue(adj["capped"])

    def test_stale_entries_ignored(self):
        from datetime import datetime, timezone
        data = {"injuries": [{"id": "30", "displayName": "USC Trojans", "injuries": [
            {"status": "Out", "date": "2020-11-21T18:31Z", "athlete": {"displayName": "Old", "position": {"abbreviation": "CB"}}},
            {"status": "Out", "date": "2026-12-29T18:31Z", "athlete": {"displayName": "New CB", "position": {"abbreviation": "CB"}}},
        ]}]}
        now = datetime(2026, 12, 31, tzinfo=timezone.utc)
        out = injuries.parse_injuries(data, lambda n: "USC" if "USC" in n else None, max_age_days=21, now=now)
        self.assertEqual([p["name"] for p in out["USC"]], ["New CB"])


class ApplyTests(unittest.TestCase):
    def test_offense_and_defense_shift_points(self):
        proj = {"exp_margin": 3.0, "exp_total": 45.0}
        # Home loses 2 offensive points: margin -2, total -2.
        adj = {"H": {"offense": 2.0, "defense": 0.0}}
        self.assertEqual(injuries.apply_adjustments(proj, "H", "A", adj), {"exp_margin": 1.0, "exp_total": 43.0})
        # Home loses 2 defensive points: opponent scores 2 more; margin -2, total +2.
        adj = {"H": {"offense": 0.0, "defense": 2.0}}
        self.assertEqual(injuries.apply_adjustments(proj, "H", "A", adj), {"exp_margin": 1.0, "exp_total": 47.0})
        # Away loses 3: home margin +3.
        adj = {"A": {"offense": 1.5, "defense": 1.5}}
        self.assertEqual(injuries.apply_adjustments(proj, "H", "A", adj), {"exp_margin": 6.0, "exp_total": 45.0})
        self.assertEqual(proj, {"exp_margin": 3.0, "exp_total": 45.0})  # input not mutated
        self.assertEqual(injuries.apply_adjustments(proj, "H", "A", {}), proj)

    def test_note_is_comma_free(self):
        adj = {"Bills": {"penalty": 3.0, "capped": False,
                         "players": [("Josh Allen", "Out", 3.0, "QB")]}}
        note = injuries.injury_note("Bills", "Jets", adj)
        self.assertIn("Injury adj: Bills -3.0 (QB Josh Allen out 3.0)", note)
        self.assertNotIn(",", note)
        self.assertEqual(injuries.injury_note("Bills", "Jets", {}), "")

    def test_loaders_fail_open(self):
        with mock.patch.object(injuries, "espn_json", side_effect=OSError("down")):
            self.assertEqual(injuries.load_nfl_adjustments(lambda n: n), {})
            self.assertEqual(injuries.load_nba_adjustments(lambda n: n), {})
            self.assertEqual(injuries.load_cfb_adjustments(lambda n: n), {})


class ModelIntegrationTests(unittest.TestCase):
    def test_models_apply_loaded_adjustments(self):
        import update_nfl, update_nba, update_cfb
        for mod, home, away in ((update_nfl, "Bills", "Jets"), (update_nba, "Celtics", "Knicks"),
                                (update_cfb, "USC", "Ole Miss")):
            mod.INJURY_ADJ = {}
            base = mod.project(home, away)
            mod.INJURY_ADJ = {away: {"offense": 2.0, "defense": 0.0, "penalty": 2.0, "players": [], "capped": False}}
            shifted = mod.project(home, away)
            self.assertAlmostEqual(shifted["exp_margin"], base["exp_margin"] + 2.0, places=6)
            self.assertAlmostEqual(shifted["exp_total"], base["exp_total"] - 2.0, places=6)
            mod.INJURY_ADJ = {}
            self.assertEqual(mod.project(home, away), base)

    def test_versions(self):
        import update_nba, update_nfl, update_cfb
        self.assertEqual(update_nba.MODEL_VERSION, "nba-v4")
        self.assertEqual(update_nfl.MODEL_VERSION, "nfl-v4")
        self.assertEqual(update_cfb.MODEL_VERSION, "cfb-v3")
        self.assertIn('save_picks("nfl", MODEL_VERSION, recs)', (ROOT / "update_nfl.py").read_text())
        self.assertIn('save_picks("cfb", MODEL_VERSION, recs)', (ROOT / "update_cfb.py").read_text())


if __name__ == "__main__":
    unittest.main()
