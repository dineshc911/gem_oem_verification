import type { Profile } from './types';
import { $, esc } from './util';

// The "Company overview" card: a short description plus overview bullets, filled in as agents report findings.
// Everything shown comes from collected evidence / the scored profile; nothing is generated here.

type Key = 'description' | 'status' | 'incorporated' | 'office' | 'directors' | 'website' | 'brand';

const BULLETS: Array<[Exclude<Key, 'description'>, string]> = [
  ['status', 'Status'],
  ['incorporated', 'Incorporated'],
  ['office', 'Registered office'],
  ['directors', 'Directors'],
  ['website', 'Website'],
  ['brand', 'Products / brand'],
];

// Evidence field (streamed while agents run) -> overview slot
const FIELD_KEY: Record<string, Key> = {
  'company.business_activity': 'description',
  'mca.status': 'status',
  'company.incorporation_date': 'incorporated',
  'company.registered_address': 'office',
  'mca.directorCount': 'directors',
  'company.directors': 'directors',
  'website.official': 'website',
  'product.brand': 'brand',
  'product.manufacturer': 'brand',
};

// Scored profile item id (available once the run finishes) -> overview slot
const ITEM_KEY: Record<string, Key> = {
  business_activity: 'description',
  company_status: 'status',
  incorporation: 'incorporated',
  registered_office: 'office',
  directors: 'directors',
  website: 'website',
  product: 'brand',
};

const MAX: Record<Key, number> = { description: 320, status: 60, incorporated: 60, office: 140, directors: 80, website: 100, brand: 100 };

let values: Partial<Record<Key, string>> = {};

const clip = (s: string, n: number): string => (s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s);

function draw(final: boolean): void {
  const d = values.description;
  $('#ovDesc').innerHTML = d ? esc(d) : `<span class="ov-wait">${final ? 'Description not available.' : 'Looking for a description of the business…'}</span>`;
  const items = BULLETS.filter(([k]) => values[k]).map(([k, label]) => `<li class="ov-in"><b>${label}:</b> ${esc(values[k])}</li>`);
  if (!final) items.push('<li class="ov-wait">⋯ looking for more</li>');
  else if (!items.length) items.push('<li class="ov-wait">No overview details were found.</li>');
  $('#ovList').innerHTML = items.join('');
}

export function overviewReset(entityName: string): void {
  values = {};
  $('#ovName').textContent = entityName;
  $('#ovMeta').textContent = 'building…';
  $('#ovMeta').classList.remove('done');
  draw(false);
}

/** Called for each streamed evidence finding. */
export function overviewEvidence(field: string, observed: string | undefined): void {
  const key = FIELD_KEY[field];
  if (!key || !observed) return;
  values[key] = clip(observed.trim(), MAX[key]);
  draw(false);
}

/** Called once with the scored profile: final values replace the provisional ones. */
export function overviewFinal(p: Profile): void {
  p.sections.forEach(s => s.items.forEach(it => {
    const key = ITEM_KEY[it.id];
    if (key && it.value && (it.status === 'verified' || it.status === 'partial' || !values[key])) values[key] = clip(it.value.trim(), MAX[key]);
  }));
  $('#ovMeta').textContent = 'complete';
  $('#ovMeta').classList.add('done');
  draw(true);
}
