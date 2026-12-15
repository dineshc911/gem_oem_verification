import type { TreeNode, OwnerTree } from './types';
import { esc } from './util';

const CW = 178, GAP_X = 18, GAP_Y = 56, PAD = 12;

interface Pill { t: string; cls: 'own' | 'eff' | 'dir' | 'warn' | 'mute' }
interface Card { n: TreeNode; pills: Pill[][]; lines: string[]; sub: string; h: number; x: number; y: number }

const PILL_STYLE: Record<Pill['cls'], [string, string]> = {
  own: ['#e7efff', '#1d3f8f'], eff: ['#efe7ff', '#4c2a99'], dir: ['#e6f4ec', '#14633f'], warn: ['#fbe6c2', '#7a5313'], mute: ['#eef1f5', '#5d6b82'],
};

const pillW = (t: string): number => Math.round(t.length * 5.9 + 14);

function wrap(name: string, max = 21): string[] {
  const words = name.split(/\s+/), out: string[] = [];
  let cur = '';
  for (const w of words) {
    if ((cur + ' ' + w).trim().length > max && cur) { out.push(cur); cur = w; } else cur = (cur + ' ' + w).trim();
  }
  if (cur) out.push(cur);
  return out.slice(0, 2).map((l, i, a) => (i === 1 && words.join(' ').length > a.join(' ').length + 1 ? l.slice(0, max - 1) + '…' : l));
}

function pillsFor(n: TreeNode, t: OwnerTree, byId: Map<string, TreeNode>): Pill[] {
  const out: Pill[] = [];
  const mine = t.links.filter(l => l.from === n.id && l.pct != null);
  mine.forEach(l => {
    const to = byId.get(l.to);
    out.push({ t: `owns ${l.pct}%${to && to.id !== t.root ? ` of ${to.name.split(' ')[0]}` : ''}`, cls: 'own' });
  });
  if (n.kind !== 'applicant' && n.eff_pct != null && (n.depth > 1 || (mine[0] && Math.abs((mine[0].pct ?? 0) - n.eff_pct) > 0.05))) {
    out.push({ t: `really ${n.eff_pct}%`, cls: 'eff' });
  }
  if (n.director) out.push({ t: mine.length ? 'also director' : `Director${n.director.role && !/^director$/i.test(n.director.role) ? ', ' + n.director.role : ''}`, cls: 'dir' });
  if (n.director?.din) out.push({ t: `DIN ${n.director.din}`, cls: 'mute' });
  if (n.kind !== 'applicant' && !n.country) out.push({ t: 'nationality not on record', cls: 'warn' });
  if (n.border) out.push({ t: 'land-border country', cls: 'warn' });
  if (n.kind === 'applicant') out.push({ t: 'Applicant', cls: 'dir' });
  return out;
}

function flow(pills: Pill[]): Pill[][] {
  const rows: Pill[][] = [[]];
  let w = 0;
  for (const p of pills) {
    const pw = pillW(p.t) + 4;
    if (w + pw > CW - 16 && rows[rows.length - 1].length) { rows.push([]); w = 0; }
    rows[rows.length - 1].push(p);
    w += pw;
  }
  return rows;
}

