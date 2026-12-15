"""The /ui page and its API: config, start (demo case and free entry), profile."""
import json
import time

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app


def _wait(c, app_id):
    for _ in range(100):
        st = c.get(f"/api/v1/applications/{app_id}/status").json()
        if st.get("state") in ("COMPLETED", "FAILED"):
            return st
        time.sleep(0.1)
    return st


def test_ui_page_config_and_runs(tmp_path):
    with TestClient(create_app(Settings(_env_file=None, data_dir=tmp_path / "d", execution_mode="replay"))) as c:
        page = c.get("/ui")
        # /ui serves the built frontend (frontend/dist); its script is a bundled asset under /ui/assets
        assert page.status_code == 200 and "OEM Verification" in page.text and "/ui/assets/" in page.text
        cfg = c.get("/api/v1/ui/config").json()
        assert cfg["execution_mode"] == "REPLAY" and [s["id"] for s in cfg["sections"]] == ["dir", "gov", "biz", "media"]
        assert sum(i["weight"] for s in cfg["sections"] for i in s["items"]) == 100 and len(cfg["agents"]) == 7
        assert c.post("/api/v1/ui/verifications", json={"entity_name": "A", "gstin": ""}).status_code == 422

        r = c.post("/api/v1/ui/verifications", json={"demo_case_id": "case_03_mismatch"}).json()
        assert _wait(c, r["application_id"])["state"] == "COMPLETED"
        p = c.get(f"/api/v1/applications/{r['application_id']}/profile").json()
        prof = p["profile"]
        assert prof["land_border"]["border_countries"] == ["China"] and prof["land_border"]["border_direct_pct"] == 40
        assert any(f["item"] == "land_border" for f in prof["flags"]) and prof["verdict"]["recommendation"] in ("Rejected", "Hold") and p["recommendation"]["final_decision_status"] == "PENDING_HUMAN_REVIEW"
        stream = c.get(f"/api/v1/applications/{r['application_id']}/stream").text
        events = [json.loads(line[6:])["event_type"] for line in stream.split("\n") if line.startswith("data: ")]
        assert "checks.completed" in events and "profile.scored" in events and events[-1] == "verification.finished"

        r = c.post("/api/v1/ui/verifications", json={"entity_name": "Acme Electricals Pvt Ltd", "gstin": "u72900ka2015ptc080901"}).json()
        assert r["gstin"] == "U72900KA2015PTC080901" and _wait(c, r["application_id"])["state"] == "COMPLETED"
        prof = c.get(f"/api/v1/applications/{r['application_id']}/profile").json()["profile"]
        gst = next(i for s in prof["sections"] for i in s["items"] if i["id"] == "t13")
        assert gst["status"] == "verified" and prof["score"] < 20  # replay without fixtures: only offline checks are real
        tasks = c.get(f"/api/v1/applications/{r['application_id']}/manual-tasks?status=ALL").json()
        assert not any(t["field_name"].startswith(("website.", "social.", "marketplace.")) for t in (tasks.get("items") or tasks.get("tasks") or []))


def test_live_start_streams_started_then_events_then_the_result(tmp_path, monkeypatch):
    """What the screen uses on a serverless host (VERCEL set): one request that answers `started` at once, streams the progress events
    and ends with the final result, so no second request has to find the run on another instance."""
    import json
    monkeypatch.setenv("VERCEL", "1")
    with TestClient(create_app(Settings(_env_file=None, data_dir=tmp_path / "d", execution_mode="replay"))) as c:
        assert c.get("/api/v1/ui/config").json()["stream_start"] is True
        with c.stream("POST", "/api/v1/ui/verifications/live", json={"demo_case_id": "case_03_mismatch"}) as r:
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            text = "".join(r.iter_text())
    blocks = [b for b in text.split("\n\n") if b.strip()]
    types = [next(ln[6:].strip() for ln in b.split("\n") if ln.startswith("event:")) for b in blocks]
    assert types[0] == "started" and types[-1] == "result" and "verification.finished" in types
    started = json.loads(blocks[0].split("data:", 1)[1])
    result = json.loads(blocks[-1].split("data:", 1)[1])
    assert started["application_id"] and result["profile"]["sections"] and "recommendation" in result["recommendation"]
