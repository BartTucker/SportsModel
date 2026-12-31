import csv
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import nhl_goalies
import picks_log
import update_nhl


NOW = datetime(2026, 12, 31, 16, 0, tzinfo=timezone.utc)
START = "2026-12-31T23:00:00Z"


def starter(name, status, gid="1"):
    return {"id": gid, "name": name, "status": status}


class GoalieRuleTests(unittest.TestCase):
    def test_basis_rules(self):
        confirmed = starter("A", "confirmed")
        expected = starter("B", "expected")
        self.assertEqual(nhl_goalies.decide_basis(START, NOW, confirmed, confirmed), "confirmed")
        self.assertEqual(nhl_goalies.decide_basis(START, NOW, confirmed, expected), "tentative")
        self.assertEqual(nhl_goalies.decide_basis(START, NOW, None, None), "tentative")
        late = datetime(2026, 12, 31, 22, 35, tzinfo=timezone.utc)
        self.assertEqual(nhl_goalies.decide_basis(START, late, confirmed, expected), "probable")
        self.assertEqual(nhl_goalies.decide_basis(START, late, None, None), "team_average")
        self.assertTrue(nhl_goalies.starter_used(expected, "probable"))
        self.assertFalse(nhl_goalies.starter_used(expected, "confirmed"))

    def test_adjustment_sign_and_cap(self):
        payload = {
            "league_sv": 0.900,
            "goalies": {
                "1": {"name": "Good", "team": "Home", "sa": 1500, "sv": 1395},
                "2": {"name": "Bad", "team": "Home", "sa": 1500, "sv": 1305},
            },
        }
        good, _ = nhl_goalies.goalie_delta(payload, "Home", "1")
        bad, _ = nhl_goalies.goalie_delta(payload, "Home", "2")
        self.assertLess(good, 0)   # better starter: opponent scores fewer
        self.assertGreater(bad, 0)
        self.assertLessEqual(abs(good), nhl_goalies.MAX_ADJ)
        self.assertLessEqual(abs(bad), nhl_goalies.MAX_ADJ)
        self.assertEqual(nhl_goalies.goalie_delta(payload, "Home", None)[0], 0.0)

    def test_parse_starters(self):
        board = {"events": [{"date": START, "competitions": [{"competitors": [
            {"homeAway": "home", "team": {"displayName": "Utah Mammoth"}, "probables": [
                {"name": "probableStartingGoalie", "athlete": {"id": "9", "displayName": "Karel Vejmelka"},
                 "status": {"type": "confirmed"}}]},
            {"homeAway": "away", "team": {"displayName": "Colorado Avalanche"}, "probables": [
                {"name": "probableStartingGoalie", "athlete": {"id": "8", "displayName": "Scott Wedgewood"},
                 "status": {"type": "confirmed"}}]},
        ]}]}]}
        games = nhl_goalies.parse_starters(board, update_nhl.match_team)
        info = games[("Colorado Avalanche", "Utah Mammoth")]
        self.assertEqual(info["home"]["status"], "confirmed")
        self.assertEqual(info["away"]["name"], "Scott Wedgewood")


class GoalieBoardTests(unittest.TestCase):
    def ratings(self):
        return {
            "league_avg_goals": 3.0,
            "home_edge": 0.15,
            "ot_home_prob": 0.52,
            "teams": {
                "Carolina Hurricanes": {"gf": 3.8, "ga": 2.4, "gp": 40},
                "Chicago Blackhawks": {"gf": 2.5, "ga": 3.6, "gp": 40},
            },
            "goalies": {"league_sv": 0.9, "goalies": {}},
        }

    def rows(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = dict(event_id="e1", event_start_time=future, sportsbook="draftkings",
                    home_team="Carolina Hurricanes", away_team="Chicago Blackhawks",
                    is_main_line=True, is_live=False)
        return [
            {**base, "id": "ml_h", "market_type": "moneyline", "selection_type": "home", "selection": "Carolina Hurricanes", "line": None, "odds_american": -120},
            {**base, "id": "ml_a", "market_type": "moneyline", "selection_type": "away", "selection": "Chicago Blackhawks", "line": None, "odds_american": 100},
        ], future

    def test_unconfirmed_play_is_tentative(self):
        rows, future = self.rows()
        starters = {("Chicago Blackhawks", "Carolina Hurricanes"): {
            "home": starter("H", "confirmed", "1"),
            "away": starter("A", "expected", "2"),
            "start": future,
        }}
        recs = update_nhl.build_recs(rows, ratings=self.ratings(), injuries={}, starters=starters)
        self.assertTrue(recs)
        self.assertTrue(all(r["goalie_basis"] == "tentative" for r in recs))
        self.assertIn("Tentative — waiting on starting goalies", recs[0]["why"])

    def test_confirmed_play_is_ready(self):
        rows, future = self.rows()
        starters = {("Chicago Blackhawks", "Carolina Hurricanes"): {
            "home": starter("H", "confirmed", "1"),
            "away": starter("A", "confirmed", "2"),
            "start": future,
        }}
        recs = update_nhl.build_recs(rows, ratings=self.ratings(), injuries={}, starters=starters)
        self.assertTrue(recs)
        self.assertTrue(all(r["goalie_basis"] == "confirmed" for r in recs))
        self.assertIn("Goalies confirmed:", recs[0]["why"])


class GoalieFlagTests(unittest.TestCase):
    def test_flagged_goalie_change_can_relog_and_csv_stays_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "picks.csv"
            with mock.patch.object(picks_log, "PICKS_FILE", path):
                picks_log.write_rows([{
                    "pick_id": "nhl|e1|Spread|Colorado Avalanche",
                    "model_version": "nhl-v0",
                    "league": "nhl",
                    "game": "Colorado Avalanche @ Utah Mammoth",
                    "market": "Spread",
                    "pick": "Colorado Avalanche -1.5",
                    "line": "-1.5",
                    "odds": "190",
                    "flag": "goalie_change",
                }])
                raw = path.read_bytes()
                self.assertIn(b"\r\n", raw)
                self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
                picks_log.save_picks("nhl", "nhl-v0", [{
                    "game": "Colorado Avalanche @ Utah Mammoth",
                    "market": "Spread",
                    "pick": "Colorado Avalanche -1.5",
                    "side": "Colorado Avalanche",
                    "line": -1.5,
                    "odds": 190,
                    "book": "fanduel",
                    "edge": 4.5,
                    "event_id": "e1",
                }])
                rows = picks_log.read_rows()
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["flag"], "goalie_change")
                self.assertEqual(rows[1]["flag"], "")


if __name__ == "__main__":
    unittest.main()
