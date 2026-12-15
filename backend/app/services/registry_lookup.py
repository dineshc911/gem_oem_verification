"""Step 0 of a live run: does this CIN belong to this company name? Answered from public pages, with no LLM and no search fee.

Company-information sites publish one page per CIN. The page address is built from the CIN alone (the name part of the address is
ignored by the site), so the page that comes back is the company the CIN really belongs to. We fetch four such pages, require each
to show the CIN itself, read the registered name from its heading, and compare it with the name the user typed:

  MATCH       two or more sites show the CIN with the typed name    -> research goes on, using the registered spelling
  MISMATCH    two or more sites show the CIN with a different name  -> research stops: the officer typed the wrong name or CIN
  NOT_FOUND   two or more sites answered but have no company with this CIN -> research stops: the CIN does not exist
  UNCONFIRMED anything else (pages blocked, one site only)          -> research goes on with the typed name, flagged

A page is accepted as being about this company when it prints the CIN OR its heading shows the registered name. Either is enough, and
the page's data is extracted and cited. A page that prints the CIN is labelled "CIN"; one that only shows the name is labelled
"name only" and carries slightly lower reliability. Only a page that prints the CIN can contradict the typed name (a MISMATCH), because a
page that shows a different name and no CIN may simply be about another company.

The same pages also give status, incorporation date, registered address and capital, so those rows are filled here, cited to the
page, before any paid search runs."""
from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass, field
from datetime import datetime

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from ..utils.url_safety import check_public_url
from ..utils.validators import normalize_name
from . import field_verification as fv
from .entity_matcher import compare_name
from .field_verification import name_status

log = get_logger("gem.registry")

UA = "Mozilla/5.0 (compatible; gem-oem-verification/0.1)"
MAX_BYTES = 2_500_000
TIMEOUT = 12.0
MIN_SITES = 2  # distinct sites that must agree before a verdict is MATCH or MISMATCH
SOURCE_TYPE, RELIABILITY = "company_registry_aggregator", 0.6  # third-party copy of MCA data: secondary evidence
NAME_ONLY_RELIABILITY = 0.5  # the page never printed the CIN, so identity rests on the name alone

def _templates(kind: str) -> dict[str, str]:
    """Page-address templates from config/registry_pages.json ("gate" or "known_pages")."""
    import json

    from ..config import get_settings
    return json.loads((get_settings().config_dir / "registry_pages.json").read_text(encoding="utf-8"))[kind]


STATUS = r"(Active|Inactive|Strike Off|Struck Off|Amalgamated|Under Liquidation|Under Process of Striking Off|Dormant|Dissolved|Liquidated)"


UNREADABLE = "UNREADABLE"  # the site refused a robot (403/429/challenge): says nothing about whether the company exists
BLOCKED_STATUS = (401, 403, 429, 503)
CHALLENGE_MARKERS = ("just a moment...", "checking your browser", "cf-chl", "challenge-platform", "attention required! | cloudflare",
                     "verify you are human", "are you a robot", "captcha", "ddos protection by", "access denied")


def is_challenge(raw: str) -> bool:
    """A bot-protection page (Cloudflare and similar) answered instead of the company page."""
    low = (raw or "").lower()
    return any(m in low for m in CHALLENGE_MARKERS) and len(_text(raw)) < 4000


@dataclass
class Page:
    site: str
    url: str
    ok: bool = False  # fetched, and the page is about this company
    identity: str = ""  # "CIN" (page prints the CIN) | "NAME" (heading shows the registered name, no CIN on the page)
    name: str | None = None
    facts: dict = field(default_factory=dict)
    error: str | None = None


@dataclass
class Registry:
    verdict: str = "UNCONFIRMED"  # MATCH | MISMATCH | NOT_FOUND | UNCONFIRMED
    registered_name: str | None = None
    entered_name: str = ""
    cin: str = ""
    pages: list[Page] = field(default_factory=list)
    reason: str = ""

    @property
    def readable(self) -> list[Page]:
        return [p for p in self.pages if p.ok and p.name]

    @property
    def unreadable(self) -> list[Page]:
        return [p for p in self.pages if (p.error or "").startswith(UNREADABLE)]


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9& ]+", " ", (name or "company").lower().replace("&", " and "))
    return re.sub(r"\s+", "-", s.strip()) or "company"


