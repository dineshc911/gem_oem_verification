import json
from datetime import date

import httpx
import pytest

from backend.app.agents.verification_agent import VerificationAgent
from backend.app.clients.claude_client import ClaudeClient
from backend.app.clients.probe42_client import Probe42AuthError, Probe42Client, Probe42ConfigError
from backend.app.config import Settings
from backend.app.services import land_border_verification as lb
from backend.app.services import shareholder_verification as sv
from backend.app.utils import validators as v

ROOT_CIN, B_CIN = "U72900KA2015PTC080901", "U74999MH2010PTC123456"


def _settings(tmp_path, **kw):
    return Settings(_env_file=None, data_dir=tmp_path / "data", probe42_api_key="test-key", probe42_base_url="https://probe.test",
                    probe42_api_key_header="x-api-key", probe42_max_retries=2, **kw)


def _company(cin, name, holders, signatories=None, pct_rows=None):
    return {"data": {"company": {"legal_name": name, "cin": cin, "pan": "AABCA1234F", "efiling_status": "Active", "active_compliance": "ACTIVE",
                                 "incorporation_date": "2015-03-01",
                                 "registered_address": {"state": "Karnataka", "city": "Bengaluru", "pincode": "560001", "full_address": "1 MG Road"}},
                      "gst_details": [{"gstin": "29AABCA1234F1Z5", "status": "Active", "company_name": name}],
                      "authorized_signatories": signatories or [], "shareholdings_more_than_five_percent": holders,
                      "shareholdings": [{"financial_year": "2024-03-31", "shareholders": [
                          {"shareholders": "Promoter", "category": "Equity", "indian_held_no_of_shares": 15, "body_corporate_held_no_of_shares": 60,
                           "total_no_of_shares": 100}]}]},
            "metadata": {"last_updated": "2024-06-01"}}


FIX = {
    ROOT_CIN: _company(ROOT_CIN, "Acme Technologies Private Limited",
                       {"company": [{"name": "B Holdings Pvt Ltd", "cin": B_CIN, "no_of_shares": 60, "shareholding_percentage": 60}],
                        "individual": [{"name": "X Kumar", "din": "11111111", "no_of_shares": 15, "shareholding_percentage": 15}]},
                       [{"name": "X Kumar", "din": "11111111", "nationality": "Indian", "designation": "Director"}]),
    B_CIN: _company(B_CIN, "B Holdings Private Limited",
                    {"individual": [{"name": "Y Wang", "din": "22222222", "no_of_shares": 80, "shareholding_percentage": 80}],
                     "other": [{"name": "Foreign Holdco Ltd", "no_of_shares": 20, "shareholding_percentage": 20}]}),
}


def _handler(request: httpx.Request):
    path = request.url.path
    assert request.headers.get("x-api-key") == "test-key"
    for cin, body in FIX.items():
        if path.endswith(f"/{cin}/comprehensive-details"):
            return httpx.Response(200, json=body)
        if path.endswith(f"/{cin}/datastatus"):
            return httpx.Response(200, json={"data": {"data_status": {"efiling_status": "Active", "next_cin": None,
                                                                      "last_details_updated": date.today().isoformat(), "last_fin_year_end": "2024-03-31"}}})
    if path.endswith("/directors/22222222"):
        return httpx.Response(200, json={"data": {"director": {"din": "22222222", "name": "Y Wang", "nationality": "Chinese"}}})
    return httpx.Response(404, json={})


def _agent(tmp_path, handler=_handler):
    s = _settings(tmp_path)
    return VerificationAgent(s, Probe42Client(s, transport=httpx.MockTransport(handler)), ClaudeClient(s))


# ---- validators
def test_validators():
    assert v.is_cin(ROOT_CIN) and not v.is_cin("BAD")
    assert v.names_match("Acme Pvt. Ltd.", "ACME PRIVATE LIMITED")
    assert not v.names_match("Acme Ltd", "Acme Industries Ltd")
    assert v.pan_from_gstin("29AABCA1234F1Z5") == "AABCA1234F"
    assert v.mask_pan("AABCA1234F") == "AA******4F"
    assert v.mask_text_pans("pan AABCA1234F x") == "pan AAXXXXXXXF x"


