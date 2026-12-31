/* Per-league record summary shown at the top of each sport board.
 * Loaded by board-live.js on boards only (not on record.html).
 * The calculation helpers below match record.html; tests/test_board_record.js checks that they agree.
 */
(function () {
  'use strict';
  function parseCSV(text) {
    text = String(text || '').replace(/^\uFEFF/, '');
    const records = [];
    let row = [], field = '', quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"') {
          if (text[i + 1] === '"') { field += '"'; i++; }
          else quoted = false;
        } else field += c;
      } else if (c === '"' && field === '') {
        quoted = true;
      } else if (c === ',') {
        row.push(field); field = '';
      } else if (c === '\n' || c === '\r') {
        if (c === '\r' && text[i + 1] === '\n') i++;
        row.push(field); records.push(row);
        row = []; field = '';
      } else {
        field += c;
      }
    }
    if (quoted) throw new Error('Unclosed quoted CSV field');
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

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, c => ({
      '&':'&' + 'amp;', '<':'&' + 'lt;', '>':'&' + 'gt;', '"':'&' + 'quot;', "'":'&#39;'
    })[c]);
  }
  function num(value) {
    if (value == null || String(value).trim() === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  function resultOf(r) {
    const v = String(r.result || '').trim().toLowerCase();
    return ({w:'win', win:'win', l:'loss', loss:'loss', p:'push', push:'push'})[v] || '';
  }
  function signed(n, digits = 2) {
    if (n == null) return '—';
    const v = Number(n.toFixed(digits));
    return (v > 0 ? '+' : '') + v.toFixed(digits);
  }
  function pct(a, b) { return b ? (100 * a / b).toFixed(1) + '%' : '—'; }
  function average(values) {
    return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
  }
  function summarize(rows) {
    const s = {w:0, l:0, p:0, pending:0, units:0, missingOdds:0, clv:[], points:[], ml:[]};
    rows.forEach(r => {
      const result = resultOf(r);
      if (result === 'win') {
        s.w++;
        const odds = num(r.odds);
        if (odds !== null && odds !== 0) s.units += odds > 0 ? odds / 100 : 100 / Math.abs(odds);
        else s.missingOdds++;
      } else if (result === 'loss') {
        s.l++; s.units -= 1;
      } else if (result === 'push') {
        s.p++;
      } else {
        s.pending++;
      }
      const clv = num(r.clv);
      if (clv !== null) {
        s.clv.push(clv);
        if (r.market === 'Moneyline' || r.market === 'Anytime TD') s.ml.push(clv);
        else s.points.push(clv);
      }
    });
    s.record = s.w + '-' + s.l + '-' + s.p;
    s.winPct = pct(s.w, s.w + s.l);
    s.beat = s.clv.filter(v => v > 0).length;
    s.avgPoints = average(s.points);
    s.avgMl = average(s.ml);
    return s;
  }

  const GRADES = ['A+','A','A-','B+','B','B-','C+','C','C-'];
  function gradeOf(r) {
    const g = String(r.grade || '').trim().toUpperCase();
    return GRADES.includes(g) ? g : 'Ungraded';
  }
  // CLV-BEGIN: verdict against the captured closing line only.
  function evImplied(odds) {
    const o = num(odds);
    if (o === null || (o > -100 && o < 100)) return null;
    return o > 0 ? 100 / (o + 100) : -o / (-o + 100);
  }
  function evNoVig(odds, other) {
    const a = evImplied(odds), b = evImplied(other);
    return a !== null && b !== null ? a / (a + b) : null;
  }
  function evVerdict(r) {
    const market = String(r.market || '');
    const league = String(r.league || '').toLowerCase();
    const taken = num(r.line), close = num(r.close_line);
    const stored = num(r.clv);
    const hasClose = close !== null || num(r.close_odds) !== null;
    if (!hasClose) return null;
    let diff = null, unit = '', detail = '', points = null;
    const fmtOdds = o => o === null ? '?' : (o > 0 ? '+' : '') + o;
    const priceDiff = () => {
      const a = evImplied(r.odds), b = evImplied(r.close_odds);
      if (a === null || b === null) return null;
      return (b - a) * 100;
    };

    if (market === 'Moneyline') {
      const takenOdds = num(r.odds) !== null ? num(r.odds) : taken;
      const a = evNoVig(takenOdds, r.ml_opp_odds), b = evNoVig(close, r.close_odds);
      let noVig = a !== null && b !== null;
      let pa = a, pb = b;
      if (!noVig) {
        pa = evImplied(takenOdds);
        pb = evImplied(close !== null ? close : r.close_odds);
      }
      if (pa !== null && pb !== null) {
        diff = (pb - pa) * 100;
        unit = ' pp';
        detail = 'Took ' + fmtOdds(takenOdds) + ', closed ' + fmtOdds(close !== null ? close : num(r.close_odds)) +
          (noVig ? ' (no-vig)' : ' (implied probability)');
      } else if (stored !== null) {
        diff = stored; unit = ' pp';
      }
    } else if (market === 'Spread' || market === 'Total') {
      let lineDiff = null;
      if (taken !== null && close !== null) {
        if (stored !== null) {
          lineDiff = stored;
        } else if (market === 'Total' && /^over\b/i.test(String(r.pick || '').trim())) {
          lineDiff = close - taken;
        } else {
          lineDiff = taken - close;
        }
      } else {
        lineDiff = stored;
      }
      if (lineDiff !== null) {
        points = lineDiff;
        if (Math.abs(lineDiff) > 1e-9) {
          diff = lineDiff; unit = ' pts';
          detail = 'Took ' + (taken === null ? '?' : taken) + ', closed ' + (close === null ? '?' : close);
        } else {
          const moved = priceDiff();
          if (moved !== null) {
            diff = moved; unit = ' pp';
            detail = 'Same line ' + (taken === null ? '' : taken) + '; took ' + fmtOdds(num(r.odds)) +
              ', closed ' + fmtOdds(num(r.close_odds));
          } else if (String(r.odds || '') !== '' && String(r.odds || '') === String(r.close_odds || '')) {
            diff = 0; unit = ' pp';
          }
        }
      }
    } else if (league === 'nfl-td' || market === 'Anytime TD') {
      // Yes-only anytime TD prices: compare the implied probability of the price.
      diff = priceDiff();
      unit = ' pp';
      detail = 'Took ' + fmtOdds(num(r.odds)) + ', closed ' + fmtOdds(num(r.close_odds));
      if (diff === null && stored !== null) diff = stored;
    } else if (league === 'nba-props' || ['Points','Rebounds','Assists'].includes(market)) {
      if (taken !== null && close !== null && Math.abs(taken - close) > 1e-9) {
        // A different prop line: first judge whether the number taken was better.
        const over = /\bOver\b/i.test(String(r.pick || ''));
        diff = over ? close - taken : taken - close;
        unit = ' pts';
        detail = 'Took ' + taken + ', closed ' + close;
      } else {
        diff = priceDiff();
        unit = ' pp';
        detail = 'Took ' + fmtOdds(num(r.odds)) + ', closed ' + fmtOdds(num(r.close_odds));
      }
    } else if (stored !== null) {
      diff = stored; unit = ' pts';
    }
    if (diff === null) return null;
    const cls = diff > 1e-9 ? 'positive' : diff < -1e-9 ? 'negative' : 'even';
    const label = cls === 'positive' ? '+EV' : cls === 'negative' ? '-EV' : 'Even';
    return {cls, label, diff, unit, detail, points};
  }
  function evSummary(allRows) {
    const rows = allRows.filter(r => !(r.flag || '').trim());
    const out = {beat:0, worse:0, even:0, total:0, points:[]};
    rows.forEach(r => {
      const v = evVerdict(r);
      if (!v) return;
      out.total++;
      if (v.cls === 'positive') out.beat++;
      else if (v.cls === 'negative') out.worse++;
      else out.even++;
      if (v.points !== null) out.points.push(v.points);
    });
    out.avgPoints = out.points.length ? out.points.reduce((a, b) => a + b, 0) / out.points.length : null;
    return out;
  }
  // CLV-END
  // DISPLAY-BEGIN
  function lineComparison(r) {
    const market=String(r.market || '');
    const league=String(r.league || '').toLowerCase();
    const odds=o => o===null ? '?' : (o>0 ? '+' : '') + o;
    const plain=n => n===null ? '?' : String(n);
    const spread=n => n===null ? '?' : (n>0 ? '+' : '') + n;
    const line=num(r.line), close=num(r.close_line);
    const price=num(r.odds), closePrice=num(r.close_odds);
    const hasClose=close!==null || closePrice!==null;
    let taken, closed;
    if (market==='Moneyline') {
      taken=odds(price!==null ? price : line);
      closed=odds(close!==null ? close : closePrice);
    } else if (league==='nfl-td' || market==='Anytime TD') {
      taken=odds(price);
      closed=odds(closePrice);
    } else if (league==='nba-props' || ['Points','Rebounds','Assists'].includes(market)) {
      taken=odds(price);
      closed=odds(closePrice);
      if (hasClose && line!==null && close!==null && line!==close) {
        const side=/\bOver\b/i.test(String(r.pick || '')) ? 'O' : /\bUnder\b/i.test(String(r.pick || '')) ? 'U' : '';
        taken=side+' '+plain(line)+' ('+taken+')';
        taken=taken.trim();
        closed=plain(close)+(closePrice!==null ? ' ('+odds(closePrice)+')' : '');
      }
    } else if (market==='Spread') {
      taken=spread(line)+(price!==null ? ' ('+odds(price)+')' : '');
      closed=spread(close)+(closePrice!==null ? ' ('+odds(closePrice)+')' : '');
    } else if (market==='Total') {
      const side=/^over\b/i.test(String(r.pick || '').trim()) ? 'O ' :
        /^under\b/i.test(String(r.pick || '').trim()) ? 'U ' : '';
      taken=side+plain(line);
      closed=plain(close);
      // When totals stay on the same number, prices explain the EV tag.
      if (hasClose && line!==null && line===close && price!==null && closePrice!==null && price!==closePrice) {
        taken+=' ('+odds(price)+')';
        closed+=' ('+odds(closePrice)+')';
      }
    } else {
      taken=plain(line)+(price!==null ? ' ('+odds(price)+')' : '');
      closed=plain(close)+(closePrice!==null ? ' ('+odds(closePrice)+')' : '');
    }
    return 'Took '+taken+' · '+(hasClose ? 'Closed '+closed : 'Close pending');
  }
  // DISPLAY-END


  function dayET(ms) {
    return new Intl.DateTimeFormat('en-CA', {timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date(ms));
  }
  function withROI(s) {
    // Pushes return the stake, so ROI is net units divided by the 1u stakes on wins and losses.
    const risked = s.w + s.l;
    s.roi = risked ? 100 * s.units / risked : null;
    return s;
  }
  function stats(rows) { return withROI(summarize(rows)); }
  function timeOf(v) { const t = Date.parse(v || ''); return Number.isNaN(t) ? 0 : t; }

  function leagueSummary(allRows, league, now) {
    const lg = String(league || '').trim().toLowerCase();
    const rows = allRows.filter(r => !(r.flag || '').trim() && String(r.league || '').trim().toLowerCase() === lg);
    const overall = stats(rows);
    const ev = evSummary(rows);
    const today = dayET(now === undefined ? Date.now() : now);
    const todayRows = rows.filter(r => {
      const t = Date.parse(r.event_start_time || '');
      return resultOf(r) && Number.isFinite(t) && dayET(t) === today;
    });
    let markets = lg === 'nba-props' ? ['Points', 'Rebounds', 'Assists'] : lg === 'nfl-td' ? ['Anytime TD'] : ['Spread', 'Total', 'Moneyline'];
    rows.forEach(r => { const m = String(r.market || ''); if (m && !markets.includes(m)) markets.push(m); });
    if (lg === 'tennis') markets = markets.filter(m => m === 'Moneyline' || rows.some(r => r.market === m));
    const groups = (names, key) => names
      .map(name => ({name, rows: rows.filter(r => key(r) === name)}))
      .filter(g => g.rows.length)
      .map(g => ({name: g.name, s: stats(g.rows)}));
    const recent = rows.map((r, i) => ({r, i})).filter(x => resultOf(x.r))
      .sort((a, b) => timeOf(b.r.event_start_time) - timeOf(a.r.event_start_time) || b.i - a.i)
      .slice(0, 10).map(x => x.r);
    let avgCLV;
    if (lg === 'nba-props') avgCLV = {value: overall.avgPoints, count: overall.points.length, unit: 'stat'};
    else if (lg === 'nfl-td') avgCLV = {value: overall.avgMl, count: overall.ml.length, unit: 'pp'};
    else avgCLV = {value: ev.avgPoints, count: ev.points.length, unit: 'pts'};
    return {
      league: lg, rows, overall, ev, avgCLV,
      today: stats(todayRows),
      grades: groups(GRADES.concat(['Ungraded']), gradeOf),
      markets: groups(markets, r => String(r.market || '')),
      recent
    };
  }

  function cls(n) {
    if (n === null || n === undefined) return '';
    const v = Number(Number(n).toFixed(2));
    return v > 0 ? 'br-pos' : v < 0 ? 'br-neg' : '';
  }
  function units(n) { return '<span class="' + cls(n) + '">' + signed(n) + 'u</span>'; }
  function roi(v) { return v === null ? '—' : '<span class="' + cls(v) + '">' + signed(v, 1) + '%</span>'; }
  function clv(v, n, unit) { return n ? signed(v) + ' ' + unit : '—'; }

  function table(title, label, list) {
    let h = '<h3>' + esc(title) + '</h3>';
    if (!list.length) return h + '<div class="br-muted">No picks yet.</div>';
    h += '<table><thead><tr><th>' + esc(label) + '</th><th>W-L-P</th><th>Win %</th><th>Units</th><th>ROI</th></tr></thead><tbody>';
    list.forEach(g => {
      const name = g.name === 'Moneyline' ? 'ML' : g.name;
      h += '<tr><td>' + esc(name) + '</td><td>' + g.s.record + '</td><td>' + g.s.winPct + '</td><td>' + units(g.s.units) + '</td><td>' + roi(g.s.roi) + '</td></tr>';
    });
    return h + '</tbody></table>';
  }

  function finalText(r) {
    const away = num(r.away_score), home = num(r.home_score);
    if (away === null || home === null) return esc(r.game || '') + ' · Final score unavailable';
    const parts = String(r.game || '').split(' @ ').map(p => p.trim());
    if (parts.length !== 2) return 'Final: ' + esc(r.away_score) + '–' + esc(r.home_score);
    const winner = away === home ? 'Tie' : (away > home ? parts[0] : parts[1]) + ' won';
    return 'Final: ' + esc(parts[0]) + ' ' + esc(r.away_score) + ' – ' + esc(parts[1]) + ' ' + esc(r.home_score) +
      ' · <span class="br-winner">' + esc(winner) + '</span>';
  }

  function recentHTML(r) {
    const result = resultOf(r);
    const label = {win: 'Win', loss: 'Loss', push: 'Push'}[result];
    const v = evVerdict(r);
    const tag = v
      ? '<span class="br-ev ' + v.cls + '" title="' + esc(v.detail) + '">' + esc(v.label) + '</span>'
      : '<span class="br-ev" title="No closing line captured yet">—</span>';
    const one = summarize([r]);
    const t = Date.parse(r.event_start_time || r.timestamp_utc || '');
    const date = Number.isFinite(t) ? new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', month: 'short', day: 'numeric'}).format(new Date(t)) : '';
    let pick = String(r.pick || '');
    const line = num(r.line);
    if (r.market !== 'Moneyline' && line !== null) {
      const m = pick.match(/([+-]?\d+(?:\.\d+)?)\s*$/);
      if (!m || Number(m[1]) !== line) pick += ' (' + (r.market === 'Spread' ? (line > 0 ? '+' : '') + line : line) + ')';
    }
    return '<li><span class="br-dot ' + result + '" role="img" aria-label="' + label + '" title="' + label + '"></span>' +
      '<div class="br-body"><div class="br-row"><div><strong>' + esc(pick) + '</strong> ' +
      (String(r.grade || '').trim() ? '<span class="br-muted">' + esc(r.grade) + '</span> ' : '') + tag + '</div>' +
      '<div class="br-unit">' + units(one.units) + '</div></div>' +
      '<div class="br-muted">' + esc([date, r.market].filter(Boolean).join(' · ')) + '</div>' +
      '<div class="br-muted">' + finalText(r) + '</div>' +
      '<div class="br-muted">' + esc(lineComparison(r)) + '</div></div></li>';
  }

  function renderHTML(d) {
    const s = d.overall, e = d.ev;
    const names = {cbb: 'CBB', nba: 'NBA', nfl: 'NFL', cfb: 'CFB', nhl: 'NHL', tennis: 'Tennis', 'nba-props': 'NBA props', 'nfl-td': 'NFL TD'};
    const name = names[d.league] || d.league.toUpperCase();
    const metric = (k, v) => '<div class="br-metric"><div class="br-k">' + k + '</div><div class="br-v">' + v + '</div></div>';
    let h = '<div class="br-head"><h2>' + esc(name) + ' record</h2><a href="../record.html">Full record</a></div>';
    h += '<div class="br-grid">' +
      metric('W-L-P', s.record) +
      metric('Win %', s.winPct) +
      metric('Units', units(s.units)) +
      metric('ROI', roi(s.roi)) +
      metric('Today', units(d.today.units)) + '</div>';
    const avg = d.league === 'tennis' || (!d.avgCLV.count && s.ml.length)
      ? (s.ml.length ? clv(s.avgMl, s.ml.length, 'pp') : '—')
      : clv(d.avgCLV.value, d.avgCLV.count, d.avgCLV.unit);
    h += '<div class="br-evline"><span class="br-pos">+EV ' + e.beat + '</span> · <span class="br-neg">-EV ' + e.worse +
      '</span> · Even ' + e.even + ' · Beat close ' + pct(e.beat, e.total) + ' · Avg CLV ' + avg + '</div>';
    const tn = d.today.w + d.today.l + d.today.p;
    h += '<details class="br-details"><summary>Show breakdown and recent results</summary><div class="br-content">';
    h += '<div class="br-muted">Today (ET): ' + (tn ? d.today.record + ' · ' + units(d.today.units) : 'no graded plays yet') +
      ' · ' + s.pending + ' pending overall</div>';
    h += '<h3>Closing line value</h3><div class="br-clv">';
    h += '<span class="br-pos">+EV ' + e.beat + '</span> · <span class="br-neg">-EV ' + e.worse + '</span> · Even ' + e.even +
      ' · Beat the close ' + pct(e.beat, e.total) + ' (' + e.beat + ' of ' + e.total + ')</div>';
    const parts = [];
    if (d.league === 'nfl-td') parts.push('Anytime TD ' + clv(s.avgMl, s.ml.length, 'pp'));
    else if (d.league === 'nba-props') parts.push('Props ' + clv(d.avgCLV.value, d.avgCLV.count, 'stat units'));
    else {
      if (d.league !== 'tennis' || d.avgCLV.count) parts.push('Spreads/totals ' + clv(d.avgCLV.value, d.avgCLV.count, 'pts'));
      if (d.league === 'tennis' || s.ml.length || d.markets.some(g => g.name === 'Moneyline')) parts.push('Moneylines ' + clv(s.avgMl, s.ml.length, 'pp'));
    }
    h += '<div class="br-clv">Average CLV: ' + parts.join(' · ') + '</div>';
    h += table(d.league === 'nba-props' ? 'By prop' : 'By market', d.league === 'nba-props' ? 'Prop' : 'Market', d.markets);
    h += table('By grade', 'Grade', d.grades);
    h += '<h3>Recent results</h3>';
    h += d.recent.length ? '<ul class="br-recent">' + d.recent.map(recentHTML).join('') + '</ul>' : '<div class="br-muted">No graded plays yet.</div>';
    h += '<div class="br-muted br-foot">Clean picks only, 1u per play. Win % and ROI exclude pushes. +EV = got a better number than the closing line.</div>';
    h += '</div></details>';
    return h;
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {parseCSV, leagueSummary, renderHTML, evVerdict, lineComparison, summarize};
  }
  if (typeof document === 'undefined') return;

  const anchor = document.getElementById('finalPicks');
  if (!anchor || document.getElementById('boardRecord')) return;
  const league = String(anchor.getAttribute('data-league') || '').trim().toLowerCase();
  if (!league) return;
  const section = document.createElement('section');
  section.id = 'boardRecord';
  section.hidden = true;
  const header = document.querySelector('body > header') || document.querySelector('header');
  if (header && header.parentNode) header.parentNode.insertBefore(section, header.nextSibling);
  else document.body.insertBefore(section, document.body.firstChild);

  const style = document.createElement('style');
  style.textContent =
    '#boardRecord[hidden]{display:none}' +
    '#boardRecord{background:var(--card,#1a1d24);border:1px solid var(--border,#2a2e38);border-radius:10px;padding:12px 14px;margin:0 0 16px;color:var(--text,#e8eaed);overflow-wrap:anywhere}' +
    '#boardRecord .br-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:8px}' +
    '#boardRecord h2{font-size:1rem;font-weight:600}' +
    '#boardRecord a{font-size:.76rem}' +
    '#boardRecord .br-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}' +
    '#boardRecord .br-metric{min-width:0}' +
    '#boardRecord .br-k{color:var(--muted,#9aa0a6);font-size:.68rem}' +
    '#boardRecord .br-v{font-size:.98rem;font-weight:700;font-variant-numeric:tabular-nums;overflow-wrap:normal}' +
    '#boardRecord .br-pos{color:var(--green,#34d399)}#boardRecord .br-neg{color:#f87171}' +
    '#boardRecord .br-evline,#boardRecord .br-muted{color:var(--muted,#9aa0a6);font-size:.75rem;margin-top:3px}' +
    '#boardRecord .br-evline{margin-top:8px}' +
    '#boardRecord summary{cursor:pointer;color:#93c5fd;font-size:.78rem;font-weight:600;margin-top:9px}' +
    '#boardRecord .br-content{margin-top:9px;font-size:.82rem}' +
    '#boardRecord h3{font-size:.86rem;font-weight:600;margin:14px 0 5px}' +
    '#boardRecord table{width:100%;border-collapse:collapse;font-size:.8rem;font-variant-numeric:tabular-nums}' +
    '#boardRecord th,#boardRecord td{text-align:right;padding:5px 3px;border-bottom:1px solid var(--border,#2a2e38)}' +
    '#boardRecord th:first-child,#boardRecord td:first-child{text-align:left}' +
    '#boardRecord th{color:var(--muted,#9aa0a6);font-weight:500}' +
    '#boardRecord .br-recent{list-style:none;padding:0;margin:0}' +
    '#boardRecord .br-recent li{display:flex;gap:9px;padding:9px 0;border-bottom:1px solid var(--border,#2a2e38)}' +
    '#boardRecord .br-dot{display:inline-block;flex:0 0 10px;width:10px;height:10px;border-radius:50%;margin-top:5px;background:#9ca3af}' +
    '#boardRecord .br-dot.win{background:#34d399}#boardRecord .br-dot.loss{background:#ef4444}' +
    '#boardRecord .br-body{flex:1;min-width:0}' +
    '#boardRecord .br-row{display:flex;justify-content:space-between;gap:8px}' +
    '#boardRecord .br-unit{font-weight:700;white-space:nowrap}' +
    '#boardRecord .br-winner{color:var(--text,#e8eaed)}' +
    '#boardRecord .br-ev{display:inline-block;border:1px solid var(--border,#2a2e38);border-radius:5px;padding:0 5px;font-size:.7rem;font-weight:700;color:var(--muted,#9aa0a6)}' +
    '#boardRecord .br-ev.positive{color:#34d399;background:#123d30}#boardRecord .br-ev.negative{color:#f87171;background:#452020}' +
    '#boardRecord .br-foot{margin-top:10px;font-size:.7rem}' +
    '@media(max-width:380px){#boardRecord{padding:10px}#boardRecord .br-grid{gap:3px}#boardRecord .br-v{font-size:.8rem}}';
  document.head.appendChild(style);

  async function load() {
    try {
      const res = await fetch('../picks/picks.csv?v=' + Date.now(), {cache: 'no-store'});
      if (!res.ok) throw new Error('picks unavailable');
      const data = leagueSummary(parseCSV(await res.text()), league);
      const old = section.querySelector('details');
      const open = !!(old && old.open);
      section.innerHTML = renderHTML(data);
      const details = section.querySelector('details');
      const summary = section.querySelector('summary');
      if (details && summary) {
        details.open = open;
        const sync = () => { summary.textContent = details.open ? 'Hide breakdown and recent results' : 'Show breakdown and recent results'; };
        details.addEventListener('toggle', sync);
        sync();
      }
      section.hidden = false;
    } catch (e) {
      // Keep any previously loaded summary; the board itself still works.
    }
  }
  load();
  setInterval(() => { if (!document.hidden) load(); }, 5 * 60 * 1000);
})();