def page_urls(cin: str, name: str, kind: str = "gate") -> dict[str, str]:
    from urllib.parse import quote
    v = {"CIN": cin, "name": slug(name), "NAME_UPPER": slug(name).upper(), "name_enc": quote((name or "company").upper())}
    return {site: tpl.format(**v) for site, tpl in _templates(kind).items()}


def known_pages(cin: str, name: str) -> dict[str, str]:
    """Pages an agent may web_fetch directly for this CIN, without a search (config/registry_pages.json -> known_pages)."""
    return page_urls(cin, name, "known_pages")


def known_pages_note(cin: str, name: str) -> str:
    if not cin:
        return ""
    return ("\n\nKnown pages - web_fetch these directly, no search needed (each is built from the CIN; skip one that does not print the CIN):\n"
            + "\n".join(f"- {u}" for u in known_pages(cin, name).values()))


def listed_pages_note(cin: str, name: str) -> str:
    """Listed company (CIN starts with L): shareholding and filing pages the ownership and control agents fetch once they know the NSE symbol."""
    if not (cin or "").upper().startswith("L"):
        return ""
    pages = "\n".join(f"- {label}: {tpl.replace('{name}', slug(name).lower())}" for label, tpl in _templates("listed_pages").items())
    return ("\n\nLISTED COMPANY (the CIN starts with L). First find the NSE symbol (search the registered name + \"NSE symbol\"), then web_fetch these pages "
            "with {SYMBOL} replaced (the patterns are assumed: skip a page that does not show this company):\n" + pages +
            "\n- the company's own board of directors / investor relations page (from its website)\n"
            "- the latest annual report / BRSR on nsearchives.nseindia.com or bseindia.com (exchange filings are GOVERNMENT-class evidence; search \"<registered name> annual report BRSR\")")


def _text(raw: str) -> str:
    raw = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _iso(d: str) -> str | None:
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(d, f).date().isoformat()
        except ValueError:
            pass
    return None


def parse_page(raw: str, cin: str, entered_name: str | None = None) -> tuple[str, str | None, dict]:
    """(identity, registered name, facts); identity is "CIN", "NAME" or "" (not this company). Pure function of the page text."""
    txt = _text(raw)
    has_cin = cin in txt.upper().replace(" ", "")
    name = None
    m = re.search(r"<h1[^>]*>(.*?)</h1>", raw, re.S | re.I)
    if m:
        name = _text(m.group(1))
    if not name or len(name) < 3:
        t = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
        name = re.split(r"\s+[|\-–]\s+(?:L|U)\d{5}|\s+\|\s+", _text(t.group(1)))[0] if t else None
    if has_cin:
        identity = "CIN"
    elif entered_name and name and name_status(entered_name, name) == fv.VERIFIED:  # exact registered name (after normalising), no CIN
        identity = "NAME"  # no CIN printed, but the page is headed with this company's name
    else:
        return "", None, {}
    facts: dict = {}
    if m := re.search(r"Company Status\s*:?\s*" + STATUS, txt, re.I):
        facts["status"] = m.group(1).title()
    if m := re.search(r"Date of Incorporation\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})|As on Incorp\.? Date\s*:?\s*(\d{2}-\d{2}-\d{4})", txt, re.I):
        if d := _iso(m.group(1) or m.group(2)):
            facts["incorporation_date"] = d
    if m := re.search(r"Registered (?:Office )?Address\s*:?\s*(.{12,180}?)(?=\s+(?:Contact|Email|E-mail|Phone|Website|Listing|Company|Date|ROC|Nature|Active|Class|Category|Authori[sz]ed|Paid)\b|$)", txt):
        facts["registered_address"] = m.group(1).strip(" ,")
    if "registered_address" not in facts:
        for pat in (r"[Rr]egistered address (?:is|of .{3,120}? is)(?: at)?\s+(.{12,200}?)(?=\s*(?:\.\s|Read more|Highlights|Follow|Company Status)|$)",  # tofler, instafinancials sentences
                    r"\bAddress\s+(.{12,200}?)\s+(?=Financial Overview|Website & Social|Website\b|Email|Phone)"):  # credhive / instafinancials "Address ..." blocks
            if m := re.search(pat, txt):
                addr = m.group(1).strip(" ,.")
                if re.search(r"\d{6}|india", addr, re.I):  # a real postal address names the country or has a PIN code
                    facts["registered_address"] = addr
                    break
    # Capital is compared as plain rupees: the sites print the same amount as 26.0 Cr, 260,000,000 or 2,600L. Authorised capital
    # is what the registry fixes; paid-up capital moves with each allotment, so it is kept only as page text, never compared.
    if c := re.search(r"Authori[sz]ed (?:Share )?Capital\s*(?:\([^)]*\))?\s*:?\s*\u20b9\s?([\d,\.]+)(?:\s?(Cr|Crore|L|Lakh))?", txt, re.I):
        try:
            n = float(c.group(1).replace(",", "")) * {"cr": 1e7, "crore": 1e7, "l": 1e5, "lakh": 1e5}.get((c.group(2) or "").lower(), 1)
            facts["capital"] = f"Authorised capital \u20b9{round(n):,}"
        except ValueError:
            pass
    if d := company_domains(raw):
        facts["domains"] = d
    return identity, name, facts