# ---- shareholding
def test_pattern_uses_class_denominator_and_flags_gaps():
    body = FIX[ROOT_CIN]["data"]
    p = sv.analyse_pattern(body)
    pr = p["primary"]
    assert pr["bucket_percentages"]["CORPORATE_ENTITY"] == 60.0 and pr["coverage_percentage"] == 75.0 and pr["unclassified_percentage"] == 25.0


def test_missing_total_gives_none_not_zero():
    p = sv.analyse_pattern({"shareholdings": [{"financial_year": "2024", "category": "Equity", "indian_held_no_of_shares": 5}]})
    assert p["primary"]["bucket_percentages"] is None and p["primary"]["coverage_percentage"] is None


# ---- land border
def test_policy_screen_never_verified_when_unapproved_and_flags_exposure():
    pol = lb.Policy()
    r = lb.screen(pol, indian_incorporation=True, individuals=[{"name": "A", "nationality": "Chinese", "effective_pct": 10.0}], corporates=[],
                  directors=[], unresolved_branches=[], coverage_pct=100.0, foreign_pct=0, nri_pct=0)
    assert r["land_border_exposure_detected"] is True and r["identified_countries"] == ["China"] and r["compliance_status"] == "NEEDS_REVIEW"
    r2 = lb.screen(pol, indian_incorporation=True, individuals=[{"name": "A", "nationality": "Indian", "effective_pct": 100.0}], corporates=[],
                   directors=[], unresolved_branches=[], coverage_pct=100.0, foreign_pct=0, nri_pct=0)
    assert r2["compliance_status"] == "NEEDS_REVIEW" and not r2["policy_approved_by_compliance"]
    approved = lb.Policy({**pol.d, "approved_by_compliance": True})
    r3 = lb.screen(approved, indian_incorporation=True, individuals=[{"name": "A", "nationality": "Indian", "effective_pct": 100.0}], corporates=[],
                   directors=[], unresolved_branches=[], coverage_pct=100.0, foreign_pct=0, nri_pct=0)
    assert r3["compliance_status"] == "VERIFIED"


def test_foreign_non_border_is_not_exposure():
    r = lb.screen(lb.Policy(), indian_incorporation=True, individuals=[{"name": "A", "nationality": "American", "effective_pct": 10}], corporates=[],
                  directors=[], unresolved_branches=[], coverage_pct=100.0, foreign_pct=0, nri_pct=0)
    assert r["land_border_exposure_detected"] is not True


# ---- client
@pytest.mark.asyncio
async def test_client_refuses_undocumented_params(tmp_path):
    c = Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(_handler))
    with pytest.raises(Probe42ConfigError):
        await c.financial_document(ROOT_CIN, "doc1")   # document-id parameter name is still undocumented
    with pytest.raises(Probe42ConfigError):
        await c.incorporation_documents(ROOT_CIN, "COI")


@pytest.mark.asyncio
async def test_client_auth_error_and_caching(tmp_path):
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(401)
    c = Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(h))
    with pytest.raises(Probe42AuthError):
        await c.company_comprehensive(ROOT_CIN)
    assert n["c"] == 1  # auth failures are not retried
    ok = Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(_handler))
    await ok.company_comprehensive(ROOT_CIN)
    await ok.company_comprehensive(ROOT_CIN)
    assert ok.calls == 1


@pytest.mark.asyncio
async def test_not_configured(tmp_path):
    c = Probe42Client(Settings(_env_file=None, data_dir=tmp_path, probe42_api_key="", probe42_base_url=""))
    with pytest.raises(Probe42ConfigError):
        await c.company_comprehensive(ROOT_CIN)


