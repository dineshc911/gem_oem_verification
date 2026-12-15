"""Deterministic field-level comparison. Identifiers are exact; names/addresses may be fuzzy."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from rapidfuzz import fuzz

SUFFIXES = {"private": "pvt", "pvt": "pvt", "limited": "ltd", "ltd": "ltd", "llp": "llp", "inc": "inc",
            "incorporated": "inc", "corporation": "corp", "corp": "corp", "company": "co", "co": "co", "plc": "plc"}
STOP = {"pvt", "ltd", "llp", "inc", "corp", "co", "plc", "and", "the"}
ADDR_ABBR = {"rd": "road", "st": "street", "ave": "avenue", "blk": "block", "nr": "near", "opp": "opposite"}
IDENTIFIER_FIELDS = {"cin", "gstin", "pan", "lei", "certificate_id", "certificate_number"}

NAME_MATCH, NAME_PARTIAL = 92, 80  # configurable via MatcherConfig below


class MatcherConfig:
    def __init__(self, name_match: int = NAME_MATCH, name_partial: int = NAME_PARTIAL):
        self.name_match, self.name_partial = name_match, name_partial


def normalize_company_name(name: Any) -> str:
    s = str(name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [SUFFIXES.get(t, t) for t in s.split()]
    return " ".join(t for t in toks if t not in STOP)


def normalize_address(addr: Any) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", str(addr or "").lower())
    return " ".join(ADDR_ABBR.get(t, t) for t in s.split())


def _result(status: str, reason: str, score: float | None = None) -> dict:
    return {"status": status, "reason": reason, "similarity": score}


_ID_TOKEN = re.compile(r"[A-Z0-9]{9,21}")


def compare_identifier(submitted: Any, observed: Any) -> dict:
    if not submitted or not observed:
        return _result("UNVERIFIED", "Identifier missing on one side.")
    a, b = str(submitted).strip().upper(), str(observed).strip().upper()
    if a == b or a in re.sub(r"[\s-]", "", b):
        return _result("MATCHED", "Identifiers are identical.", 100)
    if not any(re.search(r"\d", t) for t in _ID_TOKEN.findall(b)):  # a description ("Format valid; listed company...") is not a different identifier
        return _result("UNVERIFIED", "The source gave a description, not the identifier, so it cannot be compared.")
    return _result("MISMATCHED", "Identifiers differ (exact match required).", 0)


_LEGAL_WORDS = {"PRIVATE", "PVT", "LIMITED", "LTD", "PUBLIC", "LLP", "COMPANY", "CO", "AND", "THE", "OF", "CORPORATION", "CORP", "INC"}


def _distinct(name: str) -> list[str]:
    return [t for t in name.upper().split() if t not in _LEGAL_WORDS]


def _is_shortened_form(a: str, b: str) -> bool:
    """'Samsung India Pvt Ltd' is a shortened form of 'Samsung India Electronics Private Limited': every distinctive word of the
    shorter name is in the longer one (a word may differ by a letter or two). Legal suffixes are ignored. A single short word never counts."""
    ta, tb = _distinct(a), _distinct(b)
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if not short or (len(short) == 1 and len(short[0]) < 5):
        return False
    return all(any(w == x or fuzz.ratio(w, x) >= 88 for x in long_) for w in short)


def compare_name(submitted: Any, observed: Any, cfg: MatcherConfig | None = None) -> dict:
    cfg = cfg or MatcherConfig()
    if not submitted or not observed:
        return _result("UNVERIFIED", "Name missing on one side.")
    a, b = normalize_company_name(submitted), normalize_company_name(observed)
    if a == b:
        return _result("MATCHED", "Names are identical after normalisation.", 100)
    score = fuzz.token_sort_ratio(a, b)
    if score >= cfg.name_match:
        return _result("MATCHED", f"Names are near-identical (similarity {score:.0f}).", score)
    if _is_shortened_form(a, b):
        return _result("MATCHED", "One name is a shortened form of the other (every distinctive word of the shorter name is in the longer one).", max(score, 90))
    if score >= cfg.name_partial:
        return _result("PARTIALLY_MATCHED", f"Names are similar (similarity {score:.0f}); entity identity needs confirmation.", score)
    return _result("MISMATCHED", f"Names are different (similarity {score:.0f}); treated as a different entity.", score)


def compare_address(submitted: Any, observed: Any) -> dict:
    if not submitted or not observed:
        return _result("UNVERIFIED", "Address missing on one side.")
    a, b = normalize_address(submitted), normalize_address(observed)
    score = fuzz.token_set_ratio(a, b)
    if a == b or score >= 92:
        return _result("MATCHED", f"Addresses match (similarity {score:.0f}).", score)
    return _result("PARTIALLY_MATCHED" if score >= 75 else "MISMATCHED", f"Address similarity {score:.0f}.", score)


def _to_date(v: Any) -> date | None:
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%d.%m.%Y", "%Y/%m/%d", "%d %B, %Y", "%d %b, %Y"):
        try:
            return datetime.strptime(re.sub(r"\s+", " ", str(v).strip().split("T")[0]), fmt).date()
        except ValueError:
            continue
    return None


def compare_date(submitted: Any, observed: Any) -> dict:
    a, b = _to_date(submitted), _to_date(observed)
    if not a or not b:
        return _result("UNVERIFIED", "Date missing or unparseable.")
    return _result("MATCHED", "Dates are equal.", 100) if a == b else _result("MISMATCHED", f"Dates differ ({a} vs {b}).", 0)


def compare_number(submitted: Any, observed: Any, tol: float = 0.0) -> dict:
    try:
        a, b = float(submitted), float(observed)
    except (TypeError, ValueError):
        return _result("UNVERIFIED", "Numeric value missing or invalid.")
    return _result("MATCHED", "Numbers agree.", 100) if abs(a - b) <= tol else _result("MISMATCHED", f"Numbers differ ({a} vs {b}).", 0)


def compare_text(submitted: Any, observed: Any) -> dict:
    if not submitted or not observed:
        return _result("UNVERIFIED", "Value missing on one side.")
    return _result("MATCHED", "Values agree (case-insensitive).", 100) if str(submitted).strip().lower() == str(observed).strip().lower() else _result("MISMATCHED", "Values differ.", 0)


def compare_list(submitted: list, observed: list) -> dict:
    a = {normalize_company_name(x) for x in submitted or []}
    b = {normalize_company_name(x) for x in observed or []}
    if not a or not b:
        return _result("UNVERIFIED", "List missing on one side.")
    if a == b:
        return _result("MATCHED", "Lists contain the same members.", 100)
    inter = len(a & b) / max(len(a | b), 1) * 100
    return _result("PARTIALLY_MATCHED" if a & b else "MISMATCHED", f"Lists overlap by {inter:.0f}%: missing {sorted(a - b)}, extra {sorted(b - a)}.", inter)


def compare_certificate(valid_to: Any, on: date | None = None) -> dict:
    d = _to_date(valid_to)
    if not d:
        return _result("UNVERIFIED", "Certificate validity date missing.")
    ok = d >= (on or date.today())
    return _result("MATCHED" if ok else "MISMATCHED", f"Certificate valid until {d}." if ok else f"Certificate expired on {d}.")


PRESENCE_NAME_FIELDS = ("website.official", "marketplace.", "social.")


def compare_presence_name(submitted: Any, observed: Any) -> dict:
    """Is the company named on a page or listing? The page may add words ("NovaCam Store by ..."), so containment counts."""
    if not submitted or not observed:
        return _result("UNVERIFIED", "Name missing on one side.")
    a, b = normalize_company_name(submitted), normalize_company_name(observed)
    if a and (a == b or f" {a} " in f" {b} "):
        return _result("MATCHED", "The page or listing names this company.", 100)
    score = fuzz.token_set_ratio(a, b)
    if score >= 90:
        return _result("MATCHED", f"The page or listing names this company (similarity {score:.0f}).", score)
    if score >= 75:
        return _result("PARTIALLY_MATCHED", f"Similar name (similarity {score:.0f}); confirm it is the same company.", score)
    return _result("MISMATCHED", f"Different name (similarity {score:.0f}); likely a different business.", score)


def compare_field(field_name: str, submitted: Any, observed: Any) -> dict:
    """Dispatch on field type. Missing values are UNVERIFIED, never MISMATCHED."""
    leaf = field_name.split(".")[-1].split(":")[0].lower()
    if observed in (None, "", []):
        return _result("UNVERIFIED", "No observed value available; absence of evidence is not a mismatch.")
    if field_name.startswith(PRESENCE_NAME_FIELDS):
        return compare_presence_name(submitted, observed)
    if leaf in IDENTIFIER_FIELDS:
        return compare_identifier(submitted, observed)
    if leaf in ("name", "legalname", "legal_name", "company_name", "brand", "manufacturer"):
        return compare_name(submitted, observed)
    if "address" in leaf:
        return compare_address(submitted, observed)
    if "date" in leaf:
        return compare_date(submitted, observed)
    if isinstance(submitted, list) or isinstance(observed, list):
        return compare_list(submitted, observed)
    if isinstance(submitted, (int, float)) and not isinstance(submitted, bool):
        return compare_number(submitted, observed)
    return compare_text(submitted, observed)


LOOSE_FIELDS = ("website.contact", "public_presence", "marketplace.", "social.", "news.", "product.", "website.official")  # general presence: never a conflict
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]\b")
LIST_FIELDS = ("gst.registrations", "company.directors")


def _people(v: Any) -> list[str]:
    parts = v if isinstance(v, list) else re.split(r"[,;\n]|\band\b", str(v or ""))
    out = []
    for p in parts:
        p = re.sub(r"\(.*?\)", " ", str(p)).lower()
        p = re.sub(r"[^a-z ]", " ", p)
        p = " ".join(p.split())
        if p and p not in ("others", "other", "more", "and others", "etc") and not p.startswith("others"):
            out.append(p)
    return out


def _overlap(a: list[str], b: list[str], same) -> float:
    if not a or not b:
        return 1.0
    inter = sum(1 for x in a if any(same(x, y) for y in b))
    return inter / max(len(a) + len(b) - inter, 1)


def agreement(field_name: str, observations: list[Any]) -> float:
    """How well do the websites agree on one field? 1 = same, 0 = nothing in common. Formats do not matter (15 Jan 1993 = 15 January 1993),
    lists (directors, GSTINs) are scored by the share of members that appear on both sides."""
    vals = [o for o in observations if o not in (None, "", [])]
    if len(vals) < 2 or field_name.startswith(LOOSE_FIELDS):
        return 1.0
    leaf = field_name.split(".")[-1].split(":")[0].lower()
    if leaf in IDENTIFIER_FIELDS:  # compare identifiers with identifiers; a description ("Well-formed: listed, UP, 1993") is not a different identifier
        ids = []
        for v in vals:
            toks = [t for t in _ID_TOKEN.findall(re.sub(r"[\s-]", "", str(v).upper())) if re.search(r"\d", t)]
            if toks:
                ids.append(toks[0])
        return 1.0 if len(set(ids)) <= 1 else 0.0
    scores: list[float] = []
    for i, x in enumerate(vals):
        for y in vals[i + 1:]:
            if field_name.startswith("gst.registrations"):
                gx, gy = set(GSTIN_RE.findall(str(x).upper())), set(GSTIN_RE.findall(str(y).upper()))
                if gx and gy:
                    scores.append(len(gx & gy) / len(gx | gy))
                    continue
            if field_name.startswith("company.directors"):
                px, py = _people(x), _people(y)
                if px and py:
                    scores.append(_overlap(px, py, lambda m, n: fuzz.token_set_ratio(m, n) >= 85))
                    continue
            if leaf in ("name", "legalname", "legal_name", "company_name"):  # names: normalise, then fuzzy
                scores.append(1.0 if compare_name(x, y)["status"] == "MATCHED" else 0.0)
                continue
            if "date" in leaf and _to_date(x) and _to_date(y):
                scores.append(1.0 if _to_date(x) == _to_date(y) else 0.0)
                continue
            if "address" in leaf:
                scores.append(fuzz.token_set_ratio(normalize_address(x), normalize_address(y)) / 100)
                continue
            if isinstance(x, list) or isinstance(y, list):
                scores.append(_overlap([str(m).lower() for m in (x if isinstance(x, list) else [x])], [str(m).lower() for m in (y if isinstance(y, list) else [y])], lambda m, n: m == n))
                continue
            nx, ny = re.sub(r"[^a-z0-9]+", " ", str(x).lower()).strip(), re.sub(r"[^a-z0-9]+", " ", str(y).lower()).strip()
            scores.append(1.0 if nx == ny else fuzz.token_set_ratio(nx, ny) / 100)
    return min(scores) if scores else 1.0


def conflicting(observations: list[Any], field_name: str = "") -> bool:
    """True only when the sources really disagree. Partial overlap of a list is not a conflict (it earns partial credit instead)."""
    ag = agreement(field_name, observations)
    return ag <= 0.0 if field_name.startswith(LIST_FIELDS) else ag < 0.85
