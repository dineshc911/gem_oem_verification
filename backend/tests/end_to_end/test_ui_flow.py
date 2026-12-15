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
        assert cfg["execution_mode"] == "REPLAY" and [s["id"] for s in cfg["sections"]] == ["gov", "biz", "media", "dir"]
        assert sum(i["weight"] for s in cfg["sections"] for i in s["items"]) == 100 and len(cfg["agents"]) == 4
        assert c.post("/api/v1/ui/verifications", json={"entity_name": "A", "gstin": ""}).status_code == 422

        r = c.post("/api/v1/ui/verifications", json={"demo_case_id": "case_03_mismatch"}).json()
        assert _wait(c, r["application_id"])["state"] == "COMPLETED"
        p = c.get(f"/api/v1/applications/{r['application_id']}/profile").json()
        prof = p["profile"]
        assert prof["land_border"]["border_countries"] == ["China"] and prof["land_border"]["border_direct_pct"] == 40
        assert any(f["severity"] == "hard" for f in prof["flags"]) and p["recommendation"]["final_decision_status"] == "PENDING_HUMAN_REVIEW"
        stream = c.get(f"/api/v1/applications/{r['application_id']}/stream").text
        events = [json.loads(line[6:])["event_type"] for line in stream.split("\n") if line.startswith("data: ")]
        assert "checks.completed" in events and "profile.scored" in events and events[-1] == "verification.finished"

        r = c.post("/api/v1/ui/verifications", json={"entity_name": "Acme Electricals Pvt Ltd", "gstin": "u72900ka2015ptc080901"}).json()
        assert r["gstin"] == "U72900KA2015PTC080901" and _wait(c, r["application_id"])["state"] == "COMPLETED"
        prof = c.get(f"/api/v1/applications/{r['application_id']}/profile").json()["profile"]
        gst = next(i for s in prof["sections"] for i in s["items"] if i["id"] == "cin_format")
        assert gst["status"] == "verified" and prof["score"] < 20  # replay without fixtures: only offline checks are real
        tasks = c.get(f"/api/v1/applications/{r['application_id']}/manual-tasks?status=ALL").json()
        assert not any(t["field_name"].startswith(("website.", "social.", "marketplace.")) for t in (tasks.get("items") or tasks.get("tasks") or []))
