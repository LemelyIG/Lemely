/* Factory live view. Ported from the locked mock (live-view-final.html); renders the status.json of
   docs/agents/factory-contracts.md section 7. Read-only: no network except re-reading status.json. */
(() => {
'use strict';
const ICON = {
  chat: '<path d="M2.8 4h10.4v6.6H7.2l-3 2.4v-2.4H2.8z"/>',
  pr: '<circle cx="4.5" cy="3.6" r="1.4"/><circle cx="4.5" cy="12.4" r="1.4"/><circle cx="11.5" cy="12.4" r="1.4"/><path d="M4.5 5v6M11.5 11V6.6a2 2 0 0 0-2-2H7.6M9 3.1L7.5 4.6 9 6.1"/>',
  check: '<path d="M3.5 8.5l3 3 6-7"/>',
  chev: '<path d="M6 4l4 4-4 4"/>',
  down: '<path d="M4 6l4 4 4-4"/>',
  redo: '<path d="M12.5 8a4.5 4.5 0 1 1-1.3-3.2M12.5 3v2.6H9.9"/>',
  sun: '<circle cx="8" cy="8" r="2.6"/><path d="M8 1.8v1.6M8 12.6v1.6M1.8 8h1.6M12.6 8h1.6M3.6 3.6l1.1 1.1M11.3 11.3l1.1 1.1M3.6 12.4l1.1-1.1M11.3 4.7l1.1-1.1"/>',
  moon: '<path d="M13 9.4A5.4 5.4 0 0 1 6.6 3 5.4 5.4 0 1 0 13 9.4z"/>',
};
const svg = k => `<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[k]}</svg>`;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const $ = s => document.querySelector(s);
const pad = n => String(n).padStart(2, '0');
const HARN = { agy: 'Antigravity', claude: 'Claude Code', codex: 'Codex', opencode: 'OpenCode' };
const ALL = 'All harnesses';
const LABEL = { working: 'Working', ci: 'Waiting for CI', review: 'Waiting for review', you: 'Waiting on you', stalled: 'Stalled', stopped: 'Stopped', done: 'Done' };
const ORDER = { stalled: 0, you: 1, working: 2, ci: 3, review: 4, stopped: 5 };
const STALE_AFTER = 90;
const OPT = { merge: { A: ['Merge into develop', ''], B: ['Show me the diff first', 'Opens the changed files on GitHub.'], C: ['Hold', 'The lane stays parked until you ask again.'] } };

let M = null, V = null, failed = false;
const S = { theme: null, iniF: 'all', harness: ALL, dd: false, openAgent: {}, doneOpen: false };
try { S.theme = localStorage.getItem('factory-theme'); } catch (e) { /* storage blocked */ }
const theme = () => S.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
/* ?at=<ISO time> freezes the clock, for screenshots and previews. */
const FROZEN = Date.parse(new URLSearchParams(location.search).get('at') || '') / 1000;
const now = () => (isNaN(FROZEN) ? Date.now() / 1000 : FROZEN);
const epoch = iso => (iso ? Date.parse(iso) / 1000 : NaN);
const fmt = s => { s = Math.max(0, s | 0); const m = Math.floor(s / 60); return m < 60 ? `${m}m ${pad(s % 60)}s` : `${Math.floor(m / 60)}h ${pad(m % 60)}m`; };
const hm = iso => (iso ? new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'Africa/Cairo' }) : '');
const clock = () => new Date(now() * 1000).toLocaleTimeString('en-GB', { timeZone: 'Africa/Cairo' });
const cap = s => (s ? s[0].toUpperCase() + s.slice(1) : '');
const reset = iso => {
  const d = new Date(iso), dt = d - now() * 1000, tz = { timeZone: 'Africa/Cairo' };
  if (dt < 864e5) return hm(iso);
  return dt < 6048e5 ? d.toLocaleDateString('en-GB', { weekday: 'short', ...tz }) : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...tz });
};

