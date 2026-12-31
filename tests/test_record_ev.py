import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RUNNER = r"""
const fs = require('fs'), vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
let js = html.match(/<script>([\s\S]*?)<\/script>/)[1];
js = js.replace(/\n\s*load\(\);\s*setInterval\([\s\S]*$/, '\n');
const els = {};
function el(){return {innerHTML:'',textContent:'',addEventListener(){},isConnected:true,open:false,querySelector(){return el()},querySelectorAll(){return []}};}
const ctx = {console, Intl, Date, document:{getElementById(id){return els[id] || (els[id]=el());},querySelector(){return el()},querySelectorAll(){return []}},fetch:()=>Promise.reject(),setInterval(){}};
vm.createContext(ctx);
vm.runInContext(js + '\nthis.api={parseCSV,renderRecord,evVerdict,evSummary,lineComparison};', ctx);
const api = ctx.api;
const out = {};
if (input.cases) {
  out.cases = input.cases.map(r => { const v = api.evVerdict(r); return v ? v.label : null; });
  out.comparisons = input.cases.map(r => api.lineComparison(r));
}
let rows = input.rows;
if (input.csv) rows = api.parseCSV(fs.readFileSync(input.csv, 'utf8'));
if (rows) {
  api.renderRecord(rows, '');
  out.summary = api.evSummary(rows);
  out.verdicts = rows.map(r => api.evVerdict(r));
  out.leagues = {};
  rows.forEach(r => { out.leagues[r.league] = api.evSummary(rows.filter(x => x.league === r.league)); });
  out.html = Object.fromEntries(Object.entries(els).map(([k,v]) => [k,v.innerHTML]));
}
process.stdout.write(JSON.stringify(out));
"""

def run(payload):
    p = subprocess.run(
        ["node", "-e", RUNNER, str(ROOT / "record.html")],
        input=json.dumps(payload), text=True, capture_output=True, check=True,
    )
    return json.loads(p.stdout)

def row(market="Spread", pick="Team -3", line="-3", odds="-110", close_line="-5.5",
        close_odds="-110", clv="", **extra):
    r = dict(pick_id="p1", league="cbb", market=market, pick=pick, line=line, odds=odds,
             close_line=close_line, close_odds=close_odds, clv=clv, flag="",
             result="W", timestamp_utc="2026-12-30T12:00:00Z",
             event_start_time="2026-12-30T23:00:00Z")
    r.update(extra)
    return r

class EscapingTests(unittest.TestCase):
    def test_escape_function_keeps_html_entities(self):
        html = (ROOT / "record.html").read_bytes().decode("utf-8")
        self.assertIn("""'&':'&' + 'amp;', '<':'&' + 'lt;', '>':'&' + 'gt;', '"':'&' + 'quot;', "'":'&#39;'""", html)

