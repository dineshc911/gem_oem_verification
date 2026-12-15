"""Probe42 is level 3: it runs only after the free research levels leave gaps, and it is not run when they do not."""
import json
import time

from fastapi.testclient import TestClient

from backend.app.agents import runner
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services import execution_manager as em
from backend.app.services import probe42_evidence

FORM = json.loads(open("backend/demo_cases/case_01_complete/form.json", encoding="utf-8").read())


def _run(tmp_path, monkeypatch, gaps, source="database"):
    calls = {"research": 0, "probe42": 0}

    async def fake_research(s, app_id, run_id, form, emit):
        calls["research"] += 1
        return {"evidence": [], "agents": {}, "usage": {"external_calls": 0}}

    async def fake_collect(settings, form, app_id, run_id, client=None):
        assert calls["research"] == 1  # the paid source is called AFTER the free research, never before
        calls["probe42"] += 1
        return {"evidence": [], "form": form, "gstin_confirmed": False, "fields": set()}

    monkeypatch.setattr(runner, "run_research", fake_research)
    monkeypatch.setattr(probe42_evidence, "collect", fake_collect)
    if gaps is not None:
        monkeypatch.setattr(em.ExecutionManager, "_level3_gaps", lambda self, *a: gaps)
    s = Settings(_env_file=None, data_dir=tmp_path / "d", execution_mode="live", llm_provider="domo", domo_instance="https://x.domo.com/api",
                 domo_model_id="m", domo_developer_token="tok", tavily_api_key="tvly", probe42_api_key="k", probe42_base_url="https://p.example", level3_source=source,
                 llm_explanation=False)
    with TestClient(create_app(s)) as c:
        app_id = c.post("/api/v1/applications", json={"form": FORM}).json()["application_id"]
        assert c.post(f"/api/v1/applications/{app_id}/verify").status_code == 202
        for _ in range(150):
            st = c.get(f"/api/v1/applications/{app_id}/status").json()
            if st.get("state") in ("COMPLETED", "FAILED"):
                break
            time.sleep(0.2)
        assert st["state"] == "COMPLETED", st
        stream = c.get(f"/api/v1/applications/{app_id}/stream").text
    events = [json.loads(x[6:]) for x in stream.split("\n") if x.startswith("data: ")]
    return calls, [e for e in events if e["event_type"] == "escalation.decided"]


def test_probe42_runs_after_research_when_gaps_remain(tmp_path, monkeypatch):
    calls, esc = _run(tmp_path, monkeypatch, ["nationality", "land_border"])
    assert calls == {"research": 1, "probe42": 1}
    assert esc[0]["metadata"]["items"] == ["nationality", "land_border"]


def test_probe42_not_called_when_free_levels_verified_everything(tmp_path, monkeypatch):
    calls, esc = _run(tmp_path, monkeypatch, [])
    assert calls == {"research": 1, "probe42": 0} and esc[0]["metadata"]["items"] == []


def test_without_free_evidence_every_probe42_item_is_a_gap(tmp_path, monkeypatch):
    calls, esc = _run(tmp_path, monkeypatch, None)  # real gap check on empty research: nothing verified
    assert calls["probe42"] == 1 and {"nationality", "land_border", "registered_office", "directors"} <= set(esc[0]["metadata"]["items"])


def test_level3_is_off_by_default(tmp_path, monkeypatch):
    from backend.app.config import Settings
    assert Settings(_env_file=None).level3_source == "off"
    calls, esc = _run(tmp_path, monkeypatch, ["nationality"], source="off")
    assert calls == {"research": 1, "probe42": 0} and esc == []
