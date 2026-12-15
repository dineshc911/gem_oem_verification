"""Per-test notes come from config/note_templates.json by evidence level (no model text); badge count == note count; <= 25 words."""
import re
from pathlib import Path

from backend.app.services import note_writer

CFG = Path(__file__).parents[2] / "config"
CIN = "U32109TN2008FTC120482"  # synthetic use of a test-only CIN


def row(level, *, value=None, doms=None, values=None, hard=None, notes="", cls="PUBLIC", label=None):
    doms = doms or []
    cites = [{"site": d, "source": d, "url": f"https://{d}/x", "value": str(value), "class": cls} for d in doms]
    return {"level": level, "level_label": label or level, "value": value, "values": values or [], "citations": cites, "notes": notes,
            "hard_flag": bool(hard), "hard_flag_reason": hard}


def note(r, **kw):
    return note_writer.render(str(CFG), r, kind=kw.pop("kind", "value"), **kw)


def test_decoded_template():
    assert note(row("DECODED"), cin=CIN) == "Valid CIN: Unlisted FTC, registered in Tamil Nadu in 2008."


def test_government_template():
    assert note(row("GOVERNMENT", value="Active", doms=["api.gleif.org"], cls="GOVERNMENT")) == "Confirmed by GLEIF: Active."


def test_two_sites_agree_template():
    r = row("PUBLIC_AGREE", value="2008-06-20", doms=["tofler.in", "zaubacorp.com"], values=[{"value": "2008-06-20", "domains": ["tofler.in", "zaubacorp.com"]}])
    assert note(r) == "2008-06-20 on 2 sites (Tofler, Zauba)."


def test_social_template():
    assert note(row("SOCIAL", value="Company page found", doms=["linkedin.com"])) == "Company page found (LinkedIn)."


def test_single_site_template():
    assert note(row("PUBLIC_SINGLE", value="Active", doms=["instafinancials.com"], values=[{"value": "Active", "domains": ["instafinancials.com"]}])) == \
        "Shown on InstaFinancials only: Active. Second source needed to confirm."


def test_conflict_template():
    r = row("PUBLIC_SINGLE", value="Active", doms=["tofler.in", "zaubacorp.com"],
            values=[{"value": "Active", "domains": ["tofler.in"]}, {"value": "Strike off", "domains": ["zaubacorp.com"]}])
    assert note(r) == "Tofler shows Active; Zauba shows Strike off. Confirm the current value."


def test_not_found_template_and_next_action():
    r = row("UNRESOLVED")
    assert note(r, kind="gst_status", gstin="33AAAAA0000A1Z5", checked=["Tofler", "Zauba"]) == "Not found on the pages checked: Tofler, Zauba. Check 33AAAAA0000A1Z5 on services.gst.gov.in."
    assert note(r, kind="value", checked=["Tofler"]) == "Not found on the pages checked: Tofler."
    assert note(r, kind="declaration", tool_need="document_reader") == "Not published on open sources. Needs document_reader (NOT_CONFIGURED)."


def test_not_applicable_template():
    assert note(row("NOT_APPLICABLE", notes="No parent company on record. Nothing to check.")) == "Not applicable: No parent company on record."


def test_hard_flag_template():
    r = row("TRIGGERED", value="Strike off", doms=["tofler.in"], hard="Company is struck off (Tofler)")
    n = note(r)
    assert n == "Strike off (Tofler). Company is struck off: officer review required."


def test_long_values_are_cut_to_25_words():
    r = row("GOVERNMENT", value=" ".join(["alpha"] * 80), doms=["api.gleif.org"], cls="GOVERNMENT")
    assert len(note(r).split()) <= 25


