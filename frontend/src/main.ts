import './styles.css';
import * as api from './api';
import { AGENT_ICON, COLORS, ICON_CHECK, ICON_WARN, ICON_X, ICONS, STREAM_EVENTS } from './constants';
import { landBorder } from './landBorder';
import type { ItemCfg, Level2Compare, Level2Step, Profile, ProfileItem, ProfileResponse, Recommendation, StartBody, StreamEvent, UiConfig } from './types';
import { overviewEvidence, overviewFinal, overviewReset } from './overview';
import { $, esc, sleep } from './util';

/* ---------- state ---------- */
let cfg: UiConfig;
let appId = '';
let es: EventSource | null = null;
let live: api.LiveRun | null = null, liveResult: ProfileResponse | null = null;
let timer: number | undefined, watchdog: number | undefined, ticker: number | undefined;
let t0 = 0, finished = false, busy = false;
let itemIndex: Record<string, [string, string]> = {};   // field -> [sectionId, itemId]
let prefixIndex: Array<[string, string, string]> = [];  // [prefix, sectionId, itemId]
let prov: Record<string, number> = {};                  // itemId -> provisional credit (0..1)
let agentTools: Record<string, number> = {};
let agentStart: Record<string, number> = {};
let agentDone = new Set<string>();

/* ---------- gauge ---------- */
const ARC = 314.16;
let shown = 0, target = 0;
(function ticks() {
  let h = '';
  for (let i = 0; i <= 10; i++) {
    const a = Math.PI * (1 - i / 10), r1 = 112, r2 = i % 5 === 0 ? 122 : 118;
    h += `<line x1="${125 + r1 * Math.cos(a)}" y1="${125 - r1 * Math.sin(a)}" x2="${125 + r2 * Math.cos(a)}" y2="${125 - r2 * Math.sin(a)}" stroke="#c7d0dd" stroke-width="${i % 5 === 0 ? 2 : 1.2}"/>`;
  }
  $('#ticks').innerHTML = h;
})();
(function loop() {
  shown += (target - shown) * 0.07;
  if (Math.abs(target - shown) < 0.05) shown = target;
  $('#gArc').setAttribute('stroke-dashoffset', String(ARC * (1 - shown / 100)));
  $('#gNum').textContent = String(Math.round(shown));
  requestAnimationFrame(loop);
})();

/* ---------- config ---------- */
async function loadConfig(): Promise<void> {
  try { cfg = await api.getConfig(); }
  catch { const fe = $('#formErr'); fe.textContent = 'The backend is not reachable. Start it (python -m backend.app on port 8000) and reload this page.'; fe.classList.add('show'); return; }
  itemIndex = {}; prefixIndex = [];
  cfg.sections.forEach(s => s.items.forEach(it => {
    (it.fields || []).forEach(f => { itemIndex[f] = [s.id, it.id]; });
    const pf = it.prefix ? (Array.isArray(it.prefix) ? it.prefix : [it.prefix]) : [];
    pf.forEach(p => prefixIndex.push([p, s.id, it.id]));
  }));
}

function itemFor(field: string): [string, string] | null {
  if (itemIndex[field]) return itemIndex[field];
  const p = prefixIndex.find(([pre]) => field.startsWith(pre));
  return p ? [p[1], p[2]] : null;
}

/* ---------- rendering ---------- */
function srcHint(it: ItemCfg): string {
  if (it.check) return it.check;
  const hints: Record<string, string> = {
    land_border: 'Rules T1-T8 on directors and shareholders', prefix_match: 'Per director / shareholder', prefix_observed: 'Per director',
  };
  return hints[it.kind ?? ''] || (it.fields || []).join(', ');
}

