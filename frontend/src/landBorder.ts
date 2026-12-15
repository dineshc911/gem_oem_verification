import { MAP } from './mapData';
import { CITY } from './cities';
import { BORDER_CODE, NBLABEL, PIN } from './constants';
import type { LandBorder, ProfileItem } from './types';
import { esc } from './util';
import { ownerTree } from './ownerTree';

interface Party {
  name: string;
  role: 'Director' | 'Shareholder' | 'Corporate shareholder';
  country?: string;
  border?: string | boolean | null;
  pct: number | null;
}

const proj = (lon: number, lat: number): [number, number] =>
  [(lon - MAP.lon0) * MAP.k * MAP.c, (MAP.lat1 - lat) * MAP.k];

const isIndia = (c?: string): boolean => /^india/i.test(c || '');

function initials(n: string): string {
  return String(n).replace(/\(.*\)/, '').split(/\s+/).filter(w => /^[A-Za-z]/.test(w)).slice(0, 2).map(w => w[0].toUpperCase()).join('');
}

function avatar(x: number, y: number, h: Party, fill: string): string {
  const dir = h.role === 'Director';
  return `<g><title>${esc(h.name)} · ${esc(h.role)}${h.pct != null ? ` · ${h.pct}%` : ''}</title>
      <circle cx="${x}" cy="${y}" r="13" fill="${dir ? fill : '#fff'}" stroke="${fill}" stroke-width="2"/>
      <text x="${x}" y="${y + 3.8}" text-anchor="middle" font-size="10" font-weight="700" fill="${dir ? '#fff' : fill}">${esc(initials(h.name))}</text></g>`;
}

function parties(lb: LandBorder): Party[] {
  const out: Party[] = [];
  lb.directors.forEach(d => out.push({ name: d.name, role: 'Director', country: d.nationality, border: d.border, pct: null }));
  lb.holders.forEach(h => {
    const ex = out.find(o => o.name.toLowerCase() === h.name.toLowerCase());
    if (ex) { ex.pct = h.pct; if (!ex.country) ex.country = h.country; ex.border = ex.border || h.border; }
    else out.push({ name: h.name, role: h.kind === 'company' ? 'Corporate shareholder' : 'Shareholder', country: h.country, border: h.border, pct: h.pct });
  });
  return out;
}

function officeCity(addr?: string): string | null {
  if (!addr) return null;
  const low = addr.toLowerCase();
  return Object.keys(CITY).find(c => low.includes(c.toLowerCase())) || null;
}

