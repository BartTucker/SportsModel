import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import grade_results as g
import update_nba_props as u
from nba_team_names import NBA_TEAMS, canonical_nba_team
from test_nba_props import games


class TeamAliasTests(unittest.TestCase):
    def test_known_aliases_and_unknown_names(self):
        self.assertEqual(canonical_nba_team("Los Angeles Clippers"), "LA Clippers")
        self.assertEqual(canonical_nba_team("PHO Suns"), "Phoenix Suns")
        self.assertEqual(canonical_nba_team("Unknown Team"), "Unknown Team")
        for name in NBA_TEAMS:
            self.assertEqual(canonical_nba_team(name), name)

    def test_clippers_props_include_both_teams_and_opponent_ratings(self):
        now = datetime.now(timezone.utc)
        ratings = {
            "la clippers": {"def": 104.0, "pace": 98.0},
            "toronto raptors": {"def": 116.0, "pace": 104.0},
            "phoenix suns": {"def": 120.0, "pace": 106.0},
        }
        data = {"league_pace": 101.0, "league_eff": 110.0}

        def run(away, home, team):
            rows = []
            for side in ("over", "under"):
                rows.append({
                    "market_type": "player_points", "selection_type": side,
                    "line": 12.5 if side == "over" else 30.5,
                    "odds_american": -110, "sportsbook": "fanduel",
                    "player_name": "Test Player", "event_id": "e1",
                    "away_team": away, "home_team": home,
                    "event_start_time": (now + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%MZ"),
                })
            rows = rows[:1]
            rosters = {"test player": {"id": "1", "name": "Test Player", "team": team}}
            return u.build_recs(rows, now, rosters, {}, {"1": games(15, pts=20)},
                                (data, ratings))

        for team in ("LA Clippers", "Toronto Raptors"):
            actual = run("Los Angeles Clippers", "Toronto Raptors", team)
            expected = run("LA Clippers", "Toronto Raptors", team)
            self.assertEqual(len(actual), 1)
            self.assertEqual(actual, expected)
        actual = run("LA Clippers", "PHO Suns", "LA Clippers")
        expected = run("LA Clippers", "Phoenix Suns", "LA Clippers")
        self.assertEqual(actual, expected)
        self.assertEqual(actual[0]["game"], "LA Clippers @ Phoenix Suns")

    def test_grading_matches_nba_aliases_and_new_york_hockey_teams(self):
        nba = g.load_matcher("nba")
        suns = {"displayName": "Phoenix Suns", "location": "Phoenix", "name": "Suns"}
        clips = {"displayName": "LA Clippers", "location": "LA", "name": "Clippers"}
        self.assertTrue(g.same_team("PHO Suns", suns, "nba", nba))
        self.assertTrue(g.same_team("Los Angeles Clippers", clips, "nba", nba))
        self.assertFalse(g.same_team("Los Angeles Clippers", suns, "nba", nba))

        nhl = g.load_matcher("nhl")
        rangers = {"displayName": "New York Rangers", "location": "New York", "name": "Rangers"}
        islanders = {"displayName": "New York Islanders", "location": "New York", "name": "Islanders"}
        self.assertTrue(g.same_team("New York Rangers", rangers, "nhl", nhl))
        self.assertTrue(g.same_team("NYR Rangers", rangers, "nhl", nhl))
        self.assertFalse(g.same_team("New York Rangers", islanders, "nhl", nhl))
        self.assertTrue(g.same_team("New York Islanders", islanders, "nhl", nhl))
        self.assertFalse(g.same_team("New York Islanders", rangers, "nhl", nhl))


if __name__ == "__main__":
    unittest.main()