function render(): void {
  $('#agentList').innerHTML = cfg.agents.map(a => `
      <div class="agent" id="ag-${a.key}">
        <div class="agent-ic" style="color:${COLORS[AGENT_ICON[a.key]]}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${ICONS[AGENT_ICON[a.key]]}</svg></div>
        <div><div class="agent-name">${esc(a.label)}</div><div class="agent-state">Waiting to start…</div><div class="agent-bar"><b></b></div></div>
      </div>`).join('');
  $('#agentsMeta').textContent = `${cfg.agents.length} running in parallel`;
  let n = 0;
  const body = cfg.sections.map(s => {
    const max = s.items.reduce((x, y) => x + y.weight, 0), col = COLORS[s.id] || '#0b2a4a', short = s.short || s.title;
    const head = `<tr class="grp" id="sec-${s.id}"><td colspan="7"><span class="grp-dot" style="background:${col}"></span><b>${esc(short)}</b> <span class="grp-pts">${max} pts</span>
        <span class="grp-sub">${esc(s.subtitle)}</span><span class="sec-status" id="st-${s.id}">Queued · 0/${s.items.length} items</span>
        <span class="grp-score"><b id="rs-${s.id}">0</b> / ${max}</span></td></tr>`;
    const rows = s.items.map(it => `<tr class="vrow" id="row-${it.id}">
        <td class="c-n">${++n}</td><td class="c-field">${esc(it.label)}</td>
        <td class="c-check">${esc(srcHint(it))}</td>
        <td class="row-val c-cites"><span class="queued">Waiting for evidence</span></td>
        <td class="c-ver"><span class="badge q">Queued</span></td><td class="c-note"></td><td class="c-score">–</td></tr>`).join('');
    const map = s.id === 'dir' ? '<tr class="maprow" id="row-lbmap"><td colspan="7"><div class="row-val"><span class="queued">Waiting for evidence</span></div></td></tr>' : '';
    return head + rows + map;
  }).join('');
  $('#sections').innerHTML = `<div class="vt-wrap reveal"><table class="vtable"><thead><tr>
      <th class="c-n">#</th><th>Field / Test</th><th>What is checked</th><th>Citations</th><th>Verified or not</th><th>Notes</th><th class="c-score">Score</th>
    </tr></thead><tbody>${body}</tbody></table></div>`;
  $('#flags').innerHTML = '';
}

const secs = (k: string): string => agentStart[k] ? `${Math.round((performance.now() - agentStart[k]) / 1000)} s` : '';

function sectionsDone(): void {
  if (finished) return;
  cfg.sections.forEach(s => {
    if ((s.agents || []).length && s.agents!.every(k => agentDone.has(k))) {
      const st = $('#st-' + s.id); st.className = 'sec-status v'; st.innerHTML = ICON_CHECK + 'Agents done · final score next';
    }
  });
}

function setAgent(k: string, text: string): void {
  const ag = document.querySelector<HTMLElement>('#ag-' + k); if (!ag) return;
  ag.querySelector('.agent-state')!.textContent = text;
}

function setRing(sid: string, got: number): void {
  $('#rs-' + sid).textContent = Number.isInteger(got) ? String(got) : got.toFixed(1);
}

function provisionalTotals(): void {
  let total = 0;
  cfg.sections.forEach(s => {
    let got = 0, n = 0;
    s.items.forEach(it => { const c = prov[it.id] || 0; got += c * it.weight; if (prov[it.id] !== undefined) n++; });
    total += got; setRing(s.id, got);
    if ((s.agents || []).length && s.agents!.every(k => agentDone.has(k))) return;
    const st = $('#st-' + s.id); st.className = 'sec-status s';
    st.innerHTML = `<span class="spin"></span>Scanning · ${n}/${s.items.length} items with evidence`;
  });
  target = total;
}

/** Citations column: what was found, then one link per website the researchers referred to (two or more when two sites were read). */
function citesCell(it: ProfileItem): string {
  const web = (it.citations || []).filter(c => c.url);
  const val = it.value ? `<div class="found">${esc(it.value.length > 120 ? it.value.slice(0, 117) + '…' : it.value)}</div>` : '';
  if (!web.length) return val + (it.url || it.source ? sourceHtml(it.url, it.source, it.synthetic) : '<span class="none">No website cited</span>');
  return val + `<ol class="cl">${web.map(c => `<li><a href="${esc(c.url!)}" target="_blank" rel="noopener" title="${esc(c.url!)}">${esc(c.site)}</a>${c.value ? `<span>${esc(String(c.value).slice(0, 70))}</span>` : ''}</li>`).join('')}</ol>`;
}

const e0 = (it: { earned?: number; weight?: number }): string => ((it.earned ?? 0) >= (it.weight ?? 0) && it.weight ? 'full' : (it.earned ?? 0) > 0 ? 'part' : 'zero');

