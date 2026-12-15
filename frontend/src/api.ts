import type { ProfileResponse, StartBody, StartResponse, StatusResponse, UiConfig } from './types';

// Same-origin by default (Vite proxies /api in dev). Override with VITE_API_BASE, e.g. http://127.0.0.1:8000
export const API = `${import.meta.env.VITE_API_BASE ?? ''}/api/v1`;

interface ErrorBody { error?: { message?: string } }

export async function getConfig(): Promise<UiConfig> {
  const r = await fetch(`${API}/ui/config`);
  return r.json();
}

export async function startVerification(body: StartBody): Promise<StartResponse> {
  const r = await fetch(`${API}/ui/verifications`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  let res: unknown = null;
  try { res = await r.json(); } catch { /* not JSON: a gateway or timeout page */ }
  if (!r.ok || res === null) {
    const msg = (res as ErrorBody | null)?.error?.message;
    throw new Error(msg || (r.status === 504 || r.status === 502 || r.status === 408
      ? 'The server took too long and stopped the request (HTTP ' + r.status + '). The verification may need a longer function time limit.'
      : `The server returned an unexpected answer (HTTP ${r.status}).`));
  }
  return res as StartResponse;
}

export async function getStatus(appId: string): Promise<StatusResponse> {
  return (await fetch(`${API}/applications/${appId}/status`)).json();
}

export async function getProfile(appId: string): Promise<ProfileResponse> {
  const r = await fetch(`${API}/applications/${appId}/profile`);
  if (!r.ok) throw new Error(((await r.json()) as ErrorBody).error?.message || String(r.status));
  return r.json();
}

export const streamUrl = (appId: string): string => `${API}/applications/${appId}/stream`;
export const exportUrl = (appId: string): string => `${API}/applications/${appId}/export`;
export const evidenceUrl = (appId: string): string => `${API}/applications/${appId}/evidence`;
