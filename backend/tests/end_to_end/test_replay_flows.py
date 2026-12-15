import io
import json
import socket

import pytest
from openpyxl import load_workbook

from backend.tests.conftest import OFFICER


def run_case(client, case):
    r = client.post(f"/api/v1/demo/cases/{case}/run?wait=true")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["state"] == "COMPLETED", body
    return body["application_id"]


def rec(client, app_id):
    return client.get(f"/api/v1/applications/{app_id}/scorecard").json()


@pytest.mark.parametrize("case,expected", [("case_01_complete", "RECOMMEND_APPROVAL"), ("case_02_partial", "NEEDS_HUMAN_VERIFICATION"),
                                           ("case_03_mismatch", "RECOMMEND_REJECTION")])
def test_three_cases(client, case, expected):
    app_id = run_case(client, case)
    sc = rec(client, app_id)
    assert sc["recommendation"]["recommendation"] == expected
    assert sc["recommendation"]["final_decision_status"] == "PENDING_HUMAN_REVIEW"
    assert client.get(f"/api/v1/applications/{app_id}").json()["status"] == "PENDING_HUMAN_REVIEW"
    assert sc["recommendation"]["mode"] == "REPLAY" and "synthetic_notice" in sc["recommendation"]


def test_no_external_calls_in_replay(client, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used in replay mode")
    monkeypatch.setattr(socket.socket, "connect", boom)
    run_case(client, "case_01_complete")


def test_partial_case_tasks_and_manual_recalculation(client):
    app_id = run_case(client, "case_02_partial")
    before = rec(client, app_id)
    tasks = client.get(f"/api/v1/applications/{app_id}/manual-tasks").json()["tasks"]
    assert tasks
    statuses = {e["access_status"] for e in client.get(f"/api/v1/applications/{app_id}/evidence").json()["evidence"]}
    assert {"CAPTCHA_REQUIRED", "LOGIN_REQUIRED", "NOT_FOUND"} <= statuses
    assert any(t["official_portal_url"] for t in tasks)
    assert before["scorecard"]["metrics"]["evidence_coverage"] < 100
    # unauthenticated reviewer is refused
    assert client.post(f"/api/v1/applications/{app_id}/manual-review", json={"task_id": tasks[0]["task_id"], "action": "CONFIRM_MATCH"}).status_code == 403

    def submit(task_pred, overlay, observed):
        t = next(t for t in client.get(f"/api/v1/applications/{app_id}/manual-tasks").json()["tasks"] if task_pred(t))
        r = client.post(f"/api/v1/applications/{app_id}/manual-review", headers=OFFICER, json={
            "task_id": t["task_id"], "action": "CONFIRM_MATCH", "observed_value": observed, "comments": "checked passport copy",
            "evidence_note": "Passport copy seen by officer", "overlay": overlay})
        assert r.status_code == 200, r.text
        return r.json()

    submit(lambda t: "Vikram Shah" in t["field_name"] and t["field_name"].startswith("person"), {"person": "Vikram Shah", "nationality": "India", "proof": "passport"}, "India")
    out = submit(lambda t: "Annexure V" in t["field_name"], {"docs.annV": True}, "Annexure V(a) received")
    after = rec(client, app_id)
    assert out["recalculated"]["revision"] >= 2
    assert after["scorecard"]["metrics"]["evidence_coverage"] > before["scorecard"]["metrics"]["evidence_coverage"]
    assert after["scorecard"]["overall_confidence"] > before["scorecard"]["overall_confidence"]
    ev = client.get(f"/api/v1/applications/{app_id}/evidence?revision=1").json()
    assert ev["revision"] == 1 and len(ev["revisions"]) >= 2  # history preserved, not overwritten
    assert any(e["access_status"] == "MANUAL_EVIDENCE" for e in client.get(f"/api/v1/applications/{app_id}/evidence").json()["evidence"])


def test_decisions_require_officer_and_current_run(client):
    app_id = run_case(client, "case_01_complete")
    run_id = client.get(f"/api/v1/applications/{app_id}").json()["latest_run_id"]
    body = {"decision": "APPROVED", "reason": "Reviewed scorecard and evidence", "verification_run_id": run_id}
    assert client.post(f"/api/v1/applications/{app_id}/decision", json=body).status_code == 403  # unauthorised / AI agents have no credentials
    assert client.post(f"/api/v1/applications/{app_id}/decision", headers={"X-Officer-Id": "officer1", "X-Officer-Token": "wrong"}, json=body).status_code == 403
    stale = client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER, json={**body, "verification_run_id": "00000000-0000-4000-8000-000000000000"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_run"
    assert client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER, json={**body, "reason": "x"}).status_code == 422
    ok = client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER, json=body)
    assert ok.status_code == 201 and ok.json()["reviewer_id"] == "officer1" and ok.json()["rules_version"]
    assert client.get(f"/api/v1/applications/{app_id}").json()["status"] == "APPROVED"
    assert client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER, json=body).status_code == 409
    audit = client.get(f"/api/v1/applications/{app_id}/audit").json()
    assert any(a["action"] == "decision.recorded" for a in audit["audit"]) and len(audit["decisions"]) == 1