function verdict(it: ProfileItem): [string, string] {
  const n = (it.citations || []).filter(c => c.url).length;
  switch (it.status) {
    case 'verified':
      if (n >= 2) return ['v', ICON_CHECK + `Verified · ${n} sites`];
      if (n === 1) return ['p1', ICON_CHECK + 'Single site'];
      if (/offline/i.test(it.source || '') || /^format/i.test(it.notes || '')) return ['v', ICON_CHECK + 'Verified offline'];
      return ['nl', it.kind === 'rule' ? 'Rule passed · no link' : 'No source link'];
    case 'partial': return ['p', ICON_WARN + (n >= 2 ? `Partial · ${n} sites` : 'Partial')];
    case 'mismatch': return ['m', ICON_X + 'Mismatch'];
    case 'not_verified': return ['nv', 'Not available'];
    default: return ['nc', 'Not checked'];
  }
}

function sourceHtml(url: string | undefined, source: string | undefined, synthetic: boolean | undefined): string {
  const tag = synthetic ? '<span class="synth">SYNTHETIC</span>' : '';
  if (url) return `<span class="src"><a href="${esc(url)}" target="_blank" rel="noopener">${esc(source || url)}</a>${tag}</span>`;
  return source ? `<span class="src">${esc(source)}${tag}</span>` : '';
}

function onEvidence(ev: StreamEvent, found: boolean): void {
  const m = ev.metadata || {}, field = m.field || ev.message.split(':')[0];
  const hit = itemFor(field);
  if (found) overviewEvidence(field, m.observed || m.excerpt);
  if (!hit) return;
  const iid = hit[1], row = document.querySelector<HTMLElement>('#row-' + iid);
  if (!row || finished) return;
  if (found) prov[iid] = Math.max(prov[iid] || 0, 0.5); else if (prov[iid] === undefined) prov[iid] = 0;
  const val = row.querySelector<HTMLElement>('.row-val')!;
  if (found || !val.dataset.has) {
    val.innerHTML = `<div class="typed">${esc(m.observed || m.excerpt || (found ? 'Evidence found' : 'Source not accessible'))}${sourceHtml(m.url, m.source, m.synthetic)}</div>`;
    if (found) val.dataset.has = '1';
  }
  const b = row.querySelector<HTMLElement>('.badge')!;
  b.outerHTML = found ? '<span class="badge f">Evidence found</span>' : (val.dataset.has ? b.outerHTML : '<span class="badge u">Unavailable</span>');
  row.classList.add('flash'); setTimeout(() => row.classList.remove('flash'), 1100);
  provisionalTotals();
}

function onEvent(ev: StreamEvent): void {
  const t = ev.event_type, a = ev.agent_name;
  switch (t) {
    case 'verification.started': {
      const mode = ev.metadata?.mode || ''; const chip = $('#runMode');
      chip.textContent = mode; chip.className = 'mode-chip ' + (mode === 'LIVE' ? 'live' : 'replay');
      break;
    }
    case 'agent.started': agentStart[a] = performance.now(); setAgent(a, 'Starting…'); break;
    case 'tool.started':
      if (!agentDone.has(a)) setAgent(a, `${ev.metadata?.prefetch ? 'Prefetching' : 'Using'} ${ev.tool_name}… ${secs(a)}`);
      agentTools[a] = agentTools[a] || 0;
      break;
    case 'tool.completed': {
      const md = (ev.metadata || {}) as Record<string, unknown>;  // real work done: web searches + page fetches (registry pages: one per site read)
      agentTools[a] = (agentTools[a] || 0) + (Number(md.web_searches || 0) + Number(md.web_fetches || 0) || (Array.isArray(md.sites) ? md.sites.length : 1));
      const ag = document.querySelector<HTMLElement>('#ag-' + a);
      if (ag) {
        ag.querySelector<HTMLElement>('.agent-bar b')!.style.width = Math.min(95, agentTools[a] * 14) + '%';
      }
      break;
    }
    case 'evidence.collected': onEvidence(ev, true); break;
    case 'evidence.unavailable': onEvidence(ev, false); break;
    case 'agent.completed': {
      const ag = document.querySelector<HTMLElement>('#ag-' + a);
      const msg = ev.message.replace(/^[a-z_]+:\s*/, '').replace('record(s)', 'finding(s)');
      agentDone.add(a);
      if (ag) { ag.classList.add('done'); ag.querySelector<HTMLElement>('.agent-bar b')!.style.width = '100%'; }
      setAgent(a, `Done · ${msg} · ${secs(a)}`); sectionsDone();
      break;
    }
    case 'agent.failed':
      agentDone.add(a);
      setAgent(a, `Stopped (${ev.execution_status === 'TIMEOUT' ? 'time limit' : ev.execution_status}) · ${secs(a)}`);
      sectionsDone();
      break;
    case 'verification.finished': void finish(); break;
    case 'verification.failed': void pollUntilDone(); break;
  }
}

