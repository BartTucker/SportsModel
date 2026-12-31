// Tests for the per-league record summary. Run: node --test tests/test_board_record.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const B = require('../board-record.js');

const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, a + ' != ' + b);
const NOW = Date.parse('2026-12-31T04:20:00Z'); // Dec 30, 11:20 PM ET
function row(o) {
  return Object.assign({league: 'nba', game: 'Away Team @ Home Team', market: 'Spread', pick: 'Home Team -3',
    line: '-3', odds: '-110', result: 'win', grade: 'A', flag: '', clv: '', close_line: '', close_odds: '',
    away_score: '90', home_score: '100', event_start_time: '2026-12-30T23:00:00Z', timestamp_utc: '2026-12-30T18:00:00Z'}, o);
}
const fixture = [
  row({odds: '-110', result: 'win', close_line: '-4.5', close_odds: '-110', clv: '1.5'}),
  row({market: 'Moneyline', pick: 'Away Team ML', line: '150', odds: '150', result: 'win', grade: 'A+', close_line: '130', clv: '3.5'}),
  row({market: 'Total', pick: 'Under 220.5', line: '220.5', odds: '-105', result: 'loss', grade: 'B', close_line: '220', clv: '-0.5'}),
  row({result: 'push', grade: 'C-', close_line: '-3', close_odds: '-110', clv: '0'}),
  row({market: 'Total', pick: 'Over 210.5', line: '210.5', result: '', grade: 'B'}),
  row({result: 'loss', grade: 'A', event_start_time: '2026-12-30T04:30:00Z'}), // Dec 29, 11:30 PM ET
  row({result: 'loss', flag: 'bad_ratings', close_line: '-8', clv: '5'}),
  row({league: 'cbb', result: 'win', odds: '200', close_line: '-6', clv: '3'}),
];

test('league filtering, record, win %, units and ROI', () => {
  const d = B.leagueSummary(fixture, 'nba', NOW);
  const s = d.overall;
  assert.equal(d.rows.length, 6);
  assert.equal(s.record, '2-2-1');
  assert.equal(s.pending, 1);
  assert.equal(s.winPct, '50.0%');
  const u = 100 / 110 + 1.5 - 2;
  near(s.units, u);
  near(s.roi, 100 * u / 4);
  const c = B.leagueSummary(fixture, 'cbb', NOW).overall;
  assert.equal(c.record, '1-0-0');
  near(c.units, 2);
});

test('closing line counts and averages', () => {
  const d = B.leagueSummary(fixture, 'nba', NOW);
  assert.equal(d.ev.beat, 2);
  assert.equal(d.ev.worse, 1);
  assert.equal(d.ev.even, 1);
  assert.equal(d.ev.total, 4);
  assert.equal(d.avgCLV.count, 3);
  near(d.avgCLV.value, 1 / 3);
  near(d.overall.avgMl, 3.5);
});

test('splits by grade and market, and today in ET', () => {
  const d = B.leagueSummary(fixture, 'nba', NOW);
  assert.deepEqual(d.grades.map(g => g.name), ['A+', 'A', 'B', 'C-']);
  const g = Object.fromEntries(d.grades.map(x => [x.name, x.s]));
  assert.equal(g.A.record, '1-1-0');
  near(g.A.units, 100 / 110 - 1);
  assert.equal(g['C-'].record, '0-0-1');
  const m = Object.fromEntries(d.markets.map(x => [x.name, x.s]));
  assert.deepEqual(d.markets.map(x => x.name), ['Spread', 'Total', 'Moneyline']);
  assert.equal(m.Spread.record, '1-1-1');
  assert.equal(m.Total.record, '0-1-0');
  assert.equal(m.Moneyline.record, '1-0-0');
  assert.equal(d.today.record, '2-1-1');
  near(d.today.units, 100 / 110 + 1.5 - 1);

  const props = B.leagueSummary([
    row({league: 'nba-props', market: 'Assists', pick: 'P Over 4.5', line: '4.5', close_line: '5.5', clv: '1'}),
    row({league: 'nba-props', market: 'Points', pick: 'P Under 20.5', line: '20.5', close_line: '19.5', clv: '-1', result: 'loss'}),
  ], 'nba-props', NOW);
  assert.deepEqual(props.markets.map(x => x.name), ['Points', 'Assists']);
  near(props.avgCLV.value, 0);
});