# ---- agent
@pytest.mark.asyncio
async def test_full_run_indirect_ownership_and_exposure(tmp_path):
    res = await _agent(tmp_path).run("vid", "Acme Technologies Pvt Ltd", ROOT_CIN)
    oa = res["ownership_analysis"]
    owners = {x["name"]: x for x in oa["beneficial_owner_candidates"]}
    assert owners["Y Wang"]["effective_pct"] == 48.0 and owners["Y Wang"]["nationality"] == "Chinese"   # 60% x 80%
    assert owners["X Kumar"]["effective_pct"] == 15.0 and owners["X Kumar"]["nationality"] == "Indian"
    assert [u["name"] for u in oa["unresolved_branches"]] == ["Foreign Holdco Ltd"]
    assert oa["unverified_ultimate_ownership_percentage"] == 37.0   # 12 unresolved branch + 25 undisclosed remainder
    assert oa["all_shareholders_indian"] is None or oa["all_shareholders_indian"] is False
    lbv = res["land_border_verification"]
    assert lbv["land_border_exposure_detected"] is True and "China" in lbv["identified_countries"] and lbv["compliance_status"] == "NEEDS_REVIEW"
    assert res["verification_status"] == "NEEDS_REVIEW" and res["human_review_required"]
    assert res["incorporation"]["country_of_incorporation"] == "India"
    assert res["gst_details"][0]["verification_status"] in ("VERIFIED", "NEEDS_REVIEW") and res["evidence"]
    assert "AABCA1234F" not in json.dumps(res).replace("29AABCA1234F1Z5", "")   # raw PAN never leaves the service (a GSTIN embeds it by design)


@pytest.mark.asyncio
async def test_identity_mismatch_stops_ownership(tmp_path):
    res = await _agent(tmp_path).run("vid", "Totally Different Name Pvt Ltd", ROOT_CIN)
    assert res["verification_status"] == "MISMATCH" and not res.get("shareholders")


@pytest.mark.asyncio
async def test_not_found_is_unknown(tmp_path):
    res = await _agent(tmp_path).run("vid", "Acme", "U11111KA2000PTC000001")
    assert res["verification_status"] == "UNKNOWN"


@pytest.mark.asyncio
async def test_circular_and_depth_limit(tmp_path):
    A, Bc = "U11111KA2000PTC000001", "U22222KA2000PTC000002"
    fx = {A: _company(A, "A Pvt Ltd", {"company": [{"name": "B Pvt Ltd", "cin": Bc, "shareholding_percentage": 100}]}),
          Bc: _company(Bc, "B Pvt Ltd", {"company": [{"name": "A Pvt Ltd", "cin": A, "shareholding_percentage": 100}]})}

    def h(req):
        for k, b in fx.items():
            if req.url.path.endswith(f"/{k}/comprehensive-details"):
                return httpx.Response(200, json=b)
        return httpx.Response(404)
    res = await _agent(tmp_path, h).run("v", "A Pvt Ltd", A)
    assert res["ownership_analysis"]["circular_ownership"]


# ---- API
def test_api_flow(tmp_path):
    from fastapi.testclient import TestClient

    from backend.app.main import create_app
    s = Settings(_env_file=None, data_dir=tmp_path / "data", config_dir=__import__("pathlib").Path(__file__).resolve().parents[2] / "config",
                 execution_mode="replay", embed_mcp=False, probe42_api_key="test-key", probe42_base_url="https://probe.test",
                 probe42_api_key_header="x-api-key")
    with TestClient(create_app(s)) as c:
        c.app.state.verification_agent = VerificationAgent(s, Probe42Client(s, transport=httpx.MockTransport(_handler)), ClaudeClient(s))
        bad = c.post("/api/v1/verification/company", json={"company_name": "Acme", "cin": "nope"})
        assert bad.status_code == 422
        r = c.post("/api/v1/verification/company", json={"company_name": "Acme Technologies Pvt Ltd", "cin": ROOT_CIN.lower()})
        assert r.status_code == 202
        vid = r.json()["verification_id"]
        g = c.get(f"/api/v1/verification/{vid}")
        assert g.status_code == 200 and g.json()["state"] == "COMPLETED" and g.json()["verification_status"] == "NEEDS_REVIEW"
        for sub in ("shareholders", "ownership", "evidence"):
            assert c.get(f"/api/v1/verification/{vid}/{sub}").status_code == 200
        assert c.get("/api/v1/verification/not-a-uuid").status_code == 422
        assert c.get("/api/v1/health").status_code == 200