/* ---------- final results ---------- */
function showError(msg: string): void { const b = $('#errBanner'); b.textContent = msg; b.classList.add('show'); }

async function finish(): Promise<void> {
  if (finished) return;
  finished = true;
  if (es) { es.close(); es = null; }
  clearInterval(watchdog); clearInterval(ticker);
  let data: ProfileResponse;
  for (let i = 0; live && !liveResult && i < 40; i++) await sleep(250);  // the streamed result follows the last event by a moment
  try { data = liveResult ?? await api.getProfile(appId); }
  catch (e) { showError('Results could not be loaded: ' + (e as Error).message); return; }
  clearInterval(timer);
  applyFinal(data.profile, data.recommendation);
}

async function pollUntilDone(): Promise<void> {
  if (es) { es.close(); es = null; }
  for (let i = 0; i < 120; i++) {
    await sleep(1500);
    const st = await api.getStatus(appId);
    if (st.state === 'COMPLETED') { void finish(); return; }
    if (st.state === 'FAILED') {
      clearInterval(timer); showError('Verification failed: ' + (st.error || 'unknown error'));
      $('#runPill').classList.add('done'); $('#runTxt').textContent = 'Failed'; return;
    }
  }
  showError('Timed out waiting for the result.');
}

function applyFinal(p: Profile, rec: Recommendation): void {
  $('#gTag').textContent = 'FINAL';
  cfg.agents.forEach(ag => {
    if (agentDone.has(ag.key)) return;
    const el = document.querySelector<HTMLElement>('#ag-' + ag.key); if (!el) return;
    el.classList.add('done');
    el.querySelector<HTMLElement>('.agent-bar b')!.style.width = '100%';
    el.querySelector('.agent-state')!.textContent = 'Finished';
  });
  target = p.score;
  p.sections.forEach(s => {
    setRing(s.id, s.score);
    const counts: Record<string, number> = { verified: 0, partial: 0, mismatch: 0 };
    s.items.forEach(it => {
      counts[it.status] = (counts[it.status] || 0) + 1;
      const row = document.querySelector<HTMLElement>('#row-' + it.id); if (!row) return;
      const [cls, label] = verdict(it);
      row.querySelector('.c-ver')!.innerHTML = `<span class="badge ${cls}">${label}</span>`;
      row.querySelector<HTMLElement>('.row-val')!.innerHTML = citesCell(it);
      const note = row.querySelector<HTMLElement>('.c-note')!;
      note.innerHTML = it.notes ? `${esc(it.notes)}${it.notes_source === 'ai' ? '<span class="ai-tag">AI</span>' : ''}` : '';
      if (it.score_reason) note.innerHTML += `<div class="score-why ${e0(it)}">${esc(it.score_reason)}</div>`;
      if (it.l2) note.innerHTML += `<div class="l2-note ${it.l2.stance}"><b>Level 2 · ${L2_LABEL[it.l2.stance] || ''}:</b> ${esc(it.l2.finding)}</div>`;
      const sc = row.querySelector<HTMLElement>('.c-score')!, e = it.earned ?? 0, w = it.weight ?? 0;
      sc.className = 'c-score ' + (e >= w && w ? 'full' : e > 0 ? 'part' : 'zero');
      sc.innerHTML = `<b>${Number.isInteger(e) ? e : e.toFixed(1)}</b><small>/ ${w}</small>${it.score_source === 'ai' ? `<span class="ai-tag" title="Scored by the AI from how far the cited sites agree (${Math.round((it.ai_agreement ?? 0) * 100)}%)">AI</span>` : ''}`;
      row.classList.add('done');
    });
    if (s.id === 'dir') { const m = document.querySelector<HTMLElement>('#row-lbmap .row-val'); if (m && s.items[0]) m.innerHTML = landBorder(p.land_border, s.items[0]); }
    const st = $('#st-' + s.id);
    const flagged = counts.mismatch || 0;
    st.className = 'sec-status ' + (flagged ? 'p' : (counts.verified ? 'v' : ''));
    st.innerHTML = (flagged ? ICON_WARN : (counts.verified ? ICON_CHECK : '')) + `${counts.verified} verified · ${counts.partial || 0} partial${flagged ? ` · ${flagged} mismatch` : ''}`;
  });
  const rt = $('#rating');
  const hard = p.flags.some(f => f.severity === 'hard');
  rt.className = 'rating ' + (hard || p.flags.length ? 'warn' : (p.score >= 85 ? 'good' : ''));
  rt.textContent = '● ' + p.band;
  $('#scoreNote').textContent = `Evidence coverage ${p.coverage_pct}% of the weighted checks. Score version ${p.version} (${p.status === 'PROPOSED_NOT_APPROVED' ? 'weights pending GeM approval' : p.status}).`;
  $('#flags').innerHTML = '';  // the red flag list is not shown
  $('#checksMeta').textContent = `${p.sections.reduce((a, s) => a + s.items.filter(i => i.status !== 'not_checked').length, 0)} / ${p.sections.reduce((a, s) => a + s.items.length, 0)} items checked`;
  $('#runPill').classList.add('done'); $('#runTxt').textContent = 'Pending officer review';
  overviewFinal(p);
  $('#cTitle').textContent = `Verification complete · Trust score ${p.score}/100`;
  $('#cText').textContent = p.flags.length ? `${p.flags.length} item(s) need an officer's attention.` : 'No flags raised.';
  $('#recLine').textContent = `Land-border rule engine: ${String(rec.recommendation || '').replaceAll('_', ' ').toLowerCase()} · final decision: pending human review` + (rec.synthetic_notice ? ` · ${rec.synthetic_notice}` : '');
  $<HTMLAnchorElement>('#xlsBtn').href = api.exportUrl(appId);
  $<HTMLAnchorElement>('#jsonBtn').href = api.evidenceUrl(appId);
  $('#complete').classList.add('show');
  const l2 = $<HTMLButtonElement>('#l2Btn');
  l2.hidden = !(p.score < 80 && !p.level2_done);
  if (p.level2) {
    const panel = $('#l2panel'); panel.hidden = false;
    if (!document.querySelector('#l2Cmp')) { l2Steps(); L2_STEPS.forEach(([k]) => l2Mark(k, 'done')); }
    renderCompare(p.level2);
    $('#scoreNote').textContent += ` Level 2 (revision ${p.level2.level2.revision}); level 1 scored ${p.level2.level1.score}.`;
  }  // at 80 or above the level-1 result stands; after level 2 it is not offered again
  l2.disabled = false;
}

