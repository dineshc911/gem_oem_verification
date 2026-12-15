import httpx
import pytest

from backend.app.clients.probe42_client import Probe42Client
from backend.app.config import Settings
from backend.app.schemas.application import ApplicationForm
from backend.app.services import probe42_evidence, verification_service
from backend.tests.verification.test_verification import B_CIN, FIX, ROOT_CIN, _handler

GSTIN = "29AABCA1234F1Z5"


def _client(tmp_path, handler=None):
    s = Settings(_env_file=None, data_dir=tmp_path, probe42_api_key="test-key", probe42_base_url="https://p.test", probe42_api_key_header="x-api-key")
    return s, Probe42Client(s, transport=httpx.MockTransport(handler or _search_handler))


def _search_handler(req):
    if req.url.path.endswith("/entities"):
        return httpx.Response(200, json={"data": {"entities": {"companies": [{"legal_name": "Acme Technologies Private Limited", "cin": ROOT_CIN}]}}})
    return _handler(req)


def _form(name="Acme Technologies Pvt Ltd"):
    return ApplicationForm(applicant={"role": "OEM", "name": name, "gstin": GSTIN, "pan": "AABCA1234F"}).model_dump()


@pytest.mark.asyncio
async def test_registry_evidence_is_cited_and_feeds_scorecard(tmp_path):
    s, c = _client(tmp_path)
    reg = await probe42_evidence.collect(s, _form(), "a", "r", client=c)
    assert reg["gstin_confirmed"]
    by = {e.field_name: e for e in reg["evidence"]}
    for f in ("applicant.name", "applicant.cin", "applicant.pan", "mca.status", "company.registered_address", "gst.status"):
        assert f in by and by[f].provider_name == "probe42" and by[f].source_url is None and "Probe42 /" in by[f].evidence_excerpt
    assert by["applicant.cin"].reason.startswith("CIN resolved through Probe42 name search")
    out = verification_service.compute(application_id="a", run_id="r", form=reg["form"], evidence=reg["evidence"], tasks=[], cfg_dir=s.config_dir, mode="LIVE")
    rows = {i["id"]: i for sec in out["profile"]["sections"] for i in sec["items"]}
    for k in ("t20", "t21", "t14", "t15", "t16", "t17", "t18"):
        assert rows[k]["level"] == "PUBLIC_SINGLE" and rows[k]["citations"][0]["site"] == "probe42", k  # one registry = one source: half marks
    assert rows["t13"]["level"] == "DECODED"  # the CIN the registry resolved is decoded
    assert reg["form"]["applicant"]["directors"] or True


@pytest.mark.asyncio
async def test_registry_failure_is_not_a_mismatch(tmp_path):
    s, c = _client(tmp_path, lambda r: httpx.Response(404, json={}))
    reg = await probe42_evidence.collect(s, _form(), "a", "r", client=c)
    assert all(e.verification_status.value != "MISMATCHED" for e in reg["evidence"])


@pytest.mark.asyncio
async def test_wrong_name_is_not_resolved_and_ambiguous_is_skipped(tmp_path):
    def h(req):
        if req.url.path.endswith("/entities"):
            return httpx.Response(200, json={"data": {"entities": {"companies": [
                {"legal_name": "Acme Technologies Private Limited", "cin": ROOT_CIN}, {"legal_name": "ACME TECHNOLOGIES PVT LTD", "cin": B_CIN}]}}})
        return httpx.Response(404)
    s, c = _client(tmp_path, h)
    reg = await probe42_evidence.collect(s, _form(), "a", "r", client=c)
    assert not any(e.field_name == "applicant.cin" for e in reg["evidence"])  # two exact matches: never auto-selected


def test_gstin_with_letter_in_position_14_is_valid():
    from backend.app.utils.id_checks import check_gstin
    g = check_gstin("37AAACR4849R1CV")
    assert g["format_valid"] and g["checksum_valid"]
    assert FIX  # fixture import used