# ---- search entities, director network, name resolution
@pytest.mark.asyncio
async def test_search_and_network_request_shape(tmp_path):
    seen = []

    def h(req):
        seen.append((req.url.path, dict(req.url.params)))
        return httpx.Response(200, json={"data": {"entities": {"companies": []}}})
    c = Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(h))
    await c.search_entities("Acme", "560001")
    await c.director_network("11111111")
    assert json.loads(seen[0][1]["filters"]) == {"nameStartsWith": "Acme", "pinCode": "560001"}
    assert seen[1][1] == {"din": "11111111"}


@pytest.mark.asyncio
async def test_associations_reuse_comprehensive_then_api(tmp_path):
    from backend.app.services import director_network_service as dn
    from backend.app.services.evidence_service import EvidenceCollector
    calls = []

    def h(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"data": {"director": [{"name": "Y", "din": "22222222", "network": {"companies": [{"cin": B_CIN, "legal_name": "B"}], "llps": []}}]}})
    c = Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(h))
    body = {"director_network": [{"name": "X", "din": "11111111", "network": {"companies": [{"cin": ROOT_CIN, "legal_name": "A"}]}}]}
    out, notes = await dn.associations(c, body, [("X", "11111111"), ("Y", "22222222"), ("Z", None)], EvidenceCollector())
    assert [o["source"] for o in out] == ["comprehensive-details", "director-network-api"] and len(calls) == 1 and "shareholding" in out[0]["note"]


@pytest.mark.asyncio
async def test_name_resolution_unique_vs_ambiguous(tmp_path):
    from backend.app.services.evidence_service import EvidenceCollector
    from backend.app.services.ownership_analysis import _resolve_by_name

    def mk(companies):
        return Probe42Client(_settings(tmp_path), transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": {"entities": {"companies": companies}}})))
    h = {"name": "B Holdings Pvt Ltd", "type": "OTHER", "id": None}
    node = {}
    cin, h2 = await _resolve_by_name(mk([{"legal_name": "B Holdings Private Limited", "cin": B_CIN}]), h, node, EvidenceCollector())
    assert cin == B_CIN and h2["type"] == "COMPANY"
    node = {}
    cin, _ = await _resolve_by_name(mk([{"legal_name": "B Holdings Private Limited", "cin": B_CIN},
                                        {"legal_name": "B HOLDINGS PVT LTD", "cin": "U11111KA2000PTC000001"}]), h, node, EvidenceCollector())
    assert cin is None and "not auto-selected" in node["name_search"]
    node = {}
    cin, _ = await _resolve_by_name(mk([{"legal_name": "B Holdings Services Ltd", "cin": B_CIN}]), h, node, EvidenceCollector())
    assert cin is None   # similar but not exact: never auto-selected


@pytest.mark.asyncio
async def test_mismatch_lists_candidates_without_selecting(tmp_path):
    def h(req):
        if "/entities" in req.url.path:
            return httpx.Response(200, json={"data": {"entities": {"companies": [{"legal_name": "Other Co", "cin": B_CIN, "status": "ACTIVE"}]}}})
        return _handler(req)
    res = await _agent(tmp_path, h).run("v", "Other Co", ROOT_CIN)
    assert res["verification_status"] == "MISMATCH" and any("Candidate entities" in m for m in res["missing_information"])
    assert res["company"]["cin"] == ROOT_CIN
