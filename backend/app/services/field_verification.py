"""Deterministic field verification (no model): normalise each site's value, count DISTINCT registrable domains that agree, and give
every scorecard row one status. The agents only report what each site said; this module decides.

Statuses (their weights live in config/profile_scorecard.json -> verification.status_weights):
  Decoded                       the CIN / LLPIN format decoded offline
  Verified (2 sites)            the same value on >= 2 distinct domains (two pages on one domain count once)
  Verified (social, 1 site OK)  a social / news row with >= 1 domain
  Partial match                 the registered name is similar to the entered name (token-set ratio >= 85) but not equal
  Single site                   the value on only one domain
  Conflict                      domains disagree (every value and source is kept)
  Mismatch                      the registered name differs from the entered name, or the CIN is malformed
  Not applicable                e.g. no marketplace listing for a B2B contract manufacturer
  Not found                     nothing usable
Nothing here names a company, an identifier or a site: it is generic for any CIN / LLPIN.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlparse

from rapidfuzz import fuzz

DECODED, VERIFIED, SOCIAL, PARTIAL, SINGLE = "Decoded", "Verified (2 sites)", "Verified (social, 1 site OK)", "Partial match", "Single site"
CONFLICT, MISMATCH, NA, NOT_FOUND = "Conflict", "Mismatch", "Not applicable", "Not found"
STATUSES = (DECODED, VERIFIED, SOCIAL, PARTIAL, SINGLE, CONFLICT, MISMATCH, NA, NOT_FOUND)
NAME_PARTIAL = 85  # token-set ratio for "Partial match"
USABLE = ("ACCESSIBLE", "SEARCH_SNIPPET_ONLY", "MANUAL_EVIDENCE")
NEGATIVE = re.compile(r"^\s*(?:not found|none|n/?a|unknown|no data|not available|no result|nothing found|no [a-z]+|not (?:listed|published|available|found))\b", re.I)

# second-level labels under which the registrable domain has three labels (example.co.in, example.com.au). Generic, not site-specific.
_SECOND_LEVEL = {"co", "com", "net", "org", "gov", "ac", "edu", "res", "gen", "firm", "ind", "nic", "ltd", "plc", "mil"}
GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
PIN_RE = re.compile(r"\b(\d{3})\s?(\d{3})\b")
_NAME_SUFFIX = [(r"\bPVT\b\.?", "PRIVATE"), (r"\bPRIV\b", "PRIVATE"), (r"\bLTD\b\.?", "LIMITED"), (r"\bCO\b", "COMPANY"),
                (r"\bCORP\b", "CORPORATION"), (r"\bINC\b", "INCORPORATED"), (r"\(P\)", "PRIVATE")]


# ---------------------------------------------------------------- domains
def domain(url: str | None) -> str:
    """Registrable domain of a URL: www.tofler.in/x -> tofler.in, a.b.example.co.in -> example.co.in."""
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


# ---------------------------------------------------------------- normalisation
def norm_company_name(v) -> str:
    """Upper case, & -> AND, Pvt/Ltd spelled out, punctuation dropped, tokens sorted (word order ignored)."""
    s = f" {str(v or '').upper()} ".replace("&", " AND ")
    for pat, rep in _NAME_SUFFIX:
        s = re.sub(pat, rep, s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    return " ".join(sorted(s.split()))


def norm_date(v) -> str | None:
    if isinstance(v, (date, datetime)):
        return v.strftime("%Y-%m-%d")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(v or "").strip())
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%d %B, %Y", "%d %b, %Y",
              "%d-%b-%Y", "%d-%B-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"\d{4}-\d{2}-\d{2}", s)
    return m.group(0) if m else None


def pin_of(v) -> str | None:
    m = PIN_RE.search(str(v or ""))
    return m.group(1) + m.group(2) if m else None


def norm_address(v) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", str(v or "").upper())
    return " ".join(s.split())


def norm_din(v) -> str | None:
    d = re.sub(r"\D", "", str(v or ""))
    return d.zfill(8) if 1 <= len(d) <= 8 else None


def norm_id(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def normalize(field: str, value) -> str | None:
    """One comparable form per field family. None when the value is empty or a 'not found' statement."""
    if value in (None, "", []) or NEGATIVE.match(str(value)):
        return None
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    f = field or ""
    if f == "website.official":
        v = str(value).strip()
        return domain(v if "//" in v else "//" + v) or None
    if f in ("applicant.name", "mca.legalName") or f.startswith(("holder.pct:", "product.")):
        return norm_company_name(value) or None
    if f.endswith("date") or f == "company.incorporation_date" or f == "website.domain_registered":
        return norm_date(value)
    if f in ("company.registered_address", "website.address"):
        return norm_address(value) or None
    if f.startswith("director.din:"):
        return norm_din(value)
    if f in ("applicant.cin", "applicant.pan", "applicant.gstin", "pan.format"):
        return norm_id(value) or None
    if f == "mca.status":
        return re.sub(r"[^a-z]+", " ", str(value).lower()).strip() or None
    return re.sub(r"\s+", " ", str(value).strip().lower()) or None


def same(field: str, a: str, b: str) -> bool:
    """Do two normalised values say the same thing? Addresses: same PIN code and similar words; everything else: equal."""
    if a == b:
        return True
    if field in ("company.registered_address", "website.address"):
        pa, pb = pin_of(a), pin_of(b)
        if not (pa and pa == pb):
            return False
        # same PIN and either similar words, or the same plot / house numbers (one source adds the district or state code: "GAUTAM BUDDHA NAGAR", "IN-UP")
        nums = lambda t: {w for w in t.split() if any(c.isdigit() for c in w) and w != pa}  # noqa: E731
        na, nb = nums(a), nums(b)
        return fuzz.token_set_ratio(a, b) >= 80 or (bool(na) and na == nb and fuzz.partial_token_set_ratio(a, b) >= 70)
    return False


def name_status(entered: str, registered: str) -> str:
    """Registered name against the entered name: equal after normalising -> Verified; token-set ratio >= 85 -> Partial; else Mismatch."""
    a, b = norm_company_name(entered), norm_company_name(registered)
    if not a or not b:
        return NOT_FOUND
    if a == b:
        return VERIFIED
    return PARTIAL if fuzz.token_set_ratio(a, b) >= NAME_PARTIAL else MISMATCH


# ---------------------------------------------------------------- grouping by domain
def usable(e) -> bool:
    return e.access_status.value in USABLE and e.observed_value not in (None, "", []) and not NEGATIVE.match(str(e.observed_value))


def _cite(e) -> dict:
    v = e.observed_value
    # a record with no page (a registry API) is one source, named by its provider, however many endpoints it came from
    return {"domain": domain(e.source_url) if e.source_url else (getattr(e, "provider_name", None) or e.source_name or ""), "url": e.source_url, "source": e.source_name,
            "value": ", ".join(map(str, v)) if isinstance(v, list) else str(v), "access": e.access_status.value}


def groups(field: str, findings: list) -> list[dict]:
    """Cluster usable findings whose normalised values agree. -> [{norm, value, domains, cites}], most domains first."""
    out: list[dict] = []
    for e in findings:
        if not usable(e):
            continue
        n = normalize(field if e.field_name == field else e.field_name, e.observed_value)
        if n is None:
            continue
        d = _cite(e)["domain"]
        if not d:
            continue
        g = next((g for g in out if same(field, g["norm"], n)), None)
        if g is None:
            g = {"norm": n, "value": _cite(e)["value"], "domains": [], "cites": []}
            out.append(g)
        if d not in g["domains"]:
            g["domains"].append(d)
            g["cites"].append(_cite(e))
    return sorted(out, key=lambda g: -len(g["domains"]))


def _result(status: str, value=None, cites=None, note: str = "", values=None) -> dict:
    return {"status": status, "value": value, "citations": cites or [], "note": note, "values": values or []}


def verify(field: str, findings: list, *, social: bool = False, presence: bool = False) -> dict:
    """Generic row: >= 2 agreeing domains -> Verified; domains disagree -> Conflict; one domain -> Single site (social: Verified).
    presence=True (contact details, listings): different values are different facts, not a conflict, so every domain counts."""
    gs = groups(field, findings)
    if not gs:
        return _result(NOT_FOUND, note="No site gave this value.")
    best = gs[0]
    allv = [{"value": g["value"], "domains": g["domains"]} for g in gs]
    if social:
        return _result(SOCIAL, best["value"], best["cites"], f"Found on {', '.join(best['domains'])}.", allv)
    if presence:
        doms = list(dict.fromkeys(d for g in gs for d in g["domains"]))
        cites = list({c["domain"]: c for g in gs for c in g["cites"]}.values())
        value = "; ".join(g["value"] for g in gs)
        if len(doms) >= 2:
            return _result(VERIFIED, value, cites, f"Found on {', '.join(doms)}.", allv)
        return _result(SINGLE, value, cites, f"Only {doms[0]} shows this.", allv)
    others = [d for g in gs[1:] for d in g["domains"] if d not in best["domains"]]
    if others:
        return _result(CONFLICT, best["value"], [c for g in gs for c in g["cites"]],
                       "Sites disagree: " + "; ".join(f"{g['value']} ({', '.join(g['domains'])})" for g in gs), allv)
    if len(best["domains"]) >= 2:
        return _result(VERIFIED, best["value"], best["cites"], f"Same value on {', '.join(best['domains'])}.", allv)
    return _result(SINGLE, best["value"], best["cites"], f"Only {best['domains'][0]} gave this value.", allv)


def verify_any(fields: list[str], findings: list, **kw) -> dict:
    """Best of several fields (any marketplace, any of several social networks): the strongest status wins."""
    rank = {s: i for i, s in enumerate((VERIFIED, SOCIAL, SINGLE, CONFLICT, NOT_FOUND))}
    if kw.pop("pooled", False):  # one fact spread over several fields (email on one page, address on another): pool them
        return verify(fields[0], [e.model_copy(update={"field_name": fields[0]}) for e in findings if e.field_name in fields], presence=True)
    best = None
    for f in fields:
        r = verify(f, [e for e in findings if e.field_name == f], **kw)
        if best is None or rank.get(r["status"], 9) < rank.get(best["status"], 9):
            best = r | {"field": f}
    return best or _result(NOT_FOUND)


def verify_name(entered: str, findings: list) -> dict:
    """Registered name row: the sites' registered name (agreement counted by domain), compared with the entered name."""
    r = verify("applicant.name", findings)
    if r["status"] == NOT_FOUND:
        return r
    ns = name_status(entered, r["value"])
    if r["status"] == CONFLICT:
        return r
    if ns == VERIFIED:
        return r  # Verified (2 sites) or Single site, by the domain count
    r["note"] = (f"Registered name {r['value']} is similar to the entered name {entered!r} (not identical). " if ns == PARTIAL
                 else f"Registered name {r['value']} differs from the entered name {entered!r}. ") + r["note"]
    return r | {"status": ns}