const L2_LABEL: Record<string, string> = { confirms: 'confirms level 1', contradicts: 'contradicts level 1', adds: 'adds new information', no_data: 'no data in the record' };
const L2_STEPS: Array<[string, string]> = [
  ['find', 'Find the company record'], ['prep', 'Prepare the company data for the model'], ['score', 'Fill the missing checks from our record'],
  ['model', 'Model explains what the record adds'], ['cmp', 'List what was added and what is still missing'],
];
// which step a stream event finishes, and which one it starts
const L2_FLOW: Record<string, [string | null, string | null]> = {
  'level2.lookup': [null, 'find'], 'level2.record_found': ['find', 'prep'], 'level2.prepared': ['prep', 'score'], 'level2.scoring': [null, 'score'],
  'level2.reassessing': ['score', 'model'], 'level2.reassessed': ['model', 'cmp'], 'level2.reassess_failed': ['model', 'cmp'], 'level2.compared': ['cmp', null],
};

function l2Steps(): void {
  $('#l2panel').innerHTML = `<div class="l2-h"><h3>Level 2 analysis</h3><span id="l2Sub">Company database record for this CIN</span></div>
    <ul class="l2-steps">${L2_STEPS.map(([k, label]) => `<li class="l2-step" id="l2s-${k}"><span class="l2-dot"></span><div><div class="l2-t">${label}</div><div class="l2-d"></div></div></li>`).join('')}</ul>
    <div id="l2Cmp"></div>`;
}
function l2Mark(k: string, cls: string, detail?: string): void {
  const el = document.querySelector<HTMLElement>('#l2s-' + k); if (!el) return;
  el.className = 'l2-step ' + cls;
  el.querySelector('.l2-dot')!.textContent = cls === 'done' ? '✓' : cls === 'fail' ? '!' : cls === 'skip' ? '–' : '';
  if (detail !== undefined) el.querySelector('.l2-d')!.textContent = detail;
}
function l2OnStep(s: Level2Step): void {
  const flow = L2_FLOW[s.type]; if (!flow) return;
  const [fin, start] = flow;
  if (start && start !== fin) l2Mark(start, 'active', s.type === 'level2.scoring' ? s.message : undefined);
  if (fin) {
    l2Mark(fin, s.type === 'level2.reassess_failed' ? 'fail' : 'done', s.type === 'level2.reassess_failed' ? s.message : undefined);
  }
  if (s.type === 'level2.record_found' || s.type === 'level2.prepared') l2Mark(s.type === 'level2.prepared' ? 'prep' : 'find', 'done', s.message);
  if (s.type === 'level2.reassessing') { const m = document.querySelector('#l2s-model .l2-d'); if (m) m.textContent = s.message; if (/skipped/.test(s.message)) l2Mark('model', 'skip', s.message); }
  if (s.type === 'level2.reassessed') l2Mark('model', 'done', s.message);
  if (s.type === 'level2.compared') l2Mark('cmp', 'done', s.message);
}

