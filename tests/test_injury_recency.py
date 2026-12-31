import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import injuries


def event(gid, day, completed=True, season_type=2):
    return {"id": str(gid), "date": f"2026-12-{day:02d}T18:00Z",
            "seasonType": {"type": season_type},
            "competitions": [{"status": {"type": {"completed": completed}}}]}


class RecentParticipationTests(unittest.TestCase):
    # Game ids 1..4, oldest to newest.
    def setUp(self):
        self.games = {
            "1": {"old"},
            "2": {"two_ago", "long"},
            "3": {"previous"},
            "4": {"latest", "lineman"},
        }
        self.roster = {"old", "two_ago", "long", "previous", "latest", "lineman"}
        self.fail = False
        self.urls = []

    def fetch(self, url, timeout=25):
        self.urls.append(url)
        if self.fail and "/roster" in url and "sports.core" in url:
            raise OSError("down")
        if url.endswith("/schedule") or "/schedule?" in url:
            return {"team": {"id": "19"}, "season": {"year": 2026, "type": 2},
                    "events": [event(4, 27), event(1, 6), event(3, 20), event(2, 13),
                               event(5, 30, completed=False), event(6, 1, season_type=1)]}
        if "site.api.espn.com" in url and url.endswith("/roster"):
            members = [{"id": x} for x in self.roster]
            return {"team": {"id": "19"},
                    "athletes": [{"items": members}] if "/football/" in url else members}
        if "sports.core.api.espn.com" in url and url.endswith("/roster"):
            gid = url.split("/events/")[1].split("/")[0]
            entries = [{"playerId": x, "didNotPlay": False} for x in self.games[gid]]
            entries.append({"playerId": "dnp", "didNotPlay": True, "starter": False})
            return {"entries": entries}
        if url.endswith("/injuries"):
            return {"season": {"year": 2027}, "injuries": [{"id": "19", "displayName": "Team", "injuries": [
                {"status": "Out", "athlete": {"id": pid, "displayName": pid,
                 "position": {"abbreviation": "QB" if pid != "lineman" else "OT"},
                 "team": {"id": "19"}}} for pid in self.injured]}]}
        if url.endswith("/teams"):
            return {"sports": [{"leagues": [{"teams": [{"team": {"id": "19", "displayName": "Team"}}]}]}]}
        if url.endswith("/depthcharts"):
            return {"depthchart": [{"name": "Offense", "positions": {
                "qb": {"athletes": [{"id": self.injured[0]}]},
                "lt": {"athletes": [{"id": "lineman"}]}}}]}
        if url.endswith("/leaders"):
            return {"categories": [{"name": "passingLeader", "leaders": [
                {"athlete": {"$ref": f"http://x/athletes/{pid}"}} for pid in self.injured[:1]]}]}
        raise AssertionError(url)

    def run_nfl(self, injured):
        self.injured = injured
        with mock.patch.object(injuries, "espn_json", side_effect=self.fetch), \
             mock.patch.dict(os.environ, {"NFL_INJURY_ADJ": "1"}):
            return injuries.load_nfl_adjustments(lambda n: n)

    def run_nba(self, injured):
        self.injured = injured
        stats = {pid: (34, 20, 20) for pid in injured}
        with mock.patch.object(injuries, "espn_json", side_effect=self.fetch), \
             mock.patch.object(injuries, "_nba_stats", return_value=stats), \
             mock.patch.dict(os.environ, {"NBA_INJURY_ADJ": "1"}):
            return injuries.load_nba_adjustments(lambda n: n)

    def test_recent_starting_qb_keeps_full_penalty(self):
        self.assertEqual(self.run_nfl(["latest"])["Team"]["penalty"], 6.0)
        self.assertEqual(self.run_nfl(["previous"])["Team"]["penalty"], 6.0)
        game_urls = [u for u in self.urls if "sports.core" in u and "/events/" in u]
        self.assertTrue(game_urls)
        self.assertTrue(all("/competitors/19/" in u for u in game_urls))
        self.assertEqual({u.split("/events/")[1].split("/")[0] for u in game_urls}, {"3", "4"})

    def test_qb_missing_last_two_games_is_skipped(self):
        self.assertEqual(self.run_nfl(["two_ago"]), {})

    def test_other_nfl_positions_use_same_rule(self):
        self.assertEqual(self.run_nfl(["old", "lineman"])["Team"]["penalty"], 0.5)
        self.games["4"].discard("lineman")
        self.assertEqual(self.run_nfl(["old", "lineman"]), {})

    def test_nba_uses_last_three_games(self):
        out = self.run_nba(["old", "two_ago", "previous", "latest"])
        self.assertEqual({p[0] for p in out["Team"]["players"]}, {"two_ago", "previous", "latest"})

    def test_player_from_another_team_is_skipped(self):
        self.roster.remove("latest")
        self.assertEqual(self.run_nfl(["latest"]), {})
        with mock.patch.object(injuries, "espn_json", side_effect=self.fetch):
            p = {"id": "previous", "name": "previous", "team_id": "19", "athlete_team_id": "12"}
            self.assertEqual(injuries.recent_team_players("nfl", "Team", "19", [p]), [])
            p = {"id": "previous", "name": "previous", "team_id": "12", "athlete_team_id": "12"}
            self.assertEqual(injuries.recent_team_players("nfl", "Team", "19", [p]), [])

    def test_dnp_does_not_count_as_played(self):
        self.assertEqual(injuries.game_participants({"entries": [
            {"playerId": 1, "didNotPlay": True},
            {"playerId": 2, "didNotPlay": False},
            {"playerId": 3}]}), {"2"})

    def test_missing_participation_data_applies_no_penalty(self):
        self.fail = True
        self.assertEqual(self.run_nfl(["latest"]), {})
        self.assertEqual(self.run_nba(["latest"]), {})

    def test_early_playoffs_include_regular_season_games(self):
        def fetch(url, timeout=25):
            if url.endswith("/schedule"):
                return {"team": {"id": "19"}, "season": {"year": 2026, "type": 3},
                        "events": [event(4, 27, season_type=3)]}
            if "seasontype=2" in url:
                return {"events": [event(3, 20)]}
            return self.fetch(url, timeout)
        with mock.patch.object(injuries, "espn_json", side_effect=fetch):
            self.assertEqual(injuries.recent_participants("nfl", "19", 2), {"previous", "latest", "lineman"})


