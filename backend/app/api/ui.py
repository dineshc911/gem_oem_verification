"""The OEM verification screen (/ui) and the small API it uses.

/ui serves the built TypeScript frontend (frontend/dist, produced by `npm run build` in frontend/). The screen sends an
entity name and ID (or picks a synthetic demo case), follows the existing SSE stream, then reads the deterministic
profile score. The old static/ui.html is no longer served.
"""
from __future__ import annotations

import asyncio
import json
import os

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..agents.keys import AGENT_KEYS, AGENT_LABELS
from ..config import ROOT
from ..dependencies import Container, api_key, container, spend
from ..schemas.application import ApplicationCreate, ApplicationForm
from ..services.profile_scorecard import load_profile_config
from ..utils.exceptions import AppError, NotFound

router = APIRouter(tags=["ui"])
DIST = ROOT.parent / "frontend" / "dist"  # ROOT is backend/; the frontend sits beside it
DEMO = ROOT / "demo_cases"


class UiStart(BaseModel):
    entity_name: str = Field(default="", max_length=200)
    gstin: str = Field(default="", max_length=21)  # holds a 15-char GSTIN or a 21-char CIN
    demo_case_id: str | None = None
    fresh: bool = False  # bypass the Claude local cache and the stored findings for this run


@router.get("/ui", response_class=HTMLResponse, include_in_schema=False)
def page():
    index = DIST / "index.html"
    if not index.exists():
        return HTMLResponse("<h3>Frontend not built</h3><p>Run <code>npm install &amp;&amp; npm run build</code> in the "
                            "<code>frontend</code> folder, then reload. (For development run <code>npm run dev</code> "
                            "and open http://localhost:5173.)</p>", status_code=503, headers={"Cache-Control": "no-store"})
    return HTMLResponse(index.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


def _demo_cases() -> list[dict]:
    out = []
    for p in sorted(DEMO.glob("case_*")):
        if (p / "meta.json").exists() and (p / "form.json").exists():
            meta, form = json.loads((p / "meta.json").read_text(encoding="utf-8")), json.loads((p / "form.json").read_text(encoding="utf-8"))
            out.append({"id": p.name, "title": meta.get("title", p.name), "entity_name": form["applicant"]["name"],
                        "gstin": form["applicant"].get("gstin", "")})
    return out


@router.get("/api/v1/ui/config", dependencies=[Depends(api_key)])
def ui_config(c: Container = Depends(container)):
    s = c.settings
    pcfg = load_profile_config(s.config_dir)
    sections = [{k: sec.get(k) for k in ("id", "title", "short", "subtitle", "agents")} |
                {"items": [{k: it.get(k) for k in ("id", "no", "label", "weight", "fields", "prefix", "kind", "check", "critical")} for it in sec["items"]]}
                for sec in pcfg["sections"]]
    return {"execution_mode": s.execution_mode.upper(), "missing_live_credentials": s.missing_live_credentials(),
            "registry_configured": bool(s.probe42_api_key and s.probe42_base_url), "sections": sections,
            "agents": [{"key": k, "label": AGENT_LABELS[k]} for k in AGENT_KEYS], "demo_cases": _demo_cases(),
            "stream_start": bool(os.environ.get("VERCEL")), "profile_version": pcfg["version"], "profile_status": pcfg["status"]}


def _create_run(body: UiStart, c: Container):
    if body.demo_case_id:
        p = DEMO / body.demo_case_id
        if not body.demo_case_id.startswith("case_") or not (p / "form.json").exists():
            raise NotFound(f"Unknown demo case {body.demo_case_id}")
        form = ApplicationForm(**json.loads((p / "form.json").read_text(encoding="utf-8")))
        rec = c.apps.create(ApplicationCreate(form=form, demo_case_id=body.demo_case_id))
        c.audit.log(rec.application_id, "demo.case.created", "ui", case_id=body.demo_case_id)
    else:
        name, ident = body.entity_name.strip(), body.gstin.strip().upper().replace(" ", "")
        if len(name) < 2:
            raise AppError("Enter the registered entity name.", code="validation_error", status_code=422)
        if len(ident) != 21:
            raise AppError(f"The CIN must be exactly 21 characters; you entered {len(ident)}.", code="validation_error", status_code=422)
        from ..utils.id_checks import check_cin
        if not check_cin(ident)["format_valid"]:
            raise AppError("This is not a valid CIN: it must look like L32101UP1993PLC066581.", code="validation_error", status_code=422)
        form = ApplicationForm(applicant={"role": "OEM", "name": name, "cin": ident}, docs={"source": "", "consortium": "unknown"})  # consortium unknown until a page shows it (T5)
        rec = c.apps.create(ApplicationCreate(form=form))
        c.audit.log(rec.application_id, "application.created", "ui", name=name)
    if body.fresh:
        c.executor.fresh.add(rec.application_id)
    status, _ = c.executor.start(rec.application_id)
    return rec, status


def _started(rec, status) -> dict:
    return {"application_id": rec.application_id, "run_id": status.get("run_id"), "mode": status.get("mode"),
            "entity_name": rec.form.applicant.name, "gstin": rec.form.applicant.cin or rec.form.applicant.gstin, "demo_case_id": rec.demo_case_id}


@router.post("/api/v1/ui/verifications", status_code=202, dependencies=[Depends(spend)])
async def ui_start(body: UiStart, c: Container = Depends(container)):
    rec, status = _create_run(body, c)
    if os.environ.get("VERCEL"):  # serverless freezes background work once the response is sent: finish the run inside this request
        await c.executor.wait(rec.application_id)  # (the screen uses /verifications/live there, which streams the progress)
        status = c.executor.status(rec.application_id)
    return _started(rec, status)


@router.post("/api/v1/ui/verifications/live", dependencies=[Depends(spend)])
async def ui_start_live(body: UiStart, c: Container = Depends(container)):
    """Start a run and stream it over this one request: first a `started` message (so the screen can move on at once), then every
    progress event, then the final `result`. On a serverless host the function stays alive while this response is open, so the
    run finishes, and the screen needs no second request that might land on another instance."""
    rec, status = _create_run(body, c)
    app_id, run_id = rec.application_id, status.get("run_id")

    async def gen():
        yield f"event: started\ndata: {json.dumps(_started(rec, status), default=str)}\n\n"
        async for chunk in c.hub.stream(app_id, run_id, 0, heartbeat=5.0):
            yield chunk
        await c.executor.wait(app_id)
        try:
            rid = c.apps.get(app_id).latest_run_id
            rec_json = c.results.load(app_id, rid, "recommendation", None)
            result = {"verification_run_id": rid, "profile": c.results.load(app_id, rid, "profile", None),
                      "recommendation": {k: rec_json.get(k) for k in ("recommendation", "final_decision_status", "explanation", "mode", "synthetic_notice", "reasons")}}
            yield f"event: result\ndata: {json.dumps(result, default=str)}\n\n"
        except Exception as exc:  # noqa: BLE001 - the screen then falls back to loading the result itself
            yield f"event: result_error\ndata: {json.dumps({'message': str(exc)[:200]})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/v1/applications/{application_id}/profile", tags=["results"], dependencies=[Depends(api_key)])
