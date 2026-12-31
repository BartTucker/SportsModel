// Tests for the live probability math in board-live.js. Run: node --test tests/test_live_probs.js
const test = require('node:test');
const assert = require('node:assert/strict');
const L = require('../board-live.js');

const near = (a, b, eps = 1e-3) => assert.ok(Math.abs(a - b) <= eps, a + ' !~ ' + b);

test('normal cdf', () => {
  near(L.normCdf(0), 0.5, 1e-6);
  near(L.normCdf(1.959964), 0.975, 1e-4);
});

test('fraction remaining from ESPN status', () => {
  const st = (name, period, clock, state = 'in') => ({period, clock, displayClock: String(clock), type: {name, state}});
  near(L.fractionRemaining('nba', st('STATUS_IN_PROGRESS', 4, 360)), 0.125);
  near(L.fractionRemaining('nba', st('STATUS_HALFTIME', 2, 0)), 0.5);
  near(L.fractionRemaining('cbb', st('STATUS_IN_PROGRESS', 2, 600)), 0.25);
  near(L.fractionRemaining('cbb', st('STATUS_HALFTIME', 1, 0)), 0.5);
  near(L.fractionRemaining('nfl', st('STATUS_IN_PROGRESS', 3, 450)), 0.375);
  near(L.fractionRemaining('nba', st('STATUS_IN_PROGRESS', 5, 150)), 150 / 2880);
  assert.equal(L.fractionRemaining('nba', st('STATUS_FINAL', 4, 0, 'post')), 0);
  assert.equal(L.fractionRemaining('nba', st('STATUS_SCHEDULED', 0, 0, 'pre')), 1);
});

test('spread probability', () => {
  const pre = L.spreadProb({currentMargin: 0, pregameMargin: 3.8, fraction: 1, line: 5.5, sd: 12});
  assert.ok(pre > 0.75 && pre < 0.82, String(pre));
  const mid = L.spreadProb({currentMargin: 3, pregameMargin: 3.8, fraction: 0.5, line: 5.5, sd: 12});
  assert.ok(mid > 0.85, String(mid));
  assert.equal(L.spreadProb({currentMargin: -5, pregameMargin: 3.8, fraction: 0, line: 5.5, sd: 12}), 1);
  assert.equal(L.spreadProb({currentMargin: -6, pregameMargin: 3.8, fraction: 0, line: 5.5, sd: 12}), 0);
  assert.equal(L.spreadProb({currentMargin: -5, pregameMargin: 0, fraction: 0, line: 5, sd: 12}), 0.5);
});

test('moneyline probability', () => {
  const p = L.moneylineProb({currentMargin: 0, pregameMargin: 6, fraction: 1, sd: 12});
  near(p, L.normCdf(5.5 / 12), 2e-3); // continuity correction
  assert.equal(L.moneylineProb({currentMargin: 2, pregameMargin: -6, fraction: 0, sd: 12}), 1);
  assert.equal(L.moneylineProb({currentMargin: 0, pregameMargin: 6, fraction: 0, sd: 12}), 0.5);
  const late = L.moneylineProb({currentMargin: 7, pregameMargin: -6, fraction: 0.05, sd: 12});
  assert.ok(late > 0.95, String(late));
});

test('total probability', () => {
  const over = L.totalProb({currentTotal: 111, pregameTotal: 227.4, fraction: 0.5, line: 218.5, side: 'over', sd: 18});
  assert.ok(over > 0.6 && over < 0.75, String(over));
  const under = L.totalProb({currentTotal: 111, pregameTotal: 227.4, fraction: 0.5, line: 218.5, side: 'under', sd: 18});
  near(over + under, 1, 1e-9);
  assert.equal(L.totalProb({currentTotal: 220, pregameTotal: 200, fraction: 0.1, line: 218.5, side: 'over', sd: 18}), 1);
  assert.equal(L.totalProb({currentTotal: 220, pregameTotal: 200, fraction: 0.1, line: 218.5, side: 'under', sd: 18}), 0);
  assert.equal(L.totalProb({currentTotal: 210, pregameTotal: 230, fraction: 0, line: 218.5, side: 'under', sd: 18}), 1);
});

test('hockey Poisson', () => {
  const r = L.hockeyProbs({homeScore: 2, awayScore: 1, homeRemaining: 0, awayRemaining: 0});
  assert.equal(r.home, 1);
  const t = L.hockeyProbs({homeScore: 1, awayScore: 1, homeRemaining: 1.5, awayRemaining: 1.5});
  near(t.home, t.away, 1e-9);
  near(t.home + t.away + t.tie, 1, 1e-6);
});

test('props pace projection and probability', () => {
  const pace = L.propProjection({current: 16, minutesPlayed: 16, projMinutes: 32, pregameProj: 30});
  assert.ok(pace.projected > 24 && pace.projected < 32, String(pace.projected));
  near(pace.remainingShare, 0.5);
  assert.equal(L.propProb({current: 30, projected: 31, line: 29.5, side: 'over', market: 'Points', remainingShare: 0.1}), 1);
  assert.equal(L.propProb({current: 30, projected: 31, line: 29.5, side: 'under', market: 'Points', remainingShare: 0.1}), 0);
  const p = L.propProb({current: 10, projected: 22, line: 21.5, side: 'over', market: 'Points', remainingShare: 0.5});
  assert.ok(p > 0.4 && p < 0.65, String(p));
});

