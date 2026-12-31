import csv
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import close_lines
import grade_results


class ManualTennisTests(unittest.TestCase):
    def test_manual_result_grades_uncovered_match(self):
        rows = [{
            "pick_id": "tennis|e1|Moneyline|Ke Ren",
            "league": "tennis",
            "game": "Louna Zoppas @ Ke Ren",
            "market": "Moneyline",
            "pick": "Ke Ren ML",
            "event_start_time": "2026-12-31T08:30:00Z",
            "result": "",
        }]
        manual = {"tennis|e1|Moneyline|Ke Ren": {
            "result": "win", "home_score": "2", "away_score": "0", "source": "test"
        }}
        graded = grade_results.grade_rows(
            rows, now=datetime(2026, 12, 31, 13, 0, tzinfo=timezone.utc),
            boards=type("B", (), {"cache": {}})(), manual_tennis=manual,
        )
        self.assertEqual(graded, 1)
        self.assertEqual(rows[0]["result"], "win")
        self.assertEqual(rows[0]["home_score"], "2")
        self.assertEqual(rows[0]["away_score"], "0")


class PregameCloseTests(unittest.TestCase):
    def test_live_and_started_rows_are_not_pregame(self):
        now = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)
        self.assertFalse(close_lines._pregame_odds_row({"is_live": True}, now))
        self.assertFalse(close_lines._pregame_odds_row({"is_live": "true"}, now))
        self.assertFalse(close_lines._pregame_odds_row(
            {"is_live": False, "event_start_time": "2026-12-31T07:30:00Z"}, now))
        self.assertTrue(close_lines._pregame_odds_row(
            {"is_live": False, "event_start_time": "2026-12-31T08:30:00Z"}, now))

    def test_unusable_moneyline_snapshot_is_not_frozen(self):
        self.assertTrue(close_lines._unusable_ml_price("-10000"))
        self.assertFalse(close_lines._unusable_ml_price("-1200"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "picks.csv"
            with path.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=[
                    "league", "game", "market", "pick", "line", "odds", "book",
                    "event_start_time", "snap_line", "snap_odds", "snap_captured_at",
                    "close_line", "close_odds", "close_captured_at", "close_book", "clv",
                ])
                w.writeheader()
                w.writerow({
                    "league": "tennis", "game": "Yoana Moneva @ Margot Phanthala",
                    "market": "Moneyline", "pick": "Yoana Moneva ML",
                    "line": "1500", "odds": "1500", "book": "fanduel",
                    "event_start_time": "2026-12-30T08:30:00Z",
                    "snap_line": "1500", "snap_odds": "-10000",
                    "snap_captured_at": "2026-12-30T08:26:52Z",
                    "close_line": "", "close_odds": "", "clv": "",
                })
            with mock.patch.object(close_lines, "PICKS_FILE", path):
                close_lines.update_closing(
                    "tennis", [], now=datetime(2026, 12, 30, 8, 40, tzinfo=timezone.utc))
            with path.open(newline="", encoding="utf-8") as f:
                row = next(csv.DictReader(f))
            self.assertEqual(row["close_line"], "")
            self.assertEqual(row["close_odds"], "")


if __name__ == "__main__":
    unittest.main()