# Domains that appear on every aggregator page (the aggregator itself, mail providers, social and government portals): never the company's own.
NOT_COMPANY_DOMAINS = ("zaubacorp.", "tofler.", "credhive.", "instafinancials.", "gmail.", "yahoo.", "hotmail.", "outlook.", "rediffmail.",
                       "google.", "gstatic.", "facebook.", "twitter.", "linkedin.", "instagram.", "youtube.", "x.com", "mca.gov", "gov.in",
                       "nic.in", "w3.org", "schema.org", "cloudflare", "jsdelivr", "bootstrapcdn", "fontawesome", "googleapis", "apple.com",
                       "github.", "wikipedia.", "googletagmanager", "razorpay", "stripe.", "paypal.", "recaptcha", "hotjar", "clarity.ms", "doubleclick", "unpkg.", "tailwindcss", "wa.me", "email.com", "cdn.", "cdnjs", "gravatar", "wp.com", "sentry.", "example.", "microsoft.", "whatsapp.", "play.google", "bseindia.", "nseindia.", "sebi.")


def company_domains(raw: str) -> list[str]:
    """Domains this page links or mails to that look like the company's own, most frequent first (email domains count double)."""
    count: dict[str, int] = {}
    for m in re.finditer(r"[\w.+-]+@((?:[a-z0-9-]+\.)+[a-z]{2,})", raw, re.I):
        count[m.group(1).lower()] = count.get(m.group(1).lower(), 0) + 2
    for m in re.finditer(r"https?://(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})", raw, re.I):
        count[m.group(1).lower()] = count.get(m.group(1).lower(), 0) + 1
    return [d for d, _ in sorted(count.items(), key=lambda kv: -kv[1]) if not any(b in d for b in NOT_COMPANY_DOMAINS)][:5]


async def _get(client: httpx.AsyncClient, site: str, url: str, cin: str, entered_name: str = "") -> Page:
    p = Page(site=site, url=url)
    ok, why = check_public_url(url, resolve=False)
    if not ok:
        p.error = why
        return p
    try:
        r = await client.get(url)
        p.url = str(r.url)  # the address the site settled on (it corrects the name part)
        if r.status_code in BLOCKED_STATUS or (r.status_code == 200 and is_challenge(r.text[:200_000])):
            p.error = f"{UNREADABLE}: " + (f"HTTP {r.status_code}" if r.status_code != 200 else "bot challenge page")  # blocked, not absent
            return p
        if r.status_code != 200:
            p.error = f"HTTP {r.status_code}"
            return p
        p.identity, p.name, p.facts = parse_page(r.text[:MAX_BYTES], cin, entered_name)
        p.ok = bool(p.identity)
        if not p.ok:
            p.error = "page does not show the CIN"
    except httpx.HTTPError as exc:
        p.error = type(exc).__name__
    return p


