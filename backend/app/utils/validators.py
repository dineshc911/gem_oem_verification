"""Deterministic validators/normalisers for the Probe42 verification pipeline (no LLM, no network)."""
from __future__ import annotations

import re

CIN_RE = re.compile(r"^[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$")
LLPIN_RE = re.compile(r"^[A-Z]{3}-\d{4}$")
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z][A-Z][0-9A-Z]$")
DIN_RE = re.compile(r"^\d{8}$")
PINCODE_RE = re.compile(r"^[1-9]\d{5}$")
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

_SUFFIXES = [("PRIVATE LIMITED", "PVT LTD"), ("PRIVATE LTD", "PVT LTD"), ("PVT LIMITED", "PVT LTD"), ("LIMITED", "LTD")]


def clean_id(v: str | None) -> str:
    return re.sub(r"\s+", "", (v or "")).upper()


def is_cin(v: str | None) -> bool:
    return bool(CIN_RE.match(clean_id(v)))


def is_llpin(v: str | None) -> bool:
    return bool(LLPIN_RE.match(clean_id(v)))


def is_pan(v: str | None) -> bool:
    return bool(PAN_RE.match(clean_id(v)))


def is_din(v: str | None) -> bool:
    return bool(DIN_RE.match(clean_id(v)))


def gstin_checksum_ok(gstin: str) -> bool:
    """GSTIN mod-36 check character (15th char)."""
    g = clean_id(gstin)
    if len(g) != 15 or any(c not in _GST_CHARS for c in g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _GST_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += v // 36 + v % 36
    return _GST_CHARS[(36 - total % 36) % 36] == g[14]


def is_gstin(v: str | None) -> bool:
    return bool(GSTIN_RE.match(clean_id(v)))


def pan_from_gstin(gstin: str) -> str | None:
    g = clean_id(gstin)
    return g[2:12] if is_gstin(g) else None


def normalize_name(name: str | None) -> str:
    n = (name or "").upper().replace("&", " AND ")
    n = re.sub(r"[^A-Z0-9\s]", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    for a, b in _SUFFIXES:
        n = re.sub(rf"\b{a}\b", b, n)
    return n


def names_match(a: str | None, b: str | None) -> bool:
    """Exact match after normalisation (punctuation, case, PRIVATE LIMITED/PVT LTD). No fuzzy guessing."""
    na, nb = normalize_name(a), normalize_name(b)
    return bool(na) and na == nb


def mask_pan(pan: str | None) -> str | None:
    p = clean_id(pan)
    return None if not p else p[:2] + "*" * (len(p) - 4) + p[-2:] if len(p) >= 6 else "*" * len(p)


def mask_text_pans(text: str) -> str:
    return re.sub(r"\b([A-Z]{2})[A-Z]{3}\d{4}([A-Z])\b", lambda m: f"{m.group(1)}XXXXXXX{m.group(2)}", text)


def to_float(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None