/** Tree of who owns the applicant (owners above, the applicant at the bottom) with the directors beside the direct owners. */
export function ownerTree(t: OwnerTree | undefined): string {
  if (!t || t.nodes.length < 2) {
    return '<div class="unknown-note">No directors or shareholders found in open sources yet. The tree appears when the research names them.</div>';
  }
  const byId = new Map(t.nodes.map(n => [n.id, n] as [string, TreeNode]));
  const rows: Card[][] = [];
  for (let d = t.max_depth; d >= 0; d--) {
    const nodes = t.nodes.filter(n => n.depth === d);
    rows.push(nodes.map(n => {
      const pills = flow(pillsFor(n, t, byId)), lines = wrap(n.name);
      const sub = n.kind === 'applicant' ? 'Company' : `${n.kind === 'company' ? 'Company' : 'Person'}${n.country ? ', ' + n.country : ''}`;
      return { n, pills, lines, sub, h: 14 + lines.length * 15 + 16 + pills.length * 21 + 10, x: 0, y: 0 };
    }));
  }
  // owners with a stake first (persons, then companies), directors-only last; deeper rows follow the parent's position
  const rank = (c: Card): number => (c.n.director && !t.links.some(l => l.from === c.n.id && l.pct != null) ? 2 : c.n.kind === 'company' ? 1 : 0);
  const widest = Math.max(...rows.map(r => r.length * (CW + GAP_X) - GAP_X)) + PAD * 2;
  const W = Math.max(widest, 660);
  let y = PAD;
  const pos = new Map<string, Card>();
  for (const row of rows) {
    row.forEach(c => { c.y = y; pos.set(c.n.id, c); });
    y += Math.max(...row.map(c => c.h)) + GAP_Y;
  }
  // x positions: bottom-up so a parent is placed before its owners; owners are centred above their parent
  for (let i = rows.length - 1; i >= 0; i--) {
    const row = rows[i], total = row.length * (CW + GAP_X) - GAP_X;
    if (i === rows.length - 1) { row.forEach((c, k) => { c.x = (W - total) / 2 + k * (CW + GAP_X); }); continue; }
    const key = (c: Card): number => { const l = t.links.find(k => k.from === c.n.id), p = l ? pos.get(l.to) : undefined; return p ? p.x : W / 2; };
    row.sort((a, b) => key(a) - key(b) || rank(a) - rank(b));
    // each parent's owners sit centred above it; overlaps are pushed right, then the row is pulled back inside the canvas
    const parentOf = (c: Card): string => t.links.find(k => k.from === c.n.id)?.to ?? '';
    const groups = new Map<string, Card[]>();
    row.forEach(c => groups.set(parentOf(c), [...(groups.get(parentOf(c)) ?? []), c]));
    let edge = PAD - (CW + GAP_X);
    for (const [pid, gr] of groups) {
      const p = pos.get(pid), gw = gr.length * (CW + GAP_X) - GAP_X;
      let x = Math.max((p ? p.x + CW / 2 : W / 2) - gw / 2, edge + CW + GAP_X);
      gr.forEach(c => { c.x = x; x += CW + GAP_X; edge = c.x; });
    }
    const over = Math.max(...row.map(c => c.x + CW)) - (W - PAD);
    if (over > 0) row.forEach(c => { c.x -= over; });
    void total;
  }
  const H = y - GAP_Y + PAD;
  let g = '';
  for (const l of t.links) {
    const a = pos.get(l.from), b = pos.get(l.to);
    if (!a || !b) continue;
    const x1 = a.x + CW / 2, y1 = a.y + a.h, x2 = b.x + CW / 2, y2 = b.y, ym = y1 + (y2 - y1) / 2;
    g += `<path d="M${x1} ${y1} V${ym} H${x2} V${y2}" fill="none" stroke="${a.n.border ? '#e0a030' : '#b9c4d6'}" stroke-width="1.6"${l.pct == null ? ' stroke-dasharray="4 4"' : ''}/>`;
  }
  for (const c of pos.values()) {
    const n = c.n, app = n.kind === 'applicant', only = !!n.director && !t.links.some(l => l.from === n.id && l.pct != null) && !app;
    const fill = app ? '#14213d' : n.border ? '#fff7e6' : '#fff', stroke = n.border ? '#e0a030' : app ? '#14213d' : '#c3cddd';
    g += `<g><title>${esc(n.name)}${n.country ? ' · ' + esc(n.country) : ''}</title><rect x="${c.x}" y="${c.y}" width="${CW}" height="${c.h}" rx="11" fill="${fill}" stroke="${stroke}" stroke-width="1.3"${only ? ' stroke-dasharray="5 4"' : ''}/>`;
    c.lines.forEach((ln, i) => { g += `<text x="${c.x + CW / 2}" y="${c.y + 21 + i * 15}" text-anchor="middle" font-size="12.5" font-weight="700" fill="${app ? '#fff' : '#14213d'}">${esc(ln)}</text>`; });
    const sy = c.y + 21 + (c.lines.length - 1) * 15 + 16;
    g += `<text x="${c.x + CW / 2}" y="${sy}" text-anchor="middle" font-size="11" fill="${app ? '#c9d3e6' : '#5d6b82'}">${esc(c.sub)}</text>`;
    c.pills.forEach((row, ri) => {
      const tot = row.reduce((s, p) => s + pillW(p.t) + 4, -4);
      let px = c.x + (CW - tot) / 2;
      const py = sy + 8 + ri * 21;
      row.forEach(p => {
        const [bg, fg] = PILL_STYLE[p.cls], w = pillW(p.t);
        g += `<rect x="${px}" y="${py}" width="${w}" height="17" rx="8.5" fill="${bg}"/><text x="${px + w / 2}" y="${py + 12}" text-anchor="middle" font-size="10.2" font-weight="700" fill="${fg}">${esc(p.t)}</text>`;
        px += w + 4;
      });
    });
    g += '</g>';
  }
  const dirs = t.nodes.filter(n => n.director);
  const list = dirs.length
    ? `<div class="tree-dirs"><b>Directors on record (${dirs.length}):</b> ${dirs.map(d => `${esc(d.name)} <span>(${esc(d.country || 'nationality not on record')}${d.director?.din ? ', DIN ' + esc(d.director.din) : ''})</span>`).join(' · ')}</div>`
    : '<div class="unknown-note">No directors found in open sources.</div>';
  return `<div class="treewrap"><button type="button" class="tree-big" onclick="this.closest('.treewrap').classList.toggle('big');this.textContent=this.closest('.treewrap').classList.contains('big')?'Close':'Enlarge'">Enlarge</button><svg class="ownertree" viewBox="0 0 ${W} ${H}" role="img" aria-label="Ownership and directors tree">${g}</svg>
    <div class="tree-legend"><span><i class="solid"></i>Owner (solid box)</span><span><i class="dashed"></i>Director only (dashed box)</span><span><i class="amb"></i>Land-border country</span></div>${list}</div>`;
}
