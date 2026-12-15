"""Service container and request dependencies (demo officer authorisation)."""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from fastapi import Depends, Header, Request

from .config import Settings, get_settings
from .repositories.application_repository import ApplicationRepository
from .repositories.evidence_repository import EvidenceRepository
from .repositories.result_repository import ResultRepository
from .services.audit_service import Audit
from .services.execution_manager import ExecutionManager
from .services.storage_service import Storage
from .services.streaming_service import EventHub
from .utils.exceptions import AppError, Forbidden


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
    quota: "RunQuota" = field(default=None)  # type: ignore[assignment]

    def __post_init__(self):
        if self.quota is None:
            self.quota = RunQuota(self.settings.app_runs_per_hour)


class RateLimited(AppError):
    status_code, code = 429, "rate_limited"


class RunQuota:
    """Per-API-key limit on credit-spending runs in a rolling hour (in memory: per process, reset on restart)."""

    def __init__(self, per_hour: int):
        self.per_hour, self._hits, self._lock = per_hour, {}, threading.Lock()

    def take(self, key: str) -> None:
        if self.per_hour <= 0:
            return
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= self.per_hour:
                raise RateLimited(f"Run limit reached ({self.per_hour} per hour for this API key); try again in {int(3600 - (now - q[0])) // 60 + 1} min")
            q.append(now)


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


def api_key(request: Request, x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> str:
    """X-API-Key must equal APP_API_KEY. Returns a short fingerprint of the key (used for rate limiting; never the key itself).
    With APP_API_KEY blank the API is open (local development) and every caller shares the "open" quota."""
    expected = request.app.state.container.settings.app_api_key
    if not expected:
        return "open"
    if not x_api_key or not secrets.compare_digest(expected.encode(), x_api_key.encode()):
        raise AppError("A valid X-API-Key header is required", code="api_key_required", status_code=401)
    return hashlib.sha256(x_api_key.encode()).hexdigest()[:12]


def spend(request: Request, key: str = Depends(api_key)) -> str:
    """For endpoints that start a run or spend API credit: the API key plus the per-key hourly run limit."""
    request.app.state.container.quota.take(key)
    return key
