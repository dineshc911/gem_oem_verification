"""Per-run event hub: persisted event history (events.jsonl) + live fan-out for SSE with Last-Event-ID resume."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

from ..agents.keys import AGENT_KEYS
from ..schemas.events import VerificationEvent
from .storage_service import Storage

# progress is derived from completed workflow stages, never from timers
STAGES = {"verification.started": 0.02, "document.extraction.completed": 0.08, "agents": 0.55, "evidence.aggregated": 0.65,
          "ownership.calculated": 0.72, "scoring.completed": 0.80, "recommendation.generated": 0.90,
          "manual_review.required": 0.95, "verification.finished": 1.0}
TERMINAL = {"verification.finished", "verification.failed"}


class EventHub:
    def __init__(self, storage: Storage):
        self.s = storage
        self._subs: dict[str, list[asyncio.Queue]] = {}
        self._counters: dict[str, int] = {}
        self._progress: dict[str, float] = {}
        self._agents_done: dict[str, int] = {}

    def _path(self, app_id: str, run_id: str) -> Path:
        return self.s.run_dir(app_id, run_id, create=True) / "events.jsonl"

    def history(self, app_id: str, run_id: str, after: int = 0) -> list[dict]:
        return [e for e in self.s.read_jsonl(self._path(app_id, run_id)) if e.get("event_id", 0) > after]

    def emit(self, app_id: str, run_id: str, event_type: str, message: str = "", *, agent_name: str | None = None,
             tool_name: str | None = None, execution_status: str = "OK", metadata: dict | None = None) -> dict:
        n = self._counters.get(run_id)
        if n is None:
            n = len(self.s.read_jsonl(self._path(app_id, run_id)))
        n += 1
        self._counters[run_id] = n
        prog = self._progress.get(run_id, 0.0)
        if event_type == "agent.completed" or event_type == "agent.failed":
            done = self._agents_done.get(run_id, 0) + 1
            self._agents_done[run_id] = done
            prog = max(prog, STAGES["document.extraction.completed"] + (STAGES["agents"] - STAGES["document.extraction.completed"]) * min(done, len(AGENT_KEYS)) / len(AGENT_KEYS))
        elif event_type in STAGES:
            prog = max(prog, STAGES[event_type])
        if event_type == "verification.failed":
            prog = self._progress.get(run_id, 0.0)
        self._progress[run_id] = prog
        ev = VerificationEvent(event_id=n, application_id=app_id, verification_run_id=run_id, event_type=event_type, agent_name=agent_name,
                               tool_name=tool_name, execution_status=execution_status, message=message[:500], progress=round(prog, 3),
                               metadata=_safe(metadata or {})).model_dump()
        if event_type != "heartbeat":
            self.s.append_jsonl(self._path(app_id, run_id), ev)
        for q in self._subs.get(run_id, []):
            q.put_nowait(ev)
        return ev

    async def stream(self, app_id: str, run_id: str, last_event_id: int = 0, heartbeat: float = 10.0) -> AsyncIterator[str]:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault(run_id, []).append(q)
        try:
            sent = last_event_id
            for ev in self.history(app_id, run_id, last_event_id):
                sent = ev["event_id"]
                yield _sse(ev)
                if ev["event_type"] in TERMINAL:
                    return
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=heartbeat)
                except asyncio.TimeoutError:
                    yield _sse({"event_id": sent, "event_type": "heartbeat", "application_id": app_id, "verification_run_id": run_id,
                                "message": "keep-alive", "progress": self._progress.get(run_id, 0.0)}, with_id=False)
                    continue
                if ev["event_id"] <= sent:
                    continue
                sent = ev["event_id"]
                yield _sse(ev)
                if ev["event_type"] in TERMINAL:
                    return
        finally:
            self._subs.get(run_id, []).remove(q) if q in self._subs.get(run_id, []) else None


def evidence_meta(e) -> dict:
    """Compact, display-safe description of one evidence record for the live stream (the full record is in evidence.json)."""
    obs = e.observed_value
    return {"field": e.field_name, "url": e.source_url, "access": e.access_status.value, "source": (e.source_name or "")[:120],
            "observed": None if obs in (None, "", []) else str(obs)[:200], "excerpt": (e.evidence_excerpt or "")[:240] or None,
            "synthetic": bool(e.is_synthetic)}


_SECRET_KEYS = {"api_key", "authorization", "token", "password", "secret"}


def _safe(d: dict) -> dict:
    return {k: ("[REDACTED]" if k.lower() in _SECRET_KEYS else v) for k, v in d.items()}


def _sse(ev: dict, with_id: bool = True) -> str:
    head = f"id: {ev['event_id']}\n" if with_id else ""
    return f"{head}event: {ev['event_type']}\ndata: {json.dumps(ev, default=str)}\n\n"
