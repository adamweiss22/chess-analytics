import { Chessground } from 'https://cdn.jsdelivr.net/npm/chessground@9.1.1/+esm';

// ---------- grades ----------
const GRADES = [
  ['Only move', '□', 'g-only', "the engine's choice, and every other move was much worse"],
  ['Best', '★', 'g-best', "the engine's top choice"],
  ['Excellent', '✓', 'g-excellent', 'lost under 2 points of winning chances'],
  ['Good', '○', 'g-good', 'lost under 5 points'],
  ['Inaccuracy', '?!', 'g-inacc', 'lost 10+ points'],
  ['Mistake', '?', 'g-mistake', 'lost 20+ points'],
  ['Blunder', '??', 'g-blunder', 'lost 30+ points'],
];
const G = Object.fromEntries(GRADES.map(([name, glyph, cls, desc]) => [name, { glyph, cls, desc }]));

// ---------- helpers ----------
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : '';
const winWhite = cp => 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * cp)) - 1);
const sq = uci => [uci.slice(0, 2), uci.slice(2, 4)];
const turnOf = fen => fen.split(' ')[1] === 'w' ? 'white' : 'black';
const moveLabel = m => `${m.move_number}${m.color === 'white' ? '.' : '...'}${m.san}`;
function fmtEval(cp, mate) {
  if (mate === 0) return cp > 0 ? '1-0' : cp < 0 ? '0-1' : '½';
  if (mate != null) return `#${mate}`;
  const v = cp / 100;
  return (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(2);
}
function fmtClock(s) {
  if (s == null) return '';
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${m}:${String(r).padStart(2, '0')}`;
}
function fmtTC(tc, cls) {
  if (!tc) return '';
  if (cls === 'daily') { const d = +tc.split('/')[1] / 86400; return `${d} day${d === 1 ? '' : 's'}/move`; }
  const [base, inc] = tc.split('+');
  const mins = +base / 60;
  return `${Number.isInteger(mins) ? mins : mins.toFixed(1)}+${inc || 0}`;
}
const fmtDate = t => new Date(t * 1000).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
const fmtDateShort = t => new Date(t * 1000).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
const glyph = g => g && G[g] ? `<span class="glyph ${G[g].cls}" title="${esc(g)}">${G[g].glyph}</span>` : '';
const api = async (path, opts) => { const r = await fetch(path, opts); if (!r.ok) throw new Error(r.status); return r.json(); };

// ---------- state ----------
const S = { games: [], known: null, fresh: new Set(), detail: null, idx: 0, orientation: 'white', explore: null, pollTimer: null };
let hint = false;
try { hint = localStorage.getItem('hint') === '1'; } catch { }
$('showHint').checked = hint;

const cg = Chessground($('board'), {
  viewOnly: true, coordinates: true, animation: { enabled: true, duration: 160 },
  drawable: { enabled: false, visible: true }, highlight: { lastMove: true, check: true },
});

// ---------- game list ----------
async function loadGames() {
  let games;
  try { games = await api('/api/games'); } catch { return; }
  if (S.known) games.forEach(g => { if (!S.known.has(g.game_id)) S.fresh.add(g.game_id); });
  S.known = new Set(games.map(g => g.game_id));
  S.games = games;
  renderList();
  if (!S.detail && !location.hash && games.length) location.hash = `#/g/${games[0].game_id}`;
}
function renderList() {
  const q = $('search').value.trim().toLowerCase(), cls = $('fClass').value, onlyA = $('fAnalysed').checked;
  const cur = S.detail?.game.game_id;
  const rows = S.games.filter(g =>
    (!cls || g.time_class === cls) && (!onlyA || g.plies) &&
    (!q || (g.opponent || '').toLowerCase().includes(q) || (g.opening_family || '').toLowerCase().includes(q)));
  const shown = rows.slice(0, 400);
  $('gameList').innerHTML = shown.length ? shown.map(g => {
    const errs = g.my_grades ? (g.my_grades.Blunder || 0) : null;
    const acc = g.plies ? `${Math.round(g.my_accuracy)}%` : (g.requested ? 'queued' : '');
    return `<li data-id="${g.game_id}" class="${g.game_id === cur ? 'active' : ''} ${S.fresh.has(g.game_id) ? 'fresh' : ''}" title="${esc(g.opening_family)}">
      <span class="res ${g.outcome}" aria-label="${g.outcome}">${g.outcome === 'win' ? 'W' : g.outcome === 'loss' ? 'L' : 'D'}</span>
      <span class="opp">${esc(g.opponent)} <span class="muted">${g.opp_rating ?? ''}</span></span>
      <span class="acc">${acc}</span>
      <span class="sub">${cap(g.time_class)} · ${fmtDateShort(g.end_time)} · ${esc(g.opening_family)}${errs ? ` · ${errs} blunder${errs > 1 ? 's' : ''}` : ''}${g.plies ? '' : ' · not analysed'}</span>
    </li>`;
  }).join('') + (rows.length > shown.length ? `<li class="list-empty">${rows.length - shown.length} more — narrow the search</li>` : '')
    : `<li class="list-empty">No games match.</li>`;
}
$('gameList').addEventListener('click', e => {
  const li = e.target.closest('li[data-id]');
  if (li) location.hash = `#/g/${li.dataset.id}`;
});
['search', 'fClass', 'fAnalysed'].forEach(id => $(id).addEventListener('input', renderList));

// ---------- loading one game ----------
async function openGame(id, keepIdx = false) {
  let d;
  try { d = await api(`/api/games/${id}`); } catch { $('gameHead').innerHTML = '<h2>Game not found</h2>'; return; }
  const same = S.detail?.game.game_id === id;
  S.detail = d;
  S.fresh.delete(id);
  if (!same) { S.orientation = d.game.my_color; S.explore = null; }
  if (!same || !keepIdx) S.idx = same ? S.idx : 0;
  S.idx = Math.min(S.idx, d.moves.length);
  renderAll();
  renderList();
  document.querySelector('.game-list li.active')?.scrollIntoView({ block: 'nearest' });
  clearTimeout(S.pollTimer);
  if (d.requested && !d.analysis) S.pollTimer = setTimeout(() => openGame(id, true), 2000);
  const listed = S.games.find(g => g.game_id === id);
  if (listed && d.analysis && !listed.plies) loadGames();   // analysis just landed
}
function route() {
  const m = location.hash.match(/^#\/g\/([0-9a-f-]{36})$/);
  if (m) openGame(m[1]);
}
window.addEventListener('hashchange', route);

// ---------- rendering ----------
const analysed = () => !!(S.detail?.analysis && S.detail.analysis.plies);
function evalAt(i) {
  const mv = S.detail.moves;
  if (!analysed() || !mv.length) return null;
  return i === 0 ? { cp: mv[0].eval_before, mate: mv[0].mate_before } : { cp: mv[i - 1].eval_after, mate: mv[i - 1].mate_after };
}

function renderAll() { renderHead(); renderMoves(); renderGraph(); renderPosition(); }

function renderHead() {
  const { game: g, analysis: a } = S.detail;
  const title = `${cap(g.outcome)} vs ${esc(g.opponent)}`;
  const meta = [`${cap(g.time_class)} ${fmtTC(g.time_control, g.time_class)}`, fmtDate(g.end_time), esc(g.opening || g.opening_family),
    `you ${g.my_color} (${g.my_rating ?? '?'}) vs ${g.opp_rating ?? '?'}`, esc(g.termination)].filter(Boolean).join(' · ');
  let counts = '';
  if (a && a.plies) {
    const row = (who, acc, gr) => `<span class="who">${who} <b>${acc == null ? '–' : Math.round(acc) + '%'}</b></span>` +
      GRADES.map(([n]) => `<span class="n">${gr[n] || '·'}</span>`).join('');
    counts = `<div class="counts"><span class="h"></span>${GRADES.map(([n]) => `<span class="h">${glyph(n)}</span>`).join('')}
      ${row('You', a.my_accuracy, a.my_grades)}${row(esc(g.opponent), a.opp_accuracy, a.opp_grades)}</div>`;
  }
  $('gameHead').innerHTML = `<div><h2>${title}</h2><div class="meta">${meta} · <a href="${esc(g.url)}" target="_blank" rel="noopener">chess.com</a></div></div>${counts}`;
  $('gradeLegend').innerHTML = GRADES.map(([n, , , d]) => `<span class="gl" title="${esc(d)}">${glyph(n)} ${n}</span>`).join('');
}

function renderMoves() {
  const mv = S.detail.moves;
  const rows = new Map();
  mv.forEach((m, i) => {
    if (!rows.has(m.move_number)) rows.set(m.move_number, {});
    rows.get(m.move_number)[m.color] = i + 1;
  });
  let html = '';
  for (const [num, r] of rows) {
    html += `<div class="num">${num}.</div>`;
    for (const c of ['white', 'black']) {
      const i = r[c];
      if (!i) { html += '<div class="mv empty"></div>'; continue; }
      const m = mv[i - 1];
      html += `<div class="mv ${m.is_mine ? 'mine' : ''}" data-i="${i}"><span class="san">${esc(m.san)}</span>${glyph(m.grade)}</div>`;
    }
  }
  $('moveList').innerHTML = html;
}
$('moveList').addEventListener('click', e => { const el = e.target.closest('.mv[data-i]'); if (el) go(+el.dataset.i); });

function renderGraph() {
  const box = $('graph');
  if (!analysed()) { box.innerHTML = '<div class="muted" style="font-size:13px">Available once the game is analysed.</div>'; return; }
  const mv = S.detail.moves, n = mv.length, W = Math.max(240, box.clientWidth), H = 120;
  const X = i => (n ? i / n : 0) * W, Y = p => H - p / 100 * H;
  const pts = []; for (let i = 0; i <= n; i++) pts.push([X(i), Y(winWhite(evalAt(i).cp))]);
  const area = `M0 ${H} ` + pts.map(([x, y]) => `L${x.toFixed(1)} ${y.toFixed(1)}`).join(' ') + ` L${W} ${H} Z`;
  const line = pts.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`).join(' ');
  const dots = mv.map((m, i) => (m.is_mine && (m.grade === 'Mistake' || m.grade === 'Blunder'))
    ? `<circle cx="${X(i + 1).toFixed(1)}" cy="${Y(winWhite(m.eval_after)).toFixed(1)}" r="4.5" class="${G[m.grade].cls}" style="fill:var(--${G[m.grade].cls})" stroke="var(--surface)" stroke-width="2"/>` : '').join('');
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="White's winning chances over the game">
    <rect width="${W}" height="${H}" fill="var(--graph-black)"/>
    <path d="${area}" fill="var(--graph-white)"/>
    <path d="${line}" fill="none" stroke="var(--muted)" stroke-width="1"/>
    <line x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}" stroke="var(--muted)" stroke-width="1" stroke-opacity=".6"/>
    <line id="graphCur" x1="0" x2="0" y1="0" y2="${H}" stroke="var(--accent)" stroke-width="2"/>
    ${dots}</svg>`;
  const svg = box.querySelector('svg');
  const idxAt = e => { const r = svg.getBoundingClientRect(); return Math.round(Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * n); };
  svg.addEventListener('click', e => go(idxAt(e)));
  svg.addEventListener('mousemove', e => {
    const i = idxAt(e), t = $('tip');
    if (!i) { t.hidden = true; return; }
    const m = mv[i - 1], ev = evalAt(i);
    t.innerHTML = `<b>${esc(moveLabel(m))}</b> ${m.grade ? `· ${esc(m.grade)}` : ''}<br>${fmtEval(ev.cp, ev.mate)} · White ${Math.round(winWhite(ev.cp))}%`;
    t.hidden = false; t.style.left = (e.clientX + 14) + 'px'; t.style.top = (e.clientY + 14) + 'px';
  });
  svg.addEventListener('mouseleave', () => $('tip').hidden = true);
  moveGraphCursor();
}
function moveGraphCursor() {
  const c = document.getElementById('graphCur'); if (!c) return;
  const n = S.detail.moves.length, W = +c.ownerSVGElement.getAttribute('width');
  const x = (n ? S.idx / n : 0) * W; c.setAttribute('x1', x); c.setAttribute('x2', x);
}

function renderPosition() {
  const mv = S.detail.moves, i = S.idx, m = i ? mv[i - 1] : null;
  // board
  let fen, last, shapes = [];
  if (S.explore) {
    fen = S.explore.fen; last = sq(S.explore.uci);
  } else {
    fen = m ? m.fen_after : S.detail.start_fen;
    last = m ? sq(m.uci) : undefined;
    if (m && m.best_uci && m.best_uci !== m.uci) shapes.push({ orig: sq(m.best_uci)[0], dest: sq(m.best_uci)[1], brush: 'green' });
    const nxt = mv[i];
    if (hint && nxt && nxt.best_uci) shapes.push({ orig: sq(nxt.best_uci)[0], dest: sq(nxt.best_uci)[1], brush: 'blue' });
  }
  const inCheck = S.explore ? /[+#]/.test(S.explore.san) : m ? /[+#]/.test(m.san) : false;
  cg.set({ fen, orientation: S.orientation, turnColor: turnOf(fen), lastMove: last, check: inCheck, drawable: { autoShapes: shapes } });
  // eval bar
  const ev = S.explore ? { cp: S.explore.eval, mate: S.explore.mate } : evalAt(i);
  const bar = $('evalbar');
  bar.classList.toggle('flip', S.orientation === 'black');
  if (ev && ev.cp != null) {
    const w = winWhite(ev.cp);
    $('evalWhite').style.height = w + '%';
    const t = $('evalText');
    t.textContent = ev.mate === 0 ? '' : ev.mate != null ? `M${Math.abs(ev.mate)}` : Math.abs(ev.cp / 100).toFixed(1);
    const whiteAhead = ev.cp >= 0;
    t.style.bottom = whiteAhead ? '3px' : ''; t.style.top = whiteAhead ? '' : '3px';
    t.style.color = whiteAhead ? '#222' : '#eee';
  } else { $('evalWhite').style.height = '50%'; $('evalText').textContent = ''; }
  // explore banner
  $('exploreBar').hidden = !S.explore;
  if (S.explore) $('exploreText').textContent = S.explore.label;
  // move list highlight
  document.querySelectorAll('.mv.cur').forEach(e => e.classList.remove('cur'));
  const cur = document.querySelector(`.mv[data-i="${i}"]`);
  if (cur) {
    cur.classList.add('cur');
    // keep the current move visible inside the list, without scrolling the page
    const box = $('moveList'), top = cur.offsetTop - box.offsetTop;
    if (top < box.scrollTop) box.scrollTop = top - 4;
    else if (top + cur.offsetHeight > box.scrollTop + box.clientHeight) box.scrollTop = top + cur.offsetHeight - box.clientHeight + 4;
  }
  moveGraphCursor();
  $('btnPrev').disabled = $('btnStart').disabled = i === 0 && !S.explore;
  $('btnNext').disabled = $('btnEnd').disabled = i === mv.length && !S.explore;
  $('btnMistake').disabled = $('showHint').disabled = !analysed();
  renderDetail();
}

function renderDetail() {
  const box = $('moveDetail'), d = S.detail, mv = d.moves, i = S.idx;
  if (!analysed()) {
    const queued = d.requested;
    box.innerHTML = `<div class="notice"><p><b>This game hasn't had the move-by-move analysis yet.</b> You can still step through it.</p>
      ${queued ? '<p>Queued: the watcher is analysing it now, usually 10–30 seconds. This page updates by itself.</p>'
        : '<button class="primary" id="btnAnalyse">Analyse this game</button>'}</div>`;
    $('btnAnalyse')?.addEventListener('click', async () => {
      try { await api(`/api/games/${d.game.game_id}/analyse`, { method: 'POST' }); } catch { }
      const g = S.games.find(x => x.game_id === d.game.game_id); if (g) g.requested = true;
      openGame(d.game.game_id, true);
    });
    return;
  }
  if (i === 0) {
    const worst = mv.filter(m => m.is_mine && (m.grade === 'Blunder' || m.grade === 'Mistake'))
      .sort((a, b) => b.win_drop - a.win_drop).slice(0, 5);
    box.innerHTML = `<div class="detail-title">Start of the game</div>
      <div class="detail-row">Step through with ← and →, or press N to jump to your next mistake.</div>
      ${worst.length ? `<div class="detail-row">Your costliest moves:</div><div class="chips" style="margin-top:6px">${worst.map(m =>
        `<button class="chip" data-go="${m.ply}">${glyph(m.grade)} ${esc(moveLabel(m))} <span class="muted">−${Math.round(m.win_drop)}</span></button>`).join('')}</div>`
        : '<div class="detail-row">No mistakes or blunders from you in this game.</div>'}`;
    return;
  }
  const m = mv[i - 1], mine = !!m.is_mine, who = mine ? 'You' : esc(d.game.opponent);
  const g = m.grade && G[m.grade];
  const verdict = m.uci === m.best_uci ? "This was the engine's top choice."
    : `Best was <b>${esc(m.best_san)}</b>.`;
  const spent = m.time_spent != null ? `Took <b>${m.time_spent.toFixed(1)}s</b>${m.clock != null ? ` · ${fmtClock(m.clock)} left` : ''}` : (m.clock != null ? `${fmtClock(m.clock)} left` : '');
  const lines = (m.lines || []).map((l, li) => {
    const played = l.uci === m.uci;
    return `<div class="line"><span class="label">${li === 0 ? 'Engine’s best' : `Option ${li + 1}`}${played ? ' · what was played' : ''}</span>
      <span class="ev">${fmtEval(l.eval, l.mate)}</span>
      <span class="chips">${l.steps.map((s, k) => `<button class="chip ${S.explore && S.explore.li === li && S.explore.k === k ? 'on' : ''}" data-li="${li}" data-k="${k}">${esc(s.san)}</button>`).join('')}</span></div>`;
  }).join('');
  const playedInLines = (m.lines || []).some(l => l.uci === m.uci);
  box.innerHTML = `
    <div class="detail-title">${esc(moveLabel(m))} ${g ? `<span class="badge ${g.cls}">${g.glyph} ${esc(m.grade)}</span>` : ''} <span class="who">${who}</span></div>
    ${g ? `<div class="detail-row muted" style="margin-top:4px">${esc(m.grade)}: ${esc(g.desc)}.</div>` : ''}
    <div class="detail-row">${verdict}</div>
    <div class="detail-row">${mine ? 'Your' : 'Their'} winning chances <b>${Math.round(m.win_before)}%</b> → <b>${Math.round(m.win_after)}%</b>
      · eval <b>${fmtEval(m.eval_before, m.mate_before)}</b> → <b>${fmtEval(m.eval_after, m.mate_after)}</b></div>
    ${spent ? `<div class="detail-row">${spent}</div>` : ''}
    <div class="detail-row" style="margin-top:14px"><b>Engine's top moves here</b> <span class="muted">(evals from White's side; click a move to see the line)</span></div>
    <div class="lines">${lines}</div>
    ${playedInLines ? '' : `<div class="detail-row muted">${who} played <b>${esc(m.san)}</b>, not in the top ${m.lines.length}: ${fmtEval(m.eval_after, m.mate_after)} afterwards.</div>`}`;
}
$('moveDetail').addEventListener('click', e => {
  const goBtn = e.target.closest('[data-go]');
  if (goBtn) return go(+goBtn.dataset.go);
  const chip = e.target.closest('.chip[data-li]');
  if (!chip) return;
  const m = S.detail.moves[S.idx - 1], li = +chip.dataset.li, k = +chip.dataset.k, l = m.lines[li], s = l.steps[k];
  S.explore = { li, k, fen: s.fen, uci: s.uci, san: s.san, eval: k === l.steps.length - 1 ? l.eval : null, mate: l.mate,
    label: `Instead of ${moveLabel(m)}: ${l.steps.slice(0, k + 1).map(x => x.san).join(' ')}` };
  if (S.explore.eval == null) { S.explore.eval = l.eval; }
  renderPosition();
});
$('exploreBack').addEventListener('click', () => { S.explore = null; renderPosition(); });

// ---------- navigation ----------
function go(i) {
  if (!S.detail) return;
  S.explore = null;
  S.idx = Math.max(0, Math.min(S.detail.moves.length, i));
  renderPosition();
}
function nextMistake() {
  const mv = S.detail.moves;
  for (let k = 1; k <= mv.length; k++) {
    const i = (S.idx + k - 1) % mv.length, m = mv[i];
    if (m.is_mine && (m.grade === 'Mistake' || m.grade === 'Blunder')) return go(i + 1);
  }
}
$('btnStart').onclick = () => go(0);
$('btnPrev').onclick = () => S.explore ? (S.explore = null, renderPosition()) : go(S.idx - 1);
$('btnNext').onclick = () => go(S.idx + 1);
$('btnEnd').onclick = () => go(S.detail.moves.length);
$('btnMistake').onclick = nextMistake;
$('btnFlip').onclick = () => { S.orientation = S.orientation === 'white' ? 'black' : 'white'; renderPosition(); };
$('showHint').onchange = e => { hint = e.target.checked; try { localStorage.setItem('hint', hint ? '1' : '0'); } catch { } renderPosition(); };
document.addEventListener('keydown', e => {
  if (!S.detail || e.target.closest('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key;
  if (k === 'ArrowLeft') { e.preventDefault(); $('btnPrev').click(); }
  else if (k === 'ArrowRight') { e.preventDefault(); go(S.idx + 1); }
  else if (k === 'Home') { e.preventDefault(); go(0); }
  else if (k === 'End') { e.preventDefault(); go(S.detail.moves.length); }
  else if (k === 'n' || k === 'N') nextMistake();
  else if (k === 'f' || k === 'F') $('btnFlip').click();
  else if (k === 'Escape' && S.explore) { S.explore = null; renderPosition(); }
});
let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { if (S.detail) { renderGraph(); cg.redrawAll(); } }, 120); });

// ---------- start ----------
await loadGames();
route();
setInterval(loadGames, 15000);
