"""Probe42-based company verification endpoints. (GET /api/v1/health already exists in api/health.py and is reused.)"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Request

from ..agents.verification_agent import VerificationAgent
from ..clients.claude_client import ClaudeClient
from ..clients.probe42_client import Probe42Client
from ..dependencies import Container, container, spend
from ..schemas.request import CompanyVerificationRequest
from ..schemas.response import VerificationAccepted, VerificationResult
from ..utils.exceptions import NotFound
from ..utils.identifiers import new_id, safe_id
from ..utils.logger import get_logger
from ..utils.validators import mask_text_pans

router = APIRouter(prefix="/api/v1/verification", tags=["company-verification"])
log = get_logger("gem.verification.api")


def _dir(c: Container) -> Path:
    d = c.settings.data_dir / "verifications"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _agent(request: Request, c: Container) -> VerificationAgent:
    a = getattr(request.app.state, "verification_agent", None)
    if a is None:
        a = request.app.state.verification_agent = VerificationAgent(c.settings, Probe42Client(c.settings), ClaudeClient(c.settings))
    return a


def _save(c: Container, vid: str, data: dict) -> None:
    (_dir(c) / f"{vid}.json").write_text(json.dumps(data, default=str), encoding="utf-8")


def _load(c: Container, vid: str) -> dict:
    p = _dir(c) / f"{safe_id(vid)}.json"
    if not p.exists():
        raise NotFound("Verification not found")
    return json.loads(p.read_text(encoding="utf-8"))


async def _run(agent: VerificationAgent, c: Container, vid: str, name: str, cin: str) -> None:
    try:
        agent.client.calls, agent.client.usage = 0, {}  # per-verification request budget
        res = await agent.run(vid, name, cin)
    except Exception as e:  # noqa: BLE001
        log.exception("verification failed")
        res = {"verification_id": vid, "state": "FAILED", "verification_status": "ERROR", "error": type(e).__name__}
    _save(c, vid, json.loads(mask_text_pans(json.dumps(res, default=str))))


@router.post("/company", status_code=202, response_model=VerificationAccepted, dependencies=[Depends(spend)])
async def start(body: CompanyVerificationRequest, request: Request, bg: BackgroundTasks, c: Container = Depends(container)):
    vid = new_id()
    _save(c, vid, {"verification_id": vid, "state": "RUNNING"})
    bg.add_task(_run, _agent(request, c), c, vid, body.company_name, body.cin)
    return {"verification_id": vid, "state": "RUNNING"}


@router.get("/{verification_id}", response_model=VerificationResult)
def get_result(verification_id: str, c: Container = Depends(container)):
    return _load(c, verification_id)


@router.get("/{verification_id}/shareholders")
def shareholders(verification_id: str, c: Container = Depends(container)):
    r = _load(c, verification_id)
    return {"verification_id": verification_id, "shareholders": r.get("shareholders", []), "shareholding_pattern": r.get("shareholding_pattern"),
            "director_shareholdings": r.get("director_shareholdings", []), "directors": r.get("directors", []),
            "note": "Director shareholdings and >5% holders overlap and must not be summed."}


@router.get("/{verification_id}/ownership")
def ownership(verification_id: str, c: Container = Depends(container)):
    r = _load(c, verification_id)
    return {"verification_id": verification_id, "ownership_analysis": r.get("ownership_analysis", {}), "related_companies": r.get("related_companies", []),
            "land_border_verification": r.get("land_border_verification", {})}


@router.get("/{verification_id}/evidence")
def evidence(verification_id: str, c: Container = Depends(container)):
    r = _load(c, verification_id)
    return {"verification_id": verification_id, "evidence": r.get("evidence", []), "missing_information": r.get("missing_information", [])}
