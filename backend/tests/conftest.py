import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.chdir(ROOT.parent)  # some tests use paths such as backend/demo_cases relative to the folder that holds backend/ and frontend/


@pytest.fixture
def cfg_dir():
    return ROOT / "config"


@pytest.fixture
def form():
    def load(case):
        return json.loads((ROOT / "demo_cases" / case / "form.json").read_text(encoding="utf-8"))
    return load


@pytest.fixture
def settings(tmp_path, monkeypatch):
    from backend.app.config import Settings
    return Settings(_env_file=None, data_dir=tmp_path / "data", config_dir=ROOT / "config", execution_mode="replay")


@pytest.fixture
def client(settings):
    from fastapi.testclient import TestClient

    from backend.app.main import create_app
    with TestClient(create_app(settings)) as c:
        yield c


OFFICER = {"X-Officer-Id": "officer1", "X-Officer-Token": "demo-officer-token"}


@pytest.fixture(autouse=True)
def _no_free_tool_network(monkeypatch):
    """Unit tests never reach the internet: the free tools (GLEIF, RDAP) answer 'unavailable' unless a test replaces them."""
    from backend.app.services import equitymaster_shp, gleif_lookup, listed_shareholding, nse_shp, rdap_lookup

    async def gleif(cin, client=None):
        return {"status": "unavailable", "url": gleif_lookup.api_url(cin)}

    async def rdap(site, client=None):
        return {"status": "unavailable", "url": rdap_lookup.BASE + site, "domain": site}
    monkeypatch.setattr(gleif_lookup, "lookup", gleif)
    monkeypatch.setattr(rdap_lookup, "lookup", rdap)

    async def screener(cin, name, evidence, client=None):
        return {"status": "unavailable"}
    monkeypatch.setattr(listed_shareholding, "lookup", screener)

    async def nse(symbol, client=None):
        return {"status": "unavailable"}
    monkeypatch.setattr(nse_shp, "lookup", nse)

    async def eqm(name, cin, evidence=None, client=None):
        return {"status": "unavailable"}
    monkeypatch.setattr(equitymaster_shp, "lookup", eqm)