def test_every_row_of_a_scored_profile_follows_the_rules():
    from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
    from backend.app.services import profile_scorecard
    def ev(field, value, url):
        return Evidence(application_id="a", verification_run_id="r", field_name=field, observed_value=value, source_name=url, source_url=url,
                        access_status=AccessStatus.ACCESSIBLE, verification_status=VerificationStatus.UNVERIFIED)
    evidence = [ev("mca.status", "Active", "https://tofler.in/x"), ev("mca.status", "Active", "https://zaubacorp.com/y"),
                ev("company.incorporation_date", "2008-06-20", "https://tofler.in/x"), ev("applicant.name", "Test Co Private Limited", "https://tofler.in/x"),
                ev("applicant.name", "Test Co Private Limited", "https://zaubacorp.com/y")]
    form = {"applicant": {"name": "Test Co Pvt Ltd", "cin": CIN, "gstin": ""}, "holders": [], "entities": [], "docs": {}}
    cfg = profile_scorecard.load_profile_config(CFG)
    prof = profile_scorecard.compute(cfg, evidence, [], form, {}, set())
    rows = [i for s in prof["sections"] for i in s["items"]]
    assert len(rows) == 28
    levels = {i["level_label"] for i in rows}
    for i in rows:
        n = i["notes"]
        assert n and len(n.split()) <= 25, (i["id"], n)
        assert "Validated from open-source data" not in n and "points x" not in n and "Full score" not in n, n
        assert not i["score_reason"]
        for lab in levels - {"Not applicable"}:  # the status word is never repeated in the note (the Not applicable template says it once, as required)
            assert lab.lower() not in n.lower(), (i["id"], lab, n)
        assert n.lower().count("not applicable") <= 1
        m, b = re.search(r"on (\d+) sites", n), re.search(r"\((\d+) sites?\)", i["verify_status"])
        if m:
            assert b and int(b.group(1)) == int(m.group(1)) == i["sites"], (i["id"], n, i["verify_status"])
        assert i["note_tag"] == "Auto-checked" and i["notes_source"] == "template"
    t16 = next(i for i in rows if i["no"] == 16)
    assert t16["notes"] == "Active on 2 sites (Tofler, Zauba)." and t16["verify_status"] == "Verified (2 sites)"


def _first_party_rows(extra=()):
    from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
    from backend.app.services import oem_scoring
    def ev(field, value, url):
        return Evidence(application_id="a", verification_run_id="r", field_name=field, observed_value=value, source_name=url, source_url=url,
                        access_status=AccessStatus.ACCESSIBLE, verification_status=VerificationStatus.UNVERIFIED)
    found = [ev("website.official", "Acme Widgets", "https://acme-widgets.example"),  # the company's own site
             ev("website.official", "ACME WIDGETS PRIVATE LIMITED", "https://www.tofler.in/acme"),  # a registry page repeating the name
             ev("website.official", "ACME WIDGETS PRIVATE LIMITED", "https://www.zaubacorp.com/acme"),
             ev("website.contact", "email: hello@acme-widgets.example", "https://acme-widgets.example/contact"),
             ev("marketplace.indiamart", "Store under the registered name", "https://www.indiamart.com/acme/"), *extra]
    return oem_scoring.evaluate_tests(oem_scoring.load_rules(CFG), found, CIN, "Acme Widgets Pvt Ltd")


def test_own_website_contact_page_and_store_page_each_earn_full_marks_from_one_source():
    rows = _first_party_rows()
    for no in (23, 24, 25):
        assert rows[no]["level"] == "PUBLIC_AGREE" and rows[no]["score"] == rows[no]["marks"], (no, rows[no]["level"], rows[no]["notes"])
    assert rows[23]["value"] == "acme-widgets.example" and len(rows[23]["citations"]) == 1  # the registry pages are not website claims


def test_registry_pages_repeating_the_name_are_not_an_official_website():
    from backend.app.schemas.evidence import AccessStatus, Evidence, VerificationStatus
    from backend.app.services import oem_scoring
    e = Evidence(application_id="a", verification_run_id="r", field_name="website.official", observed_value="ACME WIDGETS PRIVATE LIMITED",
                 source_name="t", source_url="https://www.tofler.in/acme", access_status=AccessStatus.ACCESSIBLE, verification_status=VerificationStatus.UNVERIFIED)
    assert oem_scoring.evaluate_tests(oem_scoring.load_rules(CFG), [e], CIN, "Acme")[23]["level"] == "UNRESOLVED"


def test_fresh_flag_is_accepted_by_the_ui_start_body_and_registers_the_run():
    from backend.app.api.ui import UiStart
    assert UiStart(entity_name="Acme", gstin=CIN, fresh=True).fresh is True and UiStart().fresh is False
