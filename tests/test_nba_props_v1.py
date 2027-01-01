import contextlib
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SHARPAPI_KEY", "test-placeholder-not-used")

import picks_log
import update_nba_props as u


def rec(player, edge, game=0, market="Points", start="2027-01-02T00:00Z", side="Over"):
    return {
        "game": f"Away {game} @ Home {game}",
        "event_id": f"e{game}-{start}",
        "event_start_time": start,
        "market": market,
        "player": player,
        "pick": f"{player} {side} 10.5",
        "side": f"{player} {side}",
        "line": 10.5,
        "odds": -110,
        "book": "fanduel",
        "edge": edge,
        "proj": 12.0,
    }


def logged(r, **extra):
    row = {h: "" for h in picks_log.HEADERS}
    row.update({k: str(r[k]) for k in ("game", "event_id", "event_start_time", "market", "pick", "edge")})
    row.update(league="nba-props", model_version="props-v1",
               pick_id=picks_log.make_pick_id("nba-props", r))
    row.update(extra)
    return row


class CapTests(unittest.TestCase):
    def test_edge_boundaries(self):
        self.assertEqual(u.MODEL_VERSION, "props-v1")
        self.assertEqual(u.EDGE_CUTOFF, 10.0)
        self.assertEqual(u.REVIEW_LIMIT, 15.0)
        rows = [rec("A", 9.9), rec("B", 10.0), rec("C", 15.0), rec("D", 15.1)]
        self.assertEqual([r["player"] for r in u.select_props(rows[:2])], ["B"])
        self.assertEqual({r["player"] for r in u.select_props(rows)}, {"B", "C"})

    def test_one_highest_edge_per_player(self):
        rows = [rec("Gary Trent Jr.", 11.0), rec("Gary Trent", 14.0, market="Rebounds"),
                rec("Gary Trent", 12.0, market="Assists"), rec("Other", 10.5)]
        out = u.select_props(rows)
        self.assertEqual([r["edge"] for r in out], [14.0, 10.5])

    def test_three_per_game_highest_edges(self):
        rows = [rec(f"P{i}", 10.0 + i) for i in range(5)]
        rows.append(rec("Review", 16.0))
        out = u.select_props(rows)
        self.assertEqual([r["player"] for r in out], ["P4", "P3", "P2"])

    def test_twenty_per_et_day(self):
        rows = [rec(f"P{i}", 10.0 + i / 10, game=i // 3) for i in range(30)]
        # 04:30 UTC Jan 2 is still Jan 1 in ET; 05:30 UTC is Jan 2 in ET.
        late = rec("Late", 10.0, game=40, start="2027-01-02T04:30Z")
        tomorrow = rec("Tomorrow", 10.1, game=41, start="2027-01-02T05:30Z")
        out = u.select_props(rows + [late, tomorrow])
        first = [r for r in out if str(u.slate_day(r)) == "2027-01-01"]
        second = [r for r in out if str(u.slate_day(r)) == "2027-01-02"]
        self.assertEqual(len(first), 20)
        self.assertEqual({r["player"] for r in first}, {f"P{i}" for i in range(10, 30)})
        self.assertEqual([r["player"] for r in second], ["Tomorrow"])

    def test_caps_count_previous_runs(self):
        previous = [logged(rec(f"P{i}", 11.0, game=i // 3)) for i in range(19)]
        previous[0]["result"] = "win"
        same_player = rec("P1", 15.0, market="Assists")
        same_game = rec("Fourth", 14.9, game=0)
        best = rec("Best", 14.0, game=20)
        lower = rec("Lower", 13.0, game=21)
        original = rec("P0", 11.0, game=0)
        original["pick"] = "P0 Over 11.5"
        out = u.select_props([lower, same_player, same_game, best, original], previous)
        self.assertEqual({r["player"] for r in out}, {"P0", "Best"})

        previous.append(logged(best))
        out = u.select_props([lower, best, original], previous)
        self.assertEqual({r["player"] for r in out}, {"P0", "Best"})

    def test_flagged_and_other_leagues_do_not_count(self):
        old = logged(rec("A", 14.0), flag="old_formula", model_version="props-v0")
        other = logged(rec("A", 14.0), league="nfl-td")
        new = rec("A", 11.0, market="Rebounds")
        self.assertEqual(u.select_props([new], [old, other]), [new])

    def test_same_event_with_different_game_names(self):
        previous = [logged(rec(f"P{i}", 11.0)) for i in range(3)]
        new = rec("P3", 15.0)
        new["game"] = "Away alias @ Home alias"
        self.assertEqual(u.select_props([new], previous), [])


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "picks" / "picks.csv"
        self.patcher = patch.object(picks_log, "PICKS_FILE", self.path)
        self.patcher.start()
        self.now = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()
        self.patcher.stop()

    def run_quiet(self, fn, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(*args)

    def test_migration_is_selective_and_idempotent(self):
        future = (self.now + timedelta(hours=5)).isoformat()
        pending = logged(rec("Pending", 12.0, start=future), model_version="props-v0",
                         note="Quoted, \"note\"")
        rows = [
            pending,
            logged(rec("Graded", 12.0, start=future), model_version="props-v0", result="win"),
            logged(rec("Started", 12.0, start=self.now.isoformat()), model_version="props-v0"),
            logged(rec("Past", 12.0, start=(self.now - timedelta(hours=1)).isoformat()), model_version="props-v0"),
            logged(rec("Flagged", 12.0, start=future), model_version="props-v0", flag="duplicate"),
            logged(rec("New", 12.0, start=future), model_version="props-v1"),
            logged(rec("Other", 12.0, start=future), model_version="props-v0", league="nba"),
        ]
        picks_log.write_rows(rows)
        before = self.path.read_bytes()
        self.assertEqual(self.run_quiet(picks_log.flag_pending_props_v0, self.now), 1)
        after = self.path.read_bytes()
        self.assertEqual(after.replace(b",old_formula,", b",,", 1), before)
        self.assertEqual(after.count(bytes([10])), after.count(bytes([13, 10])))
        result = picks_log.read_rows()
        self.assertEqual(len(result), len(rows))
        self.assertEqual(result[0]["flag"], "old_formula")
        self.assertEqual(result[1:], rows[1:])
        self.assertEqual(self.run_quiet(picks_log.flag_pending_props_v0, self.now), 0)
        self.assertEqual(self.path.read_bytes(), after)

    def test_main_migrates_relogs_and_keeps_caps_across_runs(self):
        real_now = datetime.now(timezone.utc)
        start = (real_now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%MZ")
        candidates = [rec(f"P{i}", 10.0 + i / 10, game=i // 3, start=start) for i in range(25)]
        weak = rec("Weak", 8.0, game=30, start=start)
        old = logged(candidates[-1], model_version="props-v0")
        graded = logged(rec("Old graded", 6.0, game=31, start=(real_now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%MZ")), model_version="props-v0", result="loss")
        picks_log.write_rows([old, graded])

        boards = []
        patches = [
            patch.object(u, "get_prop_rows", return_value=([{"event_start_time": start}], False)),
            patch.object(u, "group_lines", return_value=({}, {})),
            patch.object(u, "load_rosters", return_value={}),
            patch.object(u, "load_injuries", return_value={}),
            patch.object(u, "load_gamelogs", return_value={}),
            patch.object(u, "load_team_ratings", return_value=({}, {})),
            patch.object(u, "update_prop_closing"),
            patch.object(u, "write_board", side_effect=lambda plays, review, fetched: boards.append(plays)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        with patch.object(u, "build_recs", return_value=candidates[:10] + [weak]):
            self.run_quiet(u.main)
        rows = picks_log.read_rows()
        self.assertEqual(rows[0]["flag"], "old_formula")
        self.assertEqual(rows[1], graded)
        self.assertEqual(len([r for r in rows if r["model_version"] == "props-v1"]), 10)

        with patch.object(u, "build_recs", return_value=candidates + [weak]):
            self.run_quiet(u.main)
            self.run_quiet(u.main)
        rows = picks_log.read_rows()
        active = [r for r in rows if r["model_version"] == "props-v1" and not r["flag"]]
        self.assertEqual(len(active), 20)
        self.assertEqual(len({u.prop_player(r) for r in active}), 20)
        for game in {r["game"] for r in active}:
            self.assertLessEqual(sum(r["game"] == game for r in active), 3)
        self.assertTrue(all(float(r["edge"]) >= 10.0 for r in active))
        self.assertEqual(len(boards[-1]), 20)

        # The same old play can be logged again when it still qualifies.
        picks_log.write_rows([dict(old)])
        with patch.object(u, "build_recs", return_value=[candidates[-1]]):
            self.run_quiet(u.main)
        rows = picks_log.read_rows()
        self.assertEqual([r["model_version"] for r in rows], ["props-v0", "props-v1"])
        self.assertEqual(rows[0]["flag"], "old_formula")
        self.assertEqual(rows[1]["flag"], "")
        self.assertEqual(rows[1]["pick"], old["pick"])
        self.assertNotEqual(rows[1]["pick_id"], rows[0]["pick_id"])


if __name__ == "__main__":
    unittest.main()
