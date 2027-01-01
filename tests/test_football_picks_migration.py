import contextlib
import io
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import picks_log


class FootballMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "picks" / "picks.csv"
        self.patcher = patch.object(picks_log, "PICKS_FILE", self.path)
        self.patcher.start()
        self.now = datetime(2027, 1, 1, 23, 30, tzinfo=timezone.utc)

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def row(self, name, **extra):
        row = {h: "" for h in picks_log.HEADERS}
        row.update(pick_id=name, model_version="nfl-v1", league="nfl",
                   game=f"Away {name} @ Home {name}", event_id=name,
                   market="Spread", pick=f"Away {name} +3.5", line="3.5",
                   timestamp_utc="2026-12-31T12:00:00Z",
                   event_start_time="2027-01-03T18:00Z")
        row.update(extra)
        return row

    def quiet(self, fn, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(*args)

    def test_migration_is_selective_preserves_bytes_and_is_idempotent(self):
        selected = [
            self.row("nfl1", note='Quoted, "note"\nsecond line'),
            self.row("nfl3", model_version="nfl-v3"),
            self.row("cfb1", league="cfb", model_version="cfb-v1"),
            self.row("cfb2", league="cfb", model_version="cfb-v2"),
        ]
        untouched = [
            self.row("newnfl", model_version="nfl-v4"),
            self.row("newcfb", league="cfb", model_version="cfb-v3"),
            self.row("newnfl-after", model_version="nfl-v4", timestamp_utc="2027-01-01T20:00:00Z"),
            self.row("futurenfl", model_version="nfl-v5"),
            self.row("futurecfb", league="cfb", model_version="cfb-v4"),
            self.row("graded", result="win"),
            self.row("started", event_start_time=self.now.strftime("%Y-%m-%dT%H:%MZ")),
            self.row("past", league="cfb", model_version="cfb-v2", event_start_time="2027-01-01T21:00Z"),
            self.row("flagged", flag="duplicate"),
            self.row("td", league="nfl-td", model_version="nfl-td-v0"),
            self.row("nba", league="nba", model_version="nba-v4"),
            self.row("cutoff", timestamp_utc="2027-01-01T19:53:38Z"),
            self.row("after", timestamp_utc="2027-01-01T20:00:00Z"),
            self.row("unknown-start", event_start_time=""),
        ]
        picks_log.write_rows(selected + untouched)
        before = self.path.read_bytes()
        self.assertEqual(self.quiet(picks_log.flag_pending_old_football_picks, self.now), 4)
        after = self.path.read_bytes()
        result = picks_log.read_rows()
        expected = [dict(r, flag="bad_ratings") for r in selected] + untouched
        self.assertEqual(result, expected)
        self.assertEqual(after.replace(b",bad_ratings,", b",,"), before)
        self.assertEqual(after.replace(b"\r\n", b"").count(b"\r"), 0)

        self.assertEqual(self.quiet(picks_log.flag_pending_old_football_picks, self.now), 0)
        self.assertEqual(self.path.read_bytes(), after)
        self.assertEqual(self.quiet(picks_log.flag_pending_old_football_picks,
                                    self.now + timedelta(days=5)), 0)
        self.assertEqual(self.path.read_bytes(), after)

    def test_save_picks_migrates_before_relogging(self):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%MZ")
        for league, old, new in (("nfl", "nfl-v3", "nfl-v4"), ("cfb", "cfb-v2", "cfb-v3")):
            with self.subTest(league=league):
                old_row = self.row("game", league=league, model_version=old, event_start_time=future)
                picks_log.write_rows([old_row])
                pick = {"game": old_row["game"], "event_id": "game", "event_start_time": future,
                        "market": "Spread", "pick": "Away game +4.5", "side": "Away game",
                        "line": 4.5, "odds": -110, "edge": 3.0}
                self.quiet(picks_log.save_picks, league, new, [pick])
                self.quiet(picks_log.save_picks, league, new, [pick])
                rows = picks_log.read_rows()
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0], dict(old_row, flag="bad_ratings"))
                self.assertEqual((rows[1]["model_version"], rows[1]["line"], rows[1]["flag"]),
                                 (new, "4.5", ""))
                data = self.path.read_bytes()
                self.assertTrue(all(line.endswith(b"\r\n") for line in data.splitlines(keepends=True)))

    def test_missing_file(self):
        self.assertEqual(picks_log.flag_pending_old_football_picks(self.now), 0)


if __name__ == "__main__":
    unittest.main()