test('recent results: newest ten graded plays, with score, winner and escaping', () => {
  const rows = [];
  for (let i = 1; i <= 12; i++) rows.push(row({pick: 'Pick ' + i, line: '', event_start_time: '2026-12-' + String(i).padStart(2, '0') + 'T23:00:00Z'}));
  rows.push(row({result: '', event_start_time: '2026-12-30T23:00:00Z'}));
  rows.push(row({flag: 'x', event_start_time: '2026-12-30T23:00:00Z'}));
  const d = B.leagueSummary(rows, 'nba', NOW);
  assert.equal(d.recent.length, 10);
  assert.equal(d.recent[0].pick, 'Pick 12');
  assert.equal(d.recent[9].pick, 'Pick 3');

  const html = B.renderHTML(B.leagueSummary(fixture, 'nba', NOW));
  assert.ok(html.includes('Final: Away Team 90 – Home Team 100'));
  assert.ok(html.includes('Home Team won'));
  assert.ok(html.includes('Took -3 (-110) · Closed -4.5 (-110)'));
  assert.ok(html.includes('br-dot win'));
  const unsafe = B.renderHTML(B.leagueSummary([row({pick: '<b>x</b>'})], 'nba', NOW));
  assert.ok(!unsafe.includes('<b>x</b>'));
});

test('empty league and missing odds', () => {
  const d = B.leagueSummary(fixture, 'nhl', NOW);
  assert.equal(d.overall.record, '0-0-0');
  assert.equal(d.overall.roi, null);
  assert.ok(B.renderHTML(d).includes('No graded plays yet.'));
  const missing = B.leagueSummary([row({odds: ''})], 'nba', NOW);
  assert.equal(missing.overall.units, 0);
});

test('every league in picks.csv matches record.html', () => {
  const root = path.join(__dirname, '..');
  const html = fs.readFileSync(path.join(root, 'record.html'), 'utf8');
  const js = html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/\n\s*load\(\);\s*setInterval\([\s\S]*$/, '\n');
  const ctx = {console, Intl, Date, document: {getElementById() { return null; }}, setInterval() {}};
  vm.createContext(ctx);
  vm.runInContext(js + '\nthis.api={parseCSV,summarize,evSummary,evVerdict,lineComparison,gradeOf};', ctx);
  const R = ctx.api;
  const text = fs.readFileSync(path.join(root, 'picks', 'picks.csv'), 'utf8');
  const rows = B.parseCSV(text);
  const ref = R.parseCSV(text);
  const norm = x => JSON.parse(JSON.stringify(x));
  assert.deepEqual(norm(rows), norm(ref));
  for (const lg of ['cbb', 'nba', 'nfl', 'cfb', 'nhl', 'tennis', 'nba-props']) {
    const sub = ref.filter(r => !(r.flag || '').trim() && String(r.league || '').trim().toLowerCase() === lg);
    const d = B.leagueSummary(rows, lg, NOW);
    const s = R.summarize(sub);
    assert.equal(d.overall.record, s.record, lg);
    near(d.overall.units, s.units);
    assert.equal(d.overall.winPct, s.winPct);
    assert.deepEqual(norm(d.ev), norm(R.evSummary(sub)), lg);
    for (const g of d.grades) {
      const expected = R.summarize(sub.filter(r => R.gradeOf(r) === g.name));
      assert.equal(g.s.record, expected.record);
      near(g.s.units, expected.units);
    }
  }
  for (const r of ref.concat(fixture)) {
    assert.deepEqual(norm(B.evVerdict(r)), norm(R.evVerdict(r)));
    assert.equal(B.lineComparison(r), R.lineComparison(r));
  }
});
