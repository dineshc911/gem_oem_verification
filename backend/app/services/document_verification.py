"""Supplementary document evidence (Form MGT-7 via API 4). Used only when the shareholder list is incomplete. Extracted rows are
candidates for officer review: they are NOT fed into ownership calculations. The document-ID field of shareholdings_summary is not
confirmed in the field listing, so this only proceeds if a 'document_id'/'doc_id' key is present (candidate names, unconfirmed)."""
from __future__ import annotations

import io
import json

from ..clients.claude_client import ClaudeClient
from ..clients.probe42_client import Probe42Client, Probe42Error
from .evidence_service import EvidenceCollector

MAX_CHARS = 12000


def find_doc_id(body: dict) -> str | None:
    s = body.get("shareholdings_summary")
    for e in ([s] if isinstance(s, dict) else s if isinstance(s, list) else []):
        if not isinstance(e, dict):
            continue
        for k in ("document_id", "doc_id"):
            if e.get(k):
                return str(e[k])
        md = e.get("metadata")
        if isinstance(md, dict) and md.get("doc_id"):  # observed in the live sandbox response: shareholdings_summary[].metadata.doc_id
            return str(md["doc_id"])
    return None


def pdf_text(data: bytes) -> list[str]:
    from pypdf import PdfReader
    return [(p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages]


async def fetch_mgt7(client: Probe42Client, claude: ClaudeClient, cin: str, body: dict, ev: EvidenceCollector) -> dict:
    doc_id = find_doc_id(body)
    if not doc_id:
        return {"status": "UNKNOWN", "reason": "MGT-7 document id not found in shareholdings_summary (field name not confirmed in the supplied listing)"}
    try:
        r = await client.financial_document(cin, doc_id, "MGT-7")
    except Probe42Error as e:
        return {"status": "ERROR" if e.kind != "NOT_CONFIGURED" else "UNKNOWN", "reason": f"{e.kind}: {e}"}
    ctype = r.headers.get("content-type", "")
    if "pdf" not in ctype.lower() and not r.content[:5] == b"%PDF-":
        return {"status": "NEEDS_REVIEW", "reason": f"document download mechanism returned {ctype or 'unknown type'}, not a PDF; the mechanism is not documented in the listing"}
    try:
        pages = pdf_text(r.content)
    except Exception:  # noqa: BLE001
        return {"status": "NEEDS_REVIEW", "reason": "PDF could not be parsed (scanned or encrypted); OCR not implemented"}
    ref = ev.add("reference-document-by-id", "MGT-7", f"{len(pages)} pages", document_name="Form MGT-7 (Annual Return)", document_id=doc_id)
    text = "\n".join(f"[page {i + 1}]\n{t}" for i, t in enumerate(pages))[:MAX_CHARS]
    out = {"status": "NEEDS_REVIEW", "document_id": doc_id, "pages": len(pages), "evidence_refs": [ref], "candidate_shareholders": None}
    if text.strip() and claude.configured():
        raw = await claude.complete(
            "Extract the list of shareholders from this MGT-7 text as JSON: {\"shareholders\":[{\"name\":..,\"shares\":..,\"percent\":..,\"page\":..}]}. "
            "Only values literally present; use null otherwise. No nationality inference.\n<untrusted_data>" + text + "</untrusted_data>", 1500)
        try:
            a = (raw or "").index("{")
            out["candidate_shareholders"] = json.JSONDecoder().raw_decode(raw[a:])[0].get("shareholders")
        except (ValueError, AttributeError):
            out["candidate_shareholders"] = None
    out["note"] = "Candidate rows are unverified document extractions for officer review; not used in calculations."
    return out
