import type { Level2Response, Level2Step, ProfileResponse, StartBody, StartResponse, StatusResponse, UiConfig } from './types';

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

export interface LiveRun {
  started: StartResponse;
  /** Start receiving the events (those that arrived meanwhile are delivered first). Types: STREAM_EVENTS, `result`, `closed`. */
  attach(fn: (type: string, data: unknown) => void): void;
}

/** Start a run and follow it over ONE streaming request (serverless hosts cannot run it in the background). Resolves as soon as the
 *  server says `started`, so the screen can move to the agent page at once. */
export async function startLive(body: StartBody): Promise<LiveRun> {
  const r = await fetch(`${API}/ui/verifications/live`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok || !r.body) {
    let msg = '';
    try { msg = ((await r.json()) as ErrorBody).error?.message || ''; } catch { /* not JSON */ }
    throw new Error(msg || `The server returned an unexpected answer (HTTP ${r.status}).`);
  }
  const reader = r.body.getReader(), dec = new TextDecoder();
  const queue: Array<[string, unknown]> = [];
  let handler: ((t: string, d: unknown) => void) | null = null, buf = '';
  const emit = (t: string, d: unknown): void => { if (handler) handler(t, d); else queue.push([t, d]); };
  let gotStarted: (s: StartResponse) => void = () => undefined, failStart: (e: Error) => void = () => undefined, isStarted = false;
  const startedP = new Promise<StartResponse>((ok, no) => { gotStarted = ok; failStart = no; });
  void (async () => {
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i: number;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, i); buf = buf.slice(i + 2);
          let type = 'message', data = '';
          block.split('\n').forEach(l => { if (l.startsWith('event:')) type = l.slice(6).trim(); else if (l.startsWith('data:')) data += l.slice(5).trim(); });
          if (!data) continue;
          let parsed: unknown;
          try { parsed = JSON.parse(data); } catch { continue; }
          if (type === 'started') { isStarted = true; gotStarted(parsed as StartResponse); } else emit(type, parsed);
        }
      }
    } catch { /* the connection dropped: reported below */ }
    if (!isStarted) failStart(new Error('The server closed the connection before the verification started.'));
    emit('closed', null);
  })();
  const started = await startedP;
  return { started, attach(fn) { handler = fn; queue.splice(0).forEach(([t, d]) => fn(t, d)); } };
}

/** Run level 2 over one streaming request; `onStep` gets every stage as it happens. Resolves with the final answer. */
export async function runLevel2(appId: string, onStep: (s: Level2Step) => void): Promise<Level2Response> {
  const r = await fetch(`${API}/applications/${appId}/level2/live`, { method: 'POST' });
  if (!r.ok || !r.body) {
    let msg = '';
    try { msg = ((await r.json()) as ErrorBody).error?.message || ''; } catch { /* not JSON */ }
    throw new Error(msg || `HTTP ${r.status}`);
  }
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i: number;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      let type = 'message', data = '';
      block.split('\n').forEach(l => { if (l.startsWith('event:')) type = l.slice(6).trim(); else if (l.startsWith('data:')) data += l.slice(5).trim(); });
      if (!data) continue;
      const parsed = JSON.parse(data);
      if (type === 'step') onStep(parsed as Level2Step);
      else if (type === 'done') return parsed as Level2Response;
      else if (type === 'failed') throw new Error((parsed as { message: string }).message);
    }
  }
  throw new Error('The connection closed before level 2 finished.');
}
