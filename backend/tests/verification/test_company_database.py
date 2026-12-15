import asyncio

import pytest

from backend.app.clients.company_database import CompanyDatabaseClient
from backend.app.clients.probe42_client import Probe42NotFound
from backend.app.config import ROOT
from backend.app.services import probe42_evidence

DB = ROOT / "company_database"
ACER = "U31909KA1999PTC025698"


def test_database_holds_nine_companies_and_finds_them_by_cin_pan_and_name():
    c = CompanyDatabaseClient(DB)
    assert len(c.index()) >= 9 and c.configured()
    body = asyncio.run(c.company_comprehensive(ACER))["data"]
    assert body["company"]["legal_name"] == "ACER INDIA PRIVATE LIMITED"
    assert asyncio.run(c.company_comprehensive(body["company"]["pan"]))["data"]["company"]["cin"] == ACER  # lookup by PAN too
    hits = asyncio.run(c.search_entities("Acer India Pvt Ltd"))["data"]["entities"]["companies"]
    assert [h["cin"] for h in hits] == [ACER]


def test_unknown_or_unsafe_identifier_is_not_found_without_any_api_call():
    c = CompanyDatabaseClient(DB)  # no fallback: nothing can reach the network
    for bad in ("U00000XX0000XXX000000", "../../.env", ""):
        with pytest.raises(Probe42NotFound):
            asyncio.run(c.company_comprehensive(bad))


def test_level3_evidence_comes_from_the_database_and_cites_it():
    form = {"applicant": {"name": "ACER INDIA PRIVATE LIMITED", "cin": ACER, "gstin": "", "pan": ""}, "directors": [], "holders": [], "entities": [], "docs": {}}
    from backend.app.config import Settings
    r = asyncio.run(probe42_evidence.collect(Settings(_env_file=None), form, "a", "r", CompanyDatabaseClient(DB)))
    fields = {e.field_name for e in r["evidence"]}
    assert {"applicant.pan", "mca.status", "company.registered_address", "company.directors"} <= fields
    ev = next(e for e in r["evidence"] if e.field_name == "company.registered_address")
    assert ev.source_name.startswith("Probe42 company database") and "company_database" in ev.evidence_excerpt and ev.publication_date
