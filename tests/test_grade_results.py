import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grade_results as g
import picks_log


def team(location, nickname, score, side):
    return {
        "homeAway": side,
        "score": score,
        "team": {
            "location": location,
            "name": nickname,
            "displayName": f"{location} {nickname}",
            "shortDisplayName": location,
        },
    }


def event(away=("Virginia", "Cavaliers", "74"), home=("Clemson", "Tigers", "65"),
          date="2026-12-29T17:00Z", final=True, ident="1"):
    # Home is deliberately listed second to ensure grading uses homeAway.
    return {
        "id": ident,
        "date": date,
        "status": {"type": {
            "name": "STATUS_FINAL" if final else "STATUS_IN_PROGRESS",
            "completed": final,
        }},
        "competitions": [{
            "date": date,
            "competitors": [team(*away, "away"), team(*home, "home")],
            "status": {"type": {
                "name": "STATUS_FINAL" if final else "STATUS_IN_PROGRESS",
                "completed": final,
            }},
        }],
    }


def pick(market, selection, line, league="cbb", game="Virginia @ Clemson",
         start="2026-12-29T17:00:00Z", flag=""):
    return {
        "league": league, "game": game, "market": market, "pick": selection,
        "line": str(line), "odds": "-110", "event_start_time": start,
        "home_score": "", "away_score": "", "result": "", "flag": flag, "note": "",
    }


NOW = datetime(2026, 12, 29, 20, 0, tzinfo=timezone.utc)


