"""Evidence collector. Private Probe42 data gets internal references (EV-n), never authenticated URLs or credentials."""
from __future__ import annotations

from datetime import datetime, timezone

from ..utils.validators import mask_text_pans


class EvidenceCollector:
    def __init__(self, data_last_updated: str | None = None):
        self.items: list[dict] = []
        self.data_last_updated = data_last_updated

    def add(self, endpoint: str, field: str, value, *, financial_year: str | None = None, document_name: str | None = None,
            document_id: str | None = None, page: int | None = None, public_url: str | None = None, provider: str = "Probe42",
            derived: bool = False) -> str:
        ref = f"EV-{len(self.items) + 1}"
        v = mask_text_pans(str(value)) if isinstance(value, str) else value
        self.items.append({
            "evidence_ref": ref, "source_provider": provider, "api_endpoint": endpoint, "api_field": field, "retrieved_value": v,
            "derived_by_rule": derived, "financial_year": financial_year, "data_last_updated": self.data_last_updated,
            "verified_at": datetime.now(timezone.utc).isoformat(), "document_name": document_name, "document_id": document_id,
            "document_page": page, "public_source_url": public_url,  # only ever a real public URL; otherwise null
        })
        return ref