test('units', () => {
  near(L.winPayout(-112), 100 / 112);
  near(L.winPayout(138), 1.38);
  near(L.unitsIfEnded('win', -112), 100 / 112);
  assert.equal(L.unitsIfEnded('loss', -112), -1);
  assert.equal(L.unitsIfEnded('push', -112), 0);
  near(L.expectedUnits(0.5, 100), 0);
  near(L.expectedUnits(1, -110), 100 / 110);
});

test('pregame projections parsed from notes', () => {
  let p = L.parseProjection({game: 'Houston Rockets @ Golden State Warriors', note: 'Model makes this Warriors by 3.8; market has Warriors +5.5 (9.3-pt cushion).'});
  near(p.homeMargin, 3.8);
  p = L.parseProjection({game: 'Los Angeles Clippers @ Indiana Pacers', note: 'Model makes this Pacers by 0.8; market has Clippers +9.5 (8.7-pt cushion).'});
  near(p.homeMargin, 0.8);
  p = L.parseProjection({game: 'New York Knicks @ Utah Jazz', note: 'Model gives New York Knicks a 69% win chance vs 63% implied by -194 (no-vig). Model fair ~+6.0.'});
  near(p.homeMargin, -6);
  near(p.winPct.p, 0.69);
  p = L.parseProjection({game: 'Virginia @ Clemson', note: 'Model fair ~+3.0'});
  near(p.homeMargin, -3);
  p = L.parseProjection({game: 'A @ B', note: 'Model total 214.7 vs 208.5 (+6.2).'});
  near(p.total, 214.7);
  p = L.parseProjection({game: 'A @ B', note: 'projected 32.9 min at 0.988/min over 32 games; Projection 32.7 vs line 29.5 (+3.2).'});
  near(p.prop, 32.7);
  near(p.projMinutes, 32.9);
});

test('NHL pregame projections parsed from notes', () => {
  let p = L.parseProjection({game: 'Washington Capitals @ Columbus Blue Jackets', market: 'Moneyline', pick: 'Washington Capitals ML', note: 'Model projects Capitals 3.46 – Jackets 2.98 reg goals (exp final total 6.66). Washington Capitals ML: model 56.2% vs market 50.3% no-vig.'});
  near(p.homeMargin, -0.48);
  near(p.total, 6.66);
  near(p.winPct.p, 0.562);
  p = L.parseProjection({game: 'Montreal Canadiens @ Tampa Bay Lightning', market: 'Total', pick: 'Over 5.5', note: 'Model projects Canadiens 2.77 – Lightning 2.92 reg goals (exp final total 5.93). Over 5.5: model 52.4% vs market.'});
  near(p.homeMargin, 0.15);
  near(p.total, 5.93);
});

test('live colors follow the live chance to hit', () => {
  const c = (ev, sport = 'nba', market = 'Spread') => L.colorOf(ev, sport, market);
  assert.equal(c({status: 'loss', p: 0.99}, 'nba', 'Total'), 'green');
  assert.equal(c({status: 'win', p: 0.12}, 'nba', 'Total'), 'red');
  assert.equal(c({status: 'loss', p: 0.60}), 'green');
  assert.equal(c({status: 'win', p: 0.40}), 'red');
  assert.equal(c({status: 'win', p: 0.59}), 'yellow');
  assert.equal(c({status: 'loss', p: 0.41}), 'yellow');
  assert.equal(c({status: 'push', p: 0.5}), 'yellow');
  // Close to the line no longer overrides the chance.
  assert.equal(c({status: 'win', p: 0.9, marginToFlip: 1}), 'green');
  assert.equal(c({status: 'win', p: 0.8}, 'nba', 'Points'), 'green');
  // Decided plays keep solid win/loss colors.
  assert.equal(c({status: 'win', p: 1, decided: true}, 'nba', 'Total'), 'green');
  assert.equal(c({status: 'loss', p: 0, decided: true}, 'nba', 'Points'), 'red');
  assert.equal(c({status: 'loss', p: 0.5, decided: true}, 'nba', 'Total'), 'red');
  // No live chance: use the current state; no data at all is grey.
  assert.equal(c({status: 'win', p: null}, 'tennis', 'Moneyline'), 'green');
  assert.equal(c({status: 'loss', p: null}, 'tennis', 'Moneyline'), 'red');
  assert.equal(c({status: 'push', p: null}, 'tennis', 'Moneyline'), 'yellow');
  assert.equal(c({status: null, p: null}), 'grey');
  assert.equal(L.currentStateLabel({status: 'win', p: 0.1}), 'Ahead now');
  assert.equal(L.currentStateLabel({status: 'loss', p: 0.9}), 'Behind now');
  assert.equal(L.currentStateLabel({status: 'push'}), 'Tied / push now');
  assert.equal(L.currentStateLabel({status: null}), 'No live data');
});
