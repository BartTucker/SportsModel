import math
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
import update_nfl_td as u


class MathTests(unittest.TestCase):
    def test_implied_points_from_home_spread(self):
        away, home = u.implied_team_points(44.0, -3.0)  # home favored by 3
        self.assertAlmostEqual(home, 23.5)
        self.assertAlmostEqual(away, 20.5)
        away, home = u.implied_team_points(44.0, 7.0)  # away favored by 7
        self.assertAlmostEqual(home, 18.5)
        self.assertAlmostEqual(away, 25.5)

    def test_expected_tds_uses_season_ratio(self):
        self.assertAlmostEqual(u.expected_tds(23.0), 23.0 * 0.1061)
        self.assertEqual(u.expected_tds(-4.0), 0.0)

    def test_anytime_probability_poisson(self):
        self.assertEqual(u.anytime_prob(0.0), 0.0)
        self.assertAlmostEqual(u.anytime_prob(0.7), 1 - math.exp(-0.7))
        self.assertLess(u.anytime_prob(0.3), u.anytime_prob(0.6))

    def test_yes_only_novig_removes_assumed_hold(self):
        raw = picks_log.implied_prob(150)
        self.assertAlmostEqual(u.novig_from_yes(150), raw / 1.20)
        self.assertIsNone(u.novig_from_yes(None))

    def test_grades_and_review(self):
        self.assertEqual(picks_log.grade_for("Anytime TD", "nfl-td", 4.0), "C-")
        self.assertEqual(picks_log.grade_for("Anytime TD", "nfl-td", 3.9), "")
        self.assertEqual(picks_log.grade_for("Anytime TD", "nfl-td", 15.2), "review")
        self.assertTrue(picks_log.needs_review({"market": "Anytime TD", "edge": 15.5, "league": "nfl-td"}))
        self.assertFalse(picks_log.needs_review({"market": "Anytime TD", "edge": 12.0, "league": "nfl-td"}))

    def test_pick_side_is_player(self):
        self.assertEqual(picks_log.side_of("Anytime TD", "Jahmyr Gibbs Anytime TD"), "Jahmyr Gibbs Anytime TD")


def line(pid, name, car=0, tgt=0, rush_td=0, rec_td=0, rz=0, gl=0, offense=True):
    return {"name": name, "car": car, "tgt": tgt, "rec": 0, "rush_td": rush_td, "rec_td": rec_td,
            "ret_td": 0, "rz": rz, "gl": gl, "offense": offense}


class ShareTests(unittest.TestCase):
    def setUp(self):
        self.positions = {("Team A", "star back"): "RB", ("Team A", "wide one"): "WR",
                          ("Team A", "hurt tight"): "TE", ("Team A", "backup back"): "RB"}
        games = []
        for i in range(6):
            games.append((f"2026-10-{i + 1:02d}", "1", {
                "1": line("1", "Star Back", car=18, tgt=3, rush_td=1 if i % 2 == 0 else 0, rz=4),
                "2": line("2", "Wide One", tgt=8, rec_td=1 if i == 5 else 0, rz=1),
                "3": line("3", "Hurt Tight", tgt=5, rec_td=1 if i == 1 else 0),
                "4": line("4", "Backup Back", car=3),
            }))
        self.games = games

    def test_shares_sum_to_one_and_favor_lead_back(self):
        sh = u.player_shares(self.games, "Team A", self.positions, {})
        self.assertAlmostEqual(sum(p["share"] for p in sh.values()), 1.0, places=6)
        self.assertGreater(sh["1"]["share"], sh["2"]["share"])
        self.assertGreater(sh["2"]["share"], sh["4"]["share"])

    def test_out_players_removed_and_share_redistributed(self):
        base = u.player_shares(self.games, "Team A", self.positions, {})
        hurt = u.player_shares(self.games, "Team A", self.positions, {("Team A", "hurt tight"): "Out"})
        self.assertTrue(hurt["3"]["out"])
        self.assertEqual(hurt["3"]["share"], 0.0)
        self.assertAlmostEqual(sum(p["share"] for p in hurt.values()), 1.0, places=6)
        self.assertGreater(hurt["1"]["share"], base["1"]["share"])
        ir = u.player_shares(self.games, "Team A", self.positions, {("Team A", "hurt tight"): "Injured Reserve"})
        self.assertTrue(ir["3"]["out"])
        q = u.player_shares(self.games, "Team A", self.positions, {("Team A", "hurt tight"): "Questionable"})
        self.assertFalse(q["3"]["out"])

    def test_players_off_roster_are_unavailable(self):
        pos = dict(self.positions)
        del pos[("Team A", "backup back")]
        sh = u.player_shares(self.games, "Team A", pos, {})
        self.assertTrue(sh["4"]["out"])
        self.assertEqual(sh["4"]["share"], 0.0)

    def test_small_sample_regresses_toward_prior(self):
        games = list(self.games)
        games[-1] = (games[-1][0], "1", dict(games[-1][2], **{"5": line("5", "New Back", car=20, rush_td=2)}))
        pos = dict(self.positions)
        pos[("Team A", "new back")] = "RB"
        sh = u.player_shares(games, "Team A", pos, {})
        self.assertEqual(sh["5"]["games"], 1)
        self.assertLess(sh["5"]["games"], u.MIN_GAMES)
        # One big game does not give the new back the lead back's share.
        self.assertLess(sh["5"]["share"], sh["1"]["share"])


