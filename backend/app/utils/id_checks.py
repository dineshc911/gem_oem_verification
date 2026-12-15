"""Offline identifier checks (GSTIN, PAN, CIN) and the company-registry lookup tool.

The identifier checks are pure format/checksum validation: they prove an identifier is well formed, NOT that it is
registered or active. Registration status needs the GST portal (CAPTCHA) or a licensed registry provider.
"""
from __future__ import annotations

import re

GSTIN_RE = re.compile(r"^(\d{2})([A-Z]{5}\d{4}[A-Z])([1-9A-Z])([A-Z])([0-9A-Z])$")
PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
CIN_RE = re.compile(r"^([LU])(\d{5})([A-Z]{2})(\d{4})([A-Z]{3})(\d{6})$")
B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

GST_STATES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana",
    "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland",
    "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
    "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat", "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "28": "Andhra Pradesh (old)", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman and Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction",
}
PAN_HOLDER = {"P": "Individual", "C": "Company", "H": "Hindu Undivided Family", "F": "Firm / LLP", "A": "Association of Persons",
              "T": "Trust", "B": "Body of Individuals", "L": "Local Authority", "J": "Artificial Juridical Person", "G": "Government"}
CIN_TYPES = {"PLC": "Public limited company", "PTC": "Private limited company", "OPC": "One person company",
             "FLC": "Public company, subsidiary of a foreign company", "FTC": "Private company, subsidiary of a foreign company",
             "GOI": "Government of India company", "SGC": "State government company", "NPL": "Not-for-profit licensed company (Sec. 8)",
             "GAP": "Guarantee/association company (public)", "GAT": "Guarantee/association company (private)",
             "ULL": "Unlimited liability company (public)", "ULT": "Unlimited liability company (private)"}
CIN_STATES = {"AN": "Andaman and Nicobar Islands", "AP": "Andhra Pradesh", "AR": "Arunachal Pradesh", "AS": "Assam", "BR": "Bihar",
              "CH": "Chandigarh", "CT": "Chhattisgarh", "DL": "Delhi", "DN": "Dadra and Nagar Haveli", "GA": "Goa", "GJ": "Gujarat",
              "HP": "Himachal Pradesh", "HR": "Haryana", "JH": "Jharkhand", "JK": "Jammu and Kashmir", "KA": "Karnataka", "KL": "Kerala",
              "LD": "Lakshadweep", "MH": "Maharashtra", "ML": "Meghalaya", "MN": "Manipur", "MP": "Madhya Pradesh", "MZ": "Mizoram",
              "NL": "Nagaland", "OR": "Odisha", "PB": "Punjab", "PY": "Puducherry", "RJ": "Rajasthan", "SK": "Sikkim", "TG": "Telangana",
              "TN": "Tamil Nadu", "TR": "Tripura", "UP": "Uttar Pradesh", "UR": "Uttarakhand", "WB": "West Bengal"}


def gstin_check_char(first14: str) -> str:
    """GSTIN check character (base-36 weighted sum over the first 14 characters)."""
    total = 0
    for i, ch in enumerate(first14):
        v = B36.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return B36[(36 - total % 36) % 36]


def check_pan(pan: str) -> dict:
    p = (pan or "").strip().upper()
    ok = bool(PAN_RE.match(p))
    return {"pan": p, "format_valid": ok, "holder_type": PAN_HOLDER.get(p[3]) if ok else None,
            "note": "Format check only. It does not show that the PAN is allotted or active."}


def check_gstin(gstin: str) -> dict:
    g = (gstin or "").strip().upper().replace(" ", "")
    m = GSTIN_RE.match(g)
    out = {"gstin": g, "format_valid": bool(m), "checksum_valid": False, "state_code": None, "state": None, "pan": None,
           "pan_holder_type": None, "registration_number_for_pan": None,
           "note": "Format and checksum only. Registration status (active/cancelled) needs the GST portal or a GSP/registry provider."}
    if not m:
        out["reason"] = "Does not match the 15-character GSTIN pattern (2-digit state, 10-character PAN, entity number, a letter (normally 'Z'), check character)."
        return out
    out.update(state_code=m.group(1), state=GST_STATES.get(m.group(1)), pan=m.group(2), pan_holder_type=PAN_HOLDER.get(m.group(2)[3]),
               registration_number_for_pan=m.group(3))
    out["checksum_valid"] = gstin_check_char(g[:14]) == g[14]
    if not out["state"]:
        out["reason"] = f"Unknown GST state code {m.group(1)}."
    elif not out["checksum_valid"]:
        out["reason"] = "The check character does not match: the GSTIN is mistyped or not genuine."
    return out


def check_cin(cin: str) -> dict:
    c = (cin or "").strip().upper()
    m = CIN_RE.match(c)
    if not m:
        return {"cin": c, "format_valid": False, "reason": "Does not match the 21-character CIN pattern.",
                "note": "Format check only."}
    return {"cin": c, "format_valid": True, "listed": m.group(1) == "L", "nic_code": m.group(2), "state_code": m.group(3),
            "state": CIN_STATES.get(m.group(3)), "year_of_incorporation": int(m.group(4)), "company_type_code": m.group(5),
            "company_type": CIN_TYPES.get(m.group(5), "Unknown type code"),
            "foreign_subsidiary": m.group(5) in ("FLC", "FTC"),
            "note": "Decoded from the CIN format only. Confirm against MCA master data."}


# ---- local functions used by tests 13 and 19-21 (no web calls, no model) -------------------------------------------------------------
def cin_decode(cin: str) -> dict:
    """CIN / LLPIN -> listed (L/U), NIC code, state, year, type (PLC/PTC/FTC/FLC/GOI/SGC/NPL...), registration number. LLPIN is AAA-9999."""
    from .identifiers import decode_cin
    return decode_cin(cin)


def gstin_checksum(gstin: str) -> bool:
    """Official mod-36 check character of a 15-character GSTIN (format, known state code and check character)."""
    g = (gstin or "").strip().upper()
    return bool(GSTIN_RE.match(g)) and gstin_check_char(g[:14]) == g[14]


def pan_from_gstin(gstin: str) -> str:
    """Characters 3-12 of a GSTIN are its holder's PAN."""
    return (gstin or "").strip().upper()[2:12]


def pan_type_letter(pan: str) -> str:
    """4th character of a PAN: C company, F firm/LLP, P individual, H HUF, A AOP, T trust, B BOI, L local authority, J juridical person, G government."""
    p = (pan or "").strip().upper()
    return p[3] if len(p) > 3 else ""


def home_gst_state_code(cin: str, codes: dict[str, str] | None = None) -> str | None:
    """GST state code of the state in the CIN (config/gst_state_codes.json), e.g. a Tamil Nadu CIN -> '33'. None for an LLPIN or a bad CIN."""
    from .identifiers import decode_cin
    d = decode_cin(cin)
    if not d.get("valid") or d.get("kind") != "CIN":
        return None
    if codes is not None:
        return codes.get(d["state_code"])
    return d.get("gst_state_code")


def home_gstin(gstins: list[str], cin: str) -> str | None:
    """The first GSTIN of the list whose state code is the CIN's home state."""
    code = home_gst_state_code(cin)
    return next((g for g in (x.strip().upper() for x in gstins) if code and g.startswith(code)), None)
