"""Validate and extract text from uploaded supporting documents (local only: text is never sent to search providers)."""
from __future__ import annotations

import re
from pathlib import Path

from ..utils.exceptions import AppError
from ..utils.identifiers import new_id

MAX_BYTES = 10 * 1024 * 1024
SIGNATURES = {".pdf": (b"%PDF",), ".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",), ".txt": ()}
ALLOWED = set(SIGNATURES)


def safe_filename(name: str) -> str:
    base = Path(name or "upload").name
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)[:100]
    return base or "upload"


def validate_upload(filename: str, data: bytes) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED:
        raise AppError(f"File type '{ext}' is not allowed (allowed: {sorted(ALLOWED)})", code="bad_file_type", status_code=415)
    if len(data) == 0:
        raise AppError("Empty file", code="empty_file", status_code=422)
    if len(data) > MAX_BYTES:
        raise AppError("File exceeds 10 MB", code="file_too_large", status_code=413)
    sigs = SIGNATURES[ext]
    if sigs and not any(data.startswith(s) for s in sigs):
        raise AppError("File content does not match its extension", code="bad_file_signature", status_code=415)
    if ext == ".txt":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AppError("Text file is not valid UTF-8", code="bad_file_signature", status_code=415) from exc
    return ext


def extract_text(path: Path, ext: str, limit: int = 20000) -> tuple[str, str]:
    """Return (text, method). Images are stored but not OCR'd in the prototype."""
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            text = "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages[:30])
            return text[:limit], "pypdf"
        except Exception:  # noqa: BLE001 - corrupt PDF must not abort verification
            return "", "pypdf_failed"
    if ext == ".txt":
        return path.read_text(encoding="utf-8")[:limit], "plain"
    return "", "not_extracted_image"


def save_document(app_dir: Path, filename: str, data: bytes) -> dict:
    ext = validate_upload(filename, data)
    doc_id = new_id()
    docs = app_dir / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    stored = docs / f"{doc_id}_{safe_filename(filename)}"
    if docs.resolve() not in stored.resolve().parents:
        raise AppError("Unsafe path", code="unsafe_path", status_code=400)
    stored.write_bytes(data)
    text, method = extract_text(stored, ext)
    (docs / f"{doc_id}.txt").write_text(text, encoding="utf-8")
    return {"document_id": doc_id, "filename": safe_filename(filename), "size": len(data), "extraction": method, "chars_extracted": len(text)}
