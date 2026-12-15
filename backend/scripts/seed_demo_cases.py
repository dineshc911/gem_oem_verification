"""Generate labelled SYNTHETIC evidence fixtures for the three demo cases (stdlib only).

Forms are exported from the prototype's sample cases (demo_cases/*/form.json). Fixtures are synthetic: the
URLs use the reserved .invalid TLD and every record is flagged is_synthetic=true. They are never live evidence.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "case_01_complete": {"title": "Complete verification", "expected": "RECOMMEND_APPROVAL",
                         "description": "All submitted values match reliable (synthetic) evidence."},
    "case_02_partial": {"title": "Partial verification", "expected": "NEEDS_HUMAN_VERIFICATION",
                        "description": "CAPTCHA / login-restricted portals and missing records leave fields UNVERIFIED."},
    "case_03_mismatch": {"title": "Confirmed mismatches", "expected": "RECOMMEND_REJECTION",
                         "description": "Synthetic evidence confirms a mandatory demo condition failure."},
}


def ev(agent, field, submitted, observed, source_type="official_registry", name="Synthetic registry extract", slug="doc",
       access="ACCESSIBLE", excerpt=None, reason="", **kw):
    url = None if access in ("CAPTCHA_REQUIRED", "LOGIN_REQUIRED", "NOT_FOUND") else f"https://fixtures.invalid/synthetic/{slug}"
    return {"agent_name": agent, "field_name": field, "submitted_value": submitted, "observed_value": observed,
            "source_name": f"SYNTHETIC FIXTURE: {name}", "source_url": url, "source_type": source_type,
            "evidence_excerpt": excerpt, "access_status": access, "provider_name": "synthetic_fixture", "is_synthetic": True,
            "reason": reason, **kw}


def common(form, agent_set=True):
    a, m = form["applicant"], form["mca"]
    return [
        ev("government", "applicant.name", a["name"], m["legalName"], name="MCA master data", slug=f"mca-{a['cin']}",
           excerpt=f"Company: {m['legalName']}; Status: {m['status']}; Country: {m['country']}"),
        ev("government", "applicant.cin", a["cin"], a["cin"], name="MCA master data", slug=f"mca-{a['cin']}"),
        ev("government", "applicant.country", a["country"], m["country"], name="MCA master data", slug=f"mca-{a['cin']}"),
        ev("government", "mca.status", "Active", m["status"], name="MCA master data", slug=f"mca-{a['cin']}"),
        ev("public_intelligence", "public_presence", a["name"], a["name"], source_type="company_website", name="Company website (about page)",
           slug=f"web-{a['cin']}/about", excerpt=f"About {a['name']}."),
        ev("product", "product.brand", a["brand"], a["brand"], source_type="company_website", name="Manufacturer catalogue",
           slug=f"catalogue-{a['cin']}/{a['brand'].lower()}", excerpt=f"{a['brand']} - {a['category']}"),
    ]


def case1(form):
    out = common(form)
    for h in form["holders"]:
        if h["kind"] == "person":
            out.append(ev("ownership", f"person.nationality:{h['name']}", h["country"], h["country"], name="Regulatory filing / ID record",
                          slug=f"filing-{h['name'].replace(' ', '-').lower()}", source_type="regulatory_filing", source_reliability=0.9))
    for d in form["applicant"]["directors"]:
        out.append(ev("ownership", f"director.nationality:{d['name']}", d["nationality"], d["nationality"], name="Director master data",
                      slug=f"director-{d['name'].replace(' ', '-').lower()}", source_type="regulatory_filing", source_reliability=0.9))
    return out


def case2(form):
    out = common(form)
    out += [
        ev("government", "mca.director_master:Orion Industrial Holdings Pvt Ltd", None, None, access="CAPTCHA_REQUIRED", name="MCA director master data",
           reason="Official portal requires CAPTCHA; automated access not attempted."),
        ev("ownership", "mca.mgt7:Orion Industrial Holdings Pvt Ltd", None, None, access="LOGIN_REQUIRED", name="MCA filed documents (MGT-7)",
           reason="Filed documents require login and fee."),
        ev("ownership", "person.nationality:Vikram Shah", "", None, access="NOT_FOUND", name="No official record found",
           reason="No reliable public record of nationality found."),
        ev("public_intelligence", "linkedin.profile:Vikram Shah", None, None, access="LOGIN_REQUIRED", source_type="news", name="Social media profile",
           reason="Platform restricts automated access; not scraped."),
    ]
    return out


def case3(form):
    out = common(form)
    a = form["applicant"]
    out += [
        ev("government", "applicant.pan", a["pan"], form["profile"]["pan"], name="GST taxpayer search", slug=f"gst-{a['gstin']}"),
        ev("ownership", "holder.pct:Hanwei Technology Co Ltd@Meridian Tech Distributors Pvt Ltd", 40, 40, name="Annual report (shareholding)",
           slug="annual-report-meridian/shareholding", source_type="regulatory_filing", source_reliability=0.9),
        ev("ownership", "person.nationality:Zhang Wei", "China", "China", name="Passport copy extract", slug="passport-zhang-wei",
           source_type="regulatory_filing", source_reliability=0.9),
        ev("ownership", "person.nationality:Li Na", "China", "China", name="Passport copy extract", slug="passport-li-na",
           source_type="regulatory_filing", source_reliability=0.9),
        ev("product", "goods_source", "finished_lb", "finished_lb", source_type="regulatory_filing", name="Purchase invoices (synthetic)",
           slug="invoices-meridian/hanwei", source_reliability=0.9, excerpt="Invoices: finished NovaCam units purchased from Hanwei Technology Co Ltd."),
    ]
    return out


def presence(form, variant):
    """Registry facts, website, marketplaces, social pages and news for the four-section /ui profile (all synthetic)."""
    a, slug = form["applicant"], form["applicant"]["cin"]
    legal = form["mca"]["legalName"] or a["name"]
    site = a["brand"].lower() + ".example"
    dins = {d["name"]: f"0{8812300 + i * 137}" for i, d in enumerate(a["directors"])}
    out = [
        ev("government", "gst.status", None, "Active", name="GST taxpayer search (officer extract)", slug=f"gst-{a['gstin']}"),
        ev("digital_presence", "website.official", a["name"], legal, source_type="company_website", name=f"{site} (about page)",
           slug=f"{site}/about", excerpt=f"(c) 2026 {legal}. All rights reserved."),
        ev("digital_presence", "website.https", "yes", "yes", source_type="company_website", name=f"{site}", slug=f"{site}/"),
        ev("digital_presence", "website.domain_registered", None, {"case_01_complete": "2014-08-12", "case_02_partial": "2011-02-03",
           "case_03_mismatch": "2019-01-22"}[variant], source_type="domain_registry", name="RDAP domain record", slug=f"rdap/{site}"),
        ev("digital_presence", "website.contact", None, f"email: sales@{site}; phone: +91 44 4000 1200", source_type="company_website",
           name=f"{site} (contact page)", slug=f"{site}/contact"),
        ev("media", "news.coverage", None, {"case_01_complete": "6 relevant articles; latest 2026-11-03: SunTech expands LED line",
           "case_02_partial": "2 relevant articles; latest 2026-07-19: DeltaFlow pumps for municipal water schemes",
           "case_03_mismatch": "4 relevant articles; latest 2026-10-02: NovaCam distributor under scrutiny"}[variant],
           source_type="news", name="News index", slug=f"news/{a['brand'].lower()}"),
    ]
    if variant == "case_01_complete":
        out += [
            ev("government", "company.incorporation_date", None, "2015-06-18", name="MCA master data", slug=f"mca-{slug}"),
            ev("government", "company.business_activity", None, "32109 - Manufacture of other electronic components", name="MCA master data", slug=f"mca-{slug}"),
            ev("government", "company.registered_address", None, "Plot 14, SIDCO Industrial Estate, Guindy, Chennai, Tamil Nadu 600032",
               name="MCA master data", slug=f"mca-{slug}"),
            ev("ownership", "company.directors", [d["name"] for d in a["directors"]], [d["name"] for d in a["directors"]], name="MCA signatory details",
               slug=f"mca-signatories-{slug}"),
            *[ev("ownership", f"director.din:{n}", None, din, name="MCA director master data", slug=f"din-{din}") for n, din in dins.items()],
            ev("digital_presence", "marketplace.amazon", a["name"], legal, source_type="marketplace", name="Amazon.in storefront", slug="amazon/suntech",
               access="SEARCH_SNIPPET_ONLY"),
            ev("digital_presence", "marketplace.indiamart", a["name"], legal, source_type="marketplace", name="IndiaMART supplier page",
               slug="indiamart/sunrise", access="SEARCH_SNIPPET_ONLY"),
            ev("media", "social.linkedin", a["name"], legal, source_type="social_media", name="LinkedIn company page (linked from website)",
               slug="linkedin/sunrise", access="SEARCH_SNIPPET_ONLY", reason="Linked from the company's own website."),
            ev("media", "social.youtube", a["name"], "SunTech by " + legal, source_type="social_media", name="YouTube channel", slug="youtube/suntech",
               access="SEARCH_SNIPPET_ONLY"),
            ev("media", "news.adverse", "No adverse findings", "No adverse findings", source_type="news", name="News screening", slug="news/screen"),
        ]
    elif variant == "case_02_partial":
        out += [
            *[ev("government", f, None, None, access="PROVIDER_ERROR", name="Company registry (not connected)", source_type="registry_aggregator",
                 reason="No company registry provider configured; registry facts unverified.")
              for f in ("company.incorporation_date", "company.business_activity", "company.registered_address")],
            ev("digital_presence", "marketplace.amazon", a["name"], None, access="NOT_FOUND", source_type="marketplace", name="Amazon.in search",
               reason="No listing for this company or brand."),
            ev("digital_presence", "marketplace.indiamart", a["name"], "Delta Pumps and Systems", source_type="marketplace", name="IndiaMART supplier page",
               slug="indiamart/delta", access="SEARCH_SNIPPET_ONLY"),
            ev("media", "social.linkedin", a["name"], legal, source_type="social_media", name="LinkedIn company page", slug="linkedin/delta",
               access="SEARCH_SNIPPET_ONLY"),
            ev("media", "news.adverse", "No adverse findings", "No adverse findings", source_type="news", name="News screening", slug="news/screen"),
        ]
    else:
        out += [
            ev("government", "company.incorporation_date", None, "2018-09-04", name="MCA master data", slug=f"mca-{slug}"),
            ev("government", "company.business_activity", None, "51909 - Wholesale of other machinery and equipment", name="MCA master data", slug=f"mca-{slug}"),
            ev("government", "company.registered_address", None, "B-41, Okhla Industrial Area Phase II, New Delhi, Delhi 110020",
               name="MCA master data", slug=f"mca-{slug}"),
            ev("ownership", "company.directors", [d["name"] for d in a["directors"]], [d["name"] for d in a["directors"]], name="MCA signatory details",
               slug=f"mca-signatories-{slug}"),
            ev("digital_presence", "marketplace.amazon", a["name"], "NovaCam Store by " + legal, source_type="marketplace", name="Amazon.in storefront",
               slug="amazon/novacam", access="SEARCH_SNIPPET_ONLY"),
            ev("media", "social.linkedin", a["name"], legal, source_type="social_media", name="LinkedIn company page", slug="linkedin/meridian",
               access="SEARCH_SNIPPET_ONLY"),
            ev("media", "news.adverse", "No adverse findings",
               "Allegation - Customs probe into under-valued camera imports by a NovaCam distributor (Synthetic Business Daily, 2026-10-02)",
               source_type="news", name="Synthetic Business Daily", slug="news/novacam-probe", reason="Allegation reported; not a confirmed finding."),
        ]
    return out


BUILDERS = {"case_01_complete": case1, "case_02_partial": case2, "case_03_mismatch": case3}

for cid, meta in CASES.items():
    d = ROOT / "demo_cases" / cid
    form = json.loads((d / "form.json").read_text(encoding="utf-8"))
    if cid == "case_03_mismatch":
        form["applicant"]["role"] = "Reseller"  # the scorecard document treats Meridian as a reseller
        (d / "form.json").write_text(json.dumps(form, indent=2), encoding="utf-8")
    (d / "evidence_fixtures.json").write_text(json.dumps(BUILDERS[cid](form) + presence(form, cid), indent=2), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"case_id": cid, **meta, "synthetic": True}, indent=2), encoding="utf-8")
    print("seeded", cid)
