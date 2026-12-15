from __future__ import annotations

from datetime import datetime, timezone

from ..utils.identifiers import new_id
from .storage_service import Storage


class Audit:
    """Append-only audit log per application (audit.jsonl) and usage log (usage.jsonl)."""

    def __init__(self, storage: Storage):
        self.s = storage

    def log(self, application_id: str, action: str, actor: str, **details) -> dict:
        rec = {"audit_id": new_id(), "timestamp": datetime.now(timezone.utc).isoformat(),
               "application_id": application_id, "action": action, "actor": actor, "details": details}
        self.s.append_jsonl(self.s.app_dir(application_id) / "audit.jsonl", rec)
        return rec

    def history(self, application_id: str) -> list[dict]:
        return self.s.read_jsonl(self.s.app_dir(application_id) / "audit.jsonl")

    def usage(self, application_id: str, record: dict) -> None:
        record = {"timestamp": datetime.now(timezone.utc).isoformat(), **record}
        self.s.append_jsonl(self.s.app_dir(application_id) / "usage.jsonl", record)
