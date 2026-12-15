from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse

from ..dependencies import Container, container, spend
from ..utils.exceptions import NotFound

router = APIRouter(prefix="/api/v1/applications", tags=["verification"])


@router.post("/{application_id}/verify", status_code=202, dependencies=[Depends(spend)])
async def start_verification(application_id: str, response: Response, idempotency_key: str | None = Header(default=None),
                       refresh: bool = False, c: Container = Depends(container)):
    if refresh:  # skip the per-CIN fact cache and the Claude local cache for this run
        c.executor.fresh.add(application_id)
    status, created = c.executor.start(application_id, idempotency_key)
    if not created:
        response.status_code = 200  # duplicate request: existing run returned, nothing new started
        status["duplicate_request"] = True
    return status


@router.get("/{application_id}/status")
def get_status(application_id: str, c: Container = Depends(container)):
    return c.executor.status(application_id)


@router.get("/{application_id}/stream")
async def stream(application_id: str, request: Request, run_id: str | None = None, last_event_id: int | None = None,
                 last_event_header: str | None = Header(default=None, alias="Last-Event-ID"), c: Container = Depends(container)):
    rec = c.apps.get(application_id)
    rid = run_id or rec.latest_run_id
    if not rid:
        raise NotFound("No verification run for this application")
    after = last_event_id if last_event_id is not None else (int(last_event_header) if (last_event_header or "").isdigit() else 0)
    return StreamingResponse(c.hub.stream(application_id, rid, after), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