def verify_cin_format(decoded: dict) -> dict:
    if not str(decoded.get("input") or "").strip():
        return _result(NOT_FOUND, note="No CIN / LLPIN was entered or found.")
    if not decoded.get("valid"):
        return _result(MISMATCH, decoded.get("input"), note=decoded.get("reason") or "Not a valid CIN / LLPIN.")
    if decoded["kind"] == "LLPIN":
        return _result(DECODED, decoded["input"], note="LLPIN format decoded (limited liability partnership).")
    return _result(DECODED, decoded["input"], note=(f"{decoded['listed_name'].capitalize()}, {decoded['state_name']} (GST code {decoded['gst_state_code']}), "
                                                    f"incorporated {decoded['year']}, {decoded['type']} = {decoded['type_name']}, NIC {decoded['nic_code']}."))


def verify_directors(findings: list) -> dict:
    """Board row. A director counts as verified only when >= 2 domains give the same DIN. Every DIN on 2 domains -> Verified;
    one name with two different DINs -> Conflict; otherwise Single site."""
    dins: dict[str, dict] = {}
    names_by_din: dict[str, set[str]] = {}
    din_by_name: dict[str, set[str]] = {}
    for e in findings:
        if not e.field_name.startswith("director.din:") or not usable(e):
            continue
        d, dom = norm_din(e.observed_value), _cite(e)["domain"]
        if not d or not dom:
            continue
        name = norm_company_name(e.field_name.split(":", 1)[1])
        names_by_din.setdefault(d, set()).add(e.field_name.split(":", 1)[1])
        din_by_name.setdefault(name, set()).add(d)
        rec = dins.setdefault(d, {"domains": [], "cites": []})
        if dom not in rec["domains"]:
            rec["domains"].append(dom)
            rec["cites"].append(_cite(e))
    if not dins:
        return _result(NOT_FOUND, note="No site listed a director with a DIN.")
    rows = [{"din": d, "names": sorted(names_by_din[d]), "domains": r["domains"], "verified": len(r["domains"]) >= 2} for d, r in sorted(dins.items())]
    value = "; ".join(f"{r['names'][0]} (DIN {r['din']}, {len(r['domains'])} site{'s' if len(r['domains']) != 1 else ''})" for r in rows)
    cites = [c for r in dins.values() for c in r["cites"]]
    clash = [n for n, ds in din_by_name.items() if len(ds) > 1]
    if clash:
        return _result(CONFLICT, value, cites, f"Different DINs for the same director on different sites: {', '.join(clash)}.", rows)
    ok = sum(r["verified"] for r in rows)
    if ok == len(rows):
        return _result(VERIFIED, value, cites, f"All {len(rows)} directors' DINs are on 2 or more sites.", rows)
    return _result(SINGLE, value, cites, f"{ok} of {len(rows)} directors' DINs are on 2 or more sites; the rest on one site only.", rows)


