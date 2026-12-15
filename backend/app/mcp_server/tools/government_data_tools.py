"""Search authorised government datasets (CSV/JSON/XLSX) placed in data/government_datasets/.

Each dataset may have a sidecar `<name>.meta.json` with {"source_name": ..., "source_url": ...} naming the official
source it was downloaded from. No dataset => explicit evidence gap. We do not assume MCA/GST/BIS/DPIIT offer open APIs.
"""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from ..schemas.search_response import Access, ExecStatus, SearchResult, ToolResponse


def _rows(path: Path):
    if path.suffix == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f)
    elif path.suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        yield from (data if isinstance(data, list) else data.get("records", []))
    elif path.suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        head = [str(h) for h in next(it, [])]
        for row in it:
            yield dict(zip(head, row, strict=False))


def search_dataset(datasets_dir: Path, query: str, dataset: str | None = None, max_results: int = 5) -> ToolResponse:
    t0 = time.monotonic()
    resp = ToolResponse(provider="government_dataset", query=query)
    files = [p for p in sorted(datasets_dir.glob("*")) if p.suffix in (".csv", ".json", ".xlsx", ".xlsm") and not p.name.endswith(".meta.json")]
    if dataset:
        files = [p for p in files if p.stem == dataset]
    if not files:
        resp.status, resp.access_status, resp.error_code = ExecStatus.NO_RESULTS, Access.NOT_FOUND, "NO_DATASET"
        resp.error_message = "No authorised government dataset is installed; treat as an evidence gap / manual verification."
        resp.evidence_gap = True
    terms = [t for t in query.lower().split() if len(t) > 1]
    for p in files:
        meta_path = p.with_suffix(".meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        for row in _rows(p):
            blob = " ".join(str(v) for v in row.values() if v is not None).lower()
            if terms and all(t in blob for t in terms):
                resp.results.append(SearchResult(
                    title=meta.get("source_name") or p.name, url=meta.get("source_url"),
                    text=json.dumps({k: v for k, v in row.items() if v not in (None, "")}, default=str)[:1200],
                    published_date=meta.get("published_date"), source_type="official_dataset", access_status=Access.ACCESSIBLE,
                    extra={"dataset": p.name}))
                if len(resp.results) >= max_results:
                    break
    if files:
        resp.status = ExecStatus.SUCCESS if resp.results else ExecStatus.NO_RESULTS
        resp.access_status = Access.ACCESSIBLE if resp.results else Access.NOT_FOUND
        resp.evidence_gap = not resp.results
    resp.duration_ms = int((time.monotonic() - t0) * 1000)
    return resp
