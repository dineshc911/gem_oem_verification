"""Step 0b of a live run: the company's own website, read directly with no model and no search fee.

The registry pages already name the company's domain (its e-mail address and its web link). So the official website does not have to be
found by a model that may stop after two searches: we open that domain ourselves and check what is on it.

  website.official          the site's own pages name the company (cited), plus every registry page that lists the same domain
  website.https             the site answered over https
  website.contact           e-mail address(es) and phone number(s) printed on the home page or its contact page
  website.domain_registered registration date from the public RDAP record of the domain

A domain is accepted only when its home page contains the registered company name (suffixes such as Limited ignored). Nothing here
calls a model; the research agent is told what was found and spends its budget on marketplaces and the other rows."""
from __future__ import annotations

import asyncio
import re
from collections import Counter

import httpx

from ..schemas.evidence import AccessStatus, Evidence, VerificationStatus
from ..utils.logger import get_logger
from ..utils.url_safety import check_public_url
from .registry_lookup import MAX_BYTES, UA, Registry, _text

log = get_logger("gem.website")

SUFFIX = re.compile(r"\b(?:private|pvt|public|limited|ltd|llp|inc|corporation|corp|co)\b\.?|[().,]", re.I)
CONTACT_PATHS = ("/contact-us", "/contact", "/investor-relations", "/about-us")
EMAIL = re.compile(r"\b[\w.+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.I)
PHONE = re.compile(r"(?:\+91[\s-]?|0)?(?:\(?\d{2,5}\)?[\s-]?)\d{3,5}[\s-]?\d{4,5}\b")
SOURCE_TYPE = "company_website"
REQUEST_TIMEOUT = 6.0  # one slow or blocking site must not hold up the run (a serverless function has a hard time limit)
TOTAL_BUDGET = 25.0  # seconds for the whole probe; what was found by then is used, the agent searches for the rest


def core_name(name: str) -> str:
    """'ACME WIDGETS (INDIA) LIMITED' -> 'acme widgets india' (words only, suffixes dropped)."""
    return " ".join(SUFFIX.sub(" ", name.lower().replace("&", " and ")).split())


GENERIC = {"private", "pvt", "limited", "ltd", "llp", "public", "india", "indian", "the", "and"}


def names_company(text: str, name: str) -> str | None:
    """The phrase on the page that shows the company's name; None if absent. Sites often print the trading name without 'Limited' or
    '(India)', so the full name is tried first and then the distinctive words alone (at least two words, or one long word)."""
    base = re.sub(r"[^\w\s]", " ", name.lower()).split()
    for words in ([w for w in base if w not in {"private", "pvt", "limited", "ltd", "llp", "public"}], [w for w in base if w not in GENERIC]):
        if not words or (len(words) == 1 and len(words[0]) < 6):
            continue
        pat = r"[\s(),.\-]+".join(re.escape(w) for w in words)  # at least one separator: "samsungelectronics" is not "Samsung Electronics"
        m = re.search(r"\b" + pat + r"(?:[\s(),.\-]*(?:private|pvt\.?|public)?[\s.]*(?:limited|ltd\.?))?", text, re.I)
        if m:
            return re.sub(r"\s+", " ", m.group(0)).strip(" ,.-")
    return None


def contact_details(text: str, domain: str) -> tuple[list[str], list[str]]:
    base = domain.split(".")[-2] if domain.count(".") else domain
    emails = [e.lower() for e in dict.fromkeys(EMAIL.findall(text)) if base in e.lower()][:3]
    phones = []
    for m in PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13 and m.group(0).strip() not in phones:
            phones.append(re.sub(r"\s+", " ", m.group(0)).strip())
    return emails, phones[:2]


async def _fetch(client: httpx.AsyncClient, url: str) -> tuple[str, str] | None:
    ok, _ = check_public_url(url, resolve=False)
    if not ok:
        return None
    try:
        r = await client.get(url)
    except httpx.HTTPError:
        return None
    return (str(r.url), r.text[:MAX_BYTES]) if r.status_code == 200 else None


async def _rdap(client: httpx.AsyncClient, domain: str) -> tuple[str, str] | None:
    """(registration date YYYY-MM-DD, RDAP url) from the public RDAP record, or None."""
    url = f"https://rdap.org/domain/{domain}"
    try:
        r = await client.get(url, headers={"Accept": "application/rdap+json"})
        if r.status_code != 200:
            return None
        for ev in r.json().get("events") or []:
            if ev.get("eventAction") == "registration" and ev.get("eventDate"):
                return ev["eventDate"][:10], str(r.url)
    except (httpx.HTTPError, ValueError):
        return None
    return None


def candidates(reg: Registry) -> list[str]:
    votes: Counter = Counter()
    for p in reg.readable:
        for i, d in enumerate(p.facts.get("domains") or []):
            votes[d] += 5 - i  # earlier (more frequent) on a page counts more; several sites agreeing counts most
    found = [d for d, _ in votes.most_common(4)]
    # Small companies often have no domain on the registry pages: try the obvious ones from the name. A guess is used only if the
    # page that answers names the company, exactly like a domain read from a registry page.
    words = [w for w in re.sub(r"[^a-z0-9\s]", " ", (reg.registered_name or reg.entered_name or "").lower()).split() if w not in GENERIC]
    guesses = []
    for stem in ("".join(words), "".join(words[:2]), words[0] if words and len(words[0]) >= 5 else ""):
        for tld in (".com", ".in", ".co.in"):
            if stem and stem + tld not in found + guesses:
                guesses.append(stem + tld)
    return found + guesses[:6]


async def probe(reg: Registry, app_id: str, run_id: str) -> tuple[list[Evidence], dict]:
    """Evidence for the website rows, and a summary dict (domain, found) for the agents' brief. Never raises, and never takes longer
    than TOTAL_BUDGET seconds."""
    try:
        return await asyncio.wait_for(_probe(reg, app_id, run_id), TOTAL_BUDGET)
    except asyncio.TimeoutError:
        log.warning("website probe stopped at its time budget")
        return [], {"domain": None}


async def _probe(reg: Registry, app_id: str, run_id: str) -> tuple[list[Evidence], dict]:
    name = reg.registered_name or reg.entered_name
    out: list[Evidence] = []
    info: dict = {"domain": None}
    async with httpx.AsyncClient(follow_redirects=True, timeout=REQUEST_TIMEOUT, headers={"User-Agent": UA}, max_redirects=4) as client:
        for dom in candidates(reg):
            first = await asyncio.gather(_fetch(client, f"https://{dom}"), _fetch(client, f"https://www.{dom}"))  # both at once
            got = first[0] or first[1]
            http_only = False
            if not got:
                got = await _fetch(client, f"http://{dom}")
                http_only = bool(got)
            if not got:
                continue
            url, raw = got
            home = _text(raw)
            shown = names_company(home, name)
            if not shown:
                continue  # a domain the registry page mentioned, but whose own page does not name the company
            pages = [(url, home)]
            origin = url.split("://", 1)[0] + "://" + url.split("://", 1)[1].split("/", 1)[0]
            links = [h for h in re.findall(r'href=["\']([^"\'#?]*)', raw, re.I) if re.search(r"contact|investor|reach-us|about", h, re.I)]
            paths = list(dict.fromkeys([h if h.startswith("/") else "/" + h.split("/", 3)[-1] for h in links if h.startswith("/") or h.startswith(origin)]
                                       + list(CONTACT_PATHS)))
            for path in paths[:6]:  # many sites answer 200 for any path, so go on until a page actually prints an e-mail or phone
                extra = await _fetch(client, origin + path)
                if extra:
                    pages.append((extra[0], _text(extra[1])))
                    if any(contact_details(pages[-1][1], dom)):
                        break
            emails, phones = [], []
            contact_url = url
            for u, t in pages:
                e, ph = contact_details(t, dom)
                if (e or ph) and not (emails or phones):
                    contact_url = u
                emails += [x for x in e if x not in emails]
                phones += [x for x in ph if x not in phones]
            rdap = await _rdap(client, dom)
            info = {"domain": dom, "url": url}

            def add(field_name, submitted, observed, source_name, source_url, excerpt, status=VerificationStatus.MATCHED, rel=0.9, stype=SOURCE_TYPE):
                out.append(Evidence(application_id=app_id, verification_run_id=run_id, agent_name="digital", field_name=field_name,
                                    submitted_value=submitted, observed_value=observed, verification_status=status, source_name=source_name,
                                    source_url=source_url, source_type=stype, source_reliability=rel, evidence_excerpt=excerpt[:300],
                                    access_status=AccessStatus.ACCESSIBLE, provider_name="website_probe",
                                    reason="Read directly from the page (no model)."))

            host = url.split("://", 1)[1].split("/", 1)[0].removeprefix("www.")
            add("website.official", reg.entered_name, shown, host, url, f"The home page names the company: {shown}")
            for p in reg.readable:  # registry pages that list this same domain are a second, independent pointer to the site
                if dom in (p.facts.get("domains") or []):
                    add("website.official", reg.entered_name, p.name or name, p.site, p.url,
                        f"{p.site} lists {dom} as this company's website/e-mail domain.", rel=0.6, stype="company_registry_aggregator")
            add("website.https", "yes", "no" if http_only else "yes", host, url,
                "The site is served only over http." if http_only else f"The site answers over https ({url}).")
            if emails or phones:
                add("website.contact", None, "; ".join(x for x in (("email: " + ", ".join(emails)) if emails else "",
                                                                    ("phone: " + ", ".join(phones)) if phones else "") if x), host, contact_url,
                    "Printed on the company's own page.")
            if rdap:
                add("website.domain_registered", None, rdap[0], "rdap.org", rdap[1], f"RDAP record: {dom} registered on {rdap[0]}.",
                    rel=0.8, stype="domain_registry")
            break
    return out, info


def facts_for_agents(info: dict) -> str:
    if not info.get("domain"):
        return ("\n\nWEBSITE: the registry pages did not reveal a company website that names the company. Find it yourself: search "
                "'<registered name> official website', open it with web_fetch, and report website.official, website.https and website.contact.")
    return (f"\n\nWEBSITE ALREADY VERIFIED (no need to search for it): the company's own site is {info['url']}; its home page names the company. "
            "Do not report website.* fields. Spend your searches on marketplace listings (Amazon, Flipkart, IndiaMART, TradeIndia).")