def _segments(v) -> list[str]:
    return [p.strip() for p in re.split(r"[;\n]", str(v or "")) if p.strip()]


def home_gstin(findings: list, gst_state_code: str | None) -> str | None:
    """The GSTIN whose first two digits are the state code of the CIN, chosen in Python (most domains first)."""
    if not gst_state_code:
        return None
    count: dict[str, set[str]] = {}
    for e in findings:
        if e.field_name in ("gst.registrations", "gst.status", "applicant.gstin") and usable(e):
            for g in GSTIN_RE.findall(str(e.observed_value).upper()):
                if g.startswith(gst_state_code):
                    count.setdefault(g, set()).add(_cite(e)["domain"])
    return max(count, key=lambda g: len(count[g])) if count else None


def verify_gst_registration(findings: list, gst_state_code: str | None) -> dict:
    g = home_gstin(findings, gst_state_code)
    if not g:
        others = sorted({x for e in findings if e.field_name == "gst.registrations" and usable(e) for x in GSTIN_RE.findall(str(e.observed_value).upper())})
        return _result(NOT_FOUND, note=(f"No GSTIN for the CIN's state (code {gst_state_code}) was found" + (f"; other states: {', '.join(others)}." if others else ".")))
    hits = [e.model_copy(update={"observed_value": g}) for e in findings
            if e.field_name in ("gst.registrations", "gst.status", "applicant.gstin") and usable(e) and g in str(e.observed_value).upper()]
    r = verify("applicant.gstin", hits)
    return r | {"value": g, "note": f"Home-state GSTIN (state code {gst_state_code}): " + r["note"]}