/** Renders the "land-border" row: map of India, linked foreign parties, stat tiles and the rule-engine note. */
export function landBorder(lb: LandBorder, it: ProfileItem): string {
  const all = parties(lb);
  const india = all.filter(p => !p.border && isIndia(p.country));
  const foreign = all.filter(p => p.border);
  const other = all.filter(p => !p.border && p.country && !isIndia(p.country));
  const unknown = all.filter(p => !p.country);
  const city = officeCity(lb.registered_address);
  const [rx, ry] = proj(...(city ? CITY[city] : ([78.9, 21.5] as [number, number])));
  const f1 = (v: number): string => v.toFixed(1);
  const codes = [...new Set(foreign.map(p => BORDER_CODE[p.country ?? '']).filter(Boolean))];

  let g = `<rect width="${MAP.w}" height="${MAP.h}" fill="#f5f9fd"/><path d="${MAP.ctx}" fill="#eef1f5" stroke="#fff" stroke-width=".8"/>`;
  for (const k in MAP.nb) {
    const on = codes.includes(k);
    g += `<path d="${MAP.nb[k]}" fill="${on ? '#fbe6c2' : '#e4e9f0'}" stroke="${on ? '#e0a030' : '#fff'}" stroke-width="${on ? 1.4 : 1}"/>`;
  }
  g += `<path d="${MAP.india}" fill="#e3f4ea" stroke="#1fa86a" stroke-width="1.1" stroke-linejoin="round"/>`;
  for (const k in NBLABEL) {
    if (codes.includes(k)) continue;
    const [n, lo, la] = NBLABEL[k], [x, y] = proj(lo, la);
    g += `<text x="${f1(x)}" y="${f1(y)}" text-anchor="middle" font-size="10" font-weight="600" fill="#8a96aa">${n}</text>`;
  }
  { const [x, y] = proj(78.6, 22.4); g += `<text x="${f1(x)}" y="${f1(y)}" text-anchor="middle" font-size="17" font-weight="800" fill="#14532d" opacity=".85">INDIA</text>`; }

  codes.forEach(code => {
    const [fx, fy] = proj(...PIN[code]);
    const dx = rx - fx, dy = ry - fy, d = Math.hypot(dx, dy) || 1, mx = (fx + rx) / 2 - dy / d * 40, my = (fy + ry) / 2 + dx / d * 40;
    g += `<path class="lnk" d="M${f1(fx)} ${f1(fy)} Q${f1(mx)} ${f1(my)} ${f1(rx)} ${f1(ry)}" fill="none" stroke="#e0a030" stroke-width="2.2"/>`;
  });
  g += `<circle class="pulse" cx="${f1(rx)}" cy="${f1(ry)}" r="9" fill="#1fa86a"/><circle cx="${f1(rx)}" cy="${f1(ry)}" r="6" fill="#178a55" stroke="#fff" stroke-width="2"/>`;
  india.slice(0, 6).forEach((h, i) => { g += avatar(rx + (i - (Math.min(india.length, 6) - 1) / 2) * 29, ry - 28, h, '#178a55'); });
  g += `<text x="${f1(rx + 12)}" y="${f1(ry + 16)}" font-size="11" font-weight="700" fill="#14532d" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(city || 'Registered office (city not on record)')}</text>`;
  codes.forEach(code => {
    const [fx, fy] = proj(...PIN[code]);
    const mine = foreign.filter(p => BORDER_CODE[p.country ?? ''] === code).slice(0, 4);
    g += `<circle class="pulse" cx="${f1(fx)}" cy="${f1(fy)}" r="9" fill="#e0a030"/><circle cx="${f1(fx)}" cy="${f1(fy)}" r="6" fill="#b7791f" stroke="#fff" stroke-width="2"/>`;
    mine.forEach((h, i) => { g += avatar(fx + (i - (mine.length - 1) / 2) * 29, fy - 28, h, '#b7791f'); });
    g += `<text x="${f1(fx)}" y="${f1(fy - 50)}" text-anchor="middle" font-size="12.5" font-weight="800" fill="#b7791f" paint-order="stroke" stroke="#fff" stroke-width="3.5">${esc(NBLABEL[code][0])}</text>`;
  });

  const row = (x: number, y: number, w: number, h: Party, col: string): string =>
    `<text x="${x + 10}" y="${y}" font-size="10.5" fill="#14213d">${esc(String(h.name).slice(0, 26))} <tspan fill="#5d6b82">· ${esc(h.role === 'Director' ? 'Director' : (h.role === 'Corporate shareholder' ? 'Investor' : 'Holder'))}</tspan></text>${h.pct != null ? `<text x="${x + w - 10}" y="${y}" text-anchor="end" font-size="10.5" font-weight="700" fill="${col}">${h.pct}%</text>` : ''}`;
  const box = (x: number, y: number, w: number, title: string, list: Party[], total: number, col: string, stroke: string): string => {
    const n = Math.min(list.length, 6), hgt = (n + 2) * 16 + 14;
    let t = `<rect x="${x}" y="${y}" width="${w}" height="${hgt}" rx="9" fill="#fff" fill-opacity=".96" stroke="${stroke}"/><text x="${x + 10}" y="${y + 18}" font-size="11" font-weight="800" fill="${col}">${esc(title)}</text>`;
    list.slice(0, 6).forEach((h, i) => { t += row(x, y + 18 + (i + 1) * 16, w, h, col); });
    const ty = y + 18 + (n + 1) * 16;
    return t + `<text x="${x + 10}" y="${ty}" font-size="10.5" font-weight="700" fill="#14213d">Direct holding</text><text x="${x + w - 10}" y="${ty}" text-anchor="end" font-size="11" font-weight="800" fill="${col}">${total}%</text>`;
  };
  const lbPct = lb.border_direct_pct, inPct = Math.round(india.reduce((a, p) => a + (p.pct || 0), 0) * 100) / 100;
  if (foreign.length) g += box(322, 306, 236, `⚠ ${codes.map(c => NBLABEL[c][0]).join(', ')} · land-border link`, foreign, lbPct, '#b7791f', '#e8c98a');
  if (india.length) g += box(6, 404, 196, `India${city ? ` · ${city}` : ''}`, india, inPct, '#178a55', '#a8dcc0');
  g += `<g font-size="10" fill="#5d6b82"><rect x="6" y="6" width="430" height="22" rx="6" fill="#fff" fill-opacity=".92"/>
      <circle cx="18" cy="17" r="5" fill="#5d6b82"/><text x="28" y="20.5">Director</text>
      <circle cx="82" cy="17" r="5" fill="#fff" stroke="#5d6b82" stroke-width="1.6"/><text x="92" y="20.5">Shareholder only</text>
      <line x1="180" y1="17" x2="200" y2="17" stroke="#e0a030" stroke-width="2" stroke-dasharray="4 3"/><text x="206" y="20.5">Land-border link to entity</text>
      <circle cx="342" cy="17" r="5" fill="#178a55" stroke="#fff" stroke-width="1.5"/><text x="352" y="20.5">Registered office</text></g>`;

  const nIn = lb.directors.filter(d => !d.border && isIndia(d.nationality)).length, nB = lb.directors.filter(d => d.border).length;
  const tiles = `<div class="lb-stats">
        <div class="lb-tile"><small>Directors</small><b>${nIn} India${nB ? ` · ${nB} land-border` : ''}</b></div>
        <div class="lb-tile ${lbPct ? 'warn' : 'ok'}"><small>Land-border shareholding (direct)</small><b>${lbPct}%</b></div>
        <div class="lb-tile ok"><small>Indian shareholding (direct)</small><b>${inPct}%</b></div></div>`;
  const split = (lbPct || inPct) ? `<div class="lb-split"><span style="width:${Math.max(inPct, 0)}%">India ${inPct}%</span>${lbPct ? `<span class="w" style="width:${lbPct}%">Land-border ${lbPct}%</span>` : ''}</div>` : '';
  const note = foreign.length
    ? `<div class="lb-note"><b>Action needed:</b> Under GFR Rule 144(xi), a bidder from a country sharing a land border with India can bid only if it is registered with the competent authority (DPIIT). Check the seller's registration certificate. Rule engine: ${esc(it.detail || '')}</div>`
    : `<div class="lb-note" style="background:var(--green-bg);color:#14532d">No director or direct shareholder from a land-border country on record. Rule engine: ${esc(it.detail || '')}</div>`;
  const unk = unknown.length ? `<div class="unknown-note">Nationality not on record for: ${esc(unknown.map(u => u.name).join(', '))}. An officer must confirm it from documents.</div>` : '';
  const oth = other.length ? `<div class="unknown-note">Other foreign parties: ${esc(other.map(o => `${o.name} (${o.country})`).join(', '))}.</div>` : '';
  return `${ownerTree(lb.tree)}<div class="lbwrap"><svg class="lbmap" viewBox="0 0 ${MAP.w} ${MAP.h}" role="img" aria-label="Map of India with directors and shareholders">${g}</svg>
      ${tiles}${split}${note}${unk}${oth}
      <div class="lb-foot">India's boundary follows the official outline (DataMeet "india-composite", based on Survey of India maps). Neighbouring countries from Natural Earth, for context only. Data shown is what the application and verified evidence state.</div></div>`;
}