/* ---------- model -> view ---------- */
function derive(m) {
  const lanes = [], inis = [];
  for (const i of m.initiatives || []) {
    const phases = i.phases || [];
    const cur = phases.find(p => p.lanes.some(l => l.column !== 'done')) || phases[phases.length - 1];
    const next = phases[phases.indexOf(cur) + 1];
    inis.push({ id: i.id, name: i.name || cap(i.id.replace(/^\d{4}-\d{2}-\d{2}-/, '').replace(/-/g, ' ')), head: i.headline, phase: cur ? cur.title : '', next: next ? next.title : '', phases });
    for (const p of phases) for (const l of p.lanes) lanes.push({ ...l, ini: i.id, phase: p.id, name: l.title });
  }
  const L = id => lanes.find(l => l.id === id);
  const agents = (m.agents || []).map(a => {
    const lane = a.lane ? L(a.lane) : null, s = a.state;
    let st = 'working';
    if (s === 'done') st = 'done';
    else if (s === 'user_stopped') st = 'stopped';
    else if (s === 'blocked' || s === 'stopped' || (a.light && a.light !== 'ok')) st = 'stalled';
    else if (lane && lane.column === 'waiting') st = 'you';
    else if (lane && lane.column === 'review') st = lane.ci === 'running' ? 'ci' : 'review';
    return { ...a, st, lane: lane ? a.lane : null, harness: HARN[a.agent] || a.agent, since: epoch(a.since), ini: a.initiative || (lane && lane.ini) || null };
  });
  if (agents.some(a => !a.ini)) inis.push({ id: '_', name: 'Other sessions', head: 'Sessions not tied to an initiative', phase: '', next: '', phases: [] });
  agents.forEach(a => { if (!a.ini) a.ini = '_'; });
  const prOf = t => { const x = /#(\d+)/.exec(t || ''); return x ? lanes.find(l => l.pr === +x[1]) : null; };
  const decisions = (m.waiting_on_you || []).map(w => {
    const l = (w.lane && L(w.lane)) || prOf(w.title);
    const opts = (w.options || []).map(o => {
      if (typeof o === 'object') return { k: o.k, t: o.t, d: o.d || '', link: !!o.link, rec: o.k === w.recommended };
      const dflt = (OPT[w.kind] || {})[o];
      return { k: o, t: dflt ? dflt[0] : (o.length > 1 ? o : `Option ${o}`), d: dflt ? dflt[1] : '', link: w.kind === 'merge' && o === 'B', rec: o === w.recommended };
    });
    return { ...w, q: w.title, ini: w.initiative || (l && l.ini) || null, laneId: l ? l.id : null, opts, since: epoch(w.since) };
  });
  const quota = ((m.health || {}).quota || []).map(q => ({ ...q, label: q.label || cap(q.group) }));
  return { inis, lanes, agents, decisions, quota, L, byRef: Object.fromEntries(agents.map(a => [a.ref, a])) };
}

/* ---------- pieces ---------- */
function glyph(s) {
  const m = { working: 'working', ci: 'wait', review: 'wait', you: 'you', stalled: 'bad', bad: 'bad', queued: 'queued', stopped: 'stopped', ring: 'wait' };
  if (s === 'done') return `<span class="gl ok">${svg('check')}</span>`;
  if (s === 'pr' || s === 'redo') return `<span class="gl">${svg(s)}</span>`;
  return `<span class="gl"><span class="st ${m[s] || 'wait'}"></span></span>`;
}
const slabel = a => `<span class="sl ${a.st === 'stalled' ? 'bad' : a.st === 'you' ? 'you' : ''}">${LABEL[a.st]}</span>`;
const visible = a => S.harness === ALL || a.harness === S.harness;
const aname = (a, short) => (a.lane ? V.L(a.lane).name + (a.role ? ' · ' + a.role.toLowerCase() : '') : (short ? 'Lead' : 'Lead · ' + iniName(a.ini)));
const iniName = id => (V.inis.find(i => i.id === id) || { name: '' }).name;
const prUrl = n => { const p = (M.prs || []).find(x => x.number === n); return p && p.url ? p.url : ''; };
const prLink = n => { const u = prUrl(n); return u ? `<a class="lnk code num" href="${esc(u)}" target="_blank" rel="noopener">#${n}</a>` : `<span class="lnk code num">#${n}</span>`; };
const lk = t => esc(t).replace(/#(\d{2,5})\b/g, (m, n) => prLink(+n));
const secH = (t, n) => `<div class="sh"><span>${t}${n != null ? `<span class="n num">${n}</span>` : ''}</span></div>`;
const phaseLanes = i => i.phases.flatMap(p => p.lanes);
const curLanes = i => { const p = i.phases.find(p => p.lanes.some(l => l.column !== 'done')) || i.phases[i.phases.length - 1]; return p ? p.lanes : []; };
const live = (k, text) => `<span data-live="${esc(k)}">${esc(text)}</span>`;

function actText(a) {
  if (a.st === 'stopped') return 'Stopped by you';
  if (a.st === 'done') return 'Finished';
  return cap(a.now || (a.st === 'stalled' ? 'No recent activity' : 'Working'));
}
const isOpen = a => S.openAgent[a.ref] ?? a.st === 'stalled';
function agRow(a) {
  const open = isOpen(a), prob = ['stalled', 'you', 'stopped'].includes(a.st);
  return `<div class="ag ${open ? 'open' : ''}">
   <button type="button" class="ag-t" aria-expanded="${open}" data-act="toggleAgent:${esc(a.ref)}">${glyph(a.st)}<span class="ag-a">${esc(actText(a))}</span><span class="ag-d num" data-live="since:${esc(a.ref)}">${isNaN(a.since) ? '' : fmt(now() - a.since)}</span><span class="ag-c">${svg('chev')}</span></button>
   <div class="ag-x"><div class="meta">${prob ? slabel(a) + ' · ' : ''}${a.role ? esc(a.role) + ' · ' : ''}${esc(a.harness)}${a.tier ? ' · ' + esc(a.tier) : ''}</div>${a.next ? `<div class="meta">Next: ${esc(a.next)}</div>` : ''}</div>
   ${open ? agentBtns(a) : ''}</div>`;
}
function agentBtns(a) {
  const ref = esc(a.ref);
  const reset = a.state === 'blocked' ? `<button type="button" class="btn sm" data-act="copy:${esc('factoryd breaker reset ' + a.session_id)}">Copy reset command</button>` : '';
  return `<div class="acts">${reset}<button type="button" class="ib" data-act="copy:${ref}" aria-label="Copy the ${esc(aname(a))} session reference" title="Copy session reference">${svg('chat')}</button></div>`;
}
function laneChips(l) {
  const c = [], j = l.ci_jobs;
  if (l.ci === 'running') c.push(`<span class="chip">CI running${j ? ` · <span class="num">${j.done} of ${j.total}</span>` : ''}</span>`);
  if (l.ci === 'green') c.push(`<span class="chip">${svg('check')}CI passed</span>`);
  if (l.ci === 'red') c.push('<span class="chip red">CI failed</span>');
  if (l.review === 'approved') c.push('<span class="chip">Review approved</span>');
  if (l.review === 'stalled') c.push('<span class="chip red">Review stalled</span>');
  if (l.review === 'in_progress') c.push('<span class="chip">Review in progress</span>');
  if (l.held) c.push('<span class="chip">Held by you</span>');
  return c.length ? `<div class="r3-c">${c.join('')}</div>` : '';
}
function qItem(l, showIni) {
  return `<div class="qi">${glyph('queued')}<div class="min0"><div class="qn">${esc(l.name)}</div>${showIni ? `<div class="meta">${esc(iniName(l.ini))}</div>` : ''}${l.blocked_on ? '<span class="chip amb">Needs your answer</span>' : ''}</div></div>`;
}
function r3(l) {
  if (l.column === 'queued') return qItem(l, S.iniF === 'all');
  if (l.column === 'done') return `<div class="r3 done">${glyph('done')}<span class="min0">${esc(l.name)}</span>${l.pr ? prLink(l.pr) : ''}</div>`;
  const ags = V.agents.filter(a => a.lane === l.id && a.st !== 'done' && visible(a));
  const bad = ags.some(a => a.st === 'stalled') || l.ci === 'red';
  const dec = V.decisions.find(d => d.laneId === l.id);
  return `<article class="r3 ${bad ? 'bad' : ''} ${dec ? 'you' : ''}" title="${esc(l.exit || '')}">
   <div class="r3-h"><span class="name">${esc(l.name)}</span>${l.pr ? prLink(l.pr) : ''}</div>
   ${S.iniF === 'all' ? `<div class="meta" style="margin-top:-6px">${esc(iniName(l.ini))}</div>` : ''}
   ${laneChips(l)}<div>${ags.map(agRow).join('')}</div>${dec ? w2opts(dec) : ''}</article>`;
}
function avatar(a) {
  let h = 2166136261; for (const c of a.ref) h = Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0;
  let r = ''; for (let y = 0; y < 5; y++) for (let x = 0; x < 3; x++) if ((h >>> (y * 3 + x)) & 1) { r += `<rect x="${x}" y="${y}" width="1" height="1"/>`; if (x < 2) r += `<rect x="${4 - x}" y="${y}" width="1" height="1"/>`; }
  const t = `${aname(a)} · ${a.harness} · ${LABEL[a.st]}`;
  return `<button type="button" class="av" data-act="copy:${esc(a.ref)}" title="${esc(t)}" aria-label="${esc(t)}"><svg class="idn" viewBox="0 0 5 5" shape-rendering="crispEdges" aria-hidden="true">${r}</svg>${glyph(a.st)}</button>`;
}
function threads(i) {
  const cur = i.phases.find(p => p.lanes.some(l => l.column !== 'done')) || i.phases[i.phases.length - 1];
  return `<div class="threads">${i.phases.map(p => {
    const ids = p.lanes.map(l => l.id), lead = p === cur;
    const mem = V.agents.filter(a => a.st !== 'done' && visible(a) && a.ini === i.id && (ids.includes(a.lane) || (lead && !a.lane)));
    const d = p.lanes.filter(l => l.column === 'done').length;
    return `<div class="th"><span class="th-t"><i class="tdot ${mem.length ? '' : 'off'}"></i>${esc(p.title)}</span><span class="avs">${mem.length ? mem.map(avatar).join('') : `<span class="meta">${esc(p.later || '')}</span>`}</span>${mem.length ? `<span class="tbar" role="img" aria-label="${d} of ${p.lanes.length} done"><i style="width:${Math.round(d / (p.lanes.length || 1) * 100)}%"></i></span><span class="meta num tn">${d}/${p.lanes.length}</span>` : `<span class="meta num">${p.lanes.length} queued</span>`}</div>`;
  }).join('')}</div>`;
}
function counts(i) {
  const ags = V.agents.filter(a => a.ini === i.id && a.st !== 'done'), n = s => ags.filter(a => a.st === s).length;
  const red = (M.prs || []).filter(p => p.ci === 'red' && V.L(p.lane) && V.L(p.lane).ini === i.id).length;
  const items = [[n('working'), 'working', '', ''], [V.decisions.filter(d => d.ini === i.id).length, 'waiting on you', 'you', 'you'], [n('stalled'), 'stalled', 'bad', 'bad'], [red, 'red CI', 'bad', 'bad']];
  return `<div class="cnt">${items.map(([v, t, cl, g]) => `<span class="${v ? cl : ''}">${v && g ? glyph(g) : ''}<b class="num">${v}</b>${t}</span>`).join('')}</div>`;
}
function hb(i) {
  const cl = curLanes(i), d = cl.filter(l => l.column === 'done').length;
  const segs = `<div class="segs" role="img" aria-label="${d} of ${cl.length} lanes done">${cl.map(l => `<i class="${l.column === 'done' ? 'on' : ''}" title="${esc(l.exit || l.name)}"></i>`).join('')}</div>`;
  const meta = [i.name, i.phase, i.next ? 'next: ' + i.next : (i.phases.length ? 'last phase' : '')].filter(Boolean).join(' · ');
  const lead = V.agents.filter(a => a.ini === i.id && !a.lane && a.st !== 'done' && visible(a));
  return `<section class="hb" aria-label="${esc(i.name)}"><div class="hb-top"><div class="p1"><div class="p1-h">${esc(i.head)}</div>${i.phases.length ? segs : ''}<div class="meta">${esc(meta)}</div></div></div>${counts(i)}${threads(i)}${lead.length ? `<div class="hb-lead">${lead.map(agRow).join('')}</div>` : ''}</section>`;
}

/* ---------- waiting on you ---------- */
function w2opts(d) {
  if (!d.opts.length) return d.link ? `<a class="btn sm" href="${esc(d.link)}" target="_blank" rel="noopener">Open</a>` : '';
  return `<div>${d.opts.map(o => `<button type="button" class="w2-o ${o.rec ? 'isrec' : ''}" data-act="${o.link && d.link ? 'go:' + esc(d.link) : 'answer:' + esc(d.id)}"><span class="kb">${esc(o.k)}</span><span class="min0"><b>${esc(o.t)}</b>${o.rec ? '<span class="tag">Recommended</span>' : ''}${o.d ? `<br><span class="meta">${esc(o.d)}</span>` : ''}</span></button>`).join('')}</div>`;
}
function w2(d) {
  return `<div class="w2"><div class="w-h">${glyph('you')}<span class="wq">${esc(d.q)}</span>${isNaN(d.since) ? '' : `<span class="meta">waiting <span class="num" data-live="wait:${esc(d.id)}">${fmt(now() - d.since)}</span></span>`}</div>${d.context ? `<p class="ctx" style="margin-bottom:4px">${lk(d.context)}</p>` : '<p class="ctx"></p>'}${w2opts(d)}</div>`;
}

/* ---------- feed, health ---------- */
const FG = { 'ci-fail': 'bad', stall: 'bad', ask: 'you', merge: 'done', 'ci-pass': 'done', review: 'done', answer: 'done', 'ci-run': 'ring', pr: 'pr', retry: 'redo', restart: 'redo', stop: 'stopped' };
function f2() {
  const g = [], seen = {};
  (M.feed || []).forEach(e => {
    const a = e.agent_ref && V.byRef[e.agent_ref], k = e.lane || (a && a.lane) || '_';
    if (!seen[k]) { seen[k] = { k, items: [] }; g.push(seen[k]); }
    seen[k].items.push({ ...e, a });
  });
  if (!g.length) return '<div class="empty">No activity yet</div>';
  return `<div class="f2">${g.slice(0, 6).map(x => {
    const l = V.L(x.k);
    return `<div class="f2-g"><div class="f2-h">${esc(l ? l.name : 'Whole initiative')}</div>${x.items.slice(0, 2).map(e => {
      const by = e.by || (e.a ? aname(e.a, true) + ' · ' + e.a.harness : 'Factory'), p = by.split(' · ');
      return `<div class="f2-i">${glyph(FG[e.kind] || 'ring')}<div class="fx"><div class="f2-l"><span class="who">${esc(p[0])}</span><span class="meta">${esc(p[1] || '')}</span><span class="ft num">${hm(e.ts)}</span></div><div class="f2-b">${lk(e.text)}</div></div></div>`;
    }).join('')}</div>`;
  }).join('')}</div>`;
}
function health() {
  const h = M.health || {}, rows = [];
  V.agents.filter(a => a.st === 'stalled').forEach(a => rows.push(`<div class="hr">${glyph('bad')}<div class="min0"><div class="hr-t">${esc(aname(a))} stalled</div><div class="meta">${isNaN(a.since) ? 'No recent progress' : `No progress for <span class="num" data-live="since:${esc(a.ref)}">${fmt(now() - a.since)}</span>`}${a.nudged_at ? ` · nudged once at ${hm(a.nudged_at)}` : ''}</div></div></div>`));
  (M.prs || []).filter(p => p.ci === 'red').forEach(p => rows.push(`<div class="hr">${glyph('bad')}<div class="min0"><div class="hr-t">CI is red on ${prLink(p.number)}</div></div></div>`));
  if (h.breakers_tripped) rows.push(`<div class="hr">${glyph('bad')}<div class="min0"><div class="hr-t">${h.breakers_tripped} breaker${h.breakers_tripped > 1 ? 's' : ''} tripped</div><div class="meta">Reset with factoryd breaker reset</div></div></div>`);
  if (!rows.length) rows.push(`<div class="hr">${glyph('done')}<div class="min0">Nothing stalled or failing.</div></div>`);
  if (h.retries_24h) rows.push(`<div class="hr">${glyph('redo')}<div class="min0"><div class="hr-t">${h.retries_24h} ${h.retries_24h > 1 ? 'retries' : 'retry'} today</div>${h.last_retry ? `<div class="meta">${esc(h.last_retry)}</div>` : ''}</div></div>`);
  if (h.daemon) rows.push(`<div class="hr">${glyph(h.daemon.dry_run ? 'ring' : 'done')}<div class="min0"><div class="hr-t">Recovery service ${h.daemon.dry_run ? 'in dry-run' : 'live'}</div><div class="meta">${h.daemon.last_tick ? 'Last tick ' + hm(h.daemon.last_tick) : 'No tick yet'} · ${h.resumes_24h || 0} resumes in 24 h</div></div></div>`);
  const q = V.quota.length ? `<div class="sub">Quota left per account</div><div class="quota">${V.quota.map(q => {
    const pct = typeof q.left_pct === 'number' ? q.left_pct : (q.resting ? 0 : null);
    const r = q.resting ? 'resting' + (q.resets_at ? ' · resets ' + reset(q.resets_at) : '') : (q.resets_at ? 'resets ' + reset(q.resets_at) : 'available');
    return `<div class="qr"><span>${esc(q.label)}</span><span class="qb" role="img" aria-label="${pct == null ? 'unknown' : pct + '% left'}"><i style="width:${pct == null ? 100 : pct}%"></i></span><span class="meta num">${pct == null ? '' : pct + '% left · '}${esc(r)}</span></div>`;
  }).join('')}</div>` : '';
  return rows.join('') + q;
}

/* ---------- page ---------- */
function dd() {
  const names = [ALL, ...Object.values(HARN)];
  return `<div class="dd"><button type="button" class="btn dd-b" data-act="dd" aria-haspopup="true" aria-expanded="${S.dd}">${esc(S.harness)}${svg('down')}</button>${S.dd ? `<div class="dd-m" role="group" aria-label="Harness">${names.map(h => `<button type="button" aria-pressed="${h === S.harness}" data-act="harn:${esc(h)}">${esc(h)}${h === S.harness ? svg('check') : ''}</button>`).join('')}</div>` : ''}</div>`;
}
function stateChip() {
  const age = now() - epoch(M.generated_at);
  if (failed || age > STALE_AFTER) return `<span class="live"><i class="ldot" style="background:var(--amb-dot)"></i>${failed ? 'Cannot reach status.json' : 'Stale · ' + fmt(age) + ' old'}</span>`;
  return `<span class="live"><i class="ldot"></i>Live <span class="num" data-live="clock">${clock()}</span></span>`;
}
function appBar() {
  const d = theme() === 'dark';
  return `<div class="ab"><span class="t">Factory</span><span class="sp"></span>${stateChip()}${dd()}<button type="button" class="ib" data-act="theme" aria-label="Switch to ${d ? 'light' : 'dark'} theme" title="Switch to ${d ? 'light' : 'dark'} theme">${svg(d ? 'sun' : 'moon')}</button></div>`;
}
function board(ids) {
  const lanes = V.lanes.filter(l => ids.includes(l.ini) && (l.column === 'queued' || l.column === 'done' || S.harness === ALL || V.agents.some(a => a.lane === l.id && visible(a))));
  const COLS = [['queued', 'Queued', 'queued'], ['working', 'Working', 'working'], ['review', 'Review', 'ring'], ['waiting', 'Waiting on you', 'you'], ['done', 'Done', 'done']];
  return COLS.map(([c, t, g]) => {
    let cards = lanes.filter(l => l.column === c).map(r3);
    if (c === 'waiting') V.decisions.filter(d => !d.laneId && (!d.ini || ids.includes(d.ini))).forEach(d => cards.push(w2(d)));
    const n = cards.length;
    if (c === 'done' && n && !S.doneOpen && innerWidth < 760) cards = [`<button type="button" class="btn sm" data-act="doneOpen" style="align-self:flex-start">Show ${n} done</button>`];
    const cls = { queued: 'queued', working: 'working', review: 'review', waiting: 'you', done: 'done' }[c];
    return `<div class="col ${cls}"><div class="col-h">${glyph(g)}${t}<span class="n num">${n}</span></div><div class="col-b">${cards.join('') || '<div class="empty">Nothing here</div>'}</div></div>`;
  }).join('');
}
function view() {
  if (!V.inis.length) return `<div class="surface">${appBar()}<div class="sec"><div class="empty">No initiatives yet. Add a STATE.md under .superpowers/sdd/&lt;initiative&gt;/ and run factoryd status.</div></div></div>`;
  const inis = S.iniF === 'all' ? V.inis : V.inis.filter(i => i.id === S.iniF), ids = inis.map(i => i.id);
  const tabs = [['all', 'All'], ...V.inis.map(i => [i.id, i.name])];
  const cnt = k => V.agents.filter(a => a.st !== 'done' && a.st !== 'stopped' && (k === 'all' || a.ini === k)).length;
  return `<div class="surface vb">${appBar()}
   <div class="vb-top"><div class="tabs" role="group" aria-label="Initiative">${tabs.map(([k, t]) => `<button type="button" aria-pressed="${S.iniF === k}" data-act="iniF:${esc(k)}">${esc(t)}<span class="tc num">${cnt(k)}</span></button>`).join('')}</div>
    <div class="p2s ${inis.length > 1 ? 'two' : ''}">${inis.map(hb).join('')}</div></div>
   <div class="vb-board">${board(ids)}</div>
   <div class="vb-foot"><section class="sec">${secH('Health')}<div class="card">${health()}</div></section><section class="sec">${secH('Activity by lane')}${f2()}</section></div></div>`;
}
let refocus = null;
function render() {
  const cur = document.activeElement && document.activeElement.closest ? document.activeElement.closest('[data-act]') : null;
  const want = refocus || (cur ? cur.dataset.act : null);
  refocus = null;
  document.body.dataset.theme = theme();
  V = derive(M);
  $('#page').innerHTML = view();
  if (want) { const el = [...document.querySelectorAll('[data-act]')].find(x => x.dataset.act === want); if (el) el.focus(); }
  tickLive();
}
function tickLive() {
  document.querySelectorAll('[data-live]').forEach(el => {
    const [c, id] = el.dataset.live.split(/:(.*)/s);
    let v = '';
    if (c === 'clock') v = clock();
    else if (c === 'since') { const a = V.byRef[id]; v = a && !isNaN(a.since) ? fmt(now() - a.since) : ''; }
    else if (c === 'wait') { const d = V.decisions.find(x => x.id === id); v = d && !isNaN(d.since) ? fmt(now() - d.since) : ''; }
    if (el.textContent !== v) el.textContent = v;
  });
}
function toast(m) { const t = $('#toast'); t.textContent = m; t.classList.add('on'); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove('on'), 2600); }
function copy(text) {
  const done = () => toast('Copied: ' + text);
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, () => toast(text));
  else toast(text);
}
function act(v) {
  const i = v.indexOf(':'), c = i < 0 ? v : v.slice(0, i), r = i < 0 ? '' : v.slice(i + 1);
  switch (c) {
    case 'toggleAgent': { const a = V.agents.find(x => x.ref === r); S.openAgent[r] = !(a && isOpen(a)); break; }
    case 'dd': S.dd = !S.dd; break;
    case 'harn': S.harness = r; S.dd = false; refocus = 'dd'; break;
    case 'iniF': S.iniF = r; break;
    case 'doneOpen': S.doneOpen = !S.doneOpen; break;
    case 'theme': S.theme = theme() === 'dark' ? 'light' : 'dark'; try { localStorage.setItem('factory-theme', S.theme); } catch (e) { /* ignore */ } break;
    case 'copy': copy(r); return;
    case 'go': window.open(r, '_blank', 'noopener'); return;
    case 'answer': toast('Answering from this page arrives with the live service. Reply in the lead conversation for now.'); return;
  }
  render();
}
document.addEventListener('click', e => {
  const t = e.target.closest('[data-act]');
  if (S.dd && !(t && (t.dataset.act === 'dd' || t.dataset.act.startsWith('harn:')))) { S.dd = false; if (!t) { render(); return; } }
  if (t) { e.preventDefault(); act(t.dataset.act); }
});
document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.dd) { S.dd = false; refocus = 'dd'; render(); } });
addEventListener('resize', () => { if (M) render(); });

async function poll() {
  if (location.protocol === 'file:') return;
  try {
    const r = await fetch('status.json?t=' + Date.now(), { cache: 'no-store' });
    if (!r.ok) throw new Error(String(r.status));
    const m = await r.json();
    failed = false;
    if (m.generated_at !== M.generated_at) { M = m; render(); }
  } catch (e) { failed = true; }
}
M = JSON.parse($('#status-data').textContent);
render();
setInterval(() => { tickLive(); }, 1000);
setInterval(() => { poll().then(() => { const c = $('.ab .live'); if (c) c.outerHTML = stateChip(); }); }, 10000);
if (location.protocol === 'file:') setTimeout(() => location.reload(), 30000);
})();