@unittest.skipUnless(shutil.which("node"), "Node.js is required to execute the record page script")
class RecordEVTests(unittest.TestCase):
    def check(self, cases):
        got = run({"cases": [c for c, _ in cases]})["cases"]
        for (c, expected), actual in zip(cases, got):
            with self.subTest(pick=c):
                self.assertEqual(actual, expected)

    def test_spreads_and_totals(self):
        self.check([
            (row(clv="+2.5"), "+EV"),
            (row(), "+EV"),
            (row(close_line="-2.5"), "-EV"),
            (row(line="+7", close_line="+6.5", clv="+0.5"), "+EV"),
            (row(market="Total", pick="Over 140.5", line="140.5", close_line="141", clv="+0.5"), "+EV"),
            (row(market="Total", pick="Over 140.5", line="140.5", close_line="141"), "+EV"),
            (row(market="Total", pick="Over 140.5", line="140.5", close_line="140"), "-EV"),
            (row(market="Total", pick="Under 140.5", line="140.5", close_line="140", clv="+0.5"), "+EV"),
            (row(market="Total", pick="Under 140.5", line="140.5", close_line="141"), "-EV"),
            # A better line outweighs a worse price.
            (row(close_line="-3.5", close_odds="+120"), "+EV"),
            (row(line="0", close_line="-0.5"), "+EV"),
        ])

    def test_same_line_compares_prices(self):
        self.check([
            (row(close_line="-3", clv="+0"), "Even"),
            (row(close_line="-3", clv="+0", close_odds="-120"), "+EV"),
            (row(close_line="-3", clv="+0", close_odds="-105"), "-EV"),
            (row(close_line="-3", clv="+0", close_odds=""), None),
            (row(market="Total", pick="Under 60", line="60", close_line="60", odds="+105", close_odds="105", clv="+0"), "Even"),
        ])

    def test_moneylines(self):
        ml = dict(market="Moneyline", pick="Team ML")
        self.check([
            (row(**ml, line="+150", odds="+150", close_line="+130", close_odds="-150", ml_opp_odds="-170"), "+EV"),
            (row(**ml, line="-150", odds="-150", close_line="-130", close_odds="+110", ml_opp_odds="+130"), "-EV"),
            (row(**ml, line="-150", odds="-150", close_line="-150", close_odds="+130", ml_opp_odds="+130"), "Even"),
            (row(**ml, line="+150", odds="+150", close_line="+130", close_odds=""), "+EV"),
            (row(**ml, line="+150", odds="+150", close_line="+170", close_odds=""), "-EV"),
            (row(**ml, line="+150", odds="+150", close_line="", close_odds="", clv=""), None),
        ])

    def test_props_and_missing_close(self):
        props = dict(league="nba-props", market="Points")
        self.check([
            (row(**props, pick="Player Over 20.5", line="20.5", odds="-110", close_line="20.5", close_odds="-125"), "+EV"),
            (row(**props, pick="Player Over 20.5", line="20.5", odds="-110", close_line="20.5", close_odds="+105"), "-EV"),
            (row(**props, pick="Player Under 20.5", line="20.5", odds="-110", close_line="20.5", close_odds="-110"), "Even"),
            (row(**props, pick="Player Under 20.5", line="20.5", odds="-110", close_line="19.5", close_odds="-110"), "+EV"),
            (row(**props, pick="Player Over 20.5", line="20.5", odds="-110", close_line="19.5", close_odds="-130"), "-EV"),
            (row(close_line="", close_odds="", clv="", snap_line="-10", snap_odds="-200"), None),
        ])

    def test_rendered_tags_summary_and_flagged_exclusion(self):
        rows = [
            row(pick_id="a", clv="+2.5"),
            row(pick_id="b", league="nba", close_line="-2", clv="-1"),
            row(pick_id="c", league="nba", close_line="-3", clv="+0"),
            row(pick_id="d", close_line="", close_odds=""),
            row(pick_id="e", league="nfl", flag="duplicate", clv="+2.5"),
        ]
        out = run({"rows": rows})
        s = out["summary"]
        self.assertEqual((s["beat"], s["worse"], s["even"], s["total"]), (1, 1, 1, 3))
        self.assertAlmostEqual(s["avgPoints"], 0.5)
        live = out["html"]["live"]
        self.assertIn("33.3%", live)
        self.assertIn("1 of 3 picks with a closing line", live)
        self.assertIn("+EV = got a better number than the closing line", live)
        for cls in ("positive", "negative", "even", "none"):
            # Each pick appears in both the overall record and the units list.
            self.assertEqual(live.count('class="ev-tag ' + cls + '"'), 2)
        self.assertNotIn('data-pick-id="e"', live)

    def test_taken_and_closing_numbers_display(self):
        cases = [
            (row(line="10.5", odds="-110", close_line="8.5", close_odds="-115"), "Took +10.5 (-110) · Closed +8.5 (-115)"),
            (row(), "Took -3 (-110) · Closed -5.5 (-110)"),
            (row(market="Total", pick="Over 140.5", line="140.5", close_line="141.5"), "Took O 140.5 · Closed 141.5"),
            (row(market="Total", pick="Under 140.5", line="140.5", close_line="140.5", close_odds="-120"), "Took U 140.5 (-110) · Closed 140.5 (-120)"),
            (row(market="Moneyline", line="230", odds="230", close_line="205", close_odds="-240"), "Took +230 · Closed +205"),
            (row(league="nba-props", market="Points", pick="Player Over 20.5", line="20.5", odds="230", close_line="20.5", close_odds="205"), "Took +230 · Closed +205"),
            (row(league="nba-props", market="Points", pick="Player Over 20.5", line="20.5", odds="-110", close_line="21.5", close_odds="-115"), "Took O 20.5 (-110) · Closed 21.5 (-115)"),
            (row(line="0", close_line="", close_odds="", snap_line="-2"), "Took 0 (-110) · Close pending"),
        ]
        self.assertEqual(run({"cases":[c for c,_ in cases]})["comparisons"], [e for _,e in cases])
        out=run({"rows":[c for c,_ in cases]})
        live = out["html"]["live"]
        for _,expected in cases:
            self.assertEqual(live.count('<span class="muted line-comparison">' + expected + '</span>'), 2 * sum(1 for _, e in cases if e == expected))

    def test_all_logged_lines_match_stored_clv(self):
        out = run({"csv": str(ROOT / "picks" / "picks.csv")})
        import csv
        with open(ROOT / "picks" / "picks.csv", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), len(out["verdicts"]))
        for r, v in zip(rows, out["verdicts"]):
            if r["market"] in ("Spread", "Total") and r.get("close_line") and r.get("line") and r.get("clv"):
                taken, close = float(r["line"]), float(r["close_line"])
                expected = close - taken if r["market"] == "Total" and r["pick"].strip().lower().startswith("over") else taken - close
                self.assertAlmostEqual(float(r["clv"]), expected, msg=r.get("pick_id"))
                if expected:
                    self.assertEqual(v["label"], "+EV" if expected > 0 else "-EV")

if __name__ == "__main__":
    unittest.main()
