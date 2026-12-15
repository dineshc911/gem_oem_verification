"""Versioned verification results. Revision 1 is also written at the run root; every later revision (manual
evidence / recalculation) is a new immutable snapshot under revisions/{n}/. History is never overwritten."""
from __future__ import annotations

from pathlib import Path

from ..services.storage_service import Storage
from ..utils.exceptions import NotFound

FILES = {"research_findings": "research_findings.json", "evidence": "evidence.json", "verification_results": "verification_results.json",
         "ownership": "ownership_graph.json", "scorecard": "scorecard.json", "recommendation": "recommendation.json",
         "profile": "profile_scorecard.json"}


class ResultRepository:
    def __init__(self, storage: Storage):
        self.s = storage

    def _rev_dir(self, app_id: str, run_id: str, rev: int) -> Path:
        return self.s.run_dir(app_id, run_id, create=True) / "revisions" / str(rev)

    def revisions(self, app_id: str, run_id: str) -> list[int]:
        base = self.s.run_dir(app_id, run_id) / "revisions"
        return sorted(int(p.name) for p in base.iterdir() if p.name.isdigit()) if base.exists() else []

    def latest_revision(self, app_id: str, run_id: str) -> int:
        revs = self.revisions(app_id, run_id)
        if not revs:
            raise NotFound("No results saved for this verification run yet")
        return revs[-1]

    def save(self, app_id: str, run_id: str, rev: int, docs: dict) -> None:
        d = self._rev_dir(app_id, run_id, rev)
        if (d / "scorecard.json").exists():
            raise FileExistsError(f"revision {rev} already exists and is immutable")
        for key, fname in FILES.items():
            if key in docs:
                self.s.write_json(d / fname, docs[key])
                if rev == 1:
                    self.s.write_json(self.s.run_dir(app_id, run_id) / fname, docs[key])

    def load(self, app_id: str, run_id: str, key: str, rev: int | None = None):
        rev = rev or self.latest_revision(app_id, run_id)
        return self.s.read_json(self._rev_dir(app_id, run_id, rev) / FILES[key])
