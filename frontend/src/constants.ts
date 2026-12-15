import type { ItemStatus } from './types';

export const COLORS: Record<string, string> = { gov: '#0b2a4a', biz: '#2563c9', dir: '#7a4cc2', media: '#d9622b' };

export const ICONS: Record<string, string> = {
  gov: '<path d="M3 10l9-6 9 6M5 10v8M9.5 10v8M14.5 10v8M19 10v8M3 20h18"/>',
  biz: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.7 3.8 5.7 3.8 9s-1.3 6.3-3.8 9c-2.5-2.7-3.8-5.7-3.8-9S9.5 5.7 12 3z"/>',
  dir: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><circle cx="17.5" cy="9" r="2.5"/><path d="M16 14.2c2.9.2 5 2.6 5 5.8"/>',
  media: '<path d="M4 5h12v14H6a2 2 0 0 1-2-2V5z"/><path d="M16 9h4v8a2 2 0 0 1-2 2h-2"/><path d="M7 9h6M7 12.5h6M7 16h4"/>',
};

export const AGENT_ICON: Record<string, string> = {
  government: 'gov', ownership: 'dir', digital_presence: 'biz', media: 'media', public_intelligence: 'media',
};

export const ICON_CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
export const ICON_WARN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M12 7v6M12 17h.01"/></svg>';
export const ICON_X = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M7 7l10 10M17 7L7 17"/></svg>';

export const FINAL_BADGE: Record<ItemStatus, [string, string]> = {
  verified: ['v', ICON_CHECK + 'Verified'],
  partial: ['p', ICON_WARN + 'Partial'],
  mismatch: ['m', ICON_X + 'Mismatch'],
  not_verified: ['nv', 'Not verified'],
  not_checked: ['nc', 'Not checked'],
};

export const STREAM_EVENTS = [
  'verification.started', 'checks.completed', 'agent.started', 'tool.started', 'tool.completed', 'tool.failed',
  'evidence.collected', 'evidence.unavailable', 'agent.completed', 'agent.failed', 'evidence.aggregated',
  'verification.completed', 'ownership.calculated', 'scoring.completed', 'profile.scored',
  'recommendation.generated', 'manual_review.required', 'verification.finished', 'verification.failed',
];

export const BORDER_CODE: Record<string, string> = {
  China: 'CN', Pakistan: 'PK', Bangladesh: 'BD', Nepal: 'NP', Bhutan: 'BT', Myanmar: 'MM', Afghanistan: 'AF',
};
export const PIN: Record<string, [number, number]> = {
  CN: [89.0, 33.6], PK: [68.5, 27.0], BD: [90.41, 23.81], NP: [85.32, 27.72], BT: [89.64, 27.47], MM: [96.1, 19.75], AF: [66.0, 33.5],
};
export const NBLABEL: Record<string, [string, number, number]> = {
  AF: ['Afghanistan', 65.2, 33.9], PK: ['Pakistan', 67.6, 27.6], CN: ['China', 95.5, 35.5], NP: ['Nepal', 83.6, 28.55],
  BT: ['Bhutan', 90.5, 28.55], BD: ['Bangladesh', 90.0, 25.2], MM: ['Myanmar', 96.2, 21.6],
};
