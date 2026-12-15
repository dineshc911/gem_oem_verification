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
  const res = await r.json();
  if (!r.ok) throw new Error((res as ErrorBody).error?.message || `HTTP ${r.status}`);
  return res;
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
