"""Service container and request dependencies (demo officer authorisation)."""
from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Header, Request

from .config import Settings, get_settings
from .repositories.application_repository import ApplicationRepository
from .repositories.evidence_repository import EvidenceRepository
from .repositories.result_repository import ResultRepository
from .services.audit_service import Audit
from .services.execution_manager import ExecutionManager
from .services.storage_service import Storage
from .services.streaming_service import EventHub
from .utils.exceptions import Forbidden


@dataclass
class Container:
    settings: Settings
    storage: Storage
    apps: ApplicationRepository
    results: ResultRepository
    evidence: EvidenceRepository
    audit: Audit
    hub: EventHub
    executor: ExecutionManager


def build_container(settings: Settings | None = None) -> Container:
    s = settings or get_settings()
    storage = Storage(s.data_dir)
    apps, results = ApplicationRepository(storage), ResultRepository(storage)
    audit, hub = Audit(storage), EventHub(storage)
    return Container(s, storage, apps, results, EvidenceRepository(results), audit, hub,
                     ExecutionManager(s, storage, apps, results, hub, audit))


def container(request: Request) -> Container:
    return request.app.state.container


def officer(request: Request, x_officer_id: str | None = Header(default=None), x_officer_token: str | None = Header(default=None)) -> str:
    """DEMO-ONLY officer authorisation via static tokens. Production identity management is out of scope.
    AI agents hold no officer credentials, so they can never reach the decision/manual-review endpoints."""
    officers = request.app.state.container.settings.officers
    expected = officers.get(x_officer_id or "")
    if not x_officer_id or not expected or not x_officer_token or not secrets.compare_digest(expected, x_officer_token):
        raise Forbidden("Officer authorisation required (X-Officer-Id and X-Officer-Token headers)", code="officer_auth_required")
    return x_officer_id
