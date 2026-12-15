"""Identifier checks, website parsing, presence name matching and the four-section profile score."""
from pathlib import Path

from backend.app.mcp_server.tools.presence_tools import parse_site
from backend.app.mcp_server.tools.registry_tools import check_gstin, check_pan, gstin_check_char
from backend.app.schemas.evidence import AccessStatus, Evidence
from backend.app.services import entity_matcher as em
from backend.app.services import evidence_aggregator as agg
from backend.app.services import profile_scorecard as ps

CFG = Path(__file__).resolve().parents[2] / "config"


def test_gstin_checksum_and_decode():
    g = check_gstin("27aapfu0939f1zv")
    assert g["format_valid"] and g["checksum_valid"] and g["pan_holder_type"] == "Firm / LLP"
    assert gstin_check_char("33AAACS1234F1Z") == "Z" and not check_gstin("33AAACS1234F1Z5")["checksum_valid"]
    assert not check_gstin("12345")["format_valid"] and check_pan("AAACS1234F")["holder_type"] == "Company"


def test_parse_site_extracts_self_declared_facts():
    html = """<html><head><title>SunTech | Sunrise Electronics</title><meta name="description" content="LED makers"></head><body>
      <a href="/contact-us">Contact</a><a href="mailto:sales@suntech.example">Mail</a>
      <a href="https://www.linkedin.com/company/sunrise-electronics">in</a><a href="https://www.youtube.com/@suntech">yt</a>
      <a href="https://www.linkedin.com/">generic</a>
      <p>Plot 14, SIDCO Industrial Estate, Guindy, Chennai 600032, India.</p><p>Call +91 98400 12345</p>
      <footer>© 2026 Sunrise Electronics Private Limited. All rights reserved.</footer></body></html>"""
    p = parse_site(html, "https://suntech.example/")
    assert p["https"] and p["copyright_name"].startswith("Sunrise Electronics Private Limited")
    assert p["emails"] == ["sales@suntech.example"] and p["phones"] and p["addresses"]
    assert p["social_links"] == {"linkedin": "https://www.linkedin.com/company/sunrise-electronics", "youtube": "https://www.youtube.com/@suntech"}
    assert p["contact_page"] == "https://suntech.example/contact-us"


def test_presence_name_matching():
    assert em.compare_field("marketplace.amazon", "Sunrise Electronics Pvt Ltd", "SunTech store by Sunrise Electronics Private Limited")["status"] == "MATCHED"
    assert em.compare_field("social.linkedin", "Sunrise Electronics Pvt Ltd", "Sunrise Electricals")["status"] in ("PARTIALLY_MATCHED", "MISMATCHED")
    assert em.compare_field("website.official", "Sunrise Electronics Pvt Ltd", "Moonlight Traders")["status"] == "MISMATCHED"
    assert em.compare_field("website.official", "Sunrise Electronics Pvt Ltd", None)["status"] == "UNVERIFIED"


def ev(field, sub, obs, access="ACCESSIBLE", st="company_website"):
    return Evidence(field_name=field, submitted_value=sub, observed_value=obs, access_status=AccessStatus(access), source_type=st,
                    source_name="test", source_url="https://example.org/x")


def _profile(evidence, form=None, rules=None):
    cfg = ps.load_profile_config(CFG)
    items = agg.aggregate(evidence, agg.load_reliability(CFG))
    form = form or {"applicant": {"name": "Acme Pvt Ltd", "country": "India", "directors": []}, "holders": []}
    return ps.compute(cfg, items, rules or [], form, {"effective_ownership": []}, {"China", "Pakistan"})


def test_profile_flags_and_scores():
    p = _profile([ev("gst.status", None, "Cancelled", st="official_registry"), ev("website.official", "Acme Pvt Ltd", "Acme Private Limited"),
                  ev("news.adverse", "No adverse findings", "Allegation - raid reported", st="news"),
                  ev("marketplace.amazon", "Acme Pvt Ltd", None, access="NOT_FOUND", st="marketplace")])
    items = {i["id"]: i for s in p["sections"] for i in s["items"]}
    assert items["gst_status"]["status"] == "mismatch" and items["website"]["status"] == "verified"
    assert items["adverse"]["status"] == "mismatch" and items["marketplaces"]["status"] == "not_verified"
    assert items["incorporation"]["status"] == "not_checked"
    sev = {f["item"]: f["severity"] for f in p["flags"]}
    assert sev == {"gst_status": "hard", "adverse": "review"} and p["band"].startswith("Review required")
    assert p["score"] == round(sum(s["score"] for s in p["sections"]), 1) and p["final_decision_status"] == "PENDING_HUMAN_REVIEW"


def test_land_border_view_flags_border_director_and_holder():
    form = {"applicant": {"name": "Acme Pvt Ltd", "country": "India", "directors": [{"name": "Chen Hao", "nationality": "China"},
                                                                                    {"name": "Asha Rao", "nationality": "India"}]},
            "holders": [{"heldIn": "Acme Pvt Ltd", "name": "Dragon Holdings", "kind": "company", "country": "China", "pct": 30},
                        {"heldIn": "Acme Pvt Ltd", "name": "Asha Rao", "kind": "person", "country": "India", "pct": 70}]}
    p = _profile([], form=form)
    lb = p["land_border"]
    assert lb["border_countries"] == ["China"] and lb["border_direct_pct"] == 30 and lb["holders_total_pct"] == 100
    assert [f for f in p["flags"] if f["item"] == "land_border" and "1 director" in f["message"] and "30" in f["message"]]


def test_format_check_evidence():
    out = ps.format_check_evidence({"applicant": {"gstin": "27AAPFU0939F1ZV", "cin": "U32109TN2015PTC098765"}}, "a", "r")
    by = {e.field_name: e for e in out}
    assert set(by) == {"gstin.format", "pan.format", "cin.format"} and all(e.observed_value == "valid" for e in out)
    bad = ps.format_check_evidence({"applicant": {"gstin": "27AAPFU0939F1ZW"}}, "a", "r")
    assert bad[0].observed_value.startswith("invalid") and bad[0].verification_status.value == "MISMATCHED"
