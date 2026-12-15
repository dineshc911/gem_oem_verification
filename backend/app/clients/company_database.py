"""Local company database: stored Probe42 comprehensive-details responses, one JSON file per CIN (backend/company_database/).

Drop-in for the parts of Probe42Client that level-3 analysis uses, so no Probe42 API call (and no credit) is spent for a company that is
already stored. The files are Probe42's own responses, kept as received ({"metadata": ..., "data": ...}); nothing in them is edited.
A company that is not stored is reported as NOT_FOUND (an evidence gap, never a mismatch). Optionally it can fall back to the live API."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..utils.logger import get_logger
from ..utils.validators import clean_id, names_match
from .probe42_client import Probe42Client, Probe42NotFound

log = get_logger("gem.company_db")
_SAFE = re.compile(r"^[A-Z0-9]{8,25}$")  # CIN/LLPIN/PAN only: never used to build a path otherwise


class CompanyDatabaseClient:
    source_label = "Probe42 company database (stored snapshot)"
    endpoint_label = "company_database"

    def __init__(self, directory: Path, fallback: Probe42Client | None = None):
        self.dir = Path(directory)
        self.fallback = fallback
        self._index: list[dict] | None = None

    def configured(self) -> bool:
        return self.dir.is_dir()

    # ---- index (built from the files themselves, so it can never disagree with them)
    def index(self) -> list[dict]:
        if self._index is None:
            rows = []
            for f in sorted(self.dir.glob("*.json")):
                if f.name == "index.json" or not _SAFE.match(f.stem):
                    continue
                try:
                    d = json.loads(f.read_text(encoding="utf-8"))
                    body = d.get("data") if isinstance(d.get("data"), dict) else d
                    co = body.get("company") or {}
                    rows.append({"cin": f.stem, "legal_name": co.get("legal_name"), "pan": co.get("pan"), "status": co.get("efiling_status"),
                                 "last_updated": (d.get("metadata") or {}).get("last_updated"), "file": f.name})
                except (OSError, ValueError):
                    log.warning("unreadable company file skipped: %s", f.name)
            self._index = rows
        return self._index

    def _find(self, ident: str) -> dict | None:
        ident = clean_id(ident)
        if not _SAFE.match(ident or ""):
            return None
        return next((r for r in self.index() if r["cin"] == ident or (r.get("pan") and clean_id(r["pan"]) == ident)), None)

    # ---- the Probe42Client surface used by probe42_evidence.collect
    async def company_comprehensive(self, cin_or_pan: str) -> dict:
        row = self._find(cin_or_pan)
        if row:
            return json.loads((self.dir / row["file"]).read_text(encoding="utf-8"))
        if self.fallback and self.fallback.configured():
            return await self.fallback.company_comprehensive(cin_or_pan)
        raise Probe42NotFound(f"{cin_or_pan} is not in the company database")

    async def company_datastatus(self, cin_or_pan: str) -> dict:
        raise Probe42NotFound("no separate data-status record is stored; the comprehensive record's status is used")

    async def search_entities(self, legal_name: str, pincode: str | None = None) -> dict[str, Any]:
        hits = [{"legal_name": r["legal_name"], "cin": r["cin"]} for r in self.index() if names_match(r["legal_name"], legal_name)]
        return {"data": {"entities": {"companies": hits}}}

    async def director_network(self, din_or_pan: str) -> dict:
        raise Probe42NotFound("director network lookups are not stored; the comprehensive record's director_network section is used")

    async def director_details(self, din_or_pan: str) -> dict:
        raise Probe42NotFound("director details are not stored")
