/* Live plays tracker.
 *
 * Adds a "Live" section to each sport board (and a combined one on record.html)
 * listing every logged clean pick whose game is in progress. Scores, clocks and
 * box scores come from ESPN's free public APIs, fetched in the browser and
 * refreshed about every 45 seconds. Nothing here calls SharpAPI.
 *
 * The probability math is exported for Node tests (tests/test_live_probs.js).
 */
(function (root) {
  'use strict';

  // ---------------------------------------------------------------- math
  function erf(x) {
    // Abramowitz & Stegun 7.1.26, max error ~1.5e-7.
    const sign = x < 0 ? -1 : 1;
    const a = Math.abs(x);
    const t = 1 / (1 + 0.3275911 * a);
    const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-a * a);
    return sign * y;
  }
  function normCdf(x) { return 0.5 * (1 + erf(x / Math.SQRT2)); }
  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
  function num(v) {
    if (v == null || String(v).trim() === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  function isInt(x) { return Math.abs(x - Math.round(x)) < 1e-9; }

  // Full-game standard deviations of the final margin (same as picks_log.ML_SD).
  const MARGIN_SD = {nfl: 13.5, cfb: 16.0, cbb: 11.0, nba: 12.0, nhl: 2.3};
  // Full-game standard deviations of the final total (approximate).
  const TOTAL_SD = {nfl: 10.5, cfb: 13.5, cbb: 15.0, nba: 18.0, nhl: 2.2};
  // Regulation length in minutes and periods.
  const FORMAT = {
    nba: {minutes: 48, periods: 4, ot: 5},
    cbb: {minutes: 40, periods: 2, ot: 5},
    nfl: {minutes: 60, periods: 4, ot: 10},
    cfb: {minutes: 60, periods: 4, ot: 0},
    nhl: {minutes: 60, periods: 3, ot: 5},
  };
  // "Close" band: one possession (basketball), one score (football), one goal (hockey).
  const CLOSE_BAND = {nba: 3, cbb: 3, nfl: 8, cfb: 8, nhl: 1};

  function sportOf(league) {
    const l = String(league || '').trim().toLowerCase();
    if (l === 'nba-props') return 'nba';
    if (l === 'nfl-td') return 'nfl';
    return l;
  }

  function clockSeconds(status) {
    const c = num(status && status.clock);
    if (c !== null) return c;
    const m = String((status && status.displayClock) || '').match(/^(\d+):(\d+(?:\.\d+)?)$/);
    if (m) return Number(m[1]) * 60 + Number(m[2]);
    const s = num(status && status.displayClock);
    return s === null ? 0 : s;
  }

  /* Fraction of regulation remaining, from an ESPN status object. */
  function fractionRemaining(sport, status) {
    const fmt = FORMAT[sport];
    if (!fmt || !status) return null;
    const type = status.type || {};
    if (type.state === 'post' || type.completed) return 0;
    if (type.state === 'pre') return 1;
    const name = String(type.name || '');
    const period = Number(status.period) || 0;
    const total = fmt.minutes * 60;
    if (/HALFTIME/.test(name)) return 0.5;
    const perLen = total / fmt.periods;
    if (/END_PERIOD/.test(name)) {
      if (period >= fmt.periods) return 0.005;
      return clamp((fmt.periods - period) * perLen / total, 0, 1);
    }
    const clock = clockSeconds(status);
    if (period > fmt.periods) {
      // Overtime: count only the time left in this overtime period.
      return clamp(clock / total, 0.003, fmt.ot ? fmt.ot * 60 / total : 0.05);
    }
    const p = Math.max(1, period);
    const remaining = clock + (fmt.periods - p) * perLen;
    return clamp(remaining / total, 0.002, 1);
  }

  /* P(X > threshold) for X ~ Normal(mean, sd), with continuity correction when
     X is an integer and the threshold is an integer (push excluded). */
  function pAbove(mean, sd, threshold, discrete) {
    if (sd <= 1e-9) return mean > threshold ? 1 : (mean < threshold ? 0 : 0.5);
    const t = discrete && isInt(threshold) ? threshold + 0.5 : threshold;
    return 1 - normCdf((t - mean) / sd);
  }
  function pBelow(mean, sd, threshold, discrete) {
    if (sd <= 1e-9) return mean < threshold ? 1 : (mean > threshold ? 0 : 0.5);
    const t = discrete && isInt(threshold) ? threshold - 0.5 : threshold;
    return normCdf((t - mean) / sd);
  }

  /* Spread: picked team's final margin ~ N(current + pregame margin * f, sd * sqrt(f)).
     Covers when final margin + line > 0. */
  function spreadProb(o) {
    const f = clamp(o.fraction, 0, 1);
    const mean = o.currentMargin + o.pregameMargin * f;
    const sd = o.sd * Math.sqrt(f);
    return pAbove(mean, sd, -o.line, true);
  }
  /* Moneyline: P(picked team wins). Ties are ignored except at the end. */
  function moneylineProb(o) {
    const f = clamp(o.fraction, 0, 1);
    const mean = o.currentMargin + o.pregameMargin * f;
    const sd = o.sd * Math.sqrt(f);
    if (sd <= 1e-9) return mean > 0 ? 1 : (mean < 0 ? 0 : 0.5);
    return pAbove(mean, sd, 0, true);
  }
  /* Total: final total ~ N(current + pregame total * f, sd * sqrt(f)). */
  function totalProb(o) {
    const f = clamp(o.fraction, 0, 1);
    if (o.currentTotal > o.line) return o.side === 'over' ? 1 : 0;
    const mean = o.currentTotal + o.pregameTotal * f;
    const sd = o.sd * Math.sqrt(f);
    return o.side === 'over' ? pAbove(mean, sd, o.line, true) : pBelow(mean, sd, o.line, true);
  }
  /* NHL: goals remaining for each team ~ Poisson. Returns P(home win), P(tie), P(away win)
     for the remaining-goal means, combined with the current score. */
  function poissonPmf(lambda, k) {
    if (lambda <= 0) return k === 0 ? 1 : 0;
    let p = Math.exp(-lambda);
    for (let i = 1; i <= k; i++) p *= lambda / i;
    return p;
  }
  function hockeyProbs(o) {
    const maxG = 12;
    let home = 0, away = 0, tie = 0;
    for (let h = 0; h <= maxG; h++) {
      for (let a = 0; a <= maxG; a++) {
        const p = poissonPmf(o.homeRemaining, h) * poissonPmf(o.awayRemaining, a);
        const fh = o.homeScore + h, fa = o.awayScore + a;
        if (fh > fa) home += p; else if (fa > fh) away += p; else tie += p;
      }
    }
    return {home, away, tie};
  }

  /* Props: pace-project the player's stat to the end of the game. */
  function propProjection(o) {
    // o: current, minutesPlayed, projMinutes, pregameProj, gameFraction (remaining)
    const target = Math.max(o.projMinutes || 0, o.minutesPlayed || 0, 1);
    const played = clamp((o.minutesPlayed || 0) / target, 0, 1);
    const remainingShare = 1 - played;
    const pregameRate = o.projMinutes > 0 ? o.pregameProj / o.projMinutes : 0;
    let rate = pregameRate;
    if (o.minutesPlayed >= 4) {
      const liveRate = o.current / o.minutesPlayed;
      const w = clamp(o.minutesPlayed / (o.minutesPlayed + 12), 0, 0.7);
      rate = (1 - w) * pregameRate + w * liveRate;
    }
    const projected = o.current + rate * remainingShare * target;
    return {projected, remainingShare};
  }
  function propProb(o) {
    if (o.current > o.line) return o.side === 'over' ? 1 : 0;
    const left = Math.max(0, o.projected - o.current);
    const base = Math.max(o.projected, 0.5);
    let sd;
    if (o.market === 'Points') sd = Math.max(1.0, 0.45 * Math.sqrt(base) * 1.6) * Math.sqrt(Math.max(o.remainingShare, 0.02)) * 1.4;
    else sd = Math.sqrt(Math.max(left, 0.05)) * 1.15;
    if (o.remainingShare <= 0.001 || o.gameOver) {
      if (o.current === o.line) return 0.5;
      return (o.current > o.line) === (o.side === 'over') ? 1 : 0;
    }
    return o.side === 'over' ? pAbove(o.projected, sd, o.line, true) : pBelow(o.projected, sd, o.line, true);
  }

  // ---------------------------------------------------------------- units
  function winPayout(odds) {
    const o = num(odds);
    if (o === null || o === 0) return null;
    return o > 0 ? o / 100 : 100 / Math.abs(o);
  }
  /* Flat 1-unit stake, as on the record page. status: 'win' | 'loss' | 'push'. */
  function unitsIfEnded(status, odds) {
    if (status === 'push') return 0;
    if (status === 'loss') return -1;
    const pay = winPayout(odds);
    return pay === null ? 0 : pay;
  }
  function expectedUnits(p, odds) {
    const pay = winPayout(odds);
    if (p === null || pay === null) return null;
    return p * pay - (1 - p) * 1;
  }

  // ---------------------------------------------------------------- parsing picks
  function splitGame(game) {
    const parts = String(game || '').split(' @ ');
    return parts.length === 2 ? {away: parts[0].trim(), home: parts[1].trim()} : null;
  }
  function norm(s) {
    return String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
      .replace(/&/g, ' and ').replace(/[^a-z0-9 ]+/g, ' ').replace(/\s+/g, ' ').trim();
  }
  function sideOf(market, pick) {
    const p = String(pick || '').trim();
    if (market === 'Total') return p.split(/\s+/)[0] || '';
    if (market === 'Moneyline') return p.replace(/\s+ML$/i, '').trim();
    return p.replace(/\s+[+-]?\d+(?:\.\d+)?\s*$/, '').trim();
  }
  function teamMatches(side, names) {
    const s = norm(side);
    if (!s) return false;
    return names.some(n => {
      const t = norm(n);
      if (!t) return false;
      if (t === s) return true;
      // Nickname or school name contained as whole words.
      return (' ' + t + ' ').includes(' ' + s + ' ') || (' ' + s + ' ').includes(' ' + t + ' ');
    });
  }

  /* Pregame projection from the logged note. Returns home-perspective margin,
     total, picked-side win probability, or prop projection. */
  function parseProjection(row) {
    const note = String(row.note || '');
    const g = splitGame(row.game);
    const out = {};
    let m = note.match(/Model makes this (.+?) by (\d+(?:\.\d+)?)/);
    if (m && g) {
      const by = Number(m[2]);
      if (teamMatches(m[1], [g.home])) out.homeMargin = by;
      else if (teamMatches(m[1], [g.away])) out.homeMargin = -by;
    }
    if (/Model makes this a pick'?em/i.test(note)) out.homeMargin = 0;
    m = note.match(/Model fair ~([+-]?\d+(?:\.\d+)?)/);
    if (m && out.homeMargin === undefined) out.homeMargin = -Number(m[1]); // fair is the home spread
    // NHL notes: "Model projects Capitals 3.46 – Jackets 2.98 reg goals (exp final total 6.66)." (away first).
    m = note.match(/Model projects (.+?) (\d+(?:\.\d+)?)\s*[–-]\s*(.+?) (\d+(?:\.\d+)?) reg goals/);
    if (m && g) {
      const first = Number(m[2]), second = Number(m[4]);
      if (teamMatches(m[1], [g.away]) || teamMatches(m[3], [g.home])) out.homeMargin = second - first;
      else if (teamMatches(m[1], [g.home])) out.homeMargin = first - second;
    }
    m = note.match(/Model total (\d+(?:\.\d+)?)/) || note.match(/exp final total (\d+(?:\.\d+)?)/);
    if (m) out.total = Number(m[1]);
    m = note.match(/Model gives (.+?) (?:a )?(\d+(?:\.\d+)?)%/);
    if (!m && g) {
      // NHL moneyline notes: "Washington Capitals ML: model 56.2% vs market ..."
      const h = note.match(/ML: model (\d+(?:\.\d+)?)%/);
      if (h) {
        const side = sideOf('Moneyline', row.pick);
        const p = Number(h[1]) / 100;
        out.winPct = {team: side, p};
      }
    }
    if (m) out.winPct = {team: m[1], p: Number(m[2]) / 100};
    m = note.match(/Projection (\d+(?:\.\d+)?) vs line/);
    if (m) out.prop = Number(m[1]);
    m = note.match(/projected (\d+(?:\.\d+)?) min/);
    if (m) out.projMinutes = Number(m[1]);
    return out;
  }

  const api = {
    erf, normCdf, fractionRemaining, spreadProb, moneylineProb, totalProb, hockeyProbs,
    propProjection, propProb, winPayout, unitsIfEnded, expectedUnits, parseProjection,
    sideOf, teamMatches, sportOf, colorOf, currentStateLabel, MARGIN_SD, TOTAL_SD, CLOSE_BAND,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof document === 'undefined') return;

  // ---------------------------------------------------------------- browser
  const boardSection = document.getElementById('finalPicks');
  const recordAnchor = document.getElementById('liveRecord');
  if (!boardSection && !recordAnchor) return;
  const league = boardSection ? String(boardSection.getAttribute('data-league') || '').toLowerCase() : null;
  // Each sport board also shows its league record at the top (shared board-record.js).
  if (boardSection && !document.querySelector('script[src$="board-record.js"]') && !document.getElementById('boardRecord')) {
    const recordScript = document.createElement('script');
    recordScript.src = '../board-record.js';
    document.head.appendChild(recordScript);
  }
  const base = boardSection ? '../' : '';
  const REFRESH_MS = 45 * 1000;

  const section = document.createElement('section');
  section.id = 'livePlays';
  section.setAttribute('aria-live', 'polite');
  section.hidden = true;
  if (boardSection) boardSection.parentNode.insertBefore(section, boardSection);
  else recordAnchor.parentNode.insertBefore(section, recordAnchor.nextSibling);

  const style = document.createElement('style');
  style.textContent =
    '#livePlays{margin:18px 0 22px}' +
    '#livePlays h2{font-size:1.05rem;font-weight:600;display:flex;align-items:center;gap:8px}' +
    '#livePlays .live-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#ef4444;animation:livepulse 1.6s infinite}' +
    '@keyframes livepulse{0%,100%{opacity:1}50%{opacity:.35}}' +
    '#livePlays .live-sub{color:var(--muted);font-size:.78rem;margin:3px 0 10px}' +
    '#livePlays .live-summary{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}' +
    '#livePlays .live-metric{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:9px 10px}' +
    '#livePlays .live-metric .k{color:var(--muted);font-size:.7rem}' +
    '#livePlays .live-metric .v{font-size:1.05rem;font-weight:700;margin-top:2px}' +
    '#livePlays .live-metric .n{color:var(--muted);font-size:.68rem;margin-top:2px}' +
    '.live-card{background:var(--card);border:1px solid var(--border);border-left:5px solid #9ca3af;border-radius:10px;padding:12px 14px;margin-bottom:12px;overflow-wrap:anywhere}' +
    '.live-card.green{border-left-color:#34d399}.live-card.red{border-left-color:#ef4444}.live-card.yellow{border-left-color:#fbbf24}' +
    '.live-card.decided.green{background:#123d30;border-color:#34d399}.live-card.decided.red{background:#452020;border-color:#ef4444}' +
    '.live-pick{display:flex;align-items:center;gap:8px;font-size:1.05rem;font-weight:700}' +
    '.live-status{margin-left:auto;font-size:.74rem;font-weight:500;padding:1px 7px;border-radius:6px;border:1px solid var(--border);white-space:nowrap;color:var(--muted)}' +
    '.live-status.green{color:#34d399}.live-status.red{color:#f87171}.live-status.yellow{color:#fbbf24}' +
    '.live-game{font-size:.88rem;color:var(--muted);margin-top:3px}' +
    '.live-score{font-size:.95rem;margin-top:7px}' +
    '.live-score b{font-weight:700}' +
    '.live-clock{margin-left:10px;opacity:.8}' +
    '.live-clock{color:var(--muted);margin-left:6px;font-size:.85rem}' +
    '.live-line{font-size:.84rem;margin-top:5px}' +
    '.live-units{font-size:.82rem;margin-top:5px;color:var(--muted)}' +
    '.live-bar{height:6px;border-radius:4px;background:#2a2e38;margin-top:7px;overflow:hidden}' +
    '.live-bar > span{display:block;height:100%}' +
    '.live-bar > span.green{background:#34d399}.live-bar > span.red{background:#ef4444}.live-bar > span.yellow{background:#fbbf24}.live-bar > span.grey{background:#6b7280}' +
    '#livePlays .pos{color:#34d399}#livePlays .neg{color:#f87171}';
  document.head.appendChild(style);

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function signed(v, d) {
    if (v === null || v === undefined || !Number.isFinite(v)) return '—';
    const n = Number(v.toFixed(d == null ? 2 : d));
    return (n > 0 ? '+' : '') + n.toFixed(d == null ? 2 : d) + 'u';
  }
  function pctText(p) {
    if (p === null || p === undefined) return '—';
    // Only show 0% or 100% when the play is actually decided.
    if (p > 0 && p < 1) return Math.min(99, Math.max(1, Math.round(p * 100))) + '%';
    return Math.round(p * 100) + '%';
  }
  function fmtOdds(o) { const n = num(o); return n === null ? '' : (n > 0 ? '+' : '') + n; }

  function parseCSV(text) {
    text = String(text || '').replace(/^\uFEFF/, '');
    const records = [];
    let row = [], field = '', quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false; }
        else field += c;
      } else if (c === '"' && field === '') quoted = true;
      else if (c === ',') { row.push(field); field = ''; }
      else if (c === '\n' || c === '\r') {
        if (c === '\r' && text[i + 1] === '\n') i++;
        row.push(field); records.push(row); row = []; field = '';
      } else field += c;
    }
    if (field !== '' || row.length) { row.push(field); records.push(row); }
    const nonempty = records.filter(r => !(r.length === 1 && r[0] === ''));
    if (!nonempty.length) return [];
    const headers = nonempty[0].map(h => h.trim());
    return nonempty.slice(1).map(vals => {
      const obj = {};
      headers.forEach((h, i) => { obj[h] = vals[i] || ''; });
      return obj;
    });
  }

  const ESPN_PATH = {
    nba: 'basketball/nba', cbb: 'basketball/mens-college-basketball', nfl: 'football/nfl',
    cfb: 'football/college-football', nhl: 'hockey/nhl',
  };
  const ESPN_GROUP = {cbb: '50', cfb: '80'};

  function etDay(ms, offsetDays) {
    const d = new Date(ms + (offsetDays || 0) * 86400000);
    return new Intl.DateTimeFormat('en-CA', {timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit'}).format(d).replace(/-/g, '');
  }
  function dayET(ms) {
    return new Intl.DateTimeFormat('en-CA', {timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date(ms));
  }

  async function getJSON(url) {
    const res = await fetch(url, {cache: 'no-store'});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }
  async function espn(path) {
    try { return await getJSON('https://site.api.espn.com/apis/site/v2/sports/' + path); }
    catch (e) { return getJSON('https://site.web.api.espn.com/apis/site/v2/sports/' + path); }
  }

  function teamNames(c) {
    const t = (c && c.team) || {};
    return [t.displayName, t.shortDisplayName, t.location, t.name, t.abbreviation,
      [t.location, t.name].filter(Boolean).join(' ')].filter(Boolean);
  }

  function scoreboardGames(data, sport) {
    const games = [];
    for (const ev of (data && data.events) || []) {
      const comp = (ev.competitions || [])[0];
      if (!comp) continue;
      const home = (comp.competitors || []).find(c => c.homeAway === 'home');
      const away = (comp.competitors || []).find(c => c.homeAway === 'away');
      if (!home || !away) continue;
      games.push({
        id: String(ev.id), sport, start: Date.parse(comp.date || ev.date),
        status: comp.status || ev.status || {},
        home: {names: teamNames(home), score: num(home.score), name: (home.team || {}).displayName || ''},
        away: {names: teamNames(away), score: num(away.score), name: (away.team || {}).displayName || ''},
      });
    }
    return games;
  }

  function tennisMatches(data) {
    const out = [];
    for (const ev of (data && data.events) || []) {
      for (const grp of ev.groupings || []) {
        for (const comp of grp.competitions || []) {
          const cs = comp.competitors || [];
          if (cs.length !== 2) continue;
          out.push({
            id: String(comp.id), sport: 'tennis', start: Date.parse(comp.date || ev.date),
            status: comp.status || {},
            players: cs.map(c => ({
              name: ((c.athlete || {}).displayName) || ((c.roster || {}).displayName) || '',
              lines: (c.linescores || []).map(l => num(l.value)),
              winner: c.winner === true,
            })),
          });
        }
      }
    }
    return out;
  }

  function findTeamGame(games, row) {
    const g = splitGame(row.game);
    if (!g) return null;
    const start = Date.parse(row.event_start_time || '');
    let best = null;
    for (const game of games) {
      const direct = teamMatches(g.away, game.away.names) && teamMatches(g.home, game.home.names);
      const swapped = teamMatches(g.away, game.home.names) && teamMatches(g.home, game.away.names);
      if (!direct && !swapped) continue;
      if (Number.isFinite(start) && Number.isFinite(game.start) && Math.abs(game.start - start) > 18 * 3600000) continue;
      const diff = Number.isFinite(start) && Number.isFinite(game.start) ? Math.abs(game.start - start) : 0;
      if (!best || diff < best.diff) best = {game, swapped, diff};
    }
    return best;
  }

  function findTennis(matches, row) {
    const g = splitGame(row.game);
    if (!g) return null;
    const a = norm(g.away), h = norm(g.home);
    const start = Date.parse(row.event_start_time || '');
    for (const m of matches) {
      const names = m.players.map(p => norm(p.name));
      const last = s => s.split(' ').slice(-1)[0];
      const hit = n => names.some(x => x === n || (last(n).length > 2 && last(x) === last(n) && x[0] === n[0]));
      if (hit(a) && hit(h)) {
        if (Number.isFinite(start) && Number.isFinite(m.start) && Math.abs(m.start - start) > 48 * 3600000) continue;
        return m;
      }
    }
    return null;
  }

  function stateOf(status) {
    const t = (status && status.type) || {};
    if (t.state === 'post' || t.completed) return 'post';
    if (t.state === 'in') return 'in';
    return 'pre';
  }
  function clockLabel(status) {
    const t = (status && status.type) || {};
    return t.shortDetail || t.detail || '';
  }

  // ---------------------------------------------------------------- evaluate one pick
  function currentStatusSpread(margin, line) {
    const v = margin + line;
    return v > 0 ? 'win' : (v < 0 ? 'loss' : 'push');
  }

  function evaluateTeamPick(row, found) {
    const sport = sportOf(row.league);
    const game = found.game;
    // Map logged away/home to ESPN home/away (neutral sites can be swapped).
    const homeScore = game.home.score, awayScore = game.away.score;
    if (homeScore === null || awayScore === null) return null;
    const g = splitGame(row.game);
    const loggedHomeIsEspnHome = !found.swapped;
    const home = loggedHomeIsEspnHome ? homeScore : awayScore;
    const away = loggedHomeIsEspnHome ? awayScore : homeScore;
    const f = fractionRemaining(sport, game.status);
    const proj = parseProjection(row);
    const market = row.market;
    const line = num(row.line);
    const res = {scoreText: null, clock: clockLabel(game.status), fraction: f, projection: '', p: null, status: null, detail: ''};
    const homeName = loggedHomeIsEspnHome ? game.home.name : game.away.name;
    const awayName = loggedHomeIsEspnHome ? game.away.name : game.home.name;
    res.scoreText = {away: g.away, home: g.home, awayScore: away, homeScore: home};

    if (market === 'Total') {
      const side = sideOf(market, row.pick).toLowerCase();
      const total = home + away;
      if (line === null || proj.total === undefined) { res.status = total > (line || 0) ? (side === 'over' ? 'win' : 'loss') : (side === 'over' ? 'loss' : 'win'); }
      const p = proj.total === undefined || line === null ? null : totalProb({currentTotal: total, pregameTotal: proj.total, fraction: f, line, side, sd: TOTAL_SD[sport] || 15});
      res.p = p;
      // If the game ended now: the over needs the total already past the line.
      if (total > line) { res.status = side === 'over' ? 'win' : 'loss'; res.decided = true; }
      else if (total === line) res.status = 'push';
      else res.status = side === 'over' ? 'loss' : 'win';
      res.projection = proj.total === undefined ? 'Pregame projection unavailable' : 'Pregame model total ' + proj.total.toFixed(1);
      res.detail = 'Total now ' + total + (f !== null ? ' · about ' + Math.round((1 - f) * 100) + '% played' : '');
      res.marginToFlip = Math.abs((total + (proj.total || 0) * f) - line);
      return res;
    }

    const side = sideOf(market, row.pick);
    let pickedHome;
    if (teamMatches(side, [g.home])) pickedHome = true;
    else if (teamMatches(side, [g.away])) pickedHome = false;
    else return null;
    const margin = pickedHome ? home - away : away - home;
    let preMargin = null;
    if (proj.homeMargin !== undefined) preMargin = pickedHome ? proj.homeMargin : -proj.homeMargin;
    else if (proj.winPct) {
      const p = teamMatches(proj.winPct.team, [side]) ? proj.winPct.p : 1 - proj.winPct.p;
      // Invert the normal win probability to a margin.
      const sd = MARGIN_SD[sport] || 12;
      preMargin = sport === 'nhl' ? (p - 0.5) * 4 : invNorm(clamp(p, 0.01, 0.99)) * sd;
    }
    const pickedName = side;
    res.projection = preMargin === null ? 'Pregame projection unavailable'
      : 'Pregame model: ' + (preMargin > 0 ? pickedName + ' by ' + preMargin.toFixed(1) : preMargin < 0 ? pickedName + ' by ' + preMargin.toFixed(1) : 'pick\'em')
        + (proj.winPct ? ' · ' + Math.round((teamMatches(proj.winPct.team, [side]) ? proj.winPct.p : 1 - proj.winPct.p) * 100) + '% to win' : '');

    if (sport === 'nhl') {
      const f2 = f === null ? 0 : f;
      const totalGoals = 6.0;
      const homeIsPicked = pickedHome ? loggedHomeIsEspnHome : !loggedHomeIsEspnHome;
      const hp = preMargin === null ? 0.5 : clamp(0.5 + (loggedHomeIsEspnHome ? preMargin : -preMargin) / 4, 0.2, 0.8);
      const hRem = totalGoals * f2 * hp, aRem = totalGoals * f2 * (1 - hp);
      const probs = hockeyProbs({homeScore: game.home.score, awayScore: game.away.score, homeRemaining: hRem, awayRemaining: aRem});
      const pickedIsHome = pickedHome ? loggedHomeIsEspnHome : !loggedHomeIsEspnHome;
      if (market === 'Moneyline') {
        const pw = pickedIsHome ? probs.home : probs.away;
        res.p = pw + 0.5 * probs.tie; // overtime/shootout roughly a coin flip
      } else if (line !== null) {
        // Puck line: enumerate not needed; approximate with normal on margin.
        res.p = spreadProb({currentMargin: margin, pregameMargin: preMargin || 0, fraction: f2, line, sd: MARGIN_SD.nhl});
      }
      res.status = market === 'Moneyline' ? (margin > 0 ? 'win' : margin < 0 ? 'loss' : 'push') : currentStatusSpread(margin, line || 0);
      res.marginToFlip = market === 'Moneyline' ? Math.abs(margin) : Math.abs(margin + (line || 0));
      return res;
    }

    const sd = MARGIN_SD[sport] || 12;
    if (market === 'Moneyline') {
      res.p = preMargin === null ? null : moneylineProb({currentMargin: margin, pregameMargin: preMargin, fraction: f, sd});
      res.status = margin > 0 ? 'win' : (margin < 0 ? 'loss' : 'push');
      res.marginToFlip = Math.abs(margin);
    } else if (market === 'Spread' && line !== null) {
      res.p = preMargin === null ? null : spreadProb({currentMargin: margin, pregameMargin: preMargin, fraction: f, line, sd});
      res.status = currentStatusSpread(margin, line);
      res.marginToFlip = Math.abs(margin + line);
    }
    res.detail = 'Margin for ' + pickedName + ': ' + (margin > 0 ? '+' : '') + margin;
    return res;
  }

  function invNorm(p) {
    // Acklam's approximation.
    const a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00];
    const b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01];
    const c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00];
    const d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00];
    const pl = 0.02425;
    let q, r;
    if (p < pl) { q = Math.sqrt(-2 * Math.log(p)); return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1); }
    if (p <= 1 - pl) { q = p - 0.5; r = q * q; return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1); }
    q = Math.sqrt(-2 * Math.log(1 - p)); return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }

  function evaluateTennis(row, m) {
    const g = splitGame(row.game);
    const side = sideOf('Moneyline', row.pick);
    const picked = m.players.find(p => teamMatches(side, [p.name]) || norm(p.name).split(' ').slice(-1)[0] === norm(side).split(' ').slice(-1)[0]);
    const other = m.players.find(p => p !== picked);
    const res = {clock: clockLabel(m.status), p: null, projection: '', status: null};
    const proj = parseProjection(row);
    if (proj.winPct) res.projection = 'Pregame model: ' + proj.winPct.team + ' ' + Math.round(proj.winPct.p * 100) + '%';
    if (!picked || !other) return res;
    const n = Math.max(picked.lines.length, other.lines.length);
    let ps = 0, os = 0;
    const sets = [];
    for (let i = 0; i < n; i++) {
      const a = picked.lines[i], b = other.lines[i];
      if (a == null || b == null) continue;
      sets.push(a + '-' + b);
      const last = i === n - 1 && stateOf(m.status) === 'in';
      if (!last) { if (a > b) ps++; else if (b > a) os++; }
    }
    res.scoreText = {tennis: picked.name + ' ' + (sets.join(', ') || 'no games yet') + ' ' + other.name};
    res.status = ps > os ? 'win' : (ps < os ? 'loss' : 'push');
    res.detail = 'Sets ' + ps + '-' + os + ' (' + picked.name + ')';
    res.marginToFlip = ps === os ? 0 : 99;
    return res;
  }

  function propInfo(row) {
    const m = String(row.pick || '').match(/^(.*?)\s+(Over|Under)\s+([+-]?\d+(?:\.\d+)?)\s*$/i);
    if (!m) return null;
    return {player: m[1].trim(), side: m[2].toLowerCase()};
  }
  function normPlayer(s) {
    return norm(s).split(' ').filter(w => !['jr', 'sr', 'ii', 'iii', 'iv'].includes(w)).join(' ');
  }
  const PROP_LABEL = {Points: 'PTS', Rebounds: 'REB', Assists: 'AST'};

  function evaluateProp(row, found, summary) {
    const info = propInfo(row);
    if (!info) return null;
    const sport = 'nba';
    const f = fractionRemaining(sport, found.game.status);
    const proj = parseProjection(row);
    const line = num(row.line);
    const res = {clock: clockLabel(found.game.status), fraction: f, p: null, status: null, projection: '', detail: ''};
    const g = splitGame(row.game);
    const hs = found.game.home.score, as = found.game.away.score;
    res.scoreText = found.swapped
      ? {away: g.away, home: g.home, awayScore: hs, homeScore: as}
      : {away: g.away, home: g.home, awayScore: as, homeScore: hs};
    res.projection = proj.prop === undefined ? 'Pregame projection unavailable'
      : 'Pregame projection ' + proj.prop.toFixed(1) + (proj.projMinutes ? ' in ' + proj.projMinutes.toFixed(1) + ' min' : '');
    if (!summary) { res.detail = 'Box score unavailable'; return res; }
    let stat = null, mins = null, dnp = false, seen = false;
    const label = PROP_LABEL[row.market];
    for (const team of ((summary.boxscore || {}).players) || []) {
      for (const st of team.statistics || []) {
        const labels = st.labels || st.names || [];
        if (!label || !labels.includes(label)) continue;
        for (const a of st.athletes || []) {
          if (normPlayer((a.athlete || {}).displayName) !== normPlayer(info.player)) continue;
          seen = true;
          const stats = a.stats || [];
          dnp = !!a.didNotPlay || !stats.length;
          if (!dnp) {
            stat = num(stats[labels.indexOf(label)]);
            mins = num(String(stats[labels.indexOf('MIN')] || '').split(':')[0]);
          }
        }
      }
    }
    if (!seen) { res.detail = 'Player not found in box score yet'; return res; }
    if (dnp) { stat = 0; mins = 0; }
    if (stat === null) { res.detail = 'Stat unavailable'; return res; }
    const pp = propProjection({current: stat, minutesPlayed: mins || 0, projMinutes: proj.projMinutes || 30, pregameProj: proj.prop === undefined ? line : proj.prop, gameFraction: f});
    res.p = line === null ? null : propProb({current: stat, projected: pp.projected, line, side: info.side, market: row.market, remainingShare: pp.remainingShare});
    // If the game ended now: the over needs the stat already past the line.
    if (stat > line) { res.status = info.side === 'over' ? 'win' : 'loss'; res.decided = true; }
    else if (stat === line) res.status = 'push';
    else res.status = info.side === 'over' ? 'loss' : 'win';
    res.detail = info.player + ': ' + stat + ' ' + row.market.toLowerCase() + ' in ' + (mins || 0) + ' min · pace for ' + pp.projected.toFixed(1)
      + (dnp ? ' · has not played' : '');
    res.marginToFlip = Math.abs(pp.projected - line);
    res.propClose = Math.abs(stat - line) <= 1 && pp.remainingShare < 0.25;
    return res;
  }

  const TD_CATEGORIES = ['rushing', 'receiving', 'kickReturns', 'puntReturns', 'defensive', 'interceptions'];
  /* NFL anytime TD: already scored -> won; otherwise scale the pregame chance
     ("Model 32%") by the fraction of the game remaining, Poisson style. */
  function evaluateTD(row, found, summary) {
    const m = String(row.pick || '').match(/^(.*?)\s+Anytime TD\s*$/);
    if (!m) return null;
    const player = m[1].trim();
    const f = fractionRemaining('nfl', found.game.status);
    const res = {clock: clockLabel(found.game.status), fraction: f, p: null, status: null, projection: '', detail: ''};
    const g = splitGame(row.game);
    const hs = found.game.home.score, as = found.game.away.score;
    res.scoreText = found.swapped
      ? {away: g.away, home: g.home, awayScore: hs, homeScore: as}
      : {away: g.away, home: g.home, awayScore: as, homeScore: hs};
    const mm = String(row.note || '').match(/Model (\d+(?:\.\d+)?)%/);
    const pre = mm ? Number(mm[1]) / 100 : null;
    res.projection = pre === null ? 'Pregame model probability unavailable' : 'Pregame model ' + (pre * 100).toFixed(0) + '% to score';
    if (!summary) { res.detail = 'Box score unavailable'; return res; }
    let tds = 0, seen = false;
    for (const team of ((summary.boxscore || {}).players) || []) {
      for (const st of team.statistics || []) {
        const labels = st.labels || st.names || [];
        for (const a of st.athletes || []) {
          if (normPlayer((a.athlete || {}).displayName) !== normPlayer(player)) continue;
          seen = true;
          if (TD_CATEGORIES.includes(st.name) && labels.includes('TD')) {
            const v = num((a.stats || [])[labels.indexOf('TD')]);
            tds += v || 0;
          }
        }
      }
    }
    if (tds > 0) {
      res.status = 'win'; res.decided = true; res.p = 1;
      res.detail = player + ': ' + tds + ' TD scored';
      return res;
    }
    res.status = 'loss';
    if (pre !== null && f !== null && pre < 1) {
      const lam = -Math.log(1 - pre);
      res.p = 1 - Math.exp(-lam * f);
    }
    res.detail = player + ': no TD yet' + (seen ? '' : ' (not in box score yet)')
      + (f !== null ? ' · ' + Math.round(f * 100) + '% of game left' : '');
    res.marginToFlip = 1;
    return res;
  }

  // Color follows the live chance to hit. With no live chance (tennis), fall back to the current state.
  function colorOf(ev, sport, market) {
    if (!ev || !ev.status) return 'grey';
    if (ev.decided) return ev.status === 'win' ? 'green' : 'red';
    const p = ev.p;
    if (p !== null && p !== undefined && Number.isFinite(p)) {
      if (p >= 0.6) return 'green';
      if (p <= 0.4) return 'red';
      return 'yellow';
    }
    if (ev.status === 'push') return 'yellow';
    return ev.status === 'win' ? 'green' : 'red';
  }
  function currentStateLabel(ev) {
    if (!ev || !ev.status) return 'No live data';
    if (ev.status === 'win') return 'Ahead now';
    if (ev.status === 'loss') return 'Behind now';
    return 'Tied / push now';
  }

  // ---------------------------------------------------------------- data load
  let picksCache = [];
  async function loadPicks() {
    const res = await fetch(base + 'picks/picks.csv?v=' + Date.now(), {cache: 'no-store'});
    if (!res.ok) throw new Error('picks unavailable');
    picksCache = parseCSV(await res.text());
    return picksCache;
  }

  function candidates(rows) {
    const now = Date.now();
    return rows.filter(r => {
      if (String(r.flag || '').trim()) return false;
      if (String(r.result || '').trim()) return false;
      if (league && String(r.league || '').trim().toLowerCase() !== league) return false;
      const t = Date.parse(r.event_start_time || '');
      return Number.isFinite(t) && t <= now && now - t < 8 * 3600000;
    });
  }

  async function loadScores(rows) {
    const need = {};
    rows.forEach(r => {
      const lg = String(r.league || '').toLowerCase();
      const sport = sportOf(lg);
      const t = Date.parse(r.event_start_time || '');
      const days = [etDay(t, 0)];
      (need[sport] = need[sport] || new Set());
      days.forEach(d => need[sport].add(d));
    });
    const scores = {team: {}, tennis: []};
    const jobs = [];
    Object.keys(need).forEach(sport => {
      need[sport].forEach(day => {
        if (sport === 'tennis') {
          ['atp', 'wta'].forEach(tour => jobs.push(
            espn('tennis/' + tour + '/scoreboard?dates=' + day).then(d => { scores.tennis.push(...tennisMatches(d)); }).catch(() => {})
          ));
        } else if (ESPN_PATH[sport]) {
          const group = ESPN_GROUP[sport] ? '&groups=' + ESPN_GROUP[sport] : '';
          jobs.push(espn(ESPN_PATH[sport] + '/scoreboard?dates=' + day + '&limit=400' + group)
            .then(d => { (scores.team[sport] = scores.team[sport] || []).push(...scoreboardGames(d, sport)); })
            .catch(() => {}));
        }
      });
    });
    await Promise.all(jobs);
    return scores;
  }

  async function build() {
    const rows = candidates(picksCache);
    if (!rows.length) return {live: [], rows};
    const scores = await loadScores(rows);
    const summaries = {};
    const live = [];
    for (const row of rows) {
      const lg = String(row.league || '').toLowerCase();
      try {
        if (lg === 'tennis') {
          const m = findTennis(scores.tennis, row);
          if (!m || stateOf(m.status) !== 'in') continue;
          live.push({row, ev: evaluateTennis(row, m), sport: 'tennis'});
          continue;
        }
        const sport = sportOf(lg);
        const found = findTeamGame(scores.team[sport] || [], row);
        if (!found || stateOf(found.game.status) !== 'in') continue;
        if (lg === 'nfl-td') {
          if (!(found.game.id in summaries)) {
            try { summaries[found.game.id] = await espn('football/nfl/summary?event=' + found.game.id); }
            catch (e) { summaries[found.game.id] = null; }
          }
          const ev = evaluateTD(row, found, summaries[found.game.id]);
          if (ev) live.push({row, ev, sport});
          continue;
        }
        if (lg === 'nba-props') {
          if (!(found.game.id in summaries)) {
            try { summaries[found.game.id] = await espn('basketball/nba/summary?event=' + found.game.id); }
            catch (e) { summaries[found.game.id] = null; }
          }
          const ev = evaluateProp(row, found, summaries[found.game.id]);
          if (ev) live.push({row, ev, sport});
          continue;
        }
        const ev = evaluateTeamPick(row, found);
        if (ev) live.push({row, ev, sport});
      } catch (e) { /* skip a pick that cannot be evaluated */ }
    }
    live.sort((a, b) => Date.parse(a.row.event_start_time) - Date.parse(b.row.event_start_time));
    return {live, rows};
  }

  function gradedTodayUnits(rows, onlyLeague) {
    const today = dayET(Date.now());
    let units = 0, n = 0;
    rows.forEach(r => {
      if (String(r.flag || '').trim()) return;
      if (onlyLeague && String(r.league || '').toLowerCase() !== onlyLeague) return;
      const result = String(r.result || '').trim().toLowerCase();
      const t = Date.parse(r.event_start_time || '');
      if (!Number.isFinite(t) || dayET(t) !== today) return;
      if (result === 'win' || result === 'w') { units += unitsIfEnded('win', r.odds); n++; }
      else if (result === 'loss' || result === 'l') { units -= 1; n++; }
      else if (result === 'push' || result === 'p') { n++; }
    });
    return {units, n};
  }

  function pickLabel(row) {
    let pick = String(row.pick || '');
    const line = num(row.line);
    if (row.market !== 'Moneyline' && row.market !== 'Anytime TD' && line !== null) {
      const m = pick.match(/([+-]?\d+(?:\.\d+)?)\s*$/);
      if (!m || Number(m[1]) !== line) pick += ' (' + (row.market === 'Spread' ? (line > 0 ? '+' : '') + line : line) + ')';
    }
    return pick;
  }

  function render(live) {
    section.replaceChildren();
    if (!live.length) { section.hidden = true; return; }
    section.hidden = false;
    const h = el('h2');
    h.appendChild(el('span', 'live-dot'));
    h.appendChild(document.createTextNode('Live plays'));
    section.appendChild(h);
    const updated = new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit'}).format(new Date());
    section.appendChild(el('div', 'live-sub', live.length + ' play' + (live.length === 1 ? '' : 's') + ' in progress · updated ' + updated + ' ET · refreshes every 45 seconds · chances are estimates'));

    let nowUnits = 0, expUnits = 0, expCount = 0;
    const cards = [];
    live.forEach(({row, ev, sport}) => {
      const color = colorOf(ev, sport, row.market);
      const card = el('div', 'live-card ' + color + (ev.decided ? ' decided' : ''));
      const title = el('div', 'live-pick');
      const odds = fmtOdds(row.odds);
      title.appendChild(el('span', '', pickLabel(row) + (odds ? ' (' + odds + ')' : '')));
      const grade = String(row.grade || '').trim().toUpperCase();
      if (['A+', 'A', 'A-', 'B+', 'B', 'B-', 'C+', 'C', 'C-'].includes(grade)) title.appendChild(el('span', 'grade', grade));
      const st = el('span', 'live-status', currentStateLabel(ev));
      title.appendChild(st);
      card.appendChild(title);
      const meta = (league ? '' : String(row.league || '').toUpperCase() + ' · ') + String(row.game || '') + ' · ' + String(row.market || '');
      card.appendChild(el('div', 'live-game', meta));

      const score = el('div', 'live-score');
      if (ev.scoreText && ev.scoreText.tennis) score.appendChild(el('b', '', ev.scoreText.tennis));
      else if (ev.scoreText) {
        score.appendChild(document.createTextNode(ev.scoreText.away + ' '));
        score.appendChild(el('b', '', String(ev.scoreText.awayScore)));
        score.appendChild(document.createTextNode(' @ ' + ev.scoreText.home + ' '));
        score.appendChild(el('b', '', String(ev.scoreText.homeScore)));
      } else score.appendChild(document.createTextNode('Score unavailable'));
      if (ev.clock) score.appendChild(el('span', 'live-clock', ev.clock));
      card.appendChild(score);
      if (ev.detail) card.appendChild(el('div', 'live-line', ev.detail));
      if (ev.projection) card.appendChild(el('div', 'live-line', ev.projection));

      const p = ev.p;
      const chance = el('div', 'live-line');
      chance.appendChild(document.createTextNode('Live chance to hit: '));
      chance.appendChild(el('b', '', pctText(p)));
      card.appendChild(chance);
      const bar = el('div', 'live-bar');
      const fill = el('span', p === null || p === undefined ? 'grey' : color);
      fill.style.width = (p === null || p === undefined ? 0 : Math.round(p * 100)) + '%';
      bar.appendChild(fill);
      card.appendChild(bar);

      const ended = ev.status ? unitsIfEnded(ev.status, row.odds) : null;
      const exp = expectedUnits(p === undefined ? null : p, row.odds);
      if (ended !== null) nowUnits += ended;
      if (exp !== null) { expUnits += exp; expCount++; }
      const u = el('div', 'live-units');
      u.textContent = 'If it ended now: ' + (ended === null ? '—' : signed(ended) + (ev.status === 'win' ? ' (ahead)' : ev.status === 'loss' ? ' (behind)' : ' (push)'))
        + ' · Expected: ' + (exp === null ? '—' : signed(exp)) + ' · Stake 1u';
      card.appendChild(u);
      cards.push(card);
    });

    const today = gradedTodayUnits(picksCache, league);
    const summary = el('div', 'live-summary');
    const metric = (k, v, n) => {
      const m = el('div', 'live-metric');
      m.appendChild(el('div', 'k', k));
      const val = el('div', 'v ' + (v > 0 ? 'pos' : v < 0 ? 'neg' : ''), signed(v));
      m.appendChild(val);
      if (n) m.appendChild(el('div', 'n', n));
      return m;
    };
    summary.appendChild(metric('If all ended now', nowUnits, '1u flat per play'));
    summary.appendChild(metric('Expected units', expUnits, expCount + ' play' + (expCount === 1 ? '' : 's') + ' with a live chance'));
    summary.appendChild(metric('Projected day', today.units + expUnits, (league ? league.toUpperCase() + ' today graded ' : 'All sports today graded ') + signed(today.units) + ' (' + today.n + ') + live expected'));
    section.appendChild(summary);
    cards.forEach(c => section.appendChild(c));
  }

  let busy = false;
  async function refresh(reloadPicks) {
    if (busy) return;
    busy = true;
    try {
      if (reloadPicks || !picksCache.length) await loadPicks();
      const {live} = await build();
      render(live);
    } catch (e) {
      // Leave the previous view in place.
    } finally {
      busy = false;
    }
  }
  refresh(true);
  setInterval(() => { if (!document.hidden) refresh(false); }, REFRESH_MS);
  setInterval(() => { if (!document.hidden) refresh(true); }, 5 * 60 * 1000);
})(typeof window !== 'undefined' ? window : globalThis);
