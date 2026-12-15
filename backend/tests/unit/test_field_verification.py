"""Deterministic field verification: decode, normalise, count distinct domains, pick the home GSTIN. Hand-made findings only."""
from backend.app.schemas.evidence import AccessStatus, Evidence
from backend.app.services import field_verification as fv
from backend.app.utils.identifiers import decode_cin, entity_type_conflict


def f(field, value, url, access=AccessStatus.ACCESSIBLE):
    return Evidence(application_id="a", verification_run_id="r", agent_name="government", field_name=field, observed_value=value,
                    source_name=url, source_url=url, source_type="registry_aggregator", access_status=access)


# ---- decode_cin
def test_decode_cin_listed_unlisted_types_and_llpin():
    u = decode_cin("U32109TN2008FTC120482")
    assert u["valid"] and u["listed"] == "U" and u["state_name"] == "Tamil Nadu" and u["gst_state_code"] == "33" and u["type"] == "FTC" and u["year"] == 2008
    lst = decode_cin("L32101UP1993PLC066581")
    assert lst["listed"] == "L" and lst["type"] == "PLC" and lst["gst_state_code"] == "09"
    assert decode_cin("U72900KA2015PTC080901")["type"] == "PTC"
    llp = decode_cin("AAB-1234")
    assert llp["valid"] and llp["kind"] == "LLPIN" and llp["type"] == "LLP"
    assert not decode_cin("U32109XX2008FTC12048")["valid"]
    assert fv.verify_cin_format(u)["status"] == fv.DECODED and fv.verify_cin_format(decode_cin("nonsense"))["status"] == fv.MISMATCH


def test_private_name_with_a_public_cin_is_flagged():
    assert entity_type_conflict("Acme Pvt. Ltd.", decode_cin("L32101UP1993PLC066581"))
    assert entity_type_conflict("Acme Private Limited", decode_cin("U72900KA2015PTC080901")) is None


# ---- normalize / names
def test_normalize_names_dates_addresses_dins_and_ids():
    assert fv.normalize("applicant.name", "Acme Products Pvt. Ltd.") == fv.normalize("applicant.name", "ACME PRODUCTS PRIVATE LIMITED")
    assert fv.normalize("applicant.name", "Alpha & Beta Ltd") == fv.normalize("applicant.name", "Beta and Alpha Limited")  # & and word order
    assert fv.normalize("company.incorporation_date", "20-Jun-2008") == fv.normalize("company.incorporation_date", "20th June 2008") == "2008-06-20"
    assert fv.normalize("director.din:X", "123456") == "00123456"
    assert fv.normalize("applicant.pan", "aaacx 1234 f") == "AAACX1234F"
    assert fv.same("company.registered_address", fv.normalize("company.registered_address", "12, Main Road, Chennai - 600 028"),
                   fv.normalize("company.registered_address", "12 Main Road, Chennai, Tamil Nadu 600028"))
    assert fv.normalize("social.linkedin", "Not found") is None


def test_name_rules():
    assert fv.name_status("Gamma Industries Private Limited", "Industries Gamma Pvt Ltd") == fv.VERIFIED  # reordered = match
    assert fv.name_status("Omega Products Limited", "Omega Productions Pvt. Ltd.") == fv.MISMATCH
    assert fv.name_status("Sigma Electronics Pvt Ltd", "SIGMA ELECTRONICS INDIA PRIVATE LIMITED") == fv.PARTIAL


# ---- verify
def test_two_domains_verified_same_domain_counts_once_and_conflict():
    a, b = "https://www.site-a.com/p", "https://site-b.co.in/q"
    assert fv.verify("mca.status", [f("mca.status", "Active", a), f("mca.status", "ACTIVE", b)])["status"] == fv.VERIFIED
    dup = fv.verify("mca.status", [f("mca.status", "Active", a), f("mca.status", "Active", "https://sub.site-a.com/other")])
    assert dup["status"] == fv.SINGLE and fv.domain("https://x.y.site-b.co.in/z") == "site-b.co.in"
    c = fv.verify("company.incorporation_date", [f("company.incorporation_date", "2008-06-20", a), f("company.incorporation_date", "2009-01-01", b)])
    assert c["status"] == fv.CONFLICT and len(c["values"]) == 2 and len(c["citations"]) == 2
    blocked = f("mca.status", "Active", b, access=AccessStatus.ACCESS_DENIED)
    assert fv.verify("mca.status", [f("mca.status", "Active", a), blocked])["status"] == fv.SINGLE  # an unreadable page never counts
    assert fv.verify("mca.status", [])["status"] == fv.NOT_FOUND


def test_social_needs_one_site_and_marketplaces_can_be_not_applicable():
    assert fv.verify("social.linkedin", [f("social.linkedin", "https://linkedin.com/company/x", "https://www.x.com/")], social=True)["status"] == fv.SOCIAL
    na = fv.verify_marketplaces(["marketplace.indiamart"], [], "Contract manufacturing of PCBs for OEM customers", ["contract manufactur"])
    assert na["status"] == fv.NA
    assert fv.verify_marketplaces(["marketplace.indiamart"], [], "Retail of toys", ["contract manufactur"])["status"] == fv.NOT_FOUND


def test_directors_each_din_on_two_domains():
    a, b = "https://a.com/x", "https://b.org/y"
    ok = fv.verify_directors([f("director.din:P One", "00000011", a), f("director.din:P One", "11", b)])
    assert ok["status"] == fv.VERIFIED and ok["values"][0]["din"] == "00000011"
    assert fv.verify_directors([f("director.din:P One", "00000011", a)])["status"] == fv.SINGLE


# ---- GST
def test_home_gstin_is_picked_by_the_cin_state_code():
    a, b = "https://a.com/x", "https://b.org/y"
    regs = [f("gst.registrations", "27AAACX1234F1Z5 (Maharashtra); 33AAACX1234F1ZA (Tamil Nadu)", a), f("gst.registrations", "33AAACX1234F1ZA", b)]
    assert fv.home_gstin(regs, "33") == "33AAACX1234F1ZA" and fv.home_gstin(regs, "27") == "27AAACX1234F1Z5" and fv.home_gstin(regs, "07") is None
    r = fv.verify_gst_registration(regs, "33")
    assert r["status"] == fv.VERIFIED and r["value"] == "33AAACX1234F1ZA"
    assert fv.verify_pan(regs, "33AAACX1234F1ZA")["value"] == "AAACX1234F"
    assert fv.verify_pan([f("applicant.pan", "AAACZ9999Z", a)], "33AAACX1234F1ZA")["status"] == fv.CONFLICT
    st = fv.verify_gst_status(regs + [f("gst.status", "33AAACX1234F1ZA Active", a), f("gst.status", "Active", b)], "33")
    assert st["status"] == fv.VERIFIED  # b lists only the home GSTIN, so its bare "Active" counts for it