def decide(entered: str, cin: str, pages: list[Page]) -> Registry:
    reg = Registry(entered_name=entered, cin=cin, pages=pages)
    rd = reg.readable
    # the same rule the scorecard uses: equal after normalising, or token-set ratio >= 85 ("Partial match"), is the same company name
    verdicts = {id(p): name_status(entered, p.name) for p in rd}
    same = [p for p in rd if verdicts[id(p)] in (fv.VERIFIED, fv.PARTIAL)]
    other = [p for p in rd if verdicts[id(p)] == fv.MISMATCH and p.identity == "CIN"]  # only a page that prints the CIN can contradict it
    cin_pages = [p for p in rd if p.identity == "CIN"]
    if len(same) >= MIN_SITES:  # CIN printed OR name shown: either identifies the page
        reg.verdict, reg.registered_name = "MATCH", (cin_pages[0].name if cin_pages else same[0].name)
        strong = sum(p.identity == "CIN" for p in same)
        reg.reason = (f"{len(same)} sites show the registered name {same[0].name}; {strong} of them print this CIN"
                      + (f", {len(same) - strong} identified by name only." if len(same) > strong else "."))
    elif len(other) >= MIN_SITES and not same:
        top = max({normalize_name(p.name) for p in other}, key=lambda n: sum(normalize_name(p.name) == n for p in other))
        reg.registered_name = next(p.name for p in other if normalize_name(p.name) == top)
        reg.verdict = "MISMATCH"
        reg.reason = f"{len(other)} sites show this CIN belongs to {reg.registered_name}, not {entered}."
    elif not rd and sum(p.error in ("HTTP 404", "page does not show the CIN") for p in pages) >= MIN_SITES:  # (name-only pages count as readable above)
        reg.verdict = "NOT_FOUND"
        reg.reason = f"No public registry page exists for CIN {cin} ({len(pages)} sites tried). Check the CIN."
    else:
        reg.registered_name = cin_pages[0].name if cin_pages else None  # a page that prints the CIN gives the registered name
        reg.reason = ("The name is only similar to the registered name; an officer must confirm it is the same company." if rd and not same and not other
                      else f"Only {len(rd)} of {len(pages)} pages could be read; {MIN_SITES} sites are needed to confirm the name." if rd
                      else "None of the public registry pages could be read." + (f" {len(reg.unreadable)} site(s) blocked the robot; the agents read them through web_fetch." if reg.unreadable else ""))
    return reg


async def lookup(cin: str, entered_name: str) -> Registry:
    cin = (cin or "").strip().upper()
    async with httpx.AsyncClient(follow_redirects=True, timeout=TIMEOUT, headers={"User-Agent": UA}, max_redirects=4) as client:
        pages = await asyncio.gather(*(_get(client, site, url, cin, entered_name) for site, url in page_urls(cin, entered_name).items()))
    return decide(entered_name, cin, list(pages))


FIELDS = {"status": "mca.status", "incorporation_date": "company.incorporation_date", "registered_address": "company.registered_address",
          "capital": "company.filings_capital"}


def to_evidence(reg: Registry, app_id: str, run_id: str) -> list[Evidence]:
    """One cited finding per page and field, written from the page itself (no model). The scorer counts the distinct sites."""
    out: list[Evidence] = []

    def add(p: Page, field_name: str, submitted, observed, status: VerificationStatus, excerpt: str) -> None:
        name_only = p.identity == "NAME"
        out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="registry", field_name=field_name,
                            submitted_value=submitted, observed_value=observed, verification_status=status, source_name=p.site,
                            source_url=p.url, source_type=SOURCE_TYPE, source_reliability=NAME_ONLY_RELIABILITY if name_only else RELIABILITY,
                            evidence_excerpt=(excerpt + (" [identified by name only: the page does not print the CIN]" if name_only else ""))[:300],
                            entity_match_status="NAME_ONLY" if name_only else "CIN",
                            access_status=AccessStatus.ACCESSIBLE, provider_name="registry_pages",
                            reason="Read directly from the public page (no model)."))

    for p in reg.readable:
        nm = compare_name(reg.entered_name, p.name)
        if p.identity == "CIN":  # a page that never prints the CIN cannot be cited for the CIN itself
            add(p, "applicant.cin", reg.cin, reg.cin, VerificationStatus.MATCHED, f"CIN {reg.cin} is shown on this page.")
        add(p, "applicant.name", reg.entered_name, p.name, VerificationStatus(nm["status"]),
            f"Registered name on the page: {p.name} ({nm['reason']})")
        for k, fld in FIELDS.items():
            if p.facts.get(k):
                add(p, fld, None, p.facts[k], VerificationStatus.MATCHED, f"{k.replace('_', ' ').capitalize()}: {p.facts[k]}")
    return out


def facts_for_agents(reg: Registry) -> str:
    """What the pages already gave, so the search agents skip it and spend their budget on what is still missing."""
    merged: dict = {}
    for p in reg.readable:
        for k, v in p.facts.items():
            if k != "domains":
                merged.setdefault(k, v)
    return ("\n\nALREADY VERIFIED FROM PUBLIC REGISTRY PAGES (do not search for these again; use the registered name below for every search): "
            f"registered_name={reg.registered_name!r}, " + ", ".join(f"{k}={v!r}" for k, v in merged.items())
            + ". Spend your searches on what is still missing for your own fields.")
