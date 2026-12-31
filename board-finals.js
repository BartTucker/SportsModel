(function () {
  'use strict';
  const section = document.getElementById('finalPicks');
  if (!section) return;
  const league = section.getAttribute('data-league');

  const style = document.createElement('style');
  style.textContent =
    '#finalPicks{margin-top:22px}' +
    '#finalPicks h2{font-size:1.05rem;font-weight:600}' +
    '#finalPicks .final-sub{color:var(--muted);font-size:.78rem;margin:3px 0 12px}' +
    '.final-card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px;margin-bottom:12px;overflow-wrap:anywhere}' +
    '.final-pick{display:flex;align-items:center;gap:8px;font-size:1.05rem;font-weight:700;color:var(--text);margin-bottom:4px}' +
    '.final-dot{display:inline-block;flex:0 0 11px;width:11px;height:11px;border-radius:50%;vertical-align:middle}' +
    '.final-dot.win{background:#34d399}.final-dot.loss{background:#ef4444}.final-dot.push{background:#9ca3af}' +
    '.final-score{font-size:.9rem;color:var(--muted);margin-top:8px;overflow-wrap:anywhere}' +
    '.final-winner{color:var(--text);font-weight:700}' +
    '.final-winner-note{display:inline-block;margin-left:6px;color:var(--text);font-weight:600}' +
    '.final-result{display:flex;align-items:center;gap:7px;font-size:.82rem;margin-top:5px;font-weight:600}' +
    '.final-result.win{color:#34d399}.final-result.loss{color:#f87171}.final-result.push{color:#9ca3af}';
  document.head.appendChild(style);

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
      } else field += c;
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

  function num(v) {
    if (v == null || String(v).trim() === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  function resultOf(r) {
    const v = String(r.result || '').trim().toLowerCase();
    return ({w:'win', win:'win', l:'loss', loss:'loss', p:'push', push:'push'})[v] || '';
  }
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  const labels = {win:'Pick won', loss:'Pick lost', push:'Pick pushed'};
  function dot(result) {
    const d = el('span', 'final-dot ' + result);
    d.setAttribute('role', 'img');
    d.setAttribute('aria-label', labels[result]);
    d.title = labels[result];
    return d;
  }
  function scoreBlock(r) {
    const score = el('div', 'final-score');
    const away = num(r.away_score), home = num(r.home_score);
    const parts = String(r.game || '').split(' @ ').map(p => p.trim());
    if (away === null || home === null) {
      score.textContent = 'Final score unavailable';
      return score;
    }
    score.appendChild(document.createTextNode('Final: '));
    if (parts.length !== 2) {
      score.appendChild(document.createTextNode(away + '–' + home));
      return score;
    }
    score.appendChild(el('span', away > home ? 'final-winner' : '', parts[0] + ' ' + away));
    score.appendChild(document.createTextNode(' – '));
    score.appendChild(el('span', home > away ? 'final-winner' : '', parts[1] + ' ' + home));
    const winner = away === home ? 'Tie' : '✓ ' + (away > home ? parts[0] : parts[1]) + ' won';
    score.appendChild(document.createTextNode(' '));
    score.appendChild(el('span', 'final-winner-note', winner));
    return score;
  }
  function resultBlock(r) {
    const result = resultOf(r);
    const out = el('div', 'final-result ' + result);
    out.appendChild(dot(result));
    out.appendChild(document.createTextNode(labels[result]));
    return out;
  }
  function timeOf(r) {
    const t = Date.parse(r.event_start_time || r.timestamp_utc || '');
    return Number.isNaN(t) ? 0 : t;
  }
  function dayET(t) {
    return new Intl.DateTimeFormat('en-CA', {timeZone:'America/New_York', year:'numeric', month:'2-digit', day:'2-digit'}).format(new Date(t));
  }

  function render(all) {
    const now = Date.now();
    const clean = all.filter(r =>
      String(r.league || '').trim().toLowerCase() === league &&
      !String(r.flag || '').trim() && resultOf(r));

    // If a finished game is still shown as a board card, annotate that card.
    document.querySelectorAll('.play > .card-final').forEach(e => e.remove());
    document.querySelectorAll('.play').forEach(card => {
      const gameEl = card.querySelector('.game');
      const pickEl = card.querySelector('.pick');
      const details = card.querySelector('.details');
      if (!gameEl || !pickEl || !details) return;
      const gameText = gameEl.textContent.trim();
      const market = details.textContent.split(' · ')[0].trim();
      const pickClone = pickEl.cloneNode(true);
      pickClone.querySelectorAll('.grade').forEach(g => g.remove());
      const pickText = pickClone.textContent.trim();
      const matches = clean.filter(r => {
        const game = String(r.game || '').trim();
        return game && (gameText === game || gameText.startsWith(game + ' · '));
      });
      if (!matches.length) return;
      matches.sort((a, b) => timeOf(b) - timeOf(a));
      const gameMatch = cleanGameMatch(matches, gameText);
      if (!gameMatch) return;
      const exact = matches.find(r => timeOf(r) === timeOf(gameMatch) && r.market === market && pickText.startsWith(String(r.pick || '') + ' ('));
      const box = el('div', 'card-final');
      if (exact) {
        box.appendChild(scoreBlock(exact));
        box.appendChild(resultBlock(exact));
      } else if (card.classList.contains('review')) {
        box.appendChild(scoreBlock(gameMatch));
      } else {
        return;
      }
      card.appendChild(box);
    });

    const recent = clean.map((r, i) => ({r, i})).filter(({r}) => {
      const t = timeOf(r);
      return t && (now - t <= 48 * 60 * 60 * 1000 || dayET(t) === dayET(now));
    }).sort((a, b) =>
      timeOf(b.r) - timeOf(a.r) ||
      String(a.r.game).localeCompare(String(b.r.game)) ||
      a.i - b.i);

    section.replaceChildren();
    section.hidden = false;
    section.appendChild(el('h2', '', 'Final'));
    const sub = el('div', 'final-sub', 'Last 48 hours · ');
    const link = el('a', '', 'Full record');
    link.href = '../record.html';
    sub.appendChild(link);
    section.appendChild(sub);
    if (!recent.length) {
      section.appendChild(el('div', 'final-sub', 'No finished picks in the last 48 hours.'));
      return;
    }
    recent.forEach(({r}) => {
      const result = resultOf(r);
      const card = el('div', 'final-card');
      let pick = String(r.pick || '');
      const line = num(r.line);
      if (r.market !== 'Moneyline' && r.market !== 'Anytime TD' && line !== null) {
        const m = pick.match(/([+-]?\d+(?:\.\d+)?)\s*$/);
        if (!m || Number(m[1]) !== line) {
          pick += ' (' + (r.market === 'Spread' ? (line > 0 ? '+' : '') + line : line) + ')';
        }
      }
      const odds = num(r.odds);
      const title = el('div', 'final-pick');
      title.appendChild(dot(result));
      const name = el('span', '', pick + (odds !== null ? ' (' + (odds > 0 ? '+' : '') + odds + ')' : ''));
      const grade = String(r.grade || '').trim().toUpperCase();
      if (['A+','A','A-','B+','B','B-','C+','C','C-'].includes(grade)) {
        name.appendChild(el('span', 'grade', grade));
      }
      title.appendChild(name);
      card.appendChild(title);
      const when = new Intl.DateTimeFormat('en-US', {
        timeZone:'America/New_York', weekday:'short', month:'short', day:'numeric',
        hour:'numeric', minute:'2-digit'
      }).format(new Date(timeOf(r))) + String.fromCharCode(160) + 'ET';
      card.appendChild(el('div', 'game', String(r.game || '') + ' · ' + when));
      const total = r.market === 'Total' && num(r.away_score) !== null && num(r.home_score) !== null
        ? ' · ' + (num(r.away_score) + num(r.home_score)) + ' total points' : '';
      card.appendChild(el('div', 'details', String(r.market || '') + total));
      card.appendChild(scoreBlock(r));
      const outcome = el('div', 'final-result ' + result, labels[result]);
      card.appendChild(outcome);
      section.appendChild(card);
    });
  }

  function cleanGameMatch(matches, gameText) {
    // Avoid attaching a result from an earlier meeting between the same teams.
    return matches.find(r => {
      const parts = gameText.split(' · ');
      if (parts.length < 2) return false;
      const t = timeOf(r);
      if (!t) return false;
      const d = new Date(t);
      const partsDate = new Intl.DateTimeFormat('en-US', {
        timeZone:'America/New_York', weekday:'short', month:'short', day:'numeric'
      }).formatToParts(d);
      const get = type => (partsDate.find(p => p.type === type) || {}).value;
      return parts[1] === get('weekday') + ' ' + get('month') + ' ' + get('day');
    }) || null;
  }

  const nav = document.querySelector('body > p > a[href="../index.html"]');
  let jump = null;
  if (nav) {
    jump = el('span', '', ' · ');
    const a = el('a', '', 'Final scores ↓');
    a.href = '#finalPicks';
    a.style.color = '#93c5fd';
    jump.appendChild(a);
    jump.hidden = true;
    nav.parentNode.appendChild(jump);
    const updateJump = () => { jump.hidden = !section.querySelector('.final-card'); };
    new MutationObserver(updateJump).observe(section, {childList:true, subtree:true});
  }

  async function load() {
    try {
      const res = await fetch('../picks/picks.csv?v=' + Date.now(), {cache:'no-store'});
      if (!res.ok) throw new Error('Could not load picks');
      render(parseCSV(await res.text()));
    } catch (e) {
      if (section.hidden) {
        section.replaceChildren(el('h2', '', 'Final'), el('div', 'final-sub', 'Could not load final scores. Try refreshing the page.'));
        section.hidden = false;
      }
    }
  }
  load();
  setInterval(() => { if (!document.hidden) load(); }, 5 * 60 * 1000);
})();