def test_human_rejection_of_mismatch_case(client):
    app_id = run_case(client, "case_03_mismatch")
    run_id = client.get(f"/api/v1/applications/{app_id}").json()["latest_run_id"]
    r = client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER,
                    json={"decision": "REJECTED", "reason": "Border-country beneficial owner, no DPIIT registration", "verification_run_id": run_id})
    assert r.status_code == 201 and client.get(f"/api/v1/applications/{app_id}").json()["status"] == "REJECTED"


def test_stale_revision_decision_refused(client):
    app_id = run_case(client, "case_02_partial")
    run_id = client.get(f"/api/v1/applications/{app_id}").json()["latest_run_id"]
    client.post(f"/api/v1/applications/{app_id}/recalculate", headers=OFFICER)
    r = client.post(f"/api/v1/applications/{app_id}/decision", headers=OFFICER,
                    json={"decision": "REVIEW_PENDING", "reason": "stale test", "verification_run_id": run_id, "revision": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_revision"


def test_excel_export(client):
    app_id = run_case(client, "case_03_mismatch")
    r = client.get(f"/api/v1/applications/{app_id}/export")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Profile Table", "Verification", "Citations", "Application Summary", "Company Registration", "Ownership and Directors", "Product Verification", "Evidence Ledger",
                             "Weightage Scorecard", "Manual Verification", "AI Recommendation", "Human Decision", "Audit History"]
    summary = {row[0].value: row[1].value for row in wb["Application Summary"].iter_rows(min_row=2)}
    assert "SYNTHETIC" in summary["Evidence source notice"] and summary["Rule version"]
    ws = wb["Evidence Ledger"]
    assert any(ws.cell(i, 8).hyperlink for i in range(2, ws.max_row + 1))
    assert any(str(ws.cell(i, 17).value).startswith("SYNTHETIC") for i in range(2, ws.max_row + 1))


def test_duplicate_verify_does_not_start_second_run(client):
    from backend.app.schemas.application import ApplicationForm
    form = ApplicationForm(**json.loads(open("backend/demo_cases/case_01_complete/form.json", encoding="utf-8").read()))
    app = client.post("/api/v1/applications", json={"form": form.model_dump()}).json()
    a = client.post(f"/api/v1/applications/{app['application_id']}/verify", headers={"Idempotency-Key": "k1"})
    b = client.post(f"/api/v1/applications/{app['application_id']}/verify", headers={"Idempotency-Key": "k1"})
    assert a.status_code == 202 and b.status_code == 200 and a.json()["run_id"] == b.json()["run_id"]


def test_sse_stream_and_resume(client):
    app_id = run_case(client, "case_02_partial")
    text = client.get(f"/api/v1/applications/{app_id}/stream").text
    events = [json.loads(ln[6:]) for ln in text.splitlines() if ln.startswith("data: ")]
    types = [e["event_type"] for e in events]
    for must in ("verification.started", "agent.started", "evidence.collected", "evidence.unavailable", "agent.completed", "scoring.completed",
                 "recommendation.generated", "manual_review.required", "verification.finished"):
        assert must in types, must
    prog = [e["progress"] for e in events]
    assert prog == sorted(prog) and prog[-1] == 1.0
    mid = events[len(events) // 2]["event_id"]
    resumed = [json.loads(ln[6:]) for ln in client.get(f"/api/v1/applications/{app_id}/stream", headers={"Last-Event-ID": str(mid)}).text.splitlines() if ln.startswith("data: ")]
    assert resumed and all(e["event_id"] > mid for e in resumed)


def test_upload_validation(client):
    form = json.loads(open("backend/demo_cases/case_01_complete/form.json", encoding="utf-8").read())
    app = client.post("/api/v1/applications", json={"form": form}).json()["application_id"]
    ok = client.post(f"/api/v1/applications/{app}/documents", files=[("files", ("note.txt", b"annexure text", "text/plain"))])
    assert ok.status_code == 201
    assert client.post(f"/api/v1/applications/{app}/documents", files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))]).status_code == 415
    assert client.post(f"/api/v1/applications/{app}/documents", files=[("files", ("fake.pdf", b"not a pdf", "application/pdf"))]).status_code == 415
    assert client.post(f"/api/v1/applications/{app}/documents", files=[("files", ("../../x.txt", b"hi", "text/plain"))]).status_code == 201


def test_invalid_application_and_ids(client):
    assert client.post("/api/v1/applications", json={"form": {"applicant": {"role": "Buyer", "name": "x"}}}).status_code == 422
    assert client.get("/api/v1/applications/not-a-uuid").status_code == 422
    assert client.get("/api/v1/applications/00000000-0000-4000-8000-000000000000").status_code == 404
    assert client.get("/api/v1/health").json()["status"] == "ok"
    assert client.get("/api/v1/demo/cases").json()["cases"]
