from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from ..utils.identifiers import new_id

EVENT_TYPES = [
    "verification.started", "document.extraction.started", "checks.completed", "document.extraction.completed", "agent.started",
    "tool.started", "tool.completed", "tool.failed", "evidence.collected", "evidence.unavailable",
    "agent.completed", "agent.failed", "evidence.aggregated", "verification.completed", "ownership.calculated",
    "scoring.completed", "profile.scored", "recommendation.generated", "manual_review.required", "verification.finished",
    "verification.failed", "heartbeat",
]


class VerificationEvent(BaseModel):
    event_id: int = 0  # monotonically increasing per run -> SSE Last-Event-ID
    application_id: str
    verification_run_id: str
    event_type: str
    agent_name: str | None = None
    tool_name: str | None = None
    execution_status: str = "OK"
    message: str = ""
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    progress: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
    uid: str = Field(default_factory=new_id)