class RetiredPickFlagTests(unittest.TestCase):
    def test_only_retired_flags_change_and_play_can_be_relogged(self):
        import csv
        import tempfile
        import picks_log

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "picks.csv"
            rows = []
            for i, (version, flag) in enumerate([
                ("nfl-v1", ""), ("nfl-v2", ""), ("nba-v3", ""),
                ("nfl-v3", ""), ("nba-v4", ""), ("nfl-v2", "bad_feed")
            ]):
                row = {h: "" for h in picks_log.HEADERS}
                row.update(pick_id=str(i), model_version=version, league="nfl",
                           game="A @ B", market="Total", pick="Under 44.5", flag=flag)
                rows.append(row)
            with mock.patch.object(picks_log, "PICKS_FILE", path):
                picks_log.write_rows(rows)
                before = path.read_bytes().splitlines(keepends=True)
                picks_log.save_picks("nfl", "nfl-v3", [
                    {"game": "A @ B", "market": "Total", "pick": "Under 44.5",
                     "side": "Under", "line": 44.5, "odds": -110, "edge": 3.0}
                ])
                after = path.read_bytes().splitlines(keepends=True)
                self.assertEqual(flag_values(picks_log.read_rows()[:6]),
                                 ["", "bad_ratings", "bad_ratings", "", "", "bad_feed"])
                changed = [i for i in range(len(before)) if before[i] != after[i]]
                self.assertEqual(changed, [2, 3])
                for i in changed:
                    self.assertEqual(after[i].replace(b",bad_ratings,", b",,", 1), before[i])
                self.assertTrue(all(line.endswith(b"\r\n") for line in after))
                self.assertEqual(picks_log.flag_retired_injury_picks(), 0)

                picks_log.write_rows(rows[:3])
                picks_log.save_picks("nfl", "nfl-v3", [
                    {"game": "A @ B", "market": "Total", "pick": "Under 44.5",
                     "side": "Under", "line": 44.5, "odds": -110, "edge": 3.0}
                ])
                # The nfl-v1 row still blocks this identical play.
                self.assertEqual(len(picks_log.read_rows()), 3)
                picks_log.write_rows(rows[1:3])
                picks_log.save_picks("nfl", "nfl-v3", [
                    {"game": "A @ B", "market": "Total", "pick": "Under 44.5",
                     "side": "Under", "line": 44.5, "odds": -110, "edge": 3.0}
                ])
                logged = picks_log.read_rows()
                self.assertEqual(len(logged), 3)
                self.assertEqual(logged[-1]["model_version"], "nfl-v3")
                self.assertEqual(logged[-1]["flag"], "")


def flag_values(rows):
    return [r["flag"] for r in rows]


if __name__ == "__main__":
    unittest.main()