const sgn = (n: number): string => (n > 0 ? '+' : '') + (Number.isInteger(n) ? n : n.toFixed(1));
function renderCompare(c: Level2Compare): void {
  const cls = c.delta > 0 ? 'up' : c.delta < 0 ? 'down' : '';
  const tile = (h: Level2Compare['level1'], cap: string, extra: string): string =>
    `<div class="l2-tile ${extra}"><div class="lv">${cap}</div><div class="sc">${h.score}</div><div class="ver">version ${h.level} · revision ${h.revision}${h.score_version ? ' · ' + esc(h.score_version) : ''}</div><div class="bd">${esc(h.band)}</div></div>`;
  $('#l2Cmp').innerHTML = `<div class="l2-cmp"><div class="l2-tiles">${tile(c.level1, 'Level 1 · open-source web research', '')}
    <div class="l2-delta ${cls}">${sgn(c.delta)}</div>${tile(c.level2, 'Level 2 · gaps filled from our record', 'new')}</div>
    ${c.summary ? `<p class="l2-sum"><b>Model summary:</b> ${esc(c.summary)}${c.model ? ` <span class="ai-tag">AI</span>` : ''}</p>` : ''}
    <div class="l2-sub">Added from our company record (${c.added.length} check${c.added.length === 1 ? '' : 's'} that level 1 could not find)</div>
    ${c.added.length ? `<table class="l2-tbl"><tr><th>Check</th><th>Found in our record</th><th class="n">Points</th></tr>${c.added.map(r =>
      `<tr><td>${esc(r.label || r.id)}<div class="l2-d">${esc(r.section || '')}</div></td><td>${esc(String(r.value ?? '').slice(0, 140) || r.status_after.replaceAll('_', ' '))}<div class="l2-d">${esc(r.source || 'Company record')}</div></td><td class="n pos">+${+(r.earned_after - r.earned_before).toFixed(2)}</td></tr>`).join('')}</table>`
      : '<p class="l2-d">Our record had nothing that level 1 was missing.</p>'}
    <div class="l2-sub">Still missing after level 2 (${c.still_missing.length})</div>
    ${c.still_missing.length ? `<table class="l2-tbl"><tr><th>Check</th><th>Why</th><th class="n">Points open</th></tr>${c.still_missing.map(r =>
      `<tr><td>${esc(r.label || r.id)}<div class="l2-d">${esc(r.section || '')}</div></td><td>${esc(r.why || 'Not in the record')}</td><td class="n">${r.weight ?? ''}</td></tr>`).join('')}</table>` : '<p class="l2-d">Nothing is missing.</p>'}
    <p class="l2-d">${c.kept} check(s) that level 1 already had are unchanged.</p>
    <div class="l2-sub">Score by section</div>
    <table class="l2-tbl"><tr><th>Section</th><th class="n">Level 1</th><th class="n">Level 2</th><th class="n">Change</th></tr>
      ${c.sections.map(s => `<tr><td>${esc(s.title)}</td><td class="n">${s.before} / ${s.max}</td><td class="n">${s.after} / ${s.max}</td><td class="n ${s.delta > 0 ? 'pos' : s.delta < 0 ? 'neg' : ''}">${sgn(s.delta)}</td></tr>`).join('')}</table>
    <p class="l2-d" style="margin-top:10px">${c.record.shortened ? `Company record sent to the model: ${Math.round(c.record.sent_chars / 1024)} KB of ${Math.round(c.record.original_chars / 1024)} KB (very long lists were shortened). ` : 'Complete company record sent to the model. '}${c.reassess_error ? 'The model step failed; the score is from the rule engine only.' : ''}</p></div>`;
}

