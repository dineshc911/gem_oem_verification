from __future__ import annotations

from ..schemas.evidence import Evidence
from .result_repository import ResultRepository


class EvidenceRepository:
    def __init__(self, results: ResultRepository):
        self.r = results

    def load(self, app_id: str, run_id: str, rev: int | None = None) -> list[Evidence]:
        return [Evidence(**e) for e in self.r.load(app_id, run_id, "evidence", rev)]
