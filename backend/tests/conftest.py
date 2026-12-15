import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))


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
