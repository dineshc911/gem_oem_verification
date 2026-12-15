from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response
from fastapi.responses import FileResponse

from ..config import ROOT
from ..dependencies import Container, api_key, container
from ..schemas.application import ApplicationCreate, ApplicationForm
from ..services import report_service
from ..utils.exceptions import AppError, NotFound

router = APIRouter(prefix="/api/v1", tags=["reports", "demo"])
DEMO = ROOT / "demo_cases"


@router.get("/applications/{application_id}/export")
def export(application_id: str, c: Container = Depends(container)):
    if not c.settings.enable_excel_export:
        raise AppError("Excel export is disabled", code="export_disabled", status_code=403)
    rec = c.apps.get(application_id)
    if not rec.latest_run_id:
        raise NotFound("No verification results to export")
    rid, r = rec.latest_run_id, c.results
    rev = r.latest_revision(application_id, rid)
    rd = c.results.load(application_id, rid, "recommendation", rev)
    wb = report_service.build(rec.model_dump(), rid, rev, r.load(application_id, rid, "evidence", rev),
                              r.load(application_id, rid, "verification_results", rev), r.load(application_id, rid, "scorecard", rev), rd,
                              r.load(application_id, rid, "ownership", rev), c.storage.read_json(c.storage.app_dir(application_id) / "manual_tasks.json", []),
                              c.storage.read_jsonl(c.storage.app_dir(application_id) / "decisions.jsonl"), c.audit.history(application_id), rd.get("mode", "REPLAY"),
                              profile=r.load(application_id, rid, "profile", rev))
    out = c.storage.app_dir(application_id, create=True) / "exports" / f"report_{rid[:8]}_rev{rev}_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.xlsx"
    wb.save(out)
    c.audit.log(application_id, "report.exported", "system", file=out.name)
    return FileResponse(out, filename=out.name, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _cases() -> list[dict]:
    return [json.loads((p / "meta.json").read_text(encoding="utf-8")) for p in sorted(DEMO.glob("case_*")) if (p / "meta.json").exists()]


@router.get("/demo/cases")
def demo_cases():
    return {"cases": _cases(), "notice": "Synthetic data; demo cases always run in REPLAY mode and are never live verification."}


@router.post("/demo/cases/{case_id}/run", status_code=202)
async def run_demo(case_id: str, wait: bool = False, response: Response = None, c: Container = Depends(container), key: str = Depends(api_key)):
    p = DEMO / case_id
    if not case_id.startswith("case_") or not (p / "form.json").exists():
        raise NotFound(f"Unknown demo case {case_id}")
    form = ApplicationForm(**json.loads((p / "form.json").read_text(encoding="utf-8")))
    rec = c.apps.create(ApplicationCreate(form=form, demo_case_id=case_id))
    if c.executor.mode_for(rec) == "LIVE":  # a live demo run spends API credit: it counts against the key's hourly run limit
        c.quota.take(key)
    c.audit.log(rec.application_id, "demo.case.created", "system", case_id=case_id)
    status, _ = c.executor.start(rec.application_id)
    if wait:
        await c.executor.wait(rec.application_id)
        status = c.executor.status(rec.application_id)
    return {"application_id": rec.application_id, "case_id": case_id, **status}
