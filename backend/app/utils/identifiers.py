import re
import uuid

from .exceptions import AppError

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def new_id() -> str:
    return str(uuid.uuid4())


def is_uuid(v: str) -> bool:
    return bool(_UUID.match(v or ""))


def safe_id(v: str) -> str:
    """Reject anything that is not a UUID so ids can never act as path segments."""
    if not is_uuid(v):
        raise AppError("Invalid identifier", code="invalid_id", status_code=422)
    return v


def mask(value: str | None, keep: int = 4) -> str | None:
    if not value:
        return value
    return "*" * max(0, len(value) - keep) + value[-keep:]


# ---------------------------------------------------------------- company identifiers (pure Python, no network, no model)
_LLPIN = re.compile(r"^([A-Z]{3})-?(\d{4})$")
_PRIVATE_TYPES = {"PTC", "FTC", "OPC", "GAT", "ULT"}  # the CIN type code says "private company"
_PUBLIC_TYPES = {"PLC", "FLC", "GAP", "ULL"}  # the CIN type code says "public company"
_PRIVATE_WORDS = re.compile(r"\bPVT\b|\bPRIVATE\b|\(P\)", re.I)
_LIMITED_WORDS = re.compile(r"\b(LTD|LIMITED)\b", re.I)


def _gst_codes() -> dict[str, str]:
    import json

    from ..config import get_settings
    p = get_settings().config_dir / "gst_state_codes.json"
    return json.loads(p.read_text(encoding="utf-8")).get("codes", {})


def decode_cin(cin: str) -> dict:
    """CIN (21 chars) or LLPIN (AAA-1234) -> its parts. Format only: it does not show that the company exists.
    CIN -> {valid, kind:"CIN", listed:"L"|"U", nic_code, state_code, state_name, gst_state_code, year, type, type_name, reg_no}.
    LLPIN -> {valid, kind:"LLPIN", type:"LLP"}."""
    from .id_checks import CIN_RE, CIN_STATES, CIN_TYPES
    c = (cin or "").strip().upper().replace(" ", "")
    if m := _LLPIN.match(c):
        return {"valid": True, "kind": "LLPIN", "input": c, "type": "LLP", "type_name": "Limited liability partnership",
                "series": m.group(1), "reg_no": m.group(2), "listed": None, "state_code": None, "state_name": None, "gst_state_code": None}
    m = CIN_RE.match(c)
    if not m:
        return {"valid": False, "kind": None, "input": c, "reason": "Neither a 21-character CIN nor an LLPIN (AAA-1234)."}
    return {"valid": True, "kind": "CIN", "input": c, "listed": m.group(1), "listed_name": "listed" if m.group(1) == "L" else "unlisted",
            "nic_code": m.group(2), "state_code": m.group(3), "state_name": CIN_STATES.get(m.group(3)),
            "gst_state_code": _gst_codes().get(m.group(3)), "year": int(m.group(4)), "type": m.group(5),
            "type_name": CIN_TYPES.get(m.group(5), "Unknown type code"), "reg_no": m.group(6)}


def entity_type_conflict(entered_name: str, decoded: dict) -> str | None:
    """A note when the entered name and the CIN type code disagree on private vs public (the input is never changed)."""
    t = decoded.get("type") if decoded.get("valid") else None
    if not t or not entered_name:
        return None
    says_private = bool(_PRIVATE_WORDS.search(entered_name))
    says_public = not says_private and bool(_LIMITED_WORDS.search(entered_name))
    if says_private and t in _PUBLIC_TYPES:
        return f"Entity type conflict: the name says private, but the CIN type {t} ({decoded.get('type_name')}) is a public company."
    if says_public and t in _PRIVATE_TYPES:
        return f"Entity type conflict: the name says Limited (public), but the CIN type {t} ({decoded.get('type_name')}) is a private company."
    return None


def pan_from_gstin(gstin: str) -> str:
    """Characters 3-12 of a GSTIN are its holder's PAN."""
    return (gstin or "").strip().upper()[2:12]


def gst_state(gstin: str) -> str:
    """The first two digits of a GSTIN are its GST state code."""
    return (gstin or "").strip().upper()[:2]