async function runLevel2(): Promise<void> {
  const btn = $<HTMLButtonElement>('#l2Btn'), msg = $('#l2Msg'), panel = $('#l2panel');
  btn.disabled = true; msg.className = 'l2-msg'; msg.textContent = '';
  panel.hidden = false; l2Steps(); l2Mark('find', 'active', 'Looking in the company database…');
  panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
  try {
    const r = await api.runLevel2(appId, l2OnStep);
    if (!r.available) { l2Mark('find', 'fail', r.message || "We don't have sufficient data for this company with us."); btn.hidden = true; msg.className = 'l2-msg warn'; msg.textContent = r.message || ''; return; }
    const d = await api.getProfile(appId);
    applyFinal(d.profile, d.recommendation);
    btn.hidden = true;
  } catch (e) { L2_STEPS.forEach(([k]) => { if (document.querySelector('#l2s-' + k)?.classList.contains('active')) l2Mark(k, 'fail', (e as Error).message); }); btn.disabled = false; msg.className = 'l2-msg warn'; msg.textContent = (e as Error).message; }
}
$('#l2Btn').addEventListener('click', () => { void runLevel2(); });

/* ---------- form ---------- */
const entityEl = $<HTMLInputElement>('#entity'), gstinEl = $<HTMLInputElement>('#gstin');

const CIN_RE = /^[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$/;  // 21 characters, e.g. L32101UP1993PLC066581

/** The CIN box needs exactly 21 characters in the CIN pattern; says what is wrong, or returns '' when fine. */
function cinProblem(g: string): string {
  if (g.length !== 21) return `The CIN must be exactly 21 characters (you entered ${g.length}).`;
  return CIN_RE.test(g) ? '' : 'This is not a valid CIN. It looks like L32101UP1993PLC066581.';
}

function validate(): StartBody | null {
  const n = entityEl.value.trim(), g = gstinEl.value.trim().toUpperCase(), bad = cinProblem(g);
  $('#fName').classList.toggle('invalid', n.length < 2); $('#fGst').classList.toggle('invalid', !!bad);
  if (bad) { $('#cinErr').textContent = bad; gstinEl.focus(); }
  return n.length >= 2 && !bad ? { entity_name: n, gstin: g } : null;
}
gstinEl.addEventListener('input', () => { gstinEl.value = gstinEl.value.toUpperCase().replace(/[^0-9A-Z]/g, ''); $('#fGst').classList.remove('invalid'); });
entityEl.addEventListener('input', () => $('#fName').classList.remove('invalid'));
[entityEl, gstinEl].forEach(el => el.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); void start(validate()); } }));
$('#submitBtn').addEventListener('click', () => void start(validate()));

