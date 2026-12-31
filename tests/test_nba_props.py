import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import grade_results as g
import picks_log
import update_nba_props as u


def games(n, pts=20, reb=6, ast=5, mins=32, home_every=2):
    out = []
    for i in range(n):
        out.append({"date": f"2026-12-{28 - i:02d}", "home": i % home_every == 0, "opp": "BOS",
                    "min": float(mins), "Points": float(pts), "Rebounds": float(reb), "Assists": float(ast)})
    return out


class ProjectionTests(unittest.TestCase):
    def test_flat_history_projects_average(self):
        d = u.project_stat(games(12), "Points", True, None, None, 100.0, 110.0)
        self.assertAlmostEqual(d["proj"], 20.0, places=6)
        self.assertAlmostEqual(d["proj_min"], 32.0, places=6)
        self.assertEqual(d["games"], 12)

    def test_requires_minimum_sample(self):
        self.assertIsNone(u.project_stat(games(7), "Points", True, None, None, 100.0, 110.0))
        short = games(10)
        for x in short[:3]:
            x["min"] = 3.0  # games under 5 minutes do not count
        self.assertIsNone(u.project_stat(short, "Points", True, None, None, 100.0, 110.0))

    def test_recency_weighting_favors_recent_games(self):
        gs = games(20, pts=10)
        for x in gs[:5]:
            x["Points"] = 30.0
        d = u.project_stat(gs, "Points", True, None, None, 100.0, 110.0)
        plain = (5 * 30 + 15 * 10) / 20
        self.assertGreater(d["proj"], plain)

    def test_opponent_factors_are_small_and_directional(self):
        weak = {"def": 130.0, "pace": 106.0}
        strong = {"def": 92.0, "pace": 96.0}
        team = {"def": 110.0, "pace": 101.0}
        base = u.project_stat(games(12), "Points", True, None, None, 101.0, 110.0)["proj"]
        hi = u.project_stat(games(12), "Points", True, weak, team, 101.0, 110.0)
        lo = u.project_stat(games(12), "Points", True, strong, team, 101.0, 110.0)
        self.assertGreater(hi["proj"], base)
        self.assertLess(lo["proj"], base)
        self.assertLessEqual(hi["pace_factor"] * hi["def_factor"], 1.08 * 1.08)
        reb = u.project_stat(games(12), "Rebounds", True, weak, team, 101.0, 110.0)
        self.assertEqual(reb["def_factor"], 1.0)  # defense factor only for points

    def test_home_away_factor_is_shrunk(self):
        gs = games(20)
        for x in gs:
            if x["home"]:
                x["Assists"] = 8.0
        d = u.project_stat(gs, "Assists", True, None, None, 101.0, 110.0)
        self.assertGreater(d["ha_factor"], 1.0)
        self.assertLessEqual(d["ha_factor"], 1.06)


class ProbabilityTests(unittest.TestCase):
    def test_projection_on_line_is_coin_flip(self):
        po, pu = u.side_probabilities(20.5, 5.0, 20.5)
        self.assertAlmostEqual(po, 0.5, places=6)
        self.assertAlmostEqual(po + pu, 1.0, places=9)

    def test_higher_projection_raises_over_probability(self):
        po, _ = u.side_probabilities(24.0, 5.0, 20.5)
        self.assertGreater(po, 0.75)
        _, pu = u.side_probabilities(16.0, 5.0, 20.5)
        self.assertGreater(pu, 0.75)

    def test_integer_line_conditions_on_no_push(self):
        po, pu = u.side_probabilities(7.0, 2.5, 7.0)
        self.assertAlmostEqual(po + pu, 1.0, places=9)
        self.assertAlmostEqual(po, 0.5, places=6)

    def test_sd_floors(self):
        self.assertGreaterEqual(u.stat_sd("Points", 20, 0.5), 3.0)
        self.assertGreaterEqual(u.stat_sd("Rebounds", 9, 0.5), 3.0)

    def test_grades_and_review(self):
        self.assertEqual(picks_log.grade_for("Points", "nba-props", 5.0), "C-")
        self.assertEqual(picks_log.grade_for("Rebounds", "nba-props", 12.0), "B")
        self.assertEqual(picks_log.grade_for("Assists", "nba-props", 19.0), "review")
        self.assertEqual(picks_log.grade_for("Assists", "nba-props", 14.0), "B+")
        self.assertEqual(picks_log.grade_for("Points", "nba-props", 4.9), "")
        self.assertTrue(picks_log.needs_review({"market": "Assists", "edge": 15.1}))
        self.assertFalse(picks_log.needs_review({"market": "Assists", "edge": 15.0}))
        # Existing cutoffs unchanged.
        self.assertEqual(picks_log.grade_for("Spread", "nba", 2.0), "C-")


