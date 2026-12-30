import { Chessground } from 'https://cdn.jsdelivr.net/npm/chessground@9.1.1/+esm';

// ---------- grades ----------
const GRADES = [
  ['Only move', '□', 'g-only', "the engine's choice, and every other move was much worse", 'was the only move'],
  ['Best', '★', 'g-best', "the engine's top choice", 'is the best move'],
  ['Excellent', '✓', 'g-excellent', 'lost under 2 points of winning chances', 'is excellent'],
  ['Good', '○', 'g-good', 'lost under 5 points of winning chances', 'is good'],
  ['Inaccuracy', '?!', 'g-inacc', 'lost 10 or more points of winning chances', 'is an inaccuracy'],
  ['Mistake', '?', 'g-mistake', 'lost 20 or more points of winning chances', 'is a mistake'],
  ['Blunder', '??', 'g-blunder', 'lost 30 or more points of winning chances', 'is a blunder'],
];
const G = Object.fromEntries(GRADES.map(([name, glyph, cls, desc, phrase]) => [name, { glyph, cls, desc, phrase }]));
const ERR = new Set(['Mistake', 'Blunder']);

// ---------- helpers ----------
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : '';
const winWhite = cp => 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * cp)) - 1);
const sq = uci => [uci.slice(0, 2), uci.slice(2, 4)];
const turnOf = fen => fen.split(' ')[1] === 'w' ? 'white' : 'black';
const moveLabel = m => `${m.move_number}${m.color === 'white' ? '.' : '...'}${m.san}`;
function fmtEval(cp, mate) {
  if (mate === 0) return cp > 0 ? '1-0' : cp < 0 ? '0-1' : '½-½';
  if (mate != null) return mate > 0 ? `#${mate}` : `#−${-mate}`;
  const v = cp / 100;
  return (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(2);
}
function fmtClock(s) {
  if (s == null) return '–';
  const t = Math.max(0, s), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), r = t % 60;
  if (h) return `${h}:${String(m).padStart(2, '0')}:${String(Math.floor(r)).padStart(2, '0')}`;
  return t < 20 ? `${m}:${r.toFixed(1).padStart(4, '0')}` : `${m}:${String(Math.floor(r)).padStart(2, '0')}`;
}
function fmtTC(tc, cls) {
  if (!tc) return '';
  if (cls === 'daily') { const d = +tc.split('/')[1] / 86400; return `${d} day${d === 1 ? '' : 's'}`; }
  const [base, inc] = tc.split('+'), mins = +base / 60;
  return `${Number.isInteger(mins) ? mins : mins.toFixed(1)}+${inc || 0}`;
}
const fmtDate = t => new Date(t * 1000).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
function fmtAgo(t) {
  const d = Math.floor((Date.now() / 1000 - t) / 86400);
  if (d < 1) return new Date(t * 1000).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
  if (d < 7) return new Date(t * 1000).toLocaleDateString('en-US', { weekday: 'short' });
  return new Date(t * 1000).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}
const badge = g => g && G[g] ? `<span class="gb ${G[g].cls}" title="${esc(g)}">${G[g].glyph}</span>` : '';
const api = async (path, opts) => { const r = await fetch(path, opts); if (!r.ok) throw new Error(r.status); return r.json(); };

// ---------- state ----------
const S = { games: [], known: null, fresh: new Set(), cls: '', detail: null, idx: 0, orientation: 'white', explore: null, pollTimer: null };
let hint = false;
try { hint = localStorage.getItem('hint') === '1'; } catch { }
$('showHint').checked = hint;