def verify_gst_status(findings: list, gst_state_code: str | None) -> dict:
    g = home_gstin(findings, gst_state_code)
    if not g:
        return _result(NOT_FOUND, note="No home-state GSTIN, so no status to check.")
    hits = []
    # a bare status ("Active") counts for the home GSTIN only when that source lists no other GSTIN
    by_dom: dict[str, set[str]] = {}
    for e in findings:
        if usable(e):
            by_dom.setdefault(_cite(e)["domain"], set()).update(GSTIN_RE.findall(str(e.observed_value).upper()))
    for e in findings:
        if e.field_name == "gst.status" and usable(e):
            segs = _segments(e.observed_value)
            seg = next((s for s in segs if g in s.upper()), None)
            if seg is None and len(segs) == 1 and not GSTIN_RE.search(segs[0].upper()) and by_dom.get(_cite(e)["domain"]) == {g}:
                seg = segs[0]
            if seg:
                st = re.sub(re.escape(g), "", seg, flags=re.I).strip(" :-()").lower()
                if st:
                    hits.append(e.model_copy(update={"field_name": "gst.status", "observed_value": st}))
    r = verify("gst.status", hits)
    if r["status"] == NOT_FOUND:
        r["note"] = f"The status of {g} was not on any open page (GST portal needs a CAPTCHA): manual check or the company registry record."
    return r | {"value": f"{g} {r['value']}" if r.get("value") else g}


def verify_pan(findings: list, home: str | None = None) -> dict:
    """The PAN the sites print. With none printed, the PAN inside the home-state GSTIN (characters 3-12), counted on the domains that
    print that GSTIN."""
    hits = [e for e in findings if e.field_name == "applicant.pan" and usable(e)]
    if not hits and home:
        hits = [e.model_copy(update={"field_name": "applicant.pan", "observed_value": home[2:12]}) for e in findings
                if e.field_name in ("gst.registrations", "gst.status", "applicant.gstin") and usable(e) and home in str(e.observed_value).upper()]
        r = verify("applicant.pan", hits)
        return r | {"note": f"PAN read from the home-state GSTIN {home}. " + r["note"]} if hits else r
    r = verify("applicant.pan", hits)
    if home and r["status"] != NOT_FOUND and r["value"] and norm_id(r["value"]) != home[2:12]:
        return r | {"status": CONFLICT, "note": f"PAN {r['value']} is not the PAN inside the home-state GSTIN {home}."}
    return r


def verify_marketplaces(fields: list[str], findings: list, business_text: str, b2b_keywords: list[str]) -> dict:
    r = verify_any(fields, findings, presence=True)
    if r["status"] == NOT_FOUND and business_text and any(k.lower() in business_text.lower() for k in b2b_keywords):
        return _result(NA, note="No marketplace listing, and the business activity is B2B contract manufacturing: listings are not expected.")
    return r