class MarketTests(unittest.TestCase):
    def row(self, side, line, odds, book="fanduel", main=True, player="Test Player"):
        return {"market_type": "player_points", "selection_type": side, "selection": side.title(),
                "line": line, "odds_american": odds, "sportsbook": book, "is_main_line": main,
                "player_name": player, "event_id": "e1", "away_team": "Away Team",
                "home_team": "Home Team",
                "event_start_time": (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%MZ")}

    def test_groups_main_lines_only(self):
        now = datetime.now(timezone.utc)
        rows = [self.row("over", 20.5, -110), self.row("under", 20.5, -110),
                self.row("over", 25.5, 250, main=False)]
        groups, meta = u.group_lines(rows, now)
        self.assertEqual(len(groups), 1)
        self.assertEqual(set(next(iter(groups.values()))), {"over", "under"})

    def test_build_recs_logs_edge_in_probability_points(self):
        now = datetime.now(timezone.utc)
        rows = [self.row("over", 12.5, -110), self.row("under", 12.5, -110)]
        rosters = {"test player": {"id": "1", "name": "Test Player", "team": "Home Team"}}
        logs = {"1": games(15, pts=20)}
        recs = u.build_recs(rows, now, rosters, {}, logs, ({}, {}))
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertTrue(r["pick"].startswith("Test Player Over 12.5"))
        self.assertEqual(r["market"], "Points")
        self.assertGreater(r["edge"], 5.0)
        self.assertIn("projected", r["why"])

    def test_out_players_are_excluded(self):
        now = datetime.now(timezone.utc)
        rows = [self.row("over", 12.5, -110), self.row("under", 12.5, -110)]
        rosters = {"test player": {"id": "1", "name": "Test Player", "team": "Home Team"}}
        logs = {"1": games(15, pts=20)}
        recs = u.build_recs(rows, now, rosters, {"test player": ("Out", "")}, logs, ({}, {}))
        self.assertEqual(recs, [])
        self.assertTrue(u.unavailable(("Day-To-Day", "Smith was ruled out for Tuesday")))
        self.assertFalse(u.unavailable(("Day-To-Day", "listed as questionable")))

    def test_fetch_schedule(self):
        early = datetime(2026, 12, 31, 3, 10, tzinfo=timezone.utc)
        late = datetime(2026, 12, 31, 3, 40, tzinfo=timezone.utc)
        self.assertTrue(u.should_fetch({}, late)[0])  # no cache yet: fetch
        self.assertFalse(u.should_fetch({"fetched_at": "2026-12-31T03:35:00Z"}, late)[0])
        self.assertTrue(u.should_fetch({"fetched_at": "2026-12-31T02:00:00Z"}, early)[0])
        self.assertFalse(u.should_fetch({"fetched_at": "2026-12-31T02:00:00Z"}, late)[0])

    def test_names_normalize(self):
        self.assertEqual(u.norm_name("Kristaps Porzi\u0146\u0123is"), u.norm_name("Kristaps Porzingis"))
        self.assertEqual(u.norm_name("Gary Trent Jr."), "gary trent")
        self.assertEqual(u.norm_name("De'Andre Hunter"), "deandre hunter")


class GradingTests(unittest.TestCase):
    def summary(self, stats, dnp=False, name="Test Player"):
        labels = ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST"]
        return {"boxscore": {"players": [{"statistics": [{"labels": labels, "athletes": [
            {"athlete": {"displayName": name}, "didNotPlay": dnp, "stats": stats}]}]}]}}

    def sides(self):
        return {"home": {"score": "110"}, "away": {"score": "101"}}

    def row(self, pick, line, market="Points"):
        return {"market": market, "pick": pick, "line": str(line)}

    def test_over_under_push(self):
        s = self.summary(["30", "25", "", "", "", "7", "4"])
        self.assertEqual(g.grade_prop_row(self.row("Test Player Over 24.5", 24.5), {}, {}, self.sides(), s)[2], "win")
        self.assertEqual(g.grade_prop_row(self.row("Test Player Under 24.5", 24.5), {}, {}, self.sides(), s)[2], "loss")
        self.assertEqual(g.grade_prop_row(self.row("Test Player Over 25", 25), {}, {}, self.sides(), s)[2], "push")
        self.assertEqual(g.grade_prop_row(self.row("Test Player Under 7.5", 7.5, "Rebounds"), {}, {}, self.sides(), s)[2], "win")
        self.assertEqual(g.grade_prop_row(self.row("Test Player Over 4.5", 4.5, "Assists"), {}, {}, self.sides(), s)[2], "loss")

    def test_did_not_play_is_push(self):
        s = self.summary([], dnp=True)
        self.assertEqual(g.grade_prop_row(self.row("Test Player Over 24.5", 24.5), {}, {}, self.sides(), s)[2], "push")

    def test_unknown_player_skipped(self):
        s = self.summary(["30", "25", "", "", "", "7", "4"], name="Someone Else")
        with self.assertRaises(g.Skip):
            g.grade_prop_row(self.row("Test Player Over 24.5", 24.5), {}, {}, self.sides(), s)

    def test_clv_direction(self):
        self.assertEqual(u.prop_clv({"pick": "A B Over 20.5", "line": "20.5", "close_line": "22.5"}), "+2")
        self.assertEqual(u.prop_clv({"pick": "A B Under 20.5", "line": "20.5", "close_line": "22.5"}), "-2")
        self.assertEqual(u.prop_clv({"pick": "A B Over 20.5", "line": "20.5", "close_line": ""}), "")


if __name__ == "__main__":
    unittest.main()