async function start(body: StartBody | null): Promise<void> {
  if (!body || busy || !cfg) return;
  busy = true;
  $('#formErr').classList.remove('show');
  const btn = $<HTMLButtonElement>('#submitBtn'), label = btn.innerHTML;
  btn.disabled = true; btn.textContent = 'Starting verification… this can take a minute or two';  // the server may answer only when the run is over
  let res;
  live = null; liveResult = null;
  $('#l2panel').hidden = true;
  $<HTMLButtonElement>('#l2Btn').hidden = true; $('#l2Msg').textContent = '';
  try {
    if (cfg.stream_start) { live = await api.startLive(body); res = live.started; }  // serverless host: one streaming request
    else res = await api.startVerification(body);
  }
  catch (e) { $('#formErr').textContent = (e as Error).message; $('#formErr').classList.add('show'); busy = false; btn.disabled = false; btn.innerHTML = label; return; }
  btn.disabled = false; btn.innerHTML = label;
  appId = res.application_id; finished = false; prov = {}; agentTools = {}; target = 0; shown = 0;
  agentStart = {}; agentDone = new Set(); clearInterval(watchdog); clearInterval(ticker);
  $('#gTag').textContent = 'PROVISIONAL';
  window.scrollTo(0, 0);
  $('#sumName').textContent = res.entity_name; $('#sumGst').textContent = res.gstin;
  $('#sumName').classList.remove('show'); $('#sumGst').classList.remove('show');

  // The typed values "fly" from the form into the summary bar.
  const pairs: Array<[HTMLInputElement, HTMLElement, boolean]> = [[entityEl, $('#sumName'), false], [gstinEl, $('#sumGst'), true]];
  const flies = pairs.map(([inp, chip, mono]) => {
    const a = inp.getBoundingClientRect(), cs = getComputedStyle(inp);
    const f = document.createElement('div'); f.className = 'fly' + (mono ? ' mono' : ''); f.textContent = inp.value;
    Object.assign(f.style, { left: (a.left + parseFloat(cs.paddingLeft)) + 'px', top: a.top + 'px', height: a.height + 'px', lineHeight: a.height + 'px', fontSize: cs.fontSize, fontWeight: '500' });
    document.body.appendChild(f); inp.classList.add('ghost');
    return { f, chip, x: a.left + parseFloat(cs.paddingLeft), y: a.top + a.height / 2, fs: parseFloat(cs.fontSize) };
  });
  render();
  overviewReset(res.entity_name);
  $('#complete').classList.remove('show'); $('#errBanner').classList.remove('show');
  $('#runPill').classList.remove('done'); $('#runTxt').textContent = 'AI agents verifying…';
  $('#rating').className = 'rating'; $('#rating').textContent = 'Scanning…';
  $('#hero').classList.add('leaving'); document.body.classList.add('running');
  await sleep(380);
  await Promise.all(flies.map(o => {
    const b = o.chip.getBoundingClientRect(), cfs = parseFloat(getComputedStyle(o.chip).fontSize);
    const anim = o.f.animate(
      [{ transform: 'translate(0,0) scale(1)' }, { transform: `translate(${b.left - o.x}px, ${(b.top + b.height / 2) - o.y}px) scale(${cfs / o.fs})` }],
      { duration: 750, easing: 'cubic-bezier(.65,0,.25,1)', fill: 'forwards' });
    return anim.finished.then(() => { o.chip.classList.add('show'); o.f.remove(); });
  }));
  $('#hero').style.display = 'none';
  document.querySelectorAll('.reveal').forEach((el, i) => setTimeout(() => el.classList.add('in'), 60 * i));
  t0 = performance.now(); clearInterval(timer);
  timer = window.setInterval(() => { $('#elapsed').textContent = ((performance.now() - t0) / 1000).toFixed(1) + ' s'; }, 100);

  if (live) {
    live.attach((t, d) => {
      if (t === 'result') liveResult = d as ProfileResponse;
      else if (t === 'closed') { if (!finished) void finish(); }
      else if ((STREAM_EVENTS as readonly string[]).includes(t)) { try { onEvent(d as StreamEvent); } catch (e) { console.error(e); } }
    });
  } else {
  const source = new EventSource(api.streamUrl(appId)); es = source;
  STREAM_EVENTS.forEach(t => source.addEventListener(t, m => {
    try { onEvent(JSON.parse((m as MessageEvent<string>).data) as StreamEvent); } catch (e) { console.error(e); }
  }));
  source.onerror = () => { if (!finished && es && es.readyState === EventSource.CLOSED) void pollUntilDone(); };
  }
  // Safety net: if the live stream stalls or a proxy buffers it, the run's own status still ends the scan.
  if (!live) watchdog = window.setInterval(async () => {
    if (finished) return;
    try {
      const st = await api.getStatus(appId);
      if (st.state === 'COMPLETED') void finish();
      else if (st.state === 'FAILED') { clearInterval(watchdog); showError('Verification failed: ' + (st.error || 'unknown error')); }
    } catch { /* backend briefly unreachable: try again on the next tick */ }
  }, 8000);
  ticker = window.setInterval(() => {
    cfg.agents.forEach(a => {
      if (agentStart[a.key] && !agentDone.has(a.key)) {
        const st = document.querySelector('#ag-' + a.key + ' .agent-state');
        if (st) st.textContent = (st.textContent || '').replace(/\s\d+ s$/, '') + ' ' + secs(a.key);
      }
    });
  }, 1000);
  busy = false;
}

$('#againBtn').addEventListener('click', () => {
  if (es) { es.close(); es = null; }
  clearInterval(timer); clearInterval(watchdog); clearInterval(ticker); finished = true;
  document.body.classList.remove('running');
  document.querySelectorAll('.reveal').forEach(el => el.classList.remove('in'));
  const h = $('#hero'); h.style.display = ''; requestAnimationFrame(() => h.classList.remove('leaving'));
  [entityEl, gstinEl].forEach(el => { el.value = ''; el.classList.remove('ghost'); });
  $('#elapsed').textContent = '0.0 s'; target = 0; window.scrollTo(0, 0);
  setTimeout(() => entityEl.focus(), 400);
});

void loadConfig();