class PlayTextTests(unittest.TestCase):
    def test_abbreviated_names(self):
        keys = u.play_player_keys({"text": "(Shotgun) J.Goff pass short left to A.St. Brown to NO 5 for 4 yards."})
        self.assertIn(("a", "brown"), keys)
        self.assertEqual(u.short_key("Amon-Ra St. Brown"), ("a", "brown"))
        self.assertEqual(u.short_key("Derrick Henry"), ("d", "henry"))


class OfferTests(unittest.TestCase):
    def row(self, **kw):
        base = {"market_type": "anytime_touchdown_scorer", "sportsbook": "draftkings", "selection_type": "other",
                "player_name": "Star Back", "selection": "Star Back", "odds_american": 120,
                "event_id": "e1", "event_start_time": "2027-01-03T18:00Z", "away_team": "Team A",
                "home_team": "Team B", "is_live": False, "id": "x"}
        base.update(kw)
        return base

    def test_best_price_dst_and_started_games(self):
        now = datetime(2027, 1, 1, tzinfo=timezone.utc)
        rows = [self.row(), self.row(sportsbook="fanduel", odds_american=135),
                self.row(selection_type="home", player_name="", selection="Team B D/ST"),
                self.row(event_id="e2", event_start_time="2026-12-31T18:00Z")]
        offers, events = u.group_offers(rows, now)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[("e1", "star back")]["odds"], 135)
        self.assertEqual(offers[("e1", "star back")]["book"], "fanduel")

    def test_cap_per_game_and_review(self):
        def rec(edge, i):
            return {"edge": edge, "event_start_time": "2027-01-03T18:00Z", "pick": f"P{i}"}
        by_game = {"e1": {"candidates": [rec(20, 1), rec(9, 2), rec(8, 3), rec(7, 4), rec(6, 5), rec(2, 6)]}}
        plays, review, capped = u.select_plays(by_game)
        self.assertEqual([r["edge"] for r in plays], [9, 8, 7])
        self.assertEqual([r["edge"] for r in review], [20])
        self.assertEqual([r["edge"] for r in capped], [6])

    def test_cap_counts_previously_logged_plays(self):
        cands = [{"edge": e, "event_start_time": "2027-01-03T18:00Z", "pick": f"P{i}"}
                 for i, e in enumerate([9, 8, 7])]
        by_game = {"e1": {"event_id": "e1", "game": "A @ B", "candidates": cands}}
        logged = [{"league": "nfl-td", "event_id": "e1", "game": "A @ B", "pick": pick, "flag": ""}
                  for pick in ("P2", "Old")]
        plays, review, capped = u.select_plays(by_game, logged)
        self.assertEqual([r["pick"] for r in plays], ["P0", "P2"])
        self.assertEqual([r["pick"] for r in capped], ["P1"])


class ClosingTests(unittest.TestCase):
    def test_clv_sign(self):
        self.assertGreater(float(u.td_clv(150, 120)), 0)  # price shortened: beat the close
        self.assertLess(float(u.td_clv(120, 150)), 0)
        self.assertEqual(u.td_clv(120, None), "")


def box(players):
    stats = []
    for cat, entries in players.items():
        stats.append({"name": cat, "labels": ["CAR", "TD"] if cat != "passing" else ["C/ATT", "TD"],
                      "athletes": [{"athlete": {"displayName": n}, "stats": ["1", str(td)]} for n, td in entries]})
    return {"boxscore": {"players": [{"team": {"id": "1"}, "statistics": stats}]}}


class GradingTests(unittest.TestCase):
    sides = {"home": {"score": "24"}, "away": {"score": "20"}}

    def grade(self, pick, summary):
        return g.grade_td_row({"market": "Anytime TD", "pick": pick}, {"id": "1"}, {}, self.sides, summary)

    def test_rushing_or_receiving_td_wins(self):
        s = box({"rushing": [("Star Back", 1)], "receiving": [("Wide One", 0)], "passing": [("QB One", 3)]})
        self.assertEqual(self.grade("Star Back Anytime TD", s)[2], "win")
        self.assertEqual(self.grade("Wide One Anytime TD", s)[2], "loss")

    def test_passing_td_does_not_count(self):
        s = box({"passing": [("QB One", 3)], "rushing": [("QB One", 0)]})
        self.assertEqual(self.grade("QB One Anytime TD", s)[2], "loss")

    def test_return_td_counts(self):
        s = box({"kickReturns": [("Return Man", 1)]})
        self.assertEqual(self.grade("Return Man Anytime TD", s)[2], "win")

    def test_unlisted_player_left_ungraded(self):
        s = box({"rushing": [("Star Back", 0)]})
        with self.assertRaises(g.Skip):
            self.grade("Inactive Guy Anytime TD", s)


if __name__ == "__main__":
    unittest.main()
