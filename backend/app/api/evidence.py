from __future__ import annotations

from fastapi import APIRouter, Depends

from ..dependencies import Container, container
from ..utils.exceptions import NotFound

router = APIRouter(prefix="/api/v1/applications", tags=["results"])


def _run(c: Container, app_id: str) -> str:
    rid = c.apps.get(app_id).latest_run_id
    if not rid:
        raise NotFound("No verification run for this application")
    return rid


@router.get("/{application_id}/evidence")
def evidence(application_id: str, revision: int | None = None, c: Container = Depends(container)):
    rid = _run(c, application_id)
    rev = revision or c.results.latest_revision(application_id, rid)
    return {"verification_run_id": rid, "revision": rev, "revisions": c.results.revisions(application_id, rid),
            "evidence": c.results.load(application_id, rid, "evidence", rev),
            "field_results": c.results.load(application_id, rid, "verification_results", rev)["field_results"]}


@router.get("/{application_id}/ownership")
def ownership(application_id: str, revision: int | None = None, c: Container = Depends(container)):
    rid = _run(c, application_id)
    return c.results.load(application_id, rid, "ownership", revision)


@router.get("/{application_id}/scorecard")
def scorecard(application_id: str, revision: int | None = None, c: Container = Depends(container)):
    rid = _run(c, application_id)
    return {"verification_run_id": rid, "scorecard": c.results.load(application_id, rid, "scorecard", revision),
            "rules": c.results.load(application_id, rid, "verification_results", revision)["rules"],
            "recommendation": c.results.load(application_id, rid, "recommendation", revision)}