class GradeTests(unittest.TestCase):
    def run_grade(self, rows, events):
        calls = []

        def fetch(league, day, group="default"):
            calls.append((league, day, group))
            return events

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            g.grade_rows(rows, now=NOW, boards=g.Scoreboards(fetch=fetch))
        return calls, out.getvalue()

    def test_spread_total_moneyline_and_pushes(self):
        cases = [
            ("Spread", "Clemson +10.5", 10.5, "win"),
            ("Spread", "Clemson +3.5", 3.5, "loss"),
            ("Spread", "Clemson +9", 9, "push"),
            ("Spread", "Virginia -8.5", -8.5, "win"),
            ("Spread", "Virginia -9", -9, "push"),
            ("Spread", "Virginia -9.5", -9.5, "loss"),
            ("Total", "Over 138.5", 138.5, "win"),
            ("Total", "Over 140.5", 140.5, "loss"),
            ("Total", "Over 139", 139, "push"),
            ("Total", "Under 140.5", 140.5, "win"),
            ("Total", "Under 138.5", 138.5, "loss"),
            ("Total", "Under 139", 139, "push"),
            ("Moneyline", "Virginia ML", -300, "win"),
            ("Moneyline", "Clemson ML", 250, "loss"),
        ]
        rows = [pick(m, p, line) for m, p, line, _ in cases]
        calls, _ = self.run_grade(rows, [event()])
        for row, case in zip(rows, cases):
            with self.subTest(pick=case):
                self.assertEqual(row["result"], case[3])
                self.assertEqual((row["home_score"], row["away_score"]), ("65", "74"))
        self.assertEqual(calls, [("cbb", "20261229", "default")])

    def test_team_order(self):
        e = event()
        e["competitions"][0]["competitors"].reverse()
        normal = pick("Spread", "Virginia -3", -3)
        reversed_ = pick("Spread", "Virginia -3", -3, game="Clemson @ Virginia")
        total = pick("Total", "Under 150", 150, game="Clemson @ Virginia")
        ml = pick("Moneyline", "Virginia ML", -150)
        _, log = self.run_grade([normal, reversed_, total, ml], [e])
        self.assertEqual(normal["result"], "win")
        self.assertEqual(ml["result"], "win")
        for row in (reversed_, total):
            self.assertEqual(row["result"], "")
            self.assertEqual(row["home_score"], "")
        self.assertIn("reversed", log)

    def test_unmatched_ambiguous_and_invalid(self):
        rows = [
            pick("Spread", "Duke -3", -3, game="Virginia @ Duke"),
            pick("Total", "Over 100", 100, game="West Virginia @ Clemson"),
            pick("Moneyline", "Duke ML", 100),
            pick("Spread", "Clemson +3", 4),
            pick("Total", "Over 100", 100, game="malformed"),
            pick("Total", "Over 100", 100, start="bad"),
            pick("Total", "Over 100", 100, league="unknown"),
        ]
        _, log = self.run_grade(rows, [event()])
        self.assertTrue(all(r["result"] == "" for r in rows))
        self.assertEqual(log.count("Skipped grading"), len(rows))

        duplicate = pick("Moneyline", "Virginia ML", -150)
        _, log = self.run_grade([duplicate], [event(ident="1"), event(ident="2")])
        self.assertEqual(duplicate["result"], "")
        self.assertIn("multiple", log)

    def test_only_final_and_started_games(self):
        live = pick("Total", "Under 150", 150)
        future = pick("Total", "Under 150", 150, start="2026-12-30T17:00Z")
        already = pick("Total", "Under 150", 150)
        already["result"] = "push"
        self.run_grade([live, future, already], [event(final=False)])
        self.assertEqual(live["result"], "")
        self.assertEqual(future["result"], "")
        self.assertEqual(already["result"], "push")

        calls, _ = self.run_grade([future], [event()])
        self.assertEqual(calls, [])

        canceled = event()
        canceled["status"]["type"]["name"] = "STATUS_CANCELED"
        canceled["competitions"][0]["status"]["type"]["name"] = "STATUS_CANCELED"
        row = pick("Total", "Under 150", 150)
        self.run_grade([row], [canceled])
        self.assertEqual(row["result"], "")

        completed = event()
        for obj in (completed, completed["competitions"][0]):
            obj["status"]["type"] = {"name": "", "completed": True}
        self.run_grade([row], [completed])
        self.assertEqual(row["result"], "win")

        missing = event(away=("Virginia", "Cavaliers", ""))
        row = pick("Total", "Under 150", 150)
        self.run_grade([row], [missing])
        self.assertEqual(row["result"], "")

    def test_all_leagues_eastern_dates_and_flagged_rows(self):
        # 00:30 UTC on Dec 31 is Dec 30 in Eastern time.
        late = "2026-12-31T00:30Z"
        now = datetime(2026, 12, 31, 4, 0, tzinfo=timezone.utc)
        data = {
            "cfb": event(away=("Miami", "Hurricanes", "0"), home=("Utah", "Utes", "21"), date=late),
            "nfl": event(away=("Baltimore", "Ravens", "20"), home=("Cincinnati", "Bengals", "20"), date=late),
            "nba": event(away=("Miami", "Heat", "100"), home=("Dallas", "Mavericks", "110"), date=late),
            "cbb": event(date=late),
        }
        rows = [
            pick("Moneyline", "Utah ML", -120, "cfb", "Miami Florida @ Utah", late, "neutral_hfa"),
            pick("Spread", "BAL Ravens 0", 0, "nfl", "BAL Ravens @ Cincinnati Bengals", late),
            pick("Moneyline", "Baltimore Ravens ML", -120, "nfl", "Baltimore Ravens @ Cincinnati Bengals", late),
            pick("Moneyline", "Dallas Mavericks ML", -120, "nba", "Miami Heat @ Dallas Mavericks", late),
            pick("Spread", "Clemson +10.5", 10.5, "cbb", start=late, flag="old_formula"),
        ]
        # Use a conventional pick'em spelling for the NFL spread.
        rows[1]["pick"] = "BAL Ravens +0"
        calls = []

        def fetch(league, day, group="default"):
            calls.append((league, day))
            return [data[league]]

        with contextlib.redirect_stdout(io.StringIO()):
            g.grade_rows(rows, now=now, boards=g.Scoreboards(fetch=fetch))
        self.assertEqual([r["result"] for r in rows], ["win", "push", "push", "win", "win"])
        self.assertTrue(all(day == "20261230" for _, day in calls))
        self.assertEqual(len(calls), 4)
        self.assertEqual(rows[0]["away_score"], "0")
        self.assertEqual(rows[4]["flag"], "old_formula")

    def test_wrong_date_and_fetch_failure_cache(self):
        row = pick("Total", "Under 150", 150)
        self.run_grade([row], [event(date="2026-12-28T17:00Z")])
        self.assertEqual(row["result"], "")

        fetch = mock.Mock(side_effect=RuntimeError("offline"))
        rows = [pick("Total", "Under 150", 150), pick("Moneyline", "Virginia ML", -150)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            g.grade_rows(rows, now=NOW, boards=g.Scoreboards(fetch=fetch))
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(all(not r["result"] for r in rows))
        self.assertIn("offline", out.getvalue())

    def test_file_persistence_and_note_sanitizing(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                rows = [pick("Spread", "Clemson +10.5", 10.5)]
                picks_log.save_picks("cbb", "test", [{
                    "game": "Virginia @ Clemson", "market": "Spread",
                    "pick": "Clemson +10.5", "line": 10.5, "odds": -110,
                    "edge": 7.5, "event_start_time": rows[0]["event_start_time"],
                    "note": "First, second\nthird",
                }])
                saved = picks_log.read_rows()
                self.assertNotIn(",", saved[0]["note"])
                boards = g.Scoreboards(fetch=lambda *args: [event()])
                with contextlib.redirect_stdout(io.StringIO()):
                    g.main(now=NOW, boards=boards)
                saved = picks_log.read_rows()
                self.assertEqual(saved[0]["result"], "win")
                status = json.loads(g.STATUS_FILE.read_text())
                self.assertEqual(status["graded"], 1)
                before = picks_log.PICKS_FILE.read_bytes()
                fetch = mock.Mock()
                with contextlib.redirect_stdout(io.StringIO()):
                    g.main(now=NOW, boards=g.Scoreboards(fetch=fetch))
                self.assertEqual(picks_log.PICKS_FILE.read_bytes(), before)
                fetch.assert_not_called()
            finally:
                os.chdir(old)


if __name__ == "__main__":
    unittest.main()