const cg = Chessground($('board'), {
  viewOnly: true, coordinates: true, animation: { enabled: true, duration: 180 },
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
  const q = $('search').value.trim().toLowerCase(), onlyA = $('fAnalysed').checked, cur = S.detail?.game.game_id;
  const rows = S.games.filter(g => (!S.cls || g.time_class === S.cls) && (!onlyA || g.plies) &&
    (!q || (g.opponent || '').toLowerCase().includes(q) || (g.opening_family || '').toLowerCase().includes(q)));
  const shown = rows.slice(0, 400);
  $('gameList').innerHTML = shown.length ? shown.map(g => {
    const bl = g.my_grades?.Blunder || 0;
    const acc = g.plies ? `<span class="gl-acc">${Math.round(g.my_accuracy)}%</span>`
      : `<span class="gl-acc na">${g.requested ? 'queued' : 'not analysed'}</span>`;
    return `<li data-id="${g.game_id}" class="${g.game_id === cur ? 'active' : ''}" title="${esc(g.opening_family)}">
      <span class="res ${g.outcome}">${g.outcome === 'win' ? 'W' : g.outcome === 'loss' ? 'L' : 'D'}</span>
      <span class="gl-name">${esc(g.opponent)} <span class="rating">${g.opp_rating ?? ''}</span>${S.fresh.has(g.game_id) ? '<span class="new-dot">NEW</span>' : ''}</span>
      ${acc}
      <span class="gl-sub">${cap(g.time_class)} · ${fmtAgo(g.end_time)} · ${esc(g.opening_family)}${bl ? ` · ${bl} blunder${bl > 1 ? 's' : ''}` : ''}</span>
    </li>`;
  }).join('') + (rows.length > shown.length ? `<li class="list-empty">${rows.length - shown.length} more. Narrow the search to see them.</li>` : '')
    : `<li class="list-empty">No games match.</li>`;
}
$('gameList').addEventListener('click', e => { const li = e.target.closest('li[data-id]'); if (li) location.hash = `#/g/${li.dataset.id}`; });
$('search').addEventListener('input', renderList);
$('fAnalysed').addEventListener('change', renderList);
$('fClass').addEventListener('click', e => {
  const b = e.target.closest('button[data-v]'); if (!b) return;
  S.cls = b.dataset.v;
  $('fClass').querySelectorAll('button').forEach(x => x.setAttribute('aria-checked', String(x === b)));
  renderList();
});

// ---------- loading one game ----------
async function openGame(id, refresh = false) {
  let d;
  try { d = await api(`/api/games/${id}`); } catch { $('gameHead').innerHTML = '<h1>Game not found</h1>'; return; }
  const same = S.detail?.game.game_id === id;
  S.detail = d;
  S.fresh.delete(id);
  if (!same) { S.orientation = d.game.my_color; S.explore = null; S.idx = 0; }
  S.idx = Math.min(S.idx, d.moves.length);
  renderAll();
  renderList();
  if (!refresh) document.querySelector('.game-list li.active')?.scrollIntoView({ block: 'nearest' });
  clearTimeout(S.pollTimer);
  if (d.requested && !d.analysis) S.pollTimer = setTimeout(() => openGame(id, true), 2000);
  const listed = S.games.find(g => g.game_id === id);
  if (listed && d.analysis && !listed.plies) loadGames();   // analysis just landed
}
function route() { const m = location.hash.match(/^#\/g\/([0-9a-f-]{36})$/); if (m) openGame(m[1]); }
window.addEventListener('hashchange', route);

// ---------- rendering ----------
const analysed = () => !!(S.detail?.analysis && S.detail.analysis.plies);
function evalAt(i) {
  const mv = S.detail.moves;
  if (!analysed() || !mv.length) return null;
  return i === 0 ? { cp: mv[0].eval_before, mate: mv[0].mate_before } : { cp: mv[i - 1].eval_after, mate: mv[i - 1].mate_after };
}
function clockAt(color, i) {
  const mv = S.detail.moves;
  for (let j = i - 1; j >= 0; j--) if (mv[j].color === color && mv[j].clock != null) return mv[j].clock;
  return S.detail.game.time_class === 'daily' ? null : S.detail.game.base_seconds;
}

function renderAll() { renderHead(); renderMoves(); renderGraph(); renderPosition(); }

function renderHead() {
  const { game: g, analysis: a } = S.detail;
  const tags = [`${cap(g.time_class)} ${fmtTC(g.time_control, g.time_class)}`, fmtDate(g.end_time), g.opening || g.opening_family, cap(g.termination)]
    .filter(Boolean).map(t => `<span class="tag">${esc(t)}</span>`).join('');
  const acc = a && a.plies ? `<div class="acc-duo">
      <div class="acc-box me"><div class="k">Your accuracy</div><div class="v">${Math.round(a.my_accuracy)}%</div></div>
      <div class="acc-box"><div class="k">${esc(g.opponent)}</div><div class="v">${Math.round(a.opp_accuracy)}%</div></div></div>` : '';
  $('gameHead').innerHTML = `<div style="min-width:0">
      <div class="top-title"><span class="pill ${g.outcome}">${cap(g.outcome)}</span><h1>vs ${esc(g.opponent)}</h1></div>
      <div class="meta">${tags}<a class="tag" href="${esc(g.url)}" target="_blank" rel="noopener">Open on chess.com ↗</a></div>
    </div>${acc}`;
  $('gradeLegend').innerHTML = GRADES.map(([n, , , d]) => `<span title="${esc(n)}: ${esc(d)}">${badge(n)}${n}</span>`).join('');
}

function renderPlayers() {
  const { game: g, me } = S.detail, i = S.idx;
  const fen = S.explore ? S.explore.fen : i ? S.detail.moves[i - 1].fen_after : S.detail.start_fen;
  const toMove = turnOf(fen);
  const bar = color => {
    const mine = color === g.my_color, name = mine ? me : g.opponent, rating = mine ? g.my_rating : g.opp_rating;
    return `<span class="avatar ${color}">${esc((name || '?')[0].toUpperCase())}</span>
      <span class="p-name">${esc(name)} <span class="rating">${rating ?? ''}</span>${mine ? '<span class="p-you">YOU</span>' : ''}</span>
      <span class="clock ${toMove === color && !S.explore ? 'to-move' : ''}">${fmtClock(clockAt(color, i))}</span>`;
  };
  const bottom = S.orientation, top = bottom === 'white' ? 'black' : 'white';
  $('playerTop').innerHTML = bar(top);
  $('playerBottom').innerHTML = bar(bottom);
}

function renderMoves() {
  const mv = S.detail.moves, rows = new Map();
  mv.forEach((m, i) => { if (!rows.has(m.move_number)) rows.set(m.move_number, {}); rows.get(m.move_number)[m.color] = i + 1; });
  let html = '';
  for (const [num, r] of rows) {
    html += `<div class="mn">${num}</div>`;
    for (const c of ['white', 'black']) {
      const i = r[c];
      if (!i) { html += '<div class="mv empty"></div>'; continue; }
      const m = mv[i - 1];
      html += `<div class="mv ${m.is_mine ? 'mine' : ''}" data-i="${i}"><span class="san">${esc(m.san)}</span>${badge(m.grade)}</div>`;
    }
  }
  $('moveList').innerHTML = html;
}
$('moveList').addEventListener('click', e => { const el = e.target.closest('.mv[data-i]'); if (el) go(+el.dataset.i); });

function renderGraph() {
  const box = $('graph');
  if (!analysed()) { box.innerHTML = '<div class="empty">Shown once the game is analysed</div>'; return; }
  const mv = S.detail.moves, n = mv.length, W = Math.max(240, box.clientWidth), H = 132;
  const X = i => (n ? i / n : 0) * W, Y = p => 4 + (H - 8) * (1 - p / 100);
  const pts = []; for (let i = 0; i <= n; i++) pts.push([X(i), Y(winWhite(evalAt(i).cp))]);
  const area = `M0 ${H} ` + pts.map(([x, y]) => `L${x.toFixed(1)} ${y.toFixed(1)}`).join(' ') + ` L${W} ${H} Z`;
  const line = pts.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`).join(' ');
  const dots = mv.map((m, i) => (m.is_mine && ERR.has(m.grade))
    ? `<circle cx="${X(i + 1).toFixed(1)}" cy="${Y(winWhite(m.eval_after)).toFixed(1)}" r="4.5" fill="var(--${G[m.grade].cls})" stroke="var(--panel)" stroke-width="2"/>` : '').join('');
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="White's winning chances over the game">
    <rect width="${W}" height="${H}" fill="var(--graph-black)"/>
    <path d="${area}" fill="var(--graph-white)"/>
    <path d="${line}" fill="none" stroke="var(--graph-line)" stroke-width="1.5" stroke-linejoin="round"/>
    <line x1="0" x2="${W}" y1="${Y(50)}" y2="${Y(50)}" stroke="var(--graph-line)" stroke-width="1" stroke-dasharray="0" stroke-opacity=".45"/>
    <line id="graphCur" x1="0" x2="0" y1="0" y2="${H}" stroke="var(--accent)" stroke-width="2"/>
    <circle id="graphDot" r="5" fill="var(--accent)" stroke="var(--panel)" stroke-width="2"/>
    ${dots}</svg>`;
  const svg = box.querySelector('svg');
  svg._pts = pts;
  const idxAt = e => { const r = svg.getBoundingClientRect(); return Math.round(Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * n); };
  svg.addEventListener('click', e => go(idxAt(e)));
  svg.addEventListener('mousemove', e => {
    const i = idxAt(e), t = $('tip');
    if (!i) { t.hidden = true; return; }
    const m = mv[i - 1], ev = evalAt(i);
    t.innerHTML = `<b>${esc(moveLabel(m))}</b> ${m.grade ? `${badge(m.grade)} ${esc(m.grade)}` : ''}<br><span class="muted">${fmtEval(ev.cp, ev.mate)} · White ${Math.round(winWhite(ev.cp))}%</span>`;
    t.hidden = false;
    const w = t.offsetWidth; t.style.left = (e.clientX + 14 + w > innerWidth ? e.clientX - w - 14 : e.clientX + 14) + 'px'; t.style.top = (e.clientY + 14) + 'px';
  });
  svg.addEventListener('mouseleave', () => $('tip').hidden = true);
  moveGraphCursor();
}
function moveGraphCursor() {
  const c = $('graphCur'), d = $('graphDot'); if (!c) return;
  const [x, y] = c.ownerSVGElement._pts[S.idx] || [0, 0];
  c.setAttribute('x1', x); c.setAttribute('x2', x); d.setAttribute('cx', x); d.setAttribute('cy', y);
}

function renderPosition() {
  const mv = S.detail.moves, i = S.idx, m = i ? mv[i - 1] : null;
  let fen, last, shapes = [];
  if (S.explore) { fen = S.explore.fen; last = sq(S.explore.uci); }
  else {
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
  $('evalbar').classList.toggle('flip', S.orientation === 'black');
  const t = $('evalText');
  if (ev && ev.cp != null) {
    $('evalWhite').style.height = winWhite(ev.cp) + '%';
    t.textContent = ev.mate === 0 ? '' : ev.mate != null ? `M${Math.abs(ev.mate)}` : Math.abs(ev.cp / 100).toFixed(1);
    const whiteAhead = ev.cp >= 0;
    t.style.bottom = whiteAhead ? '5px' : ''; t.style.top = whiteAhead ? '' : '5px';
    t.style.color = whiteAhead ? '#1e2430' : '#e8ecf3';
  } else { $('evalWhite').style.height = '50%'; t.textContent = ''; }
  $('exploreBar').hidden = !S.explore;
  if (S.explore) $('exploreText').textContent = S.explore.label;
  // move list
  document.querySelectorAll('.mv.cur').forEach(e => e.classList.remove('cur'));
  const cur = document.querySelector(`.mv[data-i="${i}"]`);
  if (cur) {
    cur.classList.add('cur');
    const box = $('moveList'), top = cur.offsetTop - box.offsetTop;
    if (top < box.scrollTop) box.scrollTop = top - 4;
    else if (top + cur.offsetHeight > box.scrollTop + box.clientHeight) box.scrollTop = top + cur.offsetHeight - box.clientHeight + 4;
  }
  moveGraphCursor();
  $('btnPrev').disabled = $('btnStart').disabled = i === 0 && !S.explore;
  $('btnNext').disabled = $('btnEnd').disabled = i === mv.length && !S.explore;
  $('btnMistake').disabled = $('showHint').disabled = !analysed();
  renderPlayers();
  renderDetail();
}

function winbar(before, after, cls) {
  const lo = Math.min(before, after), hi = Math.max(before, after), lost = after < before;
  return `<div class="winbar"><div class="winbar-labels"><span>Winning chances</span><span><b>${Math.round(before)}%</b> → <b>${Math.round(after)}%</b></span></div>
    <div class="winbar-track"><i style="width:${lo}%;background:var(--accent)"></i>
    <i style="left:${lo}%;width:${hi - lo}%;background:${lost ? `var(--${cls || 'g-good'})` : 'var(--g-best)'};opacity:.85;border-radius:0 99px 99px 0"></i></div></div>`;
}

function renderDetail() {
  const box = $('moveDetail'), linesBox = $('linesCard'), d = S.detail, mv = d.moves, i = S.idx;
  linesBox.hidden = true;
  if (!analysed()) {
    box.innerHTML = `<div class="empty-state"><div class="v-icon">★</div>
      <h3 style="font-size:16px">Not analysed yet</h3>
      ${d.requested ? '<p><span class="spinner"></span>Analysing now. This usually takes 10–30 seconds and the page updates by itself.</p>'
        : `<p>Get the best move, a grade and the engine's top lines for every move.</p><button class="btn btn-primary" id="btnAnalyse">Analyse this game</button>`}</div>`;
    $('btnAnalyse')?.addEventListener('click', async () => {
      try { await api(`/api/games/${d.game.game_id}/analyse`, { method: 'POST' }); } catch { }
      const g = S.games.find(x => x.game_id === d.game.game_id); if (g) g.requested = true;
      openGame(d.game.game_id, true);
    });
    return;
  }
  const a = d.analysis;
  if (i === 0) {
    const row = n => {
      const mine = a.my_grades[n] || 0, opp = a.opp_grades[n] || 0;
      return `<div>${badge(n)} ${n}</div><div class="n ${mine ? '' : 'zero'}">${mine}</div><div class="n ${opp ? '' : 'zero'}">${opp}</div>`;
    };
    const worst = mv.filter(m => m.is_mine && ERR.has(m.grade)).sort((x, y) => y.win_drop - x.win_drop).slice(0, 5);
    box.innerHTML = `<div class="verdict"><div class="v-icon" style="--g:var(--accent)">◎</div>
        <div class="v-title">Game overview</div><div class="v-sub">${mv.length} moves · press N to jump to your next mistake</div></div>
      <div class="ov-grid"><div class="h"></div><div class="h n">You</div><div class="h n">${esc(d.game.opponent)}</div>
        <div><b>Accuracy</b></div><div class="n">${Math.round(a.my_accuracy)}%</div><div class="n">${Math.round(a.opp_accuracy)}%</div>
        ${GRADES.map(([n]) => row(n)).join('')}</div>
      <div class="section-label">Your costliest moves</div>
      ${worst.length ? `<div class="costly">${worst.map(m => `<button data-go="${m.ply}">${badge(m.grade)} <b>${esc(moveLabel(m))}</b>
          <span class="muted">best ${esc(m.best_san)}</span><span class="drop">−${Math.round(m.win_drop)}%</span></button>`).join('')}</div>`
        : '<p class="desc">No mistakes or blunders from you in this game.</p>'}`;
    return;
  }
  const m = mv[i - 1], mine = !!m.is_mine, who = mine ? 'You' : esc(d.game.opponent), g = m.grade && G[m.grade];
  const title = g ? `${esc(m.san)} ${g.phrase}` : `${esc(m.san)} is playable`;
  const spent = m.time_spent != null ? `${m.time_spent.toFixed(1)}s` : '–';
  box.innerHTML = `<div class="verdict">
      <div class="v-icon ${g ? g.cls : 'g-good'}">${g ? g.glyph : '–'}</div>
      <div class="v-title">${title}</div>
      <div class="v-sub">Move ${m.move_number} · ${who}${g ? '' : ' · a small slip, 5–10 points'}</div></div>
    ${winbar(m.win_before, m.win_after, g?.cls)}
    ${m.uci !== m.best_uci ? `<div class="best-row"><span class="lbl">Best was</span><span class="san">${esc(m.best_san)}</span>
      <button class="btn btn-sm" data-li="0" data-k="0">Show it on the board</button></div>` : ''}
    <div class="facts">
      <div class="fact wide"><div class="k">Evaluation (White's side)</div><div class="v">${fmtEval(m.eval_before, m.mate_before)} → ${fmtEval(m.eval_after, m.mate_after)}</div></div>
      <div class="fact"><div class="k">Time spent</div><div class="v">${spent}</div></div>
      <div class="fact"><div class="k">Clock after</div><div class="v">${fmtClock(m.clock)}</div></div>
    </div>`;
  // engine lines
  const lines = m.lines || [];
  if (lines.length) {
    linesBox.hidden = false;
    const playedIn = lines.some(l => l.uci === m.uci);
    linesBox.innerHTML = `<div class="card-head"><h3>Engine lines</h3><span class="muted small">instead of ${esc(moveLabel(m))} · click a move to play it out</span></div>
      ${lines.map((l, li) => `<div class="line"><span class="ev-pill ${l.eval >= 0 ? 'w' : 'b'}">${fmtEval(l.eval, l.mate)}</span>
        <div><div class="line-meta">${li === 0 ? 'Best' : `Option ${li + 1}`}${l.uci === m.uci ? '<span class="played-tag">played</span>' : ''}</div>
        <div class="chips">${l.steps.map((s, k) => `<button class="chip ${S.explore && S.explore.li === li && S.explore.k === k ? 'on' : ''}" data-li="${li}" data-k="${k}">${esc(s.san)}</button>`).join('')}</div></div></div>`).join('')}
      ${playedIn ? '' : `<div class="desc">${who} played <b>${esc(m.san)}</b> (${fmtEval(m.eval_after, m.mate_after)}), which isn't in the top ${lines.length}.</div>`}`;
  }
}
function onDetailClick(e) {
  const goBtn = e.target.closest('[data-go]');
  if (goBtn) return go(+goBtn.dataset.go);
  const el = e.target.closest('[data-li]');
  if (!el) return;
  const m = S.detail.moves[S.idx - 1], li = +el.dataset.li, k = +el.dataset.k, l = m.lines[li], s = l.steps[k];
  S.explore = { li, k, fen: s.fen, uci: s.uci, san: s.san, eval: l.eval, mate: l.mate,
    label: `Instead of ${moveLabel(m)}: ${l.steps.slice(0, k + 1).map(x => x.san).join(' ')}` };
  renderPosition();
}
$('moveDetail').addEventListener('click', onDetailClick);
$('linesCard').addEventListener('click', onDetailClick);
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
    const i = (S.idx + k - 1) % mv.length;
    if (mv[i].is_mine && ERR.has(mv[i].grade)) return go(i + 1);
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
  if (!S.detail || e.target.closest('input[type=search], select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key;
  if (k === 'ArrowLeft') { e.preventDefault(); $('btnPrev').click(); }
  else if (k === 'ArrowRight') { e.preventDefault(); go(S.idx + 1); }
  else if (k === 'Home') { e.preventDefault(); go(0); }
  else if (k === 'End') { e.preventDefault(); go(S.detail.moves.length); }
  else if ((k === 'n' || k === 'N') && analysed()) nextMistake();
  else if (k === 'f' || k === 'F') $('btnFlip').click();
  else if (k === 'Escape' && S.explore) { S.explore = null; renderPosition(); }
});
let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { if (S.detail) { renderGraph(); cg.redrawAll(); } }, 120); });

// ---------- start ----------
await loadGames();
route();
setInterval(loadGames, 15000);