def profile(application_id: str, revision: int | None = None, c: Container = Depends(container)):
    rid = c.apps.get(application_id).latest_run_id
    if not rid:
        raise NotFound("No verification run for this application")
    rec = c.results.load(application_id, rid, "recommendation", revision)
    prof = c.results.load(application_id, rid, "profile", revision)
    prof["level2_eligible"] = not prof.get("level2_done") and prof.get("score", 0) < c.executor.LEVEL2_MIN_SCORE
    return {"verification_run_id": rid, "profile": prof,
            "recommendation": {k: rec.get(k) for k in ("recommendation", "final_decision_status", "explanation", "mode", "synthetic_notice", "reasons")}}


@router.post("/api/v1/applications/{application_id}/level2", tags=["results"], dependencies=[Depends(spend)])
async def level2(application_id: str, c: Container = Depends(container)):
    """Level 2 analysis from the stored company database (looked up by the application's CIN)."""
    return await c.executor.level2(application_id)


@router.post("/api/v1/applications/{application_id}/level2/live", dependencies=[Depends(spend)])
async def level2_live(application_id: str, c: Container = Depends(container)):
    """Level 2 over one streaming request: a `step` event per stage (record found, data prepared, model reassessing, re-scoring), then `done`."""
    c.apps.get(application_id)
    q: asyncio.Queue = asyncio.Queue()
    emit = lambda et, msg="", **kw: q.put_nowait(("step", {"type": et, "message": msg, **kw}))  # noqa: E731

    async def work():
        try:
            q.put_nowait(("done", await c.executor.level2(application_id, emit=emit)))
        except AppError as exc:
            q.put_nowait(("failed", {"message": exc.message}))
        except Exception as exc:  # noqa: BLE001 - the screen shows the message instead of hanging
            q.put_nowait(("failed", {"message": f"{type(exc).__name__}: {str(exc)[:200]}"}))

    task = asyncio.create_task(work())

    async def gen():
        try:
            while True:
                try:
                    kind, data = await asyncio.wait_for(q.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"
                if kind in ("done", "failed"):
                    return
        finally:
            await asyncio.shield(task) if not task.done() else None

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
